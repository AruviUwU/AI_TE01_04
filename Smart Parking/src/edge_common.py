"""Konstanta, encoding fitur, dan konfigurasi bersama untuk Edge AI (Bagian 3 & 5 PLAN.md)."""
from __future__ import annotations

from dataclasses import dataclass

CLOUD_PRED_MAP = {"EMPTY": 0, "OCCUPIED": 1}
PREV_STATE_MAP = {"EMPTY": 0, "OCCUPIED": 1, "UNCERTAIN": 2}
EDGE_OUTPUT_CLASSES = ("EMPTY", "OCCUPIED", "UNCERTAIN")
EDGE_OUTPUT_MAP = {name: i for i, name in enumerate(EDGE_OUTPUT_CLASSES)}
SYSTEM_STATES = ("NORMAL", "UNCERTAIN", "DEGRADED", "FAULT")

EDGE_CSV_FIELDS = [
    "cloud_prediction",
    "confidence",
    "observation_age",
    "previous_state",
    "ir_entry_event",
    "ir_exit_event",
    "camera_id",
    "ground_truth",
]

FEATURE_NAMES = [
    "cloud_prediction",
    "confidence",
    "observation_age",
    "previous_state",
    "ir_entry_event",
    "ir_exit_event",
    "camera_id",
]


@dataclass(frozen=True)
class EdgeConfig:
    min_confidence: float = 0.70
    max_observation_age_s: float = 15.0
    confirm_steps: int = 2
    ir_debounce_s: float = 2.0
    ir_window_s: float = 30.0


def build_camera_map(camera_ids: list[str]) -> dict[str, int]:
    """Petakan camera_id string ke kode numerik stabil (berurut leksikografis)."""
    unique = sorted({str(c).strip() for c in camera_ids if str(c).strip()})
    return {cid: i for i, cid in enumerate(unique)}


def encode_features(row: dict, camera_map: dict[str, int]) -> list[float]:
    """Konversi satu baris fitur tabular ke vektor numerik yang konsisten dengan C/C++."""
    cloud_raw = str(row["cloud_prediction"]).strip().upper()
    prev_raw = str(row["previous_state"]).strip().upper()
    cam_raw = str(row["camera_id"]).strip()

    if cloud_raw not in CLOUD_PRED_MAP:
        raise ValueError(f"cloud_prediction tidak dikenal: {cloud_raw}")
    if prev_raw not in PREV_STATE_MAP:
        raise ValueError(f"previous_state tidak dikenal: {prev_raw}")

    return [
        float(CLOUD_PRED_MAP[cloud_raw]),
        float(row["confidence"]),
        float(row["observation_age"]),
        float(PREV_STATE_MAP[prev_raw]),
        float(int(row["ir_entry_event"])),
        float(int(row["ir_exit_event"])),
        float(camera_map.get(cam_raw, -1)),
    ]
