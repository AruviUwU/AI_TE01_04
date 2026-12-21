"""Potong tiap slot dari frame mentah menjadi crop berlabel (EMPTY/OCCUPIED).

Membaca data/raw/<sesi>/labels.csv dan data/rois.json, lalu menulis
data/crops/<sesi>/<LABEL>/<gambar>__<slot>.jpg dan manifest.csv per sesi.
Frame dengan resolusi berbeda dari ROI dilewati (ROI harus dikalibrasi ulang).

Contoh:
  python src/extract_rois.py            # semua sesi
  python src/extract_rois.py --session siang_cerah malam
"""
from __future__ import annotations

import argparse
import csv
import shutil
import sys
from collections import defaultdict

import cv2

from common import (MANIFEST_FIELDS, crop_roi, load_config, normalize_label,
                    read_csv_rows, read_rois)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--session", nargs="*", default=None, help="Nama sesi; default semua")
    args = ap.parse_args()

    cfg = load_config(args.config)
    raw, crops_root, roi_path = cfg["paths"]["raw"], cfg["paths"]["crops"], cfg["paths"]["roi_file"]
    size = int(cfg["crop_size"])
    if not roi_path.exists():
        print(f"{roi_path} belum ada. Jalankan calibrate_roi.py dulu.")
        return 1
    rois = read_rois(roi_path)

    if args.session:
        sessions = args.session
    elif raw.exists():
        sessions = sorted(p.name for p in raw.iterdir() if (p / "labels.csv").exists())
    else:
        sessions = []
    if not sessions:
        print("Tidak ada sesi dengan labels.csv di", raw)
        return 1

    grand_total = 0
    for sess in sessions:
        sess_dir = raw / sess
        labels_path = sess_dir / "labels.csv"
        if not labels_path.exists():
            print(f"[{sess}] labels.csv tidak ada, dilewati")
            continue

        by_image: dict[str, list[dict]] = defaultdict(list)
        for row in read_csv_rows(labels_path):
            by_image[row["image"]].append(row)

        out_dir = crops_root / sess
        if out_dir.exists():
            shutil.rmtree(out_dir)  # bangun ulang supaya konsisten dengan labels.csv
        out_dir.mkdir(parents=True)

        manifest, skipped_img, skipped_slot = [], 0, 0
        for image, rows in by_image.items():
            img = cv2.imread(str(sess_dir / image))
            if img is None:
                print(f"  ! gambar hilang/rusak: {image}")
                skipped_img += 1
                continue
            h, w = img.shape[:2]
            if [w, h] != rois["image_size"]:
                print(f"  ! {image}: {w}x{h} != ROI {rois['image_size']}, dilewati")
                skipped_img += 1
                continue
            for r in rows:
                slot = r["slot_id"]
                if slot not in rois["slots"]:
                    skipped_slot += 1
                    continue
                label = normalize_label(r["label"])
                crop = crop_roi(img, rois["slots"][slot], size)
                rel = f"{sess}/{label}/{image[:-4]}__{slot}.jpg"
                dest = crops_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(dest), crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
                manifest.append({"crop_path": rel, "session": sess, "round": r["round"],
                                 "image": image, "slot_id": slot, "label": label})

        with open(out_dir / "manifest.csv", "w", newline="", encoding="utf-8") as f:
            wr = csv.DictWriter(f, fieldnames=MANIFEST_FIELDS)
            wr.writeheader()
            wr.writerows(manifest)
        counts = defaultdict(int)
        for m in manifest:
            counts[m["label"]] += 1
        print(f"[{sess}] {len(manifest)} crop  {dict(counts)}  "
              f"(gambar dilewati: {skipped_img}, slot tanpa ROI: {skipped_slot})")
        grand_total += len(manifest)

    print(f"Total crop: {grand_total}")
    return 0 if grand_total else 1


if __name__ == "__main__":
    sys.exit(main())
