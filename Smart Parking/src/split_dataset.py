"""Bagi crop menjadi train/validation/test (70/20/10) per KELOMPOK, bukan per gambar.

Frame dari sesi yang sama hampir identik, jadi seluruh sesi dimasukkan ke satu split
agar tidak terjadi data leakage. Pembagian ditentukan oleh jumlah crop terhadap target rasio.

  --group-by session  (default, paling aman): satu sesi utuh masuk satu split.
  --group-by round    : satu susunan miniatur (round) utuh masuk satu split. Lebih fleksibel
                        jika sesi sedikit, tapi latar/pencahayaan yang sama bisa muncul di
                        beberapa split sehingga evaluasi lebih optimistis.

Output: data/dataset/{train,validation,test}/{EMPTY,OCCUPIED}/ dan
data/reports/split_report.csv + split_assignment.json
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import shutil
import sys
from collections import defaultdict
from pathlib import Path

from common import load_config, read_csv_rows

SPLITS = ("train", "validation", "test")


def assign_groups(group_sizes: dict[str, int], ratios: dict[str, float], seed: int) -> dict[str, str]:
    splits = tuple(ratios)
    total = sum(group_sizes.values())
    target = {s: ratios[s] * total for s in splits}
    current = {s: 0 for s in splits}
    names = sorted(group_sizes)
    random.Random(seed).shuffle(names)
    names.sort(key=lambda g: -group_sizes[g])  # stabil: urutan acak tetap untuk ukuran sama
    assignment = {}
    for g in names:
        # pilih split dengan kekurangan relatif terbesar terhadap targetnya
        best = max(splits, key=lambda s: (target[s] - current[s]) / target[s] if target[s] else -1)
        assignment[g] = best
        current[best] += group_sizes[g]
    return assignment


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--crops", default=None, help="Folder crop sumber (default paths.crops dari config)")
    ap.add_argument("--out", default=None, help="Folder output dataset (default paths.dataset dari config)")
    ap.add_argument("--group-by", choices=["session", "round"], default="session")
    ap.add_argument("--overwrite", action="store_true", help="Hapus folder output lama jika ada")
    args = ap.parse_args()

    cfg = load_config(args.config)
    crops_root = Path(args.crops).resolve() if args.crops else cfg["paths"]["crops"]
    ds_root = Path(args.out).resolve() if args.out else cfg["paths"]["dataset"]
    reports = (cfg["paths"]["reports"] / ds_root.name) if args.out else cfg["paths"]["reports"]
    ratios = {k: float(cfg["split"][k]) for k in SPLITS}
    if abs(sum(ratios.values()) - 1.0) > 1e-6:
        print("Rasio split di config harus berjumlah 1.0")
        return 2

    rows = []
    for m in sorted(crops_root.glob("*/manifest.csv")) if crops_root.exists() else []:
        rows.extend(read_csv_rows(m))
    if not rows:
        print("Manifest crop tidak ditemukan. Jalankan extract_rois.py dulu.")
        return 1

    def gkey(r):
        return r["session"] if args.group_by == "session" else f"{r['session']}::round{r['round']}"

    sizes: dict[str, int] = defaultdict(int)
    for r in rows:
        sizes[gkey(r)] += 1
    if len(sizes) < 3:
        print(f"Hanya {len(sizes)} kelompok ({args.group_by}); butuh minimal 3 agar train/val/test terisi.")
        print("Tambah sesi pengambilan, atau coba --group-by round (dengan risiko evaluasi lebih optimistis).")
        return 1

    assignment = assign_groups(sizes, ratios, int(cfg["split"]["seed"]))

    if ds_root.exists():
        if not args.overwrite:
            print(f"{ds_root} sudah ada. Pakai --overwrite untuk membangun ulang.")
            return 1
        shutil.rmtree(ds_root)

    counts: dict[tuple[str, str], int] = defaultdict(int)
    for r in rows:
        split = assignment[gkey(r)]
        src = crops_root / r["crop_path"]
        dest = ds_root / split / r["label"] / f"{r['session']}__{src.name}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        counts[(split, r["label"])] += 1

    reports.mkdir(parents=True, exist_ok=True)
    with open(reports / "split_report.csv", "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow(["split", "label", "count"])
        for s in SPLITS:
            for label in cfg["classes"]:
                wr.writerow([s, label, counts[(s, label)]])
    (reports / "split_assignment.json").write_text(json.dumps({
        "group_by": args.group_by, "seed": cfg["split"]["seed"], "target_ratios": ratios,
        "groups": {g: {"split": assignment[g], "crops": sizes[g]} for g in sorted(sizes)},
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    total = sum(counts.values())
    print(f"{'split':<12}" + "".join(f"{c:>10}" for c in cfg["classes"]) + f"{'total':>10}{'share':>8}")
    for s in SPLITS:
        per = [counts[(s, c)] for c in cfg["classes"]]
        print(f"{s:<12}" + "".join(f"{n:>10}" for n in per) + f"{sum(per):>10}{sum(per)/total:>8.0%}")
        if min(per) == 0:
            print(f"  PERINGATAN: split '{s}' tidak punya salah satu kelas")
    return 0


if __name__ == "__main__":
    sys.exit(main())
