r"""Bangun paket deploy ramping (~6 MB) untuk diunggah ke Hugging Face Spaces (Docker SDK).

Menyalin hanya file yang dibutuhkan server Cloud AI (FastAPI + MobileNetV3-Small best.pt +
web/dashboard.html + Dockerfile + README.md dengan metadata YAML Hugging Face Spaces)
ke folder dist/hf_space/.

Contoh penggunaan:
  .\.venv\Scripts\python.exe src/prepare_hf_bundle.py
  .\.venv\Scripts\python.exe src/prepare_hf_bundle.py --include-rois
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

RUNTIME_SRC_FILES = [
    "api_server.py",
    "auto_roi.py",
    "cloud_inference.py",
    "collect.py",
    "common.py",
    "edge_common.py",
    "ir_processor.py",
    "supabase_store.py",
    "train_baseline.py",
]

HF_README = """---
title: Smart Parking Hybrid AI
emoji: 🅿️
colorFrom: gray
colorTo: yellow
sdk: docker
app_port: 7860
pinned: false
---

# Smart Parking Hybrid AI — Cloud API & Live Monitor

Server inferensi **MobileNetV3-Small** (FastAPI) dan dashboard monitoring realtime untuk sistem Smart Parking berbasis Hybrid AI (Cloud + Edge + IR Sensor + Supabase).

## Endpoint Utama
- `GET /dashboard` — Dashboard monitoring okupansi slot parkir & event IR realtime
- `GET /health` — Status checkpoint model, ROI, dan konfigurasi Supabase
- `GET /supabase/check` — Verifikasi koneksi & tabel Supabase PostgreSQL
- `POST /predict/frame` — Inferensi multi-slot dari frame JPEG ESP32-CAM
- `GET /observations/latest` — Observasi terakhir per kamera (untuk ESP32 FreeRTOS)
- `POST /events/ir` & `GET /events/ir/status` — Event sensor IR + debounce
- `POST /telemetry/edge` & `GET /telemetry/latest` — Telemetri keputusan Edge AI ESP32
- `GET /rois` & `POST /rois` — Baca/perbarui koordinat kalibrasi ROI tanpa rebuild

## Secrets yang Diperlukan (Settings -> Variables and secrets)
- `SUPABASE_URL` — Project URL Supabase (`https://<ref>.supabase.co`)
- `SUPABASE_SERVICE_ROLE_KEY` — Secret key / service_role key Supabase
- `SMARTPARKING_ROIS_JSON` *(opsional)* — Isi JSON dari `data/rois.json` agar ROI tetap aktif walau Space restart
"""


def build_bundle(out_dir: Path, include_rois: bool = False) -> dict:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. File root Docker & konfigurasi
    for fname in ("Dockerfile", ".dockerignore", "requirements-deploy.txt", "config.json"):
        src = ROOT / fname
        if not src.is_file():
            raise FileNotFoundError(f"File wajib tidak ditemukan: {src}")
        shutil.copy2(src, out_dir / fname)

    # 2. README.md khusus Hugging Face Spaces (YAML frontmatter)
    (out_dir / "README.md").write_text(HF_README, encoding="utf-8")

    # 3. Modul Python runtime saja
    src_out = out_dir / "src"
    src_out.mkdir(parents=True, exist_ok=True)
    for fname in RUNTIME_SRC_FILES:
        shutil.copy2(ROOT / "src" / fname, src_out / fname)

    # 4. Dashboard web
    web_out = out_dir / "web"
    web_out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "web" / "dashboard.html", web_out / "dashboard.html")

    # 5. Checkpoint model terpilih (MobileNetV3-Small, ~5.92 MB)
    ckpt_rel = Path("experiments/task3_mobilenetv3_small_public/best.pt")
    ckpt_dst = out_dir / ckpt_rel
    ckpt_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / ckpt_rel, ckpt_dst)

    # 6. Folder data minimal (+ opsional rois.json)
    data_out = out_dir / "data"
    data_out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "data" / "edge_ai_template.csv", data_out / "edge_ai_template.csv")
    rois_copied = False
    if include_rois and (ROOT / "data" / "rois.json").is_file():
        shutil.copy2(ROOT / "data" / "rois.json", data_out / "rois.json")
        rois_copied = True

    files = [p for p in out_dir.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in files)
    return {
        "out_dir": str(out_dir),
        "file_count": len(files),
        "total_mb": round(total_bytes / (1024 * 1024), 2),
        "rois_included": rois_copied,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="dist/hf_space", help="Folder output paket Hugging Face Space")
    ap.add_argument("--include-rois", action="store_true", help="Sertakan data/rois.json lokal ke paket deploy")
    args = ap.parse_args()

    out_dir = Path(args.out)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir

    info = build_bundle(out_dir, include_rois=args.include_rois)
    print(f"[OK] Paket Hugging Face Spaces siap di: {info['out_dir']}")
    print(f"     Jumlah file : {info['file_count']} file")
    print(f"     Total ukuran: {info['total_mb']} MB")
    print(f"     data/rois.json disertakan: {info['rois_included']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
