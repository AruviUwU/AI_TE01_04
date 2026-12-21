"""Kalibrasi ROI tiap slot parkir pada frame referensi dari kamera tetap.

Interaktif: jendela OpenCV terbuka, drag kotak untuk tiap slot lalu Enter/Space
untuk konfirmasi, atau 'c' untuk melewati slot. Hasil disimpan ke rois.json.

ROI harus dikalibrasi ulang jika posisi/sudut kamera atau resolusi berubah.

Contoh:
  python src/calibrate_roi.py --image data/raw/siang/CAM_01_xxx.jpg
  python src/calibrate_roi.py --capture
  python src/calibrate_roi.py --image frame.jpg --preview   # hanya gambar overlay, tanpa GUI
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

import cv2

from common import draw_rois, load_config, read_rois, write_rois


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="Path frame referensi")
    src.add_argument("--capture", action="store_true", help="Ambil frame referensi langsung dari kamera")
    ap.add_argument("--preview", action="store_true",
                    help="Tidak membuka GUI; gambar overlay dari rois.json yang sudah ada")
    args = ap.parse_args()

    cfg = load_config(args.config)
    roi_path = cfg["paths"]["roi_file"]
    reports = cfg["paths"]["reports"]
    reports.mkdir(parents=True, exist_ok=True)

    if args.capture:
        from collect import fetch_jpeg  # impor lokal agar mode --image tidak butuh jaringan
        import numpy as np
        data, _, _ = fetch_jpeg(cfg["camera"]["capture_url"], float(cfg["camera"]["timeout_s"]))
        img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    else:
        img = cv2.imread(args.image)
    if img is None:
        print("Gagal membaca frame referensi.")
        return 1
    h, w = img.shape[:2]
    print(f"Frame referensi: {w}x{h}")

    if args.preview:
        if not roi_path.exists():
            print(f"{roi_path} belum ada. Jalankan tanpa --preview untuk kalibrasi.")
            return 1
        rois = read_rois(roi_path)
        if rois["image_size"] != [w, h]:
            print(f"PERINGATAN: ROI dibuat untuk {rois['image_size']}, frame ini {w}x{h}.")
        out = reports / "roi_overlay.jpg"
        cv2.imwrite(str(out), draw_rois(img, rois))
        print(f"Overlay disimpan: {out}")
        return 0

    rois = {
        "camera_id": cfg["camera"]["camera_id"],
        "image_size": [w, h],
        "calibrated_at": datetime.now(timezone.utc).isoformat(),
        "slots": {},
    }
    win = "Kalibrasi ROI"
    for slot in cfg["slots"]:
        view = draw_rois(img, rois)
        cv2.putText(view, f"Pilih ROI untuk {slot} (Enter=ok, c=lewati)", (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
        x, y, rw, rh = cv2.selectROI(win, view, showCrosshair=True, fromCenter=False)
        if rw == 0 or rh == 0:
            print(f"  {slot}: dilewati")
            continue
        rois["slots"][slot] = {"x": int(x), "y": int(y), "w": int(rw), "h": int(rh)}
        print(f"  {slot}: x={x} y={y} w={rw} h={rh}")
    cv2.destroyAllWindows()

    if not rois["slots"]:
        print("Tidak ada ROI yang disimpan.")
        return 1
    write_rois(roi_path, rois)
    out = reports / "roi_overlay.jpg"
    cv2.imwrite(str(out), draw_rois(img, rois))
    missing = [s for s in cfg["slots"] if s not in rois["slots"]]
    print(f"ROI disimpan: {roi_path}\nOverlay: {out}")
    if missing:
        print(f"Slot belum punya ROI: {', '.join(missing)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
