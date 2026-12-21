"""FastAPI server untuk Cloud AI Smart Parking (Bagian 8 PLAN.md).

Menjalankan inferensi slot parkir (EMPTY/OCCUPIED + confidence) dari gambar ESP32-CAM,
menerima event IR dari STM32/ESP32, dan opsional menyimpan ke Supabase jika dikonfigurasi.
"""
from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cloud_inference import ParkingSlotClassifier
from common import load_config, read_rois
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


class AppState:
    cfg: dict
    classifier: ParkingSlotClassifier | None = None
    rois: dict | None = None
    store: SupabaseStore
    ir: IRProcessor
    latest_observations: dict[str, dict]
    latest_telemetry: dict[str, dict]


state = AppState()


def _decode_image_bytes(raw: bytes) -> np.ndarray:
    arr = np.frombuffer(raw, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(status_code=400, detail="File gambar tidak dapat didekode.")
    return img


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
    state.rois = read_rois(roi_path) if roi_path.is_file() else None
    state.store = SupabaseStore()
    state.ir = IRProcessor()
    state.latest_observations = {}
    state.latest_telemetry = {}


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

    img = _decode_image_bytes(await file.read())
    cam_id = camera_id or state.cfg["camera"]["camera_id"]
    obs = state.classifier.predict_frame(img, rois, camera_id=cam_id, observation_id=observation_id)
    state.latest_observations[cam_id] = obs
    obs["supabase"] = state.store.save_observation(obs)
    return obs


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
    return {
        "accepted": accepted,
        "ir_entry_event": ir_entry,
        "ir_exit_event": ir_exit,
        "accepted_total": state.ir.accepted_count,
        "debounced_total": state.ir.debounced_count,
        "supabase": db_res,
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


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
