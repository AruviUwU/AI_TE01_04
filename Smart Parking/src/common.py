"""Utilitas bersama untuk pipeline dataset Smart Parking (Task 2)."""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

import cv2

DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config.json"

LABEL_FIELDS = ["image", "slot_id", "label", "camera_id", "captured_at", "round"]
MANIFEST_FIELDS = ["crop_path", "session", "round", "image", "slot_id", "label"]
PUBLIC_MANIFEST_FIELDS = MANIFEST_FIELDS + ["source", "weather"]

_LABEL_ALIASES = {
    "E": "EMPTY", "EMPTY": "EMPTY", "0": "EMPTY",
    "O": "OCCUPIED", "OCCUPIED": "OCCUPIED", "1": "OCCUPIED",
}


def load_config(path=None) -> dict:
    path = Path(path or DEFAULT_CONFIG).resolve()
    cfg = json.loads(path.read_text(encoding="utf-8"))
    root = path.parent
    cfg["_root"] = root
    cfg["paths"] = {k: (root / v) for k, v in cfg["paths"].items()}
    return cfg


def normalize_label(value: str) -> str:
    key = str(value).strip().upper()
    if key not in _LABEL_ALIASES:
        raise ValueError(f"Label tidak dikenal: '{value}' (pakai E/EMPTY atau O/OCCUPIED)")
    return _LABEL_ALIASES[key]


def parse_state(text: str, slots: list[str]) -> dict[str, str]:
    """Ubah teks seperti 'all=E,A03=O' menjadi {slot: label}.

    Semua slot harus punya label supaya tidak ada ground truth yang tertukar.
    Token 'all=' selalu diterapkan lebih dulu, lalu token per-slot menimpanya.
    """
    known = {s.upper(): s for s in slots}
    tokens = [t for t in re.split(r"[,\s;]+", text.strip()) if t]
    if not tokens:
        raise ValueError("State kosong")
    state: dict[str, str] = {}
    per_slot: list[tuple[str, str]] = []
    for tok in tokens:
        if "=" not in tok:
            raise ValueError(f"Token '{tok}' harus berbentuk SLOT=LABEL")
        key, val = tok.split("=", 1)
        label = normalize_label(val)
        if key.strip().lower() == "all":
            state = {s: label for s in slots}
        else:
            if key.strip().upper() not in known:
                raise ValueError(f"Slot '{key}' tidak ada di config (slot: {', '.join(slots)})")
            per_slot.append((known[key.strip().upper()], label))
    for slot, label in per_slot:
        state[slot] = label
    missing = [s for s in slots if s not in state]
    if missing:
        raise ValueError(f"Slot belum diberi label: {', '.join(missing)} (gunakan all=E untuk dasar)")
    return state


def read_rois(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "slots" not in data or "image_size" not in data:
        raise ValueError(f"Format ROI tidak valid: {path}")
    return data


def write_rois(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def scale_rois_to_frame(rois: dict, img) -> dict:
    """Skalakan koordinat ROI secara proporsional bila ukuran frame berbeda dari image_size kalibrasi."""
    h_img, w_img = img.shape[:2]
    src_size = rois.get("image_size")
    if isinstance(src_size, (list, tuple)) and len(src_size) == 2:
        src_w, src_h = float(src_size[0] or w_img), float(src_size[1] or h_img)
    else:
        src_w, src_h = float(w_img), float(h_img)

    fx = (w_img / src_w) if src_w > 0 else 1.0
    fy = (h_img / src_h) if src_h > 0 else 1.0

    scaled_slots: dict[str, dict[str, int]] = {}
    for sid, box in rois.get("slots", {}).items():
        x = int(round(float(box["x"]) * fx))
        y = int(round(float(box["y"]) * fy))
        w = int(round(float(box["w"]) * fx))
        h = int(round(float(box["h"]) * fy))
        x = max(0, min(w_img - 4, x))
        y = max(0, min(h_img - 4, y))
        w = max(4, min(w_img - x, w))
        h = max(4, min(h_img - y, h))
        scaled_slots[sid] = {"x": x, "y": y, "w": w, "h": h}

    return {
        **rois,
        "image_size": [w_img, h_img],
        "slots": scaled_slots,
    }


def crop_roi(img, roi: dict, size: int):
    """Potong ROI persegi panjang lalu resize ke size x size (tanpa menjaga aspect ratio)."""
    h_img, w_img = img.shape[:2]
    x, y, w, h = (int(roi[k]) for k in ("x", "y", "w", "h"))
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(w_img, x + w), min(h_img, y + h)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ValueError(f"ROI di luar gambar atau terlalu kecil: {roi}")
    return cv2.resize(img[y0:y1, x0:x1], (size, size), interpolation=cv2.INTER_AREA)


def read_csv_rows(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def draw_rois(img, rois: dict):
    out = img.copy()
    for slot, r in rois["slots"].items():
        x, y, w, h = (int(r[k]) for k in ("x", "y", "w", "h"))
        cv2.rectangle(out, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.putText(out, slot, (x + 4, y + 18), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
    return out


def public_crops_dir(cfg: dict) -> Path:
    """Folder crop dataset publik; fallback jika config lama belum punya kuncinya."""
    return cfg["paths"].get("crops_public", cfg["_root"] / "data" / "crops_public")
