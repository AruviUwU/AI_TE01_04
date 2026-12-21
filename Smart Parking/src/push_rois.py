r"""Kirim file kalibrasi data/rois.json lokal ke server FastAPI Cloud (mis. Hugging Face Spaces).

Contoh penggunaan:
  .\.venv\Scripts\python.exe src/push_rois.py --api https://<username>-smart-parking.hf.space
  .\.venv\Scripts\python.exe src/push_rois.py --api http://127.0.0.1:8000 --rois data/rois.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

import httpx

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from common import load_config, read_rois


def _is_lan(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return (
        host in {"127.0.0.1", "localhost", "::1"}
        or host.startswith(("192.168.", "10.", "172."))
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", required=True, help="Base URL FastAPI (mis. https://user-smart-parking.hf.space)")
    ap.add_argument("--rois", help="Path ke rois.json (default dari config.json)")
    ap.add_argument("--config", help="Path ke config.json")
    args = ap.parse_args()

    cfg = load_config(args.config)
    roi_path = Path(args.rois) if args.rois else cfg["paths"]["roi_file"]
    if not roi_path.is_file():
        print(f"[ERROR] File ROI tidak ditemukan: {roi_path}")
        return 1

    rois = read_rois(roi_path)
    base = args.api.rstrip("/")
    with httpx.Client(timeout=15.0, trust_env=not _is_lan(base)) as client:
        r = client.post(f"{base}/rois", json=rois)
        r.raise_for_status()
        print("[OK] ROI berhasil dikirim ke cloud:", json.dumps(r.json()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
