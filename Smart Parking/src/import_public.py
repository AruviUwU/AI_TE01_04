"""Impor dataset publik (PKLot Segmented, CNRPark-EXT patches) ke crop berlabel + manifest.

Hasil: data/crops_public/<grup>/<LABEL>/*.jpg dan manifest.csv per grup, dengan crop di-resize
ke crop_size (sama seperti crop prototipe). Jumlah crop dibatasi per grup per kelas (--cap)
dengan sampling acak berbenih tetap, agar ukuran dan keseimbangan terkendali.

"Grup" adalah unit yang tidak boleh terbelah antar split (mencegah kebocoran data):
  pklot       -> satu lahan + satu tanggal   (mis. pklot_UFPR04_2012-12-07)
  cnrpark-ext -> satu tanggal, SEMUA kamera  (mis. cnrext_2015-11-22), karena kamera-kamera
                 CNR mengamati lahan yang sama pada waktu yang sama.

Layout yang diharapkan:
  PKLot Segmented : <root>/<LOT>/<Weather>/<YYYY-MM-DD>/<Empty|Occupied>/<file>.jpg
  CNRPark-EXT     : <root>/PATCHES/<WEATHER>/<YYYY-MM-DD>/camera<N>/<file>.jpg
                    + file label (baris '<path> <0|1>', 0=free, 1=busy), default <root>/LABELS/*.txt

Contoh:
  python src/import_public.py --source pklot --root D:/data/PKLotSegmented
  python src/import_public.py --source cnrpark-ext --root D:/data/CNR-EXT-Patches-150x150 --labels D:/data/LABELS
"""
from __future__ import annotations

import argparse
import csv
import random
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

import cv2

from common import PUBLIC_MANIFEST_FIELDS, load_config, public_crops_dir

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
CNR_RE = re.compile(r"(?:PATCHES/)?(SUNNY|OVERCAST|RAINY)/(\d{4}-\d{2}-\d{2})/camera(\d+)/([^/]+\.jpg)$", re.I)
LABELS = ("EMPTY", "OCCUPIED")


def scan_pklot(root: Path):
    groups: dict = defaultdict(lambda: defaultdict(list))
    parsed, skipped, examples = 0, 0, []
    for p in root.rglob("*"):
        if p.suffix.lower() != ".jpg":
            continue
        parts = p.relative_to(root).parts
        label = None
        if len(parts) >= 5:
            lot, weather, date, label_dir = parts[-5], parts[-4], parts[-3], parts[-2]
            label = {"empty": "EMPTY", "occupied": "OCCUPIED"}.get(label_dir.lower())
            if label and not DATE_RE.match(date):
                label = None
        if label is None:
            skipped += 1
            if len(examples) < 3:
                examples.append(str(p))
            continue
        groups[f"pklot_{lot.upper()}_{date}"][label].append((str(p), weather.lower()))
        parsed += 1
    return groups, parsed, skipped, examples


def read_cnr_labels(files: list[Path]):
    labels: dict[str, str] = {}
    conflicts: set[str] = set()
    ignored = 0
    for f in files:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            tok = line.split()
            if len(tok) < 2:
                continue
            path, lab = tok[0].replace("\\", "/"), tok[-1]
            m = CNR_RE.search(path)
            if lab not in ("0", "1") or not m:
                ignored += 1  # baris PKLot/CNRPark A-B atau format lain
                continue
            key = path[m.start(1):]
            label = "EMPTY" if lab == "0" else "OCCUPIED"
            if key in labels and labels[key] != label:
                conflicts.add(key)
            labels[key] = label
    for k in conflicts:
        labels.pop(k, None)
    return labels, len(conflicts), ignored


def scan_cnr(root: Path, label_files: list[Path]):
    labels, n_conflict, ignored = read_cnr_labels(label_files)
    patch_root = root / "PATCHES" if (root / "PATCHES").is_dir() else root
    groups: dict = defaultdict(lambda: defaultdict(list))
    missing = 0
    for key, label in labels.items():
        file = patch_root / key
        if not file.exists():
            missing += 1
            continue
        m = CNR_RE.search(key)
        groups[f"cnrext_{m.group(2)}"][label].append((str(file), m.group(1).lower()))
    return groups, {"label_lines_ignored": ignored, "label_conflicts": n_conflict, "missing_files": missing}


def slot_of(stem: str, source: str) -> str:
    m = re.search(r"#(\d+)$", stem) if source == "pklot" else re.search(r"_(\d+)$", stem)
    return m.group(1) if m else ""


def write_groups(groups, source, cap, size, out_root: Path, seed: int):
    rng = random.Random(seed)
    totals = {"EMPTY": 0, "OCCUPIED": 0}
    bad = 0
    for i, gid in enumerate(sorted(groups), 1):
        gdir = out_root / gid
        if gdir.exists():
            shutil.rmtree(gdir)  # bangun ulang grup ini agar sesuai cap/seed saat ini
        rows = []
        for label in LABELS:
            items = sorted(groups[gid].get(label, []))
            if cap and len(items) > cap:
                items = rng.sample(items, cap)
            for path, weather in items:
                img = cv2.imread(path)
                if img is None:
                    bad += 1
                    continue
                stem = Path(path).stem
                name = stem.replace("#", "_s") + ".jpg"
                rel = f"{gid}/{label}/{name}"
                dest = out_root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(dest), cv2.resize(img, (size, size), interpolation=cv2.INTER_AREA),
                            [cv2.IMWRITE_JPEG_QUALITY, 95])
                rows.append({"crop_path": rel, "session": gid, "round": 0, "image": Path(path).name,
                             "slot_id": slot_of(stem, source), "label": label,
                             "source": source, "weather": weather})
                totals[label] += 1
        if rows:
            with open(gdir / "manifest.csv", "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=PUBLIC_MANIFEST_FIELDS)
                w.writeheader()
                w.writerows(rows)
        if i % 20 == 0:
            print(f"  ... {i}/{len(groups)} grup")
    return totals, bad


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--source", required=True, choices=["pklot", "cnrpark-ext"])
    ap.add_argument("--root", required=True, help="Folder hasil ekstrak dataset")
    ap.add_argument("--labels", default=None, help="CNRPark-EXT: folder/file list label (default <root>/LABELS)")
    ap.add_argument("--cap", type=int, default=200,
                    help="Maks crop per grup per kelas (0 = tanpa batas, bisa sangat besar)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    root = Path(args.root)
    if not root.is_dir():
        print(f"Folder tidak ditemukan: {root}")
        return 1
    out_root = public_crops_dir(cfg)
    size, seed = int(cfg["crop_size"]), int(cfg["split"]["seed"])

    if args.source == "pklot":
        print("Memindai PKLot (bisa beberapa menit untuk ratusan ribu file)...")
        groups, parsed, skipped, examples = scan_pklot(root)
        print(f"File terbaca: {parsed}, dilewati (layout tak dikenali): {skipped}")
        if not parsed:
            print("Tidak ada file yang cocok dengan layout <LOT>/<Weather>/<YYYY-MM-DD>/<Empty|Occupied>/<file>.jpg")
            for e in examples:
                print("  contoh file dilewati:", e)
            print("Periksa --root (harus folder yang berisi PUCPR/UFPR04/UFPR05) atau sesuaikan scan_pklot().")
            return 1
        for e in examples:
            print("  contoh file dilewati:", e)
    else:
        lp = Path(args.labels) if args.labels else root / "LABELS"
        files = sorted(lp.glob("*.txt")) if lp.is_dir() else ([lp] if lp.is_file() else [])
        if not files:
            print(f"File label tidak ditemukan di {lp}. Beri --labels <folder atau file list>.")
            return 1
        print(f"File label: {', '.join(f.name for f in files)}")
        groups, info = scan_cnr(root, files)
        print(f"Info label: {info}")
        if not groups:
            print("Tidak ada patch CNR-EXT yang cocok. Periksa --root dan isi file label.")
            return 1

    n_groups = len(groups)
    avail = {l: sum(len(g.get(l, [])) for g in groups.values()) for l in LABELS}
    print(f"{n_groups} grup; tersedia {avail}; cap={args.cap or 'tanpa batas'} per grup per kelas")
    totals, bad = write_groups(groups, args.source, args.cap, size, out_root, seed)
    one_class = sum(1 for g in groups.values() if not (g.get("EMPTY") and g.get("OCCUPIED")))
    print(f"Tersimpan: {totals} di {out_root}  (gambar rusak dilewati: {bad})")
    if one_class:
        print(f"Catatan: {one_class} grup hanya punya satu kelas (wajar; split dilakukan per grup).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
