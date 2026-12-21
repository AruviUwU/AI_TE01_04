"""FastAPI server untuk Cloud AI Smart Parking (Bagian 8 PLAN.md).

Menjalankan inferensi slot parkir (EMPTY/OCCUPIED + confidence) dari gambar ESP32-CAM,
menerima event IR dari STM32/ESP32, dan opsional menyimpan ke Supabase jika dikonfigurasi.
"""
from __future__ import annotations

import json
import os
import sys
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from auto_roi import detect_parking_slots_auto
from cloud_inference import ParkingSlotClassifier
from collect import fetch_jpeg
from common import load_config, read_rois, write_rois
from ir_processor import IRProcessor
from supabase_store import SupabaseStore

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - opsional jika python-dotenv belum terpasang
    load_dotenv = None


DEFAULT_CKPT = "experiments/task3_mobilenetv3_small_public/best.pt"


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


state = AppState()


def _decode_image_bytes(raw: bytes) -> np.ndarray:
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(status_code=400, detail="File gambar tidak dapat didekode.")
    return img


def _render_annotated_jpeg(frame: np.ndarray, rois: dict, obs: dict) -> bytes:
    out = frame.copy()
    preds = {s["slot_id"]: s for s in obs.get("slots", [])}
    for sid, box in rois.get("slots", {}).items():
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
    ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    return buf.tobytes() if ok else b""


def _init_state() -> None:
    cfg = load_config(os.getenv("SMARTPARKING_CONFIG") or None)
    root = cfg["_root"]
    if load_dotenv is not None and os.getenv("SMARTPARKING_SKIP_DOTENV") != "1":
        env_file = root / ".env"
        if env_file.is_file():
            load_dotenv(env_file, override=False)

    ckpt_env = os.getenv("SMARTPARKING_MODEL", DEFAULT_CKPT)
    ckpt_path = Path(ckpt_env) if Path(ckpt_env).is_absolute() else (root / ckpt_env)

    state.cfg = cfg
    state.classifier = ParkingSlotClassifier(ckpt_path) if ckpt_path.is_file() else None
    roi_path = cfg["paths"]["roi_file"]
    rois_env = os.getenv("SMARTPARKING_ROIS_JSON", "").strip()
    if rois_env:
        try:
            state.rois = json.loads(rois_env)
        except json.JSONDecodeError:
            state.rois = read_rois(roi_path) if roi_path.is_file() else None
    else:
        state.rois = read_rois(roi_path) if roi_path.is_file() else None
    state.store = SupabaseStore()
    state.ir = IRProcessor()
    state.latest_observations = {}
    state.latest_telemetry = {}
    state.recent_observations = deque(maxlen=40)
    state.recent_ir_events = deque(maxlen=40)
    state.latest_frame_jpeg = {}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _init_state()
    yield


app = FastAPI(title="Smart Parking Cloud AI API", version="1.0.0", lifespan=lifespan)


@app.get("/health")
def health():
    clf = state.classifier
    return {
        "status": "ok" if clf is not None else "model_missing",
        "model": clf.model_name if clf else None,
        "checkpoint": str(clf.checkpoint_path) if clf else None,
        "device": str(clf.device) if clf else None,
        "rois_loaded": state.rois is not None,
        "slots": list(state.rois["slots"].keys()) if state.rois else state.cfg["slots"],
        "supabase_configured": state.store.enabled,
    }


@app.get("/supabase/check")
def check_supabase():
    return state.store.check_connection()


@app.get("/rois")
def get_rois():
    if state.rois is None:
        raise HTTPException(status_code=404, detail="ROI belum tersedia di server.")
    return state.rois


@app.post("/rois")
def update_rois(payload: RoisPayload):
    """Perbarui koordinat ROI aktif di server cloud tanpa perlu rebuild/redeploy."""
    if not payload.slots:
        raise HTTPException(status_code=400, detail="Daftar slots tidak boleh kosong.")
    data = payload.model_dump()
    if not data.get("calibrated_at"):
        data["calibrated_at"] = datetime.now(timezone.utc).isoformat()
    state.rois = data
    roi_path = state.cfg["paths"]["roi_file"]
    saved_to_disk = False
    try:
        write_rois(roi_path, data)
        saved_to_disk = True
    except OSError:
        saved_to_disk = False
    return {
        "updated": True,
        "saved_to_disk": saved_to_disk,
        "camera_id": data["camera_id"],
        "slots": list(data["slots"].keys()),
    }


@app.post("/rois/auto")
async def auto_detect_rois(
    file: UploadFile | None = File(default=None),
    camera_id: str | None = Form(default=None),
    max_slots: int | None = Form(default=None),
):
    """Deteksi otomatis kotak ROI dari frame upload atau langsung dari ESP32-CAM."""
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    if file is not None:
        raw_bytes = await file.read()
    else:
        url = state.cfg["camera"]["capture_url"]
        timeout_s = float(state.cfg["camera"].get("timeout_s", 8))
        try:
            raw_bytes, _, _ = fetch_jpeg(url, timeout_s)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=f"ESP32-CAM ({url}) tidak merespons: {exc}. Tutup tab http://10.146.8.76/ jika masih terbuka atau tekan RST.",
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

    obs = None
    if state.classifier is not None:
        obs = state.classifier.predict_frame(img, rois, camera_id=cam_id)
        state.latest_observations[cam_id] = obs
        annotated = _render_annotated_jpeg(img, rois, obs)
        state.latest_frame_jpeg[cam_id] = annotated or raw_bytes
        obs["supabase"] = state.store.save_observation(obs)
        state.recent_observations.appendleft(obs)

    return {
        "detected": True,
        "saved_to_disk": saved_to_disk,
        "meta": meta,
        "slots": list(rois["slots"].keys()),
        "observation": obs,
    }


@app.post("/predict/slot")
async def predict_slot(file: UploadFile = File(...)):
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
):
    if state.classifier is None:
        raise HTTPException(status_code=503, detail="Model checkpoint belum dimuat.")

    rois = state.rois
    if rois_json:
        try:
            rois = json.loads(rois_json)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"rois_json tidak valid: {exc}")
    if not rois or "slots" not in rois:
        raise HTTPException(status_code=400, detail="ROIs belum tersedia (sediakan data/rois.json atau rois_json).")

    raw_bytes = await file.read()
    img = _decode_image_bytes(raw_bytes)
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    obs = state.classifier.predict_frame(img, rois, camera_id=cam_id, observation_id=observation_id)
    state.latest_observations[cam_id] = obs
    annotated = _render_annotated_jpeg(img, rois, obs)
    state.latest_frame_jpeg[cam_id] = annotated or raw_bytes
    obs["supabase"] = state.store.save_observation(obs)
    state.recent_observations.appendleft(obs)
    return obs


@app.post("/capture/predict")
def capture_and_predict(camera_id: str | None = None):
    """Tarik 1 frame langsung dari ESP32-CAM (config.json), jalankan inferensi, & simpan ke Supabase."""
    if state.classifier is None:
        raise HTTPException(status_code=503, detail="Model checkpoint belum dimuat.")
    # Muat ulang rois.json bila baru saja dikalibrasi saat server sudah berjalan
    roi_path = state.cfg["paths"]["roi_file"]
    if roi_path.is_file():
        state.rois = read_rois(roi_path)
    if not state.rois or "slots" not in state.rois:
        raise HTTPException(status_code=400, detail="data/rois.json belum tersedia. Jalankan calibrate_roi.py --capture.")

    url = state.cfg["camera"]["capture_url"]
    timeout_s = float(state.cfg["camera"].get("timeout_s", 8))
    try:
        raw_bytes, _, _ = fetch_jpeg(url, timeout_s)
    except Exception as exc:
        raise HTTPException(
            status_code=503,
            detail=f"ESP32-CAM ({url}) tidak merespons: {exc}. Tutup tab http://10.146.8.76/ jika masih terbuka atau tekan RST.",
        )

    img = _decode_image_bytes(raw_bytes)
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    obs = state.classifier.predict_frame(img, state.rois, camera_id=cam_id)
    state.latest_observations[cam_id] = obs
    annotated = _render_annotated_jpeg(img, state.rois, obs)
    state.latest_frame_jpeg[cam_id] = annotated or raw_bytes
    obs["supabase"] = state.store.save_observation(obs)
    state.recent_observations.appendleft(obs)
    return obs


@app.get("/camera/latest.jpg")
def latest_camera_frame(camera_id: str | None = None):
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    jpg = state.latest_frame_jpeg.get(cam_id)
    if jpg is None:
        raise HTTPException(status_code=404, detail=f"Belum ada frame tersimpan untuk {cam_id}.")
    return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.get("/observations/latest")
def latest_observations(camera_id: str | None = None):
    if camera_id:
        obs = state.latest_observations.get(camera_id)
        if obs is None:
            raise HTTPException(status_code=404, detail=f"Belum ada observasi untuk {camera_id}.")
        return obs
    return {"observations": state.latest_observations}


@app.post("/events/ir")
def ingest_ir_event(payload: IREventPayload):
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
    data = payload.model_dump()
    state.latest_telemetry[data["device_id"]] = data
    return {
        "received": True,
        "device_id": data["device_id"],
        "system_state": data["system_state"],
        "occupied_count": data["occupied_count"],
        "valid": data["valid"],
    }


@app.get("/telemetry/latest")
def latest_edge_telemetry(device_id: str | None = None):
    if device_id:
        item = state.latest_telemetry.get(device_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Belum ada telemetri untuk {device_id}.")
        return item
    return {"devices": state.latest_telemetry}


@app.get("/dashboard/state")
def dashboard_state(camera_id: str | None = None):
    """Kembalikan snapshot state lengkap untuk dashboard web monitoring realtime."""
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    roi_path = state.cfg["paths"]["roi_file"]
    if state.rois is None and roi_path.is_file():
        state.rois = read_rois(roi_path)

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
    if latest_obs is None and recent_obs:
        latest_obs = recent_obs[0]

    latest_tel = None
    if state.latest_telemetry:
        latest_tel = next(iter(state.latest_telemetry.values()))

    return {
        "server_time": now_iso,
        "camera_id": cam_id,
        "capture_url": state.cfg["camera"]["capture_url"],
        "model": state.classifier.model_name if state.classifier else None,
        "device": str(state.classifier.device) if state.classifier else None,
        "rois_loaded": state.rois is not None,
        "slots": list(state.rois["slots"].keys()) if state.rois else state.cfg["slots"],
        "supabase_configured": state.store.enabled,
        "has_latest_frame": cam_id in state.latest_frame_jpeg,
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
