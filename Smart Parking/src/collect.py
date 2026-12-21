"""Ambil gambar dari ESP32-CAM beserta label ground truth per slot.

Alur: susun miniatur di layout -> ketik state (mis. all=E,A03=O) -> script mengambil
N frame dan mencatat label tiap slot ke labels.csv. Satu sesi = satu periode
pengambilan dengan kondisi tetap (kamera, pencahayaan); split dataset dilakukan per sesi.

Contoh:
  python src/collect.py --session siang_cerah --note "lampu ruangan + jendela"
  python src/collect.py --session malam --state "all=E,A03=O" --count 20
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from common import LABEL_FIELDS, load_config, parse_state, read_csv_rows

MAX_CONSECUTIVE_FAILURES = 5


def _is_lan_host(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return (
        host in {"127.0.0.1", "localhost", "::1"}
        or host.startswith(("192.168.", "10.", "172."))
    )


def fetch_jpeg(url: str, timeout: float, retries: int = 2) -> tuple[bytes, int, int]:
    opener = (
        urllib.request.build_opener(urllib.request.ProxyHandler({}))
        if _is_lan_host(url)
        else urllib.request.build_opener()
    )
    last_exc: Exception | None = None
    for attempt in range(max(1, retries)):
        req = urllib.request.Request(
            url,
            headers={"Cache-Control": "no-cache", "Connection": "close"},
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                data = resp.read()
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                raise ValueError("Respons bukan gambar yang valid")
            return data, img.shape[1], img.shape[0]
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_exc = exc
            if attempt + 1 < retries:
                time.sleep(0.35)
    raise last_exc if last_exc is not None else RuntimeError("Gagal mengambil JPEG")


def load_or_create_session(session_dir: Path, cfg: dict, note: str) -> dict:
    meta_path = session_dir / "session.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if note:
            meta["note"] = note
        return meta
    meta = {
        "session": session_dir.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "camera_id": cfg["camera"]["camera_id"],
        "capture_url": cfg["camera"]["capture_url"],
        "note": note,
        "image_size": None,
    }
    return meta


def save_meta(session_dir: Path, meta: dict) -> None:
    (session_dir / "session.json").write_text(
        json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")


def next_round(labels_path: Path) -> int:
    if not labels_path.exists():
        return 1
    rows = read_csv_rows(labels_path)
    return (max(int(r["round"]) for r in rows) + 1) if rows else 1


def capture_round(cfg, url, session_dir, meta, state, rnd, count, interval, warmup) -> int:
    cam_id = cfg["camera"]["camera_id"]
    timeout = float(cfg["camera"]["timeout_s"])
    labels_path = session_dir / "labels.csv"
    new_file = not labels_path.exists()

    # Frame awal sering basi (buffer kamera); buang beberapa frame dulu.
    for _ in range(warmup):
        try:
            fetch_jpeg(url, timeout)
        except (urllib.error.URLError, OSError, ValueError):
            pass
        time.sleep(0.3)

    saved, failures = 0, 0
    index = len(list(session_dir.glob("*.jpg")))
    with open(labels_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=LABEL_FIELDS)
        if new_file:
            writer.writeheader()
        while saved < count:
            try:
                data, w, h = fetch_jpeg(url, timeout)
                failures = 0
            except (urllib.error.URLError, OSError, ValueError) as exc:
                failures += 1
                print(f"  ! gagal ambil frame ({failures}/{MAX_CONSECUTIVE_FAILURES}): {exc}")
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    raise RuntimeError("Kamera tidak merespons, round dihentikan")
                time.sleep(max(interval, 0.5))
                continue

            if meta["image_size"] is None:
                meta["image_size"] = [w, h]
                save_meta(session_dir, meta)
            elif meta["image_size"] != [w, h]:
                print(f"  ! resolusi {w}x{h} berbeda dari sesi {meta['image_size']}, frame dilewati")
                time.sleep(interval)
                continue

            index += 1
            now = datetime.now(timezone.utc)
            name = f"{cam_id}_{now:%Y%m%d_%H%M%S}_{index:04d}.jpg"
            (session_dir / name).write_bytes(data)  # simpan byte asli, tanpa re-encode
            for slot, label in state.items():
                writer.writerow({
                    "image": name, "slot_id": slot, "label": label, "camera_id": cam_id,
                    "captured_at": now.isoformat(), "round": rnd,
                })
            f.flush()
            saved += 1
            print(f"  [{saved}/{count}] {name}")
            time.sleep(interval)
    return saved


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--session", default=None, help="Nama sesi (tanpa spasi). Default: session_<waktu>")
    ap.add_argument("--note", default="", help="Catatan kondisi (pencahayaan, posisi kamera, dst.)")
    ap.add_argument("--state", default=None, help="Mode sekali jalan, mis. 'all=E,A03=O'")
    ap.add_argument("--count", type=int, default=10, help="Jumlah frame per state")
    ap.add_argument("--interval", type=float, default=1.0, help="Jeda antar frame (detik)")
    ap.add_argument("--warmup", type=int, default=2, help="Frame awal yang dibuang")
    ap.add_argument("--url", default=None, help="Override capture_url dari config")
    args = ap.parse_args()

    cfg = load_config(args.config)
    slots = cfg["slots"]
    url = args.url or cfg["camera"]["capture_url"]
    name = args.session or f"session_{datetime.now():%Y%m%d_%H%M%S}"
    if any(c in name for c in " /\\"):
        print("Nama sesi tidak boleh mengandung spasi atau slash.")
        return 2

    single_state = None
    if args.state:
        try:
            single_state = parse_state(args.state, slots)
        except ValueError as exc:
            print(f"State tidak valid: {exc}")
            return 2

    session_dir = cfg["paths"]["raw"] / name
    session_dir.mkdir(parents=True, exist_ok=True)
    meta = load_or_create_session(session_dir, cfg, args.note)
    meta["capture_url"] = url
    save_meta(session_dir, meta)
    labels_path = session_dir / "labels.csv"
    print(f"Sesi: {name}  |  kamera: {url}  |  slot: {', '.join(slots)}")

    try:
        if single_state is not None:
            state = single_state
            rnd = next_round(labels_path)
            print(f"Round {rnd}: {state}")
            n = capture_round(cfg, url, session_dir, meta, state, rnd, args.count, args.interval, args.warmup)
            print(f"Selesai: {n} frame tersimpan di {session_dir}")
            return 0

        print("Mode interaktif. Ketik state, mis. 'all=E' atau 'all=E,A03=O,A05=O'. 'q' untuk selesai.")
        total = 0
        while True:
            text = input("\nState> ").strip()
            if text.lower() in {"q", "quit", "exit"}:
                break
            try:
                state = parse_state(text, slots)
            except ValueError as exc:
                print(f"  ! {exc}")
                continue
            print("  " + "  ".join(f"{s}={l[0]}" for s, l in state.items()))
            ok = input("  Susunan miniatur sudah sesuai? Enter = mulai, n = batal: ").strip().lower()
            if ok == "n":
                continue
            rnd = next_round(labels_path)
            try:
                total += capture_round(cfg, url, session_dir, meta, state, rnd,
                                       args.count, args.interval, args.warmup)
            except RuntimeError as exc:
                print(f"  ! {exc}")
        print(f"\nSelesai: {total} frame tersimpan di {session_dir}")
    except (KeyboardInterrupt, EOFError):
        print("\nDihentikan oleh pengguna. Data yang sudah tersimpan tetap aman.")
    except RuntimeError as exc:
        print(f"! {exc}")
        return 1
    finally:
        if not any(session_dir.glob("*.jpg")):
            shutil.rmtree(session_dir, ignore_errors=True)  # jangan tinggalkan sesi kosong
    return 0


if __name__ == "__main__":
    sys.exit(main())
