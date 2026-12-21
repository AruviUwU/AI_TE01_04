"""Split dataset gabungan (publik + prototipe) per grup, dengan test set hanya dari prototipe.

Mode:
  transfer : data publik -> train/validation; SEMUA sesi prototipe -> test.
             Untuk mengukur domain gap: model dilatih tanpa melihat prototipe.
             Catatan: validation hanya berisi data publik, jadi pemilihan checkpoint
             tidak mewakili domain prototipe.
  finetune : sesi prototipe dibagi ke train/validation/test (70/20/10 dari config, per sesi,
             minimal 3 sesi); data publik ditambahkan ke train/validation.
             Test tetap hanya dari prototipe. Untuk fine-tuning pada domain target.

Setiap grup (sesi prototipe, atau lahan-tanggal publik) masuk ke tepat satu split.
Output: <out>/{train,validation,test}/{EMPTY,OCCUPIED}/ + dataset_manifest.csv
        (kolom: split,label,source,group,weather,path) dan laporan di reports/.
Rasio per split tidak akan persis 70/20/10 karena pembagian per grup utuh.
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from collections import defaultdict
from pathlib import Path

from common import load_config, public_crops_dir, read_csv_rows
from split_dataset import assign_groups

SPLITS = ("train", "validation", "test")


def read_manifests(root: Path, default_source: str | None) -> list[dict]:
    rows = []
    if not root.exists():
        return rows
    for m in sorted(root.glob("*/manifest.csv")):
        for r in read_csv_rows(m):
            r["_root"] = str(root)
            r["source"] = r.get("source") or default_source
            r["weather"] = r.get("weather", "")
            rows.append(r)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--mode", required=True, choices=["transfer", "finetune"])
    ap.add_argument("--out", default=None, help="Folder output (default data/dataset_hybrid)")
    ap.add_argument("--overwrite", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    seed = int(cfg["split"]["seed"])
    ratios = {k: float(cfg["split"][k]) for k in SPLITS}
    out = Path(args.out).resolve() if args.out else cfg["_root"] / "data" / "dataset_hybrid"
    reports = cfg["paths"]["reports"]

    proto_rows = read_manifests(cfg["paths"]["crops"], "prototype")
    pub_rows = read_manifests(public_crops_dir(cfg), None)
    rows = proto_rows + pub_rows

    def sizes_of(rs):
        d: dict[str, int] = defaultdict(int)
        for r in rs:
            d[r["session"]] += 1
        return dict(d)

    proto, pub = sizes_of(proto_rows), sizes_of(pub_rows)
    if len(pub) < 2:
        print(f"Grup publik: {len(pub)}. Jalankan import_public.py dulu (butuh minimal 2 grup), "
              "atau pakai split_dataset.py untuk data prototipe saja.")
        return 1
    if args.mode == "transfer" and len(proto) < 1:
        print("Mode transfer butuh minimal 1 sesi prototipe (untuk test). Jalankan extract_rois.py dulu.")
        return 1
    if args.mode == "finetune" and len(proto) < 3:
        print(f"Mode finetune butuh minimal 3 sesi prototipe agar train/val/test terisi (sekarang {len(proto)}).")
        print("Tambah sesi, atau gunakan --mode transfer.")
        return 1

    tv = ratios["train"] + ratios["validation"]
    pub_assign = assign_groups(pub, {"train": ratios["train"] / tv, "validation": ratios["validation"] / tv}, seed)
    if args.mode == "transfer":
        proto_assign = {g: "test" for g in proto}
    else:
        proto_assign = assign_groups(proto, ratios, seed)
    assignment = {**pub_assign, **proto_assign}

    if out.exists():
        if not args.overwrite:
            print(f"{out} sudah ada. Pakai --overwrite untuk membangun ulang.")
            return 1
        shutil.rmtree(out)

    counts: dict[tuple[str, str, str], int] = defaultdict(int)
    manifest = []
    for r in rows:
        split = assignment[r["session"]]
        src = Path(r["_root"]) / r["crop_path"]
        rel = f"{split}/{r['label']}/{r['session']}__{src.name}"
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        counts[(split, r["source"], r["label"])] += 1
        manifest.append({"split": split, "label": r["label"], "source": r["source"],
                         "group": r["session"], "weather": r["weather"], "path": rel})

    reports.mkdir(parents=True, exist_ok=True)
    with open(out / "dataset_manifest.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["split", "label", "source", "group", "weather", "path"])
        w.writeheader()
        w.writerows(manifest)
    sources = sorted({r["source"] for r in rows}, key=lambda s: (s != "prototype", s))
    with open(reports / f"hybrid_{args.mode}_report.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["split", "source", "label", "count"])
        for s in SPLITS:
            for src in sources:
                for label in cfg["classes"]:
                    w.writerow([s, src, label, counts[(s, src, label)]])
    (reports / f"hybrid_{args.mode}_assignment.json").write_text(json.dumps({
        "mode": args.mode, "seed": seed, "target_ratios": ratios,
        "groups": {g: {"split": assignment[g], "source": "prototype" if g in proto else "public",
                       "crops": (proto.get(g) or pub.get(g))} for g in sorted(assignment)},
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Mode: {args.mode}  |  output: {out}")
    print(f"{'split':<12}{'source':<14}" + "".join(f"{c:>10}" for c in cfg["classes"]))
    for s in SPLITS:
        for src in sources:
            per = [counts[(s, src, c)] for c in cfg["classes"]]
            if sum(per):
                print(f"{s:<12}{src:<14}" + "".join(f"{n:>10}" for n in per))
    for s in ("validation", "test"):
        per = [sum(counts[(s, src, c)] for src in sources) for c in cfg["classes"]]
        if min(per) == 0:
            print(f"PERINGATAN: split '{s}' tidak punya salah satu kelas")
    if args.mode == "transfer":
        print("Catatan: validation hanya berisi data publik; test hanya prototipe.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
