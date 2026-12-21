"""Skrip verifikasi live untuk FastAPI Cloud AI API dan konektivitas Supabase.

Contoh penggunaan:
  1. Jalankan server di terminal 1:
     uvicorn api_server:app --app-dir src --host 0.0.0.0 --port 8000
  2. Jalankan verifikasi di terminal 2:
     python src/verify_live_api.py --base-url http://127.0.0.1:8000
     python src/verify_live_api.py --base-url http://127.0.0.1:8000 --require-supabase
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import cv2
import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from common import crop_roi

SAMPLE_FRAME = ROOT / "parking-lot-example-2.png"
SAMPLE_ROIS = {
    "image_size": [1672, 941],
    "slots": {
        "A01": {"x": 78, "y": 115, "w": 175, "h": 280},   # EMPTY
        "A02": {"x": 262, "y": 115, "w": 178, "h": 280},  # OCCUPIED (putih)
        "A03": {"x": 450, "y": 115, "w": 182, "h": 280},  # EMPTY
        "A04": {"x": 640, "y": 115, "w": 190, "h": 280},  # EMPTY
        "A05": {"x": 840, "y": 115, "w": 190, "h": 280},  # OCCUPIED (hitam)
        "A06": {"x": 1042, "y": 115, "w": 188, "h": 280}, # OCCUPIED (silver)
    },
}
EXPECTED_PREDS = {
    "A01": "EMPTY",
    "A02": "OCCUPIED",
    "A03": "EMPTY",
    "A04": "EMPTY",
    "A05": "OCCUPIED",
    "A06": "OCCUPIED",
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://127.0.0.1:8000", help="Base URL FastAPI server")
    ap.add_argument("--camera-id", default="CAM_01", help="Camera ID untuk uji frame")
    ap.add_argument(
        "--require-supabase",
        action="store_true",
        help="Gagal (exit code 1) jika Supabase belum terkonfigurasi atau penyimpanan gagal.",
    )
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    if not SAMPLE_FRAME.is_file():
        print(f"[FAIL] Gambar contoh tidak ditemukan: {SAMPLE_FRAME}")
        return 1

    frame = cv2.imread(str(SAMPLE_FRAME))
    if frame is None:
        print(f"[FAIL] Gagal membaca {SAMPLE_FRAME}")
        return 1

    is_local = urlparse(base).hostname in {"127.0.0.1", "localhost", "::1"}
    with httpx.Client(timeout=15.0, trust_env=not is_local) as client:
        # 1. Health check
        r_health = client.get(f"{base}/health")
        r_health.raise_for_status()
        health = r_health.json()
        print("[1/7] GET /health ->", json.dumps(health))
        assert health["status"] == "ok", f"Model belum siap: {health}"

        # 2. Supabase connectivity & tables check
        r_sb = client.get(f"{base}/supabase/check")
        r_sb.raise_for_status()
        sb = r_sb.json()
        print("[2/7] GET /supabase/check ->", json.dumps(sb))
        if args.require_supabase and not sb.get("connected"):
            print("[FAIL] Supabase diminta aktif (--require-supabase), tetapi koneksi/tabel belum siap.")
            return 1

        # 3. Predict single slot crop (A02 = OCCUPIED)
        crop = crop_roi(frame, SAMPLE_ROIS["slots"]["A02"], 224)
        ok, crop_buf = cv2.imencode(".jpg", crop)
        assert ok
        r_slot = client.post(
            f"{base}/predict/slot",
            files={"file": ("slot_a02.jpg", crop_buf.tobytes(), "image/jpeg")},
        )
        r_slot.raise_for_status()
        slot_res = r_slot.json()
        print("[3/7] POST /predict/slot (A02) ->", json.dumps(slot_res))
        assert slot_res["prediction"] == "OCCUPIED", f"Prediksi A02 meleset: {slot_res}"

        # 4. Predict full frame (6 slots A01-A06)
        ok, frame_buf = cv2.imencode(".jpg", frame)
        assert ok
        obs_id = f"OBS_LIVE_{uuid.uuid4().hex[:8].upper()}"
        r_frame = client.post(
            f"{base}/predict/frame",
            files={"file": (SAMPLE_FRAME.name, frame_buf.tobytes(), "image/jpeg")},
            data={
                "camera_id": args.camera_id,
                "observation_id": obs_id,
                "rois_json": json.dumps(SAMPLE_ROIS),
            },
        )
        r_frame.raise_for_status()
        frame_res = r_frame.json()
        got_preds = {s["slot_id"]: s["prediction"] for s in frame_res["slots"]}
        print(
            f"[4/7] POST /predict/frame ({obs_id}, {frame_res['inference_ms']} ms) -> "
            f"preds={got_preds} supabase={frame_res['supabase']}"
        )
        assert got_preds == EXPECTED_PREDS, f"Prediksi mismatch: got={got_preds}, expected={EXPECTED_PREDS}"
        if args.require_supabase and not frame_res["supabase"].get("stored"):
            print("[FAIL] Gagal menyimpan observasi ke Supabase:", frame_res["supabase"])
            return 1

        # 5. Latest observation check
        r_latest = client.get(f"{base}/observations/latest", params={"camera_id": args.camera_id})
        r_latest.raise_for_status()
        latest = r_latest.json()
        print(f"[5/7] GET /observations/latest -> observation_id={latest['observation_id']}")
        assert latest["observation_id"] == obs_id

        # 6. IR event ingestion + debounce check
        now_dt = datetime.now(timezone.utc)
        ts1 = now_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        ts2 = now_dt.replace(microsecond=350000).isoformat().replace("+00:00", "Z")
        r_ir1 = client.post(
            f"{base}/events/ir",
            json={
                "event_id": 9001,
                "event_type": "ENTRY",
                "sensor_id": "IR_ENTRY_01",
                "timestamp": ts1,
                "status": "DETECTED",
            },
        )
        r_ir1.raise_for_status()
        r_ir2 = client.post(
            f"{base}/events/ir",
            json={
                "event_id": 9002,
                "event_type": "ENTRY",
                "sensor_id": "IR_ENTRY_01",
                "timestamp": ts2,
                "status": "DETECTED",
            },
        )
        r_ir2.raise_for_status()
        ir1, ir2 = r_ir1.json(), r_ir2.json()
        print(f"[6/7] POST /events/ir -> ev1.accepted={ir1['accepted']} ev2.accepted={ir2['accepted']} supabase={ir1['supabase']}")
        assert ir1["accepted"] is True and ir2["accepted"] is False
        if args.require_supabase and not ir1["supabase"].get("stored"):
            print("[FAIL] Gagal menyimpan event IR ke Supabase:", ir1["supabase"])
            return 1

        # 7. Edge AI telemetry from ESP32 FreeRTOS
        r_tel = client.post(
            f"{base}/telemetry/edge",
            json={
                "device_id": "ESP32_MAIN_01",
                "camera_id": args.camera_id,
                "occupied_count": 3,
                "total_slots": 6,
                "valid": True,
                "system_state": "NORMAL",
                "parking_status": "TERSEDIA",
                "emergency": False,
                "gate_open": False,
                "ir_entry_event": 0,
                "ir_exit_event": 0,
                "slots": [
                    {"slot_id": sid, "output": pred, "system_state": "NORMAL"}
                    for sid, pred in got_preds.items()
                ],
            },
        )
        r_tel.raise_for_status()
        r_tel_latest = client.get(f"{base}/telemetry/latest", params={"device_id": "ESP32_MAIN_01"})
        r_tel_latest.raise_for_status()
        print(f"[7/7] POST/GET /telemetry/edge -> device={r_tel_latest.json()['device_id']} state={r_tel_latest.json()['system_state']}")
        assert r_tel_latest.json()["occupied_count"] == 3

    print("\n[OK] Semua 7 tahap verifikasi live API lulus.")
    if not sb.get("connected"):
        print(
            "[INFO] Supabase belum terkonfigurasi/terhubung. Salin .env.example -> .env, "
            "isi SUPABASE_URL & SUPABASE_SERVICE_ROLE_KEY, jalankan sql/supabase_schema.sql, "
            "lalu ulangi dengan --require-supabase."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
