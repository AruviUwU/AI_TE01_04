r"""Helper Logger Phase 6: Pencatatan Dataset Edge AI (Observasi Cloud AI + Event IR + Ground Truth).

Sesuai Bagian 3 & 5 PLAN.md:
- Mengambil prediksi Cloud AI (cloud_prediction, confidence, observation_age, camera_id)
  dan fitur IR aktif (ir_entry_event, ir_exit_event) dari server FastAPI.
- Operator WAJIB memasukkan ground_truth aktual per slot (E=EMPTY, O=OCCUPIED, U=UNCERTAIN);
  skrip tidak pernah menyalin prediksi Cloud AI menjadi ground_truth tanpa verifikasi.

Contoh penggunaan:
  # Mode interaktif (tarik observasi terbaru dari server FastAPI):
  .\.venv\Scripts\python.exe src/log_edge_dataset.py --out data/edge_ai_real.csv

  # Mode interaktif + otomatis ambil frame baru dari ESP32-CAM dulu sebelum dicatat:
  .\.venv\Scripts\python.exe src/log_edge_dataset.py --capture-first --out data/edge_ai_real.csv

  # Mode satu kali (non-interaktif) dengan ground truth eksplisit:
  .\.venv\Scripts\python.exe src/log_edge_dataset.py --once --state "all=E,A01=O,A04=O,A05=O"
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from common import load_config, read_rois
from edge_common import EDGE_CSV_FIELDS
from ir_processor import parse_timestamp

_GT_ALIASES = {
    "E": "EMPTY", "EMPTY": "EMPTY", "0": "EMPTY",
    "O": "OCCUPIED", "OCCUPIED": "OCCUPIED", "1": "OCCUPIED",
    "U": "UNCERTAIN", "UNCERTAIN": "UNCERTAIN", "2": "UNCERTAIN",
}


def _is_lan(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return (
        host in {"127.0.0.1", "localhost", "::1"}
        or host.startswith(("192.168.", "10.", "172."))
    )


def parse_ground_truth(text: str, slots: list[str]) -> dict[str, str]:
    """Ubah input seperti 'all=E,A01=O,A04=O' menjadi {slot_id: EMPTY|OCCUPIED|UNCERTAIN}."""
    known = {s.upper(): s for s in slots}
    tokens = [t for t in re.split(r"[,\s;]+", text.strip()) if t]
    if not tokens:
        raise ValueError("Input ground_truth kosong.")

    state: dict[str, str] = {}
    per_slot: list[tuple[str, str]] = []
    for tok in tokens:
        if "=" not in tok:
            raise ValueError(f"Token '{tok}' harus berbentuk SLOT=E|O|U (contoh: all=E,A01=O)")
        key, val = tok.split("=", 1)
        gt = _GT_ALIASES.get(val.strip().upper())
        if gt is None:
            raise ValueError(f"Label tidak dikenal: '{val}' (pakai E/EMPTY, O/OCCUPIED, atau U/UNCERTAIN)")
        if key.strip().lower() == "all":
            state = {s: gt for s in slots}
        else:
            k_up = key.strip().upper()
            if k_up not in known:
                raise ValueError(f"Slot '{key}' tidak dikenal (slot: {', '.join(slots)})")
            per_slot.append((known[k_up], gt))

    for slot, gt in per_slot:
        state[slot] = gt

    missing = [s for s in slots if s not in state]
    if missing:
        raise ValueError(f"Slot belum diberi ground_truth: {', '.join(missing)} (gunakan all=E untuk dasar)")
    return state


def build_edge_rows(
    obs: dict,
    ir_entry: int,
    ir_exit: int,
    prev_states: dict[str, str],
    ground_truths: dict[str, str],
    now_s: float | None = None,
) -> tuple[list[dict], dict[str, str]]:
    """Susun baris CSV sesuai skema EDGE_CSV_FIELDS dan kembalikan prev_states terbaru."""
    now_ts = now_s if now_s is not None else datetime.now(timezone.utc).timestamp()
    obs_ts = parse_timestamp(obs["timestamp"])
    obs_age = max(0.0, round(now_ts - obs_ts, 2))
    cam_id = str(obs["camera_id"])

    rows: list[dict] = []
    next_prev = dict(prev_states)
    for slot_info in obs.get("slots", []):
        sid = str(slot_info["slot_id"])
        if sid not in ground_truths:
            continue
        gt = ground_truths[sid]
        rows.append({
            "cloud_prediction": str(slot_info["prediction"]).upper(),
            "confidence": f"{float(slot_info['confidence']):.6f}",
            "observation_age": f"{obs_age:.2f}",
            "previous_state": next_prev.get(sid, "EMPTY"),
            "ir_entry_event": int(bool(ir_entry)),
            "ir_exit_event": int(bool(ir_exit)),
            "camera_id": cam_id,
            "ground_truth": gt,
        })
        next_prev[sid] = gt
    return rows, next_prev


def append_edge_rows(csv_path: Path, rows: list[dict]) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not csv_path.exists() or csv_path.stat().st_size == 0
    with open(csv_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=EDGE_CSV_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerows(rows)


def _fetch_observation(
    api_client: httpx.Client,
    api_base: str,
    cam_id: str,
    capture_first: bool,
    cfg: dict,
    cam_url: str | None,
) -> dict:
    if capture_first:
        url = cam_url or cfg["camera"]["capture_url"]
        roi_path = cfg["paths"]["roi_file"]
        if not roi_path.is_file():
            raise FileNotFoundError(f"ROI belum ada di {roi_path}; jalankan calibrate_roi.py --capture dulu.")
        rois = read_rois(roi_path)
        with httpx.Client(timeout=float(cfg["camera"].get("timeout_s", 8)), trust_env=not _is_lan(url)) as cam_cli:
            rc = cam_cli.get(url)
            rc.raise_for_status()
            jpg_bytes = rc.content
        r = api_client.post(
            f"{api_base}/predict/frame",
            files={"file": ("esp32_frame.jpg", jpg_bytes, "image/jpeg")},
            data={"camera_id": cam_id, "rois_json": json.dumps(rois)},
        )
        r.raise_for_status()
        return r.json()

    r = api_client.get(f"{api_base}/observations/latest", params={"camera_id": cam_id})
    r.raise_for_status()
    return r.json()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="Path ke config.json")
    ap.add_argument("--api", default="http://127.0.0.1:8000", help="Base URL FastAPI Cloud AI")
    ap.add_argument("--camera-id", help="Override camera_id")
    ap.add_argument("--url", help="Override capture_url ESP32-CAM (untuk --capture-first)")
    ap.add_argument("--out", default="data/edge_ai_real.csv", help="File output dataset CSV Edge AI")
    ap.add_argument("--capture-first", action="store_true", help="Ambil frame baru dari ESP32-CAM ke /predict/frame")
    ap.add_argument("--state", help="Ground truth eksplisit (mis. 'all=E,A01=O,A04=O') untuk mode non-interaktif")
    ap.add_argument("--once", action="store_true", help="Catat 1 ronde lalu keluar")
    args = ap.parse_args()

    cfg = load_config(args.config)
    cam_id = args.camera_id or cfg["camera"]["camera_id"]
    api_base = args.api.rstrip("/")
    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = cfg["_root"] / out_path

    prev_states: dict[str, str] = {}
    total_written = 0

    with httpx.Client(timeout=15.0, trust_env=not _is_lan(api_base)) as api_client:
        while True:
            try:
                obs = _fetch_observation(api_client, api_base, cam_id, args.capture_first, cfg, args.url)
                r_ir = api_client.get(f"{api_base}/events/ir/status")
                r_ir.raise_for_status()
                ir_status = r_ir.json()
            except Exception as exc:
                print(f"[ERROR] Gagal mengambil data dari server FastAPI ({api_base}): {exc}")
                return 1

            slots = [str(s["slot_id"]) for s in obs.get("slots", [])]
            if not slots:
                print("[ERROR] Observasi tidak memiliki daftar slot.")
                return 1

            ir_entry = int(ir_status.get("ir_entry_event", 0))
            ir_exit = int(ir_status.get("ir_exit_event", 0))
            age_s = max(0.0, datetime.now(timezone.utc).timestamp() - parse_timestamp(obs["timestamp"]))

            print(
                f"\n--- Observasi {obs['observation_id']} | cam={cam_id} | age={age_s:.1f}s "
                f"| ir_entry={ir_entry} ir_exit={ir_exit} ---"
            )
            for s in obs["slots"]:
                sid = s["slot_id"]
                print(
                    f"  {sid}: cloud={s['prediction']:8s} (conf={s['confidence']:.3f}) "
                    f"| prev={prev_states.get(sid, 'EMPTY')}"
                )

            if args.state:
                raw_gt = args.state
            else:
                try:
                    raw_gt = input("Masukkan ground_truth (mis. all=E,A01=O | q=keluar): ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\nBerhenti.")
                    break
                if raw_gt.lower() in {"q", "quit", "exit"}:
                    break

            try:
                gt_map = parse_ground_truth(raw_gt, slots)
            except ValueError as exc:
                print(f"[INVALID] {exc}")
                if args.once or args.state:
                    return 1
                continue

            rows, prev_states = build_edge_rows(obs, ir_entry, ir_exit, prev_states, gt_map)
            append_edge_rows(out_path, rows)
            total_written += len(rows)
            print(f"[OK] +{len(rows)} baris disimpan ke {out_path} (total sesi ini: {total_written}).")

            if args.once or args.state:
                break

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
