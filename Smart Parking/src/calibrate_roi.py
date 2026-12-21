"""Kalibrasi ROI tiap slot parkir pada frame referensi dari kamera tetap.

Tiga mode kalibrasi:
1. Manual per slot (default): drag kotak untuk tiap slot di config.json (Enter/Space=ok, c=lewati).
2. Auto-detect garis marka (--auto): OpenCV mendeteksi garis pembatas slot otomatis.
3. Grid cepat 1-drag (--grid RxC): tarik 1 kotak area lalu dibagi otomatis menjadi R baris x C kolom.

Contoh:
  python src/calibrate_roi.py --capture
  python src/calibrate_roi.py --capture --auto
  python src/calibrate_roi.py --image parking-lot-example-2.png --auto
  python src/calibrate_roi.py --capture --grid 1x6
  python src/calibrate_roi.py --capture --grid 2x4 --lane-gap 0.25
  python src/calibrate_roi.py --image frame.jpg --preview
"""
from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone

import cv2

from auto_roi import build_grid_rois, detect_parking_slots_auto
from common import draw_rois, load_config, read_rois, write_rois


def _parse_grid(spec: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*[xX×]\s*(\d+)\s*", spec)
    if not m:
        raise ValueError(f"Format --grid tidak valid: '{spec}' (gunakan bentuk RxC, mis. 1x6 atau 2x4)")
    rows, cols = int(m.group(1)), int(m.group(2))
    if rows < 1 or cols < 1:
        raise ValueError("Jumlah baris dan kolom harus >= 1")
    return rows, cols


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--image", help="Path frame referensi")
    src.add_argument("--capture", action="store_true", help="Ambil frame referensi langsung dari kamera")

    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true",
                      help="Tidak membuka GUI; gambar overlay dari rois.json yang sudah ada")
    mode.add_argument("--auto", action="store_true",
                      help="Deteksi kotak slot parkir otomatis dari garis pembatas (tanpa drag manual)")
    mode.add_argument("--grid", metavar="RxC",
                      help="Drag 1 kotak area parkir lalu bagi rata menjadi R baris x C kolom (mis. 1x6, 2x4)")

    ap.add_argument("--lane-gap", type=float, default=0.0,
                    help="Proporsi celah jalan tengah (0.0-0.5) saat --grid memiliki >= 2 baris")
    ap.add_argument("--max-slots", type=int, default=None,
                    help="Opsional: batasi jumlah maksimal slot pada mode --auto")
    ap.add_argument("--use-config-names", action="store_true",
                    help="Gunakan nama slot dari config.json untuk hasil --auto / --grid")
    args = ap.parse_args()

    cfg = load_config(args.config)
    roi_path = cfg["paths"]["roi_file"]
    reports = cfg["paths"]["reports"]
    reports.mkdir(parents=True, exist_ok=True)
    cam_id = cfg["camera"]["camera_id"]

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

    custom_names = cfg["slots"] if args.use_config_names else None

    if args.auto:
        rois, meta = detect_parking_slots_auto(
            img,
            camera_id=cam_id,
            max_slots=args.max_slots,
            slot_names=custom_names,
        )
        if not rois["slots"]:
            print("Auto-detect tidak menemukan garis pembatas slot yang cukup jelas.")
            print("Gunakan mode --grid 1x6 (1-drag) atau kalibrasi manual tanpa --auto.")
            return 1
        write_rois(roi_path, rois)
        out = reports / "roi_overlay.jpg"
        cv2.imwrite(str(out), draw_rois(img, rois))
        print(
            f"[AUTO-ROI] Terdeteksi {meta['slots_detected']} slot dalam {meta['rows_detected']} baris "
            f"(mode={meta['mode']}): {', '.join(rois['slots'].keys())}"
        )
        print(f"ROI disimpan: {roi_path}\nOverlay: {out}")
        return 0

    if args.grid:
        try:
            rows, cols = _parse_grid(args.grid)
        except ValueError as exc:
            print(exc)
            return 1
        win = "Kalibrasi Grid Cepat"
        view = img.copy()
        cv2.putText(
            view,
            f"Drag 1 area untuk grid {rows}x{cols} (Enter=ok, c=batal)",
            (10, 28),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (0, 0, 255),
            2,
        )
        x, y, rw, rh = cv2.selectROI(win, view, showCrosshair=True, fromCenter=False)
        cv2.destroyAllWindows()
        if rw == 0 or rh == 0:
            print("Kalibrasi grid dibatalkan.")
            return 1
        rois = build_grid_rois(
            (int(x), int(y), int(rw), int(rh)),
            rows=rows,
            cols=cols,
            image_size=(w, h),
            camera_id=cam_id,
            lane_gap_ratio=args.lane_gap,
            slot_names=custom_names,
        )
        write_rois(roi_path, rois)
        out = reports / "roi_overlay.jpg"
        cv2.imwrite(str(out), draw_rois(img, rois))
        print(f"[GRID-ROI] {len(rois['slots'])} slot dibuat: {', '.join(rois['slots'].keys())}")
        print(f"ROI disimpan: {roi_path}\nOverlay: {out}")
        return 0

    rois = {
        "camera_id": cam_id,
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
