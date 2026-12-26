"""FastAPI server untuk Cloud AI Smart Parking (Bagian 8 PLAN.md).

Menjalankan inferensi slot parkir (EMPTY/OCCUPIED + confidence) menggunakan ONNX Runtime
(default untuk deploy ringan di Vercel) atau PyTorch (.pt), menerima event IR, telemetri
ESP32 FreeRTOS, serta menyimpan observasi & state runtime ke Supabase.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from auto_roi import detect_parking_slots_auto
from cloud_inference import ParkingSlotClassifier
from collect import fetch_jpeg
from common import load_config, read_rois, scale_rois_to_frame, write_rois
from ir_processor import IRProcessor
from supabase_store import SupabaseStore

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - opsional jika python-dotenv belum terpasang
    load_dotenv = None


DEFAULT_ONNX = "experiments/task3_mobilenetv3_small_public/best.onnx"
DEFAULT_PT = "experiments/task3_mobilenetv3_small_public/best.pt"
LIVE_DB_HEARTBEAT_S = 30.0


class IREventPayload(BaseModel):
    event_id: int
    event_type: Literal["ENTRY", "EXIT"]
    sensor_id: str
    timestamp: str
    status: str = "DETECTED"


class EdgeSlotTelemetry(BaseModel):
    slot_id: str
    output: Literal["EMPTY", "OCCUPIED", "UNCERTAIN"]
    system_state: Literal["NORMAL", "UNCERTAIN", "DEGRADED", "FAULT"]


class EdgeTelemetryPayload(BaseModel):
    device_id: str = "ESP32_MAIN_01"
    camera_id: str = "CAM_01"
    occupied_count: int
    total_slots: int
    valid: bool
    system_state: Literal["NORMAL", "UNCERTAIN", "DEGRADED", "FAULT"]
    parking_status: str = "KOSONG"
    emergency: bool = False
    gate_open: bool = False
    ir_entry_event: int = 0
    ir_exit_event: int = 0
    slots: list[EdgeSlotTelemetry] = []


class SlotBox(BaseModel):
    x: int
    y: int
    w: int
    h: int


class RoisPayload(BaseModel):
    camera_id: str = "CAM_01"
    image_size: list[int]
    calibrated_at: str | None = None
    slots: dict[str, SlotBox]


class AppState:
    initialized: bool = False
    cfg: dict
    classifier: ParkingSlotClassifier | None = None
    rois: dict | None = None
    store: SupabaseStore
    ir: IRProcessor
    latest_observations: dict[str, dict]
    latest_telemetry: dict[str, dict]
    recent_observations: deque[dict]
    recent_ir_events: deque[dict]
    latest_frame_jpeg: dict[str, bytes]
    latest_raw_jpeg: dict[str, bytes]
    latest_frame_id: dict[str, str]
    last_raw_saved_at: dict[str, float]
    last_db_signature: dict[str, tuple[tuple[str, str], ...]]
    last_db_saved_at: dict[str, float]


state = AppState()


def _is_cloud_hosted() -> bool:
    return bool(os.getenv("VERCEL") or os.getenv("RENDER"))


def _is_newer_iso(candidate: str | None, current: str | None) -> bool:
    if not candidate:
        return False
    if not current:
        return True
    try:
        dt_cand = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
        dt_curr = datetime.fromisoformat(current.replace("Z", "+00:00"))
        return dt_cand > dt_curr
    except ValueError:
        return candidate > current


def _decode_image_bytes(raw: bytes) -> np.ndarray:
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(status_code=400, detail="File gambar tidak dapat didekode.")
    return img


def _encode_bounded_jpeg(img: np.ndarray, max_bytes: int = 240_000) -> bytes:
    for quality in (82, 72, 60, 48, 38):
        ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if ok and len(buf) <= max_bytes:
            return buf.tobytes()
    h, w = img.shape[:2]
    if w > 1280:
        scale = 1280.0 / w
        small = cv2.resize(img, (1280, max(1, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
        for quality in (75, 62, 50):
            ok, buf = cv2.imencode(".jpg", small, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
            if ok and len(buf) <= max_bytes:
                return buf.tobytes()
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), 40])
    return buf.tobytes() if ok else b""


def _render_annotated_jpeg(frame: np.ndarray, rois: dict, obs: dict) -> bytes:
    out = frame.copy()
    scaled_rois = scale_rois_to_frame(rois, out)
    preds = {s["slot_id"]: s for s in obs.get("slots", [])}
    for sid, box in scaled_rois.get("slots", {}).items():
        x, y, w, h = (int(box[k]) for k in ("x", "y", "w", "h"))
        info = preds.get(sid)
        if info is None:
            color, line2 = (160, 165, 175), "?"
        elif info["prediction"] == "OCCUPIED":
            color = (79, 90, 224)  # BGR coral-red (#E05A4F)
            line2 = f"OCC {info['confidence']:.2f}"
        else:
            color = (115, 182, 43)  # BGR emerald (#2BB673)
            line2 = f"EMP {info['confidence']:.2f}"
        cv2.rectangle(out, (x, y), (x + w, y + h), color, 2)
        tag_h = min(30, max(24, h))
        cv2.rectangle(out, (x, y), (x + w, y + tag_h), color, -1)
        cv2.putText(out, sid, (x + 3, y + 11), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(out, line2, (x + 3, y + 23), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (255, 255, 255), 1, cv2.LINE_AA)
    return _encode_bounded_jpeg(out, max_bytes=240_000)


def _resolve_model_path(root: Path) -> Path:
    ckpt_env = os.getenv("SMARTPARKING_MODEL", "").strip()
    if ckpt_env:
        p = Path(ckpt_env)
        return p if p.is_absolute() else (root / p)
    onnx_path = root / DEFAULT_ONNX
    if onnx_path.is_file():
        return onnx_path
    return root / DEFAULT_PT


def _init_state() -> None:
    cfg = load_config(os.getenv("SMARTPARKING_CONFIG") or None)
    root = cfg["_root"]
    if load_dotenv is not None and os.getenv("SMARTPARKING_SKIP_DOTENV") != "1":
        env_file = root / ".env"
        if env_file.is_file():
            load_dotenv(env_file, override=False)

    ckpt_path = _resolve_model_path(root)
    state.cfg = cfg
    state.classifier = ParkingSlotClassifier(ckpt_path) if ckpt_path.is_file() else None
    state.store = SupabaseStore()
    state.ir = IRProcessor()
    state.latest_observations = {}
    state.latest_telemetry = {}
    state.recent_observations = deque(maxlen=40)
    state.recent_ir_events = deque(maxlen=40)
    state.latest_frame_jpeg = {}
    state.latest_raw_jpeg = {}
    state.latest_frame_id = {}
    state.last_raw_saved_at = {}
    state.last_db_signature = {}
    state.last_db_saved_at = {}

    roi_path = cfg["paths"]["roi_file"]
    cam_id = cfg["camera"]["camera_id"]
    rois_env = os.getenv("SMARTPARKING_ROIS_JSON", "").strip()
    state.rois = None
    if rois_env:
        try:
            state.rois = json.loads(rois_env)
        except json.JSONDecodeError:
            state.rois = None
    if state.rois is None and state.store.enabled:
        state.rois = state.store.load_runtime_state(f"rois:{cam_id}")
    if state.rois is None and roi_path.is_file():
        state.rois = read_rois(roi_path)
    state.initialized = True


def _ensure_initialized() -> None:
    if not state.initialized:
        _init_state()


def _load_active_rois(cam_id: str) -> dict | None:
    roi_path = state.cfg["paths"]["roi_file"]
    if _is_cloud_hosted():
        if state.store.enabled:
            remote = state.store.load_runtime_state(f"rois:{cam_id}")
            if remote:
                state.rois = remote
        return state.rois
    if roi_path.is_file():
        state.rois = read_rois(roi_path)
    elif state.rois is None and state.store.enabled:
        state.rois = state.store.load_runtime_state(f"rois:{cam_id}")
    return state.rois


def _encode_clean_jpeg(img: np.ndarray, raw_bytes: bytes) -> bytes:
    """Pastikan frame mentah berukuran ringkas (<= 240 KB) untuk penyimpanan state serverless."""
    if raw_bytes.startswith(b"\xff\xd8") and len(raw_bytes) <= 240_000:
        return raw_bytes
    encoded = _encode_bounded_jpeg(img, max_bytes=240_000)
    return encoded or raw_bytes


def _get_latest_raw_bytes(cam_id: str) -> bytes | None:
    jpg = None
    if _is_cloud_hosted() and state.store.enabled:
        saved = state.store.load_runtime_state(f"latest_raw_frame:{cam_id}")
        if saved and saved.get("jpeg_b64"):
            try:
                jpg = base64.b64decode(saved["jpeg_b64"])
            except Exception:
                jpg = None
    if jpg is None:
        jpg = state.latest_raw_jpeg.get(cam_id)
    if jpg is None and state.store.enabled and not _is_cloud_hosted():
        saved = state.store.load_runtime_state(f"latest_raw_frame:{cam_id}")
        if saved and saved.get("jpeg_b64"):
            try:
                jpg = base64.b64decode(saved["jpeg_b64"])
                state.latest_raw_jpeg[cam_id] = jpg
            except Exception:
                jpg = None
    return jpg


def _persist_frame_and_observation(
    cam_id: str,
    img: np.ndarray,
    rois: dict,
    obs: dict,
    raw_bytes: bytes,
    skip_db_if_unchanged: bool = False,
) -> dict:
    state.latest_observations[cam_id] = obs
    clean_raw = _encode_clean_jpeg(img, raw_bytes)
    state.latest_raw_jpeg[cam_id] = clean_raw
    annotated = _render_annotated_jpeg(img, rois, obs)
    frame_bytes = annotated or clean_raw
    state.latest_frame_jpeg[cam_id] = frame_bytes
    state.latest_frame_id[cam_id] = obs["observation_id"]

    sig = tuple((s["slot_id"], s["prediction"]) for s in obs.get("slots", []))
    now_m = time.monotonic()
    prev_sig = state.last_db_signature.get(cam_id)
    prev_t = state.last_db_saved_at.get(cam_id, 0.0)
    should_save_db = (
        not skip_db_if_unchanged
        or prev_sig != sig
        or (now_m - prev_t) >= LIVE_DB_HEARTBEAT_S
    )

    if should_save_db:
        obs["supabase"] = state.store.save_observation(obs)
        if obs["supabase"].get("stored"):
            state.last_db_signature[cam_id] = sig
            state.last_db_saved_at[cam_id] = now_m
        state.recent_observations.appendleft(obs)
    else:
        obs["supabase"] = {"stored": False, "reason": "unchanged_throttled"}

    # Di lingkungan serverless (Vercel), simpan frame terbaru (~15-30 KB) ke app_runtime_state
    # agar permintaan GET /camera/latest.jpg & Web ROI Editor lintas instance selalu sinkron.
    if _is_cloud_hosted() and state.store.enabled and len(frame_bytes) <= 260_000:
        state.store.save_runtime_state(
            f"latest_frame:{cam_id}",
            {
                "observation_id": obs["observation_id"],
                "timestamp": obs["timestamp"],
                "jpeg_b64": base64.b64encode(frame_bytes).decode("ascii"),
            },
        )
    prev_raw_t = state.last_raw_saved_at.get(cam_id, 0.0)
    if (
        _is_cloud_hosted()
        and state.store.enabled
        and len(clean_raw) <= 260_000
        and (not skip_db_if_unchanged or (now_m - prev_raw_t) >= 5.0)
    ):
        res_raw = state.store.save_runtime_state(
            f"latest_raw_frame:{cam_id}",
            {
                "observation_id": obs["observation_id"],
                "timestamp": obs["timestamp"],
                "jpeg_b64": base64.b64encode(clean_raw).decode("ascii"),
            },
        )
        if res_raw.get("stored"):
            state.last_raw_saved_at[cam_id] = now_m
    return obs


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _init_state()
    yield


app = FastAPI(title="Smart Parking Cloud AI API", version="1.2.0", lifespan=lifespan)


@app.get("/health")
def health():
    _ensure_initialized()
    clf = state.classifier
    return {
        "status": "ok" if clf is not None else "model_missing",
        "model": clf.model_name if clf else None,
        "backend": clf.backend if clf else None,
        "checkpoint": str(clf.checkpoint_path) if clf else None,
        "device": str(clf.device) if clf else None,
        "rois_loaded": state.rois is not None,
        "slots": list(state.rois["slots"].keys()) if state.rois else state.cfg["slots"],
        "supabase_configured": state.store.enabled,
        "is_cloud_hosted": _is_cloud_hosted(),
    }


@app.get("/supabase/check")
def check_supabase():
    _ensure_initialized()
    return state.store.check_connection()


@app.get("/rois")
def get_rois(camera_id: str | None = None):
    _ensure_initialized()
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    rois = _load_active_rois(cam_id)
    if rois is None:
        raise HTTPException(status_code=404, detail="ROI belum tersedia di server.")
    return rois


@app.post("/rois")
def update_rois(
    payload: RoisPayload,
    repredict: bool = Query(default=False),
):
    """Perbarui koordinat ROI aktif di server cloud (opsional: langsung prediksi ulang frame terakhir)."""
    _ensure_initialized()
    if not payload.slots:
        raise HTTPException(status_code=400, detail="Daftar slots tidak boleh kosong.")
    data = payload.model_dump()
    if not data.get("calibrated_at"):
        data["calibrated_at"] = datetime.now(timezone.utc).isoformat()
    cam_id = data["camera_id"]
    state.rois = data
    saved_to_disk = False
    try:
        write_rois(state.cfg["paths"]["roi_file"], data)
        saved_to_disk = True
    except OSError:
        saved_to_disk = False
    sb_res = state.store.save_runtime_state(f"rois:{cam_id}", data)

    obs = None
    if repredict and state.classifier is not None:
        raw_bytes = _get_latest_raw_bytes(cam_id)
        if raw_bytes:
            img = _decode_image_bytes(raw_bytes)
            obs = state.classifier.predict_frame(img, data, camera_id=cam_id)
            obs = _persist_frame_and_observation(
                cam_id, img, data, obs, raw_bytes, skip_db_if_unchanged=False
            )

    return {
        "updated": True,
        "saved_to_disk": saved_to_disk,
        "supabase_state": sb_res,
        "camera_id": cam_id,
        "slots": list(data["slots"].keys()),
        "observation": obs,
    }


@app.post("/rois/auto")
async def auto_detect_rois(
    file: UploadFile | None = File(default=None),
    camera_id: str | None = Form(default=None),
    max_slots: int | None = Form(default=None),
    use_latest: bool = Query(default=False),
):
    """Deteksi otomatis kotak ROI dari frame upload, frame live terakhir, atau langsung dari ESP32-CAM lokal."""
    _ensure_initialized()
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    if file is not None:
        raw_bytes = await file.read()
    elif use_latest:
        raw_bytes = _get_latest_raw_bytes(cam_id)
        if not raw_bytes:
            raise HTTPException(
                status_code=400,
                detail="Belum ada frame terakhir di server untuk auto-detect. Unggah gambar atau tunggu kiriman ESP32-CAM.",
            )
    else:
        if _is_cloud_hosted():
            raw_bytes = _get_latest_raw_bytes(cam_id)
            if not raw_bytes:
                raise HTTPException(
                    status_code=400,
                    detail="Server berjalan di cloud dan belum menerima frame ESP32-CAM. Unggah gambar melalui tombol Upload atau gunakan src/calibrate_roi.py --capture --auto lalu src/push_rois.py.",
                )
        else:
            url = state.cfg["camera"]["capture_url"]
            timeout_s = float(state.cfg["camera"].get("timeout_s", 8))
            try:
                raw_bytes, _, _ = fetch_jpeg(url, timeout_s)
            except Exception as exc:
                raise HTTPException(
                    status_code=503,
                    detail=f"ESP32-CAM ({url}) tidak merespons: {exc}. Tutup tab kamera jika masih terbuka atau tekan RST.",
                )

    img = _decode_image_bytes(raw_bytes)
    rois, meta = detect_parking_slots_auto(img, camera_id=cam_id, max_slots=max_slots)
    if not rois["slots"]:
        raise HTTPException(
            status_code=422,
            detail="Garis pembatas slot parkir tidak cukup jelas untuk auto-detect. Gunakan calibrate_roi.py --grid atau kalibrasi manual.",
        )

    state.rois = rois
    saved_to_disk = False
    try:
        write_rois(state.cfg["paths"]["roi_file"], rois)
        saved_to_disk = True
    except OSError:
        saved_to_disk = False
    state.store.save_runtime_state(f"rois:{cam_id}", rois)

    obs = None
    if state.classifier is not None:
        obs = state.classifier.predict_frame(img, rois, camera_id=cam_id)
        obs = _persist_frame_and_observation(cam_id, img, rois, obs, raw_bytes, skip_db_if_unchanged=False)

    return {
        "detected": True,
        "saved_to_disk": saved_to_disk,
        "meta": meta,
        "slots": list(rois["slots"].keys()),
        "observation": obs,
    }


@app.post("/predict/slot")
async def predict_slot(file: UploadFile = File(...)):
    _ensure_initialized()
    if state.classifier is None:
        raise HTTPException(status_code=503, detail="Model checkpoint belum dimuat.")
    img = _decode_image_bytes(await file.read())
    return state.classifier.predict_crop(img)


@app.post("/predict/frame")
async def predict_frame(
    file: UploadFile = File(...),
    camera_id: str | None = Form(default=None),
    observation_id: str | None = Form(default=None),
    rois_json: str | None = Form(default=None),
    skip_db_if_unchanged: bool = Query(default=False),
):
    _ensure_initialized()
    if state.classifier is None:
        raise HTTPException(status_code=503, detail="Model checkpoint belum dimuat.")

    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    rois = _load_active_rois(cam_id)
    if rois_json:
        try:
            rois = json.loads(rois_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"rois_json tidak valid: {exc}")

    raw_bytes = await file.read()
    img = _decode_image_bytes(raw_bytes)
    if not rois or "slots" not in rois or not rois["slots"]:
        clean_raw = _encode_clean_jpeg(img, raw_bytes)
        frame_id = observation_id or f"RAW_{uuid.uuid4().hex[:10].upper()}"
        ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        state.latest_raw_jpeg[cam_id] = clean_raw
        state.latest_frame_jpeg[cam_id] = clean_raw
        state.latest_frame_id[cam_id] = frame_id
        if _is_cloud_hosted() and state.store.enabled and len(clean_raw) <= 260_000:
            payload_b64 = {
                "observation_id": frame_id,
                "timestamp": ts,
                "jpeg_b64": base64.b64encode(clean_raw).decode("ascii"),
            }
            state.store.save_runtime_state(f"latest_frame:{cam_id}", payload_b64)
            state.store.save_runtime_state(f"latest_raw_frame:{cam_id}", payload_b64)
        return {
            "camera_id": cam_id,
            "observation_id": frame_id,
            "timestamp": ts,
            "model": state.classifier.model_name,
            "inference_ms": 0.0,
            "slots": [],
            "awaiting_roi": True,
            "supabase": {"stored": False, "reason": "awaiting_roi"},
            "message": "Frame diterima. Gunakan tombol Edit ROI atau Auto-Detect ROI di dashboard untuk menandai slot parkir.",
        }

    try:
        obs = state.classifier.predict_frame(img, rois, camera_id=cam_id, observation_id=observation_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _persist_frame_and_observation(
        cam_id, img, rois, obs, raw_bytes, skip_db_if_unchanged=skip_db_if_unchanged
    )


@app.post("/capture/predict")
def capture_and_predict(
    camera_id: str | None = None,
    skip_db_if_unchanged: bool = Query(default=False),
):
    """Tarik 1 frame langsung dari ESP32-CAM lokal (config.json), jalankan inferensi, & simpan ke Supabase."""
    _ensure_initialized()
    if state.classifier is None:
        raise HTTPException(status_code=503, detail="Model checkpoint belum dimuat.")
    if _is_cloud_hosted():
        raise HTTPException(
            status_code=400,
            detail="Mode cloud (Vercel) tidak dapat mengakses IP lokal ESP32-CAM. Aktifkan ENABLE_CLOUD_AUTO_PUSH di ESP32-CAM atau unggah gambar lewat dashboard.",
        )

    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    rois = _load_active_rois(cam_id)
    if not rois or "slots" not in rois:
        raise HTTPException(status_code=400, detail="data/rois.json belum tersedia. Jalankan calibrate_roi.py --capture.")

    url = state.cfg["camera"]["capture_url"]
    timeout_s = float(state.cfg["camera"].get("timeout_s", 8))
    try:
        raw_bytes, _, _ = fetch_jpeg(url, timeout_s)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"ESP32-CAM ({url}) tidak merespons: {exc}. Tutup tab kamera jika masih terbuka atau tekan RST.",
        )

    img = _decode_image_bytes(raw_bytes)
    obs = state.classifier.predict_frame(img, rois, camera_id=cam_id)
    return _persist_frame_and_observation(
        cam_id, img, rois, obs, raw_bytes, skip_db_if_unchanged=skip_db_if_unchanged
    )


@app.get("/camera/latest.jpg")
def latest_camera_frame(camera_id: str | None = None, raw: bool = Query(default=False)):
    _ensure_initialized()
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    jpg = None
    if raw:
        jpg = _get_latest_raw_bytes(cam_id)
    if jpg is None and _is_cloud_hosted() and state.store.enabled:
        saved = state.store.load_runtime_state(f"latest_frame:{cam_id}")
        if saved and saved.get("jpeg_b64"):
            try:
                jpg = base64.b64decode(saved["jpeg_b64"])
            except Exception:
                jpg = None
    if jpg is None:
        jpg = state.latest_frame_jpeg.get(cam_id)
    if jpg is None and state.store.enabled and not _is_cloud_hosted():
        saved = state.store.load_runtime_state(f"latest_frame:{cam_id}")
        if saved and saved.get("jpeg_b64"):
            try:
                jpg = base64.b64decode(saved["jpeg_b64"])
                state.latest_frame_jpeg[cam_id] = jpg
            except Exception:
                jpg = None
    if jpg is None:
        raise HTTPException(status_code=404, detail=f"Belum ada frame tersimpan untuk {cam_id}.")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/observations/latest")
def latest_observations(camera_id: str | None = None):
    _ensure_initialized()
    if camera_id:
        obs = state.latest_observations.get(camera_id)
        if state.store.enabled and (obs is None or _is_cloud_hosted()):
            sb_obs = state.store.fetch_recent_observations(limit=1)
            if sb_obs and sb_obs[0].get("camera_id") == camera_id:
                if obs is None or _is_newer_iso(sb_obs[0].get("timestamp"), obs.get("timestamp")):
                    obs = sb_obs[0]
        if obs is None:
            raise HTTPException(status_code=404, detail=f"Belum ada observasi untuk {camera_id}.")
        return obs
    return {"observations": state.latest_observations}


@app.post("/events/ir")
def ingest_ir_event(payload: IREventPayload):
    _ensure_initialized()
    ev = payload.model_dump()
    accepted = state.ir.ingest(ev)
    ir_entry, ir_exit = state.ir.features_at(ev["timestamp"])
    db_res = state.store.save_ir_event(ev, accepted)
    record = {
        **ev,
        "accepted": accepted,
        "ir_entry_event": ir_entry,
        "ir_exit_event": ir_exit,
    }
    state.recent_ir_events.appendleft(record)
    return {
        "accepted": accepted,
        "ir_entry_event": ir_entry,
        "ir_exit_event": ir_exit,
        "accepted_total": state.ir.accepted_count,
        "debounced_total": state.ir.debounced_count,
        "supabase": db_res,
    }


@app.get("/events/ir/status")
def ir_event_status():
    _ensure_initialized()
    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    ir_entry, ir_exit = state.ir.features_at(now_iso)
    return {
        "timestamp": now_iso,
        "ir_entry_event": ir_entry,
        "ir_exit_event": ir_exit,
        "accepted_total": state.ir.accepted_count,
        "debounced_total": state.ir.debounced_count,
        "window_s": state.ir.window_s,
        "debounce_s": state.ir.debounce_s,
        "recent_events": list(state.recent_ir_events),
    }


@app.post("/telemetry/edge")
def ingest_edge_telemetry(payload: EdgeTelemetryPayload):
    _ensure_initialized()
    data = payload.model_dump()
    data["received_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    state.latest_telemetry[data["device_id"]] = data
    state.store.save_runtime_state(f"telemetry:{data['device_id']}", data)
    return {
        "received": True,
        "device_id": data["device_id"],
        "system_state": data["system_state"],
        "occupied_count": data["occupied_count"],
        "valid": data["valid"],
    }


@app.get("/telemetry/latest")
def latest_edge_telemetry(device_id: str | None = None):
    _ensure_initialized()
    if device_id:
        item = state.latest_telemetry.get(device_id)
        if item is None and state.store.enabled:
            item = state.store.load_runtime_state(f"telemetry:{device_id}")
        if item is None:
            raise HTTPException(status_code=404, detail=f"Belum ada telemetri untuk {device_id}.")
        return item
    return {"devices": state.latest_telemetry}


@app.get("/dashboard/state")
def dashboard_state(camera_id: str | None = None):
    """Kembalikan snapshot state lengkap untuk dashboard web monitoring realtime."""
    _ensure_initialized()
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    rois = _load_active_rois(cam_id)

    now_iso = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    ir_entry, ir_exit = state.ir.features_at(now_iso)

    recent_obs = list(state.recent_observations)
    recent_ir = list(state.recent_ir_events)
    if state.store.enabled:
        seen_obs = {o.get("observation_id") for o in recent_obs}
        for row in state.store.fetch_recent_observations(limit=12):
            if row.get("observation_id") not in seen_obs:
                recent_obs.append(row)
                seen_obs.add(row.get("observation_id"))

        seen_ir = {(ev.get("event_id"), ev.get("timestamp")) for ev in recent_ir}
        for row in state.store.fetch_recent_ir_events(limit=15):
            key = (row.get("event_id"), row.get("timestamp"))
            if key not in seen_ir:
                recent_ir.append(row)
                seen_ir.add(key)

    latest_obs = state.latest_observations.get(cam_id)
    if recent_obs:
        for row in recent_obs:
            if row.get("camera_id") == cam_id and row.get("slots"):
                if latest_obs is None or _is_newer_iso(row.get("timestamp"), latest_obs.get("timestamp")):
                    latest_obs = row
                break
        if latest_obs is None:
            latest_obs = recent_obs[0]

    latest_tel = next(iter(state.latest_telemetry.values())) if state.latest_telemetry else None
    if state.store.enabled and (latest_tel is None or _is_cloud_hosted()):
        remote_tel = state.store.load_runtime_state("telemetry:ESP32_MAIN_01")
        if remote_tel and (
            latest_tel is None
            or _is_newer_iso(remote_tel.get("received_at"), latest_tel.get("received_at"))
        ):
            latest_tel = remote_tel

    has_frame = cam_id in state.latest_frame_jpeg
    latest_frame_id = state.latest_frame_id.get(cam_id)
    if state.store.enabled and (not has_frame or _is_cloud_hosted()):
        remote_frame_ts = state.store.load_runtime_state_meta(f"latest_frame:{cam_id}")
        if remote_frame_ts:
            has_frame = True
            latest_frame_id = remote_frame_ts

    return {
        "server_time": now_iso,
        "camera_id": cam_id,
        "capture_url": state.cfg["camera"]["capture_url"],
        "is_cloud_hosted": _is_cloud_hosted(),
        "model": state.classifier.model_name if state.classifier else None,
        "backend": state.classifier.backend if state.classifier else None,
        "device": str(state.classifier.device) if state.classifier else None,
        "rois_loaded": rois is not None,
        "slots": list(rois["slots"].keys()) if rois else state.cfg["slots"],
        "supabase_configured": state.store.enabled,
        "has_latest_frame": has_frame,
        "latest_frame_id": latest_frame_id,
        "latest_observation": latest_obs,
        "latest_telemetry": latest_tel,
        "ir_status": {
            "ir_entry_event": ir_entry,
            "ir_exit_event": ir_exit,
            "accepted_total": state.ir.accepted_count,
            "debounced_total": state.ir.debounced_count,
            "window_s": state.ir.window_s,
            "debounce_s": state.ir.debounce_s,
        },
        "recent_observations": recent_obs[:12],
        "recent_ir_events": recent_ir[:15],
    }


def _load_dashboard_html() -> str:
    _ensure_initialized()
    html_path = state.cfg["_root"] / "web" / "dashboard.html"
    if not html_path.is_file():
        raise HTTPException(status_code=404, detail="File web/dashboard.html tidak ditemukan.")
    return html_path.read_text(encoding="utf-8")


@app.get("/", response_class=HTMLResponse)
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard_page():
    return HTMLResponse(content=_load_dashboard_html())


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
