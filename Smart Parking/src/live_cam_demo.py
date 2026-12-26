r"""Demo live ESP32-CAM -> FastAPI Cloud AI -> Supabase dengan tampilan overlay OpenCV.

Cara pakai:
  1. Jalankan server FastAPI:
     .\.venv\Scripts\uvicorn.exe api_server:app --app-dir src --host 0.0.0.0 --port 8000
  2. Pastikan data/rois.json sudah dikalibrasi (python src/calibrate_roi.py --capture).
  3. Jalankan skrip ini:
     .\.venv\Scripts\python.exe src/live_cam_demo.py
     .\.venv\Scripts\python.exe src/live_cam_demo.py --url http://192.168.1.50/capture --interval 2
     .\.venv\Scripts\python.exe src/live_cam_demo.py --once --no-gui
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import cv2
import httpx
import numpy as np

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from common import load_config, read_rois


def _is_local_or_lan(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return (
        host in {"127.0.0.1", "localhost", "::1"}
        or host.startswith(("192.168.", "10.", "172."))
    )


def draw_predictions(frame: np.ndarray, rois: dict, obs: dict) -> np.ndarray:
    out = frame.copy()
    preds = {s["slot_id"]: s for s in obs.get("slots", [])}
    occ = 0
    for sid, box in rois["slots"].items():
        x, y, w, h = (int(box[k]) for k in ("x", "y", "w", "h"))
        info = preds.get(sid)
        if info is None:
            color, line2 = (180, 180, 180), "?"
        elif info["prediction"] == "OCCUPIED":
            occ += 1
            color = (0, 0, 230)
            line2 = f"OCC {info['confidence']:.2f}"
        else:
            color = (0, 200, 0)
            line2 = f"EMP {info['confidence']:.2f}"
        cv2.rectangle(out, (x, y), (x + w, y + h), color, 2)
        # Label 2 baris ringkas agar tidak bertumpuk pada slot sempit di resolusi VGA 640x480
        tag_h = min(30, max(24, h))
        cv2.rectangle(out, (x, y), (x + w, y + tag_h), color, -1)
        cv2.putText(out, sid, (x + 3, y + 11), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(out, line2, (x + 3, y + 23), cv2.FONT_HERSHEY_SIMPLEX, 0.34, (255, 255, 255), 1, cv2.LINE_AA)

    sb = obs.get("supabase", {})
    sb_txt = "Supabase: OK" if sb.get("stored") else f"Supabase: {sb.get('reason', 'err')}"
    banner = (
        f"OCCUPIED {occ}/{len(rois['slots'])} | "
        f"{obs.get('inference_ms', 0):.1f} ms | {sb_txt} | [q] keluar"
    )
    cv2.rectangle(out, (0, 0), (out.shape[1], 28), (20, 20, 20), -1)
    cv2.putText(out, banner, (8, 19), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="Path ke config.json")
    ap.add_argument("--url", help="Override capture_url ESP32-CAM")
    ap.add_argument("--api", default="http://127.0.0.1:8000", help="Base URL server FastAPI Cloud AI")
    ap.add_argument("--interval", type=float, default=2.0, help="Jeda antar capture (detik)")
    ap.add_argument("--save-all", action="store_true", help="Simpan setiap frame ke Supabase walau status slot belum berubah")
    ap.add_argument("--once", action="store_true", help="Ambil & prediksi 1 frame saja lalu keluar")
    ap.add_argument("--no-gui", action="store_true", help="Tanpa jendela OpenCV (log terminal saja)")
    ap.add_argument("--save", help="Opsional: simpan hasil overlay terakhir ke path gambar")
    args = ap.parse_args()

    cfg = load_config(args.config)
    capture_url = args.url or cfg["camera"]["capture_url"]
    cam_id = cfg["camera"]["camera_id"]
    roi_path = cfg["paths"]["roi_file"]
    if not roi_path.is_file():
        print(f"[ERROR] File ROI belum ada: {roi_path}")
        print("Jalankan dulu: python src/calibrate_roi.py --capture")
        return 1

    rois = read_rois(roi_path)
    api_base = args.api.rstrip("/")

    cam_client = httpx.Client(timeout=float(cfg["camera"].get("timeout_s", 8)), trust_env=not _is_local_or_lan(capture_url))
    api_client = httpx.Client(timeout=15.0, trust_env=not _is_local_or_lan(api_base))

    print(f"ESP32-CAM : {capture_url}")
    print(f"Cloud API : {api_base}/predict/frame (camera_id={cam_id}, slots={len(rois['slots'])})")

    try:
        while True:
            t0 = time.perf_counter()
            try:
                r_cam = cam_client.get(capture_url)
                r_cam.raise_for_status()
                raw_jpg = r_cam.content
            except Exception as exc:
                print(f"[WARN] Gagal ambil frame dari ESP32-CAM: {exc}")
                if args.once:
                    return 1
                time.sleep(args.interval)
                continue

            frame = cv2.imdecode(np.frombuffer(raw_jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is None:
                print("[WARN] Frame JPEG tidak valid.")
                if args.once:
                    return 1
                time.sleep(args.interval)
                continue

            try:
                skip_flag = "false" if (args.save_all or args.once) else "true"
                r_api = api_client.post(
                    f"{api_base}/predict/frame?skip_db_if_unchanged={skip_flag}",
                    files={"file": ("esp32_frame.jpg", raw_jpg, "image/jpeg")},
                    data={"camera_id": cam_id, "rois_json": json.dumps(rois)},
                )
                r_api.raise_for_status()
                obs = r_api.json()
            except Exception as exc:
                print(f"[WARN] Gagal panggil Cloud AI API: {exc}")
                if args.once:
                    return 1
                time.sleep(args.interval)
                continue

            summary = {s["slot_id"]: f"{s['prediction']}({s['confidence']:.2f})" for s in obs["slots"]}
            print(f"[{obs['observation_id']}] {obs['inference_ms']:.1f}ms | supabase={obs['supabase']} | {summary}")

            vis = draw_predictions(frame, rois, obs)
            if args.save:
                out_path = Path(args.save)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(out_path), vis)

            if not args.no_gui:
                cv2.imshow("Smart Parking Live (ESP32-CAM -> Cloud AI)", vis)
                wait_ms = max(50, int((args.interval - (time.perf_counter() - t0)) * 1000))
                if (cv2.waitKey(1 if args.once else wait_ms) & 0xFF) == ord("q"):
                    break
            elif not args.once:
                remain = args.interval - (time.perf_counter() - t0)
                if remain > 0:
                    time.sleep(remain)

            if args.once:
                break
    finally:
        cam_client.close()
        api_client.close()
        if not args.no_gui:
            cv2.destroyAllWindows()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
