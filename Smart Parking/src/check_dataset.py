"""Cek kualitas dataset hasil split dan buat visualisasi sampel.

Pemeriksaan: gambar rusak, jumlah per kelas per split + rasio ketidakseimbangan,
duplikat persis (MD5) terutama lintas split, ringkasan kecerahan per split/kelas,
dan grid sampel per kelas (data/reports/samples_<split>.jpg).

Catatan: duplikat hampir identik (near-duplicate) tidak dideteksi di sini; pencegahannya
adalah split per sesi (split_dataset.py).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import random
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from common import load_config

SPLITS = ("train", "validation", "test")
TILE = 112
PER_CLASS = 8


def sample_grid(paths_by_label: dict[str, list], seed: int):
    rng = random.Random(seed)
    rows = []
    for label, paths in paths_by_label.items():
        chosen = rng.sample(paths, min(PER_CLASS, len(paths)))
        tiles = [cv2.resize(cv2.imread(str(p)), (TILE, TILE)) for p in chosen]
        while len(tiles) < PER_CLASS:
            tiles.append(np.zeros((TILE, TILE, 3), np.uint8))
        row = np.hstack(tiles)
        cv2.putText(row, label, (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 255), 2)
        rows.append(row)
    return np.vstack(rows) if rows else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--dataset", default=None,
                    help="Folder dataset lain (mis. data/dataset_hybrid); laporan masuk ke reports/<nama folder>/")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.dataset:
        ds_root = Path(args.dataset).resolve()
        reports = cfg["paths"]["reports"] / ds_root.name
    else:
        ds_root, reports = cfg["paths"]["dataset"], cfg["paths"]["reports"]
    classes = cfg["classes"]
    if not ds_root.exists():
        print(f"{ds_root} belum ada. Jalankan split_dataset.py dulu.")
        return 1
    reports.mkdir(parents=True, exist_ok=True)

    issues = 0
    counts: dict[tuple[str, str], int] = defaultdict(int)
    brightness: dict[tuple[str, str], list[float]] = defaultdict(list)
    hashes: dict[str, list[str]] = defaultdict(list)
    files_by: dict[str, dict[str, list]] = {s: {c: [] for c in classes} for s in SPLITS}

    for s in SPLITS:
        for c in classes:
            for p in sorted((ds_root / s / c).glob("*.jpg")):
                img = cv2.imread(str(p))
                if img is None:
                    print(f"RUSAK: {p}")
                    issues += 1
                    continue
                counts[(s, c)] += 1
                brightness[(s, c)].append(float(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).mean()))
                hashes[hashlib.md5(p.read_bytes()).hexdigest()].append(f"{s}/{c}/{p.name}")
                files_by[s][c].append(p)

    print(f"{'split':<12}" + "".join(f"{c:>10}" for c in classes) + f"{'ratio':>8}")
    with open(reports / "dataset_summary.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["split", "label", "count", "brightness_min", "brightness_mean", "brightness_max"])
        for s in SPLITS:
            per = [counts[(s, c)] for c in classes]
            ratio = (max(per) / min(per)) if min(per) else float("inf")
            print(f"{s:<12}" + "".join(f"{n:>10}" for n in per) + f"{ratio:>8.2f}")
            if ratio > 2.0:
                print(f"  PERINGATAN: kelas di split '{s}' tidak seimbang (rasio > 2:1)")
                issues += 1
            for c in classes:
                b = brightness[(s, c)]
                if b:
                    wr.writerow([s, c, len(b), f"{min(b):.1f}", f"{np.mean(b):.1f}", f"{max(b):.1f}"])
                else:
                    wr.writerow([s, c, 0, "", "", ""])

    print("\nKecerahan rata-rata (0-255) per split/kelas:")
    for s in SPLITS:
        print(f"  {s:<12}" + "  ".join(
            f"{c}={np.mean(brightness[(s, c)]):.0f}" if brightness[(s, c)] else f"{c}=-" for c in classes))

    dups = {h: v for h, v in hashes.items() if len(v) > 1}
    cross = [v for v in dups.values() if len({x.split('/')[0] for x in v}) > 1]
    print(f"\nDuplikat persis: {len(dups)} kelompok, lintas split: {len(cross)}")
    for v in cross[:5]:
        print("  LEAKAGE:", v)
    issues += len(cross)

    for s in SPLITS:
        grid = sample_grid({c: files_by[s][c] for c in classes if files_by[s][c]}, int(cfg["split"]["seed"]))
        if grid is not None:
            cv2.imwrite(str(reports / f"samples_{s}.jpg"), grid)
    print(f"\nLaporan dan grid sampel: {reports}")
    print("Hasil: " + ("ada hal yang perlu diperiksa" if issues else "tidak ada masalah terdeteksi"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
