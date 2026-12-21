"""Modul inferensi Cloud AI untuk klasifikasi ROI slot parkir (Bagian 2 & 8 PLAN.md)."""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image

from common import crop_roi
from train_baseline import MODEL_SPECS, build_model, build_transforms


NAME_TO_KEY = {spec["display"].lower(): key for key, spec in MODEL_SPECS.items()}


class ParkingSlotClassifier:
    """Memuat checkpoint PyTorch dan menjalankan inferensi crop atau frame ROI."""

    def __init__(self, checkpoint_path: Path, device: str | None = None):
        self.checkpoint_path = Path(checkpoint_path)
        if not self.checkpoint_path.is_file():
            raise FileNotFoundError(f"Checkpoint model tidak ditemukan: {self.checkpoint_path}")

        self.device = torch.device(
            device or ("cuda" if torch.cuda.is_available() else "cpu")
        )
        ckpt = torch.load(self.checkpoint_path, map_location=self.device, weights_only=True)
        self.model_name = str(ckpt.get("model_name", "MobileNetV3-Small"))
        self.classes = list(ckpt.get("classes", ["EMPTY", "OCCUPIED"]))
        self.crop_size = int(ckpt.get("crop_size", 224))

        model_key = NAME_TO_KEY.get(self.model_name.lower())
        if model_key is None:
            raise ValueError(f"Arsitektur model di checkpoint tidak dikenal: {self.model_name}")
        spec = MODEL_SPECS[model_key]
        _, self.eval_tf = build_transforms(self.crop_size, mean=spec["mean"], std=spec["std"])

        self.model = build_model(model_key, len(self.classes), pretrained=False).to(self.device)
        self.model.load_state_dict(ckpt["model_state_dict"])
        self.model.eval()

    @torch.no_grad()
    def _predict_bgr_batch(self, crops_bgr: list[np.ndarray]) -> tuple[list[dict], float]:
        if not crops_bgr:
            return [], 0.0
        tensors = []
        for crop in crops_bgr:
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            tensors.append(self.eval_tf(Image.fromarray(rgb)))
        batch = torch.stack(tensors, dim=0).to(self.device)

        if self.device.type == "cuda":
            torch.cuda.synchronize()
        t0 = time.perf_counter()
        probs = torch.softmax(self.model(batch), dim=1).cpu().numpy()
        if self.device.type == "cuda":
            torch.cuda.synchronize()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        results = []
        for row in probs:
            best_idx = int(np.argmax(row))
            results.append({
                "prediction": self.classes[best_idx],
                "confidence": round(float(row[best_idx]), 6),
                "probabilities": {cls_name: round(float(row[i]), 6) for i, cls_name in enumerate(self.classes)},
            })
        return results, elapsed_ms

    def predict_crop(self, crop_bgr: np.ndarray) -> dict:
        """Klasifikasikan satu gambar crop slot parkir."""
        preds, elapsed_ms = self._predict_bgr_batch([crop_bgr])
        out = preds[0]
        out["model"] = self.model_name
        out["inference_ms"] = round(elapsed_ms, 3)
        return out

    def predict_frame(
        self,
        frame_bgr: np.ndarray,
        rois: dict,
        camera_id: str,
        observation_id: str | None = None,
    ) -> dict:
        """Potong semua slot dari frame berdasarkan ROIs dan kembalikan JSON observasi."""
        slots_cfg = rois.get("slots", {})
        if not slots_cfg:
            raise ValueError("Daftar slots di rois kosong")

        slot_ids = list(slots_cfg.keys())
        crops = [crop_roi(frame_bgr, slots_cfg[sid], self.crop_size) for sid in slot_ids]
        preds, elapsed_ms = self._predict_bgr_batch(crops)

        obs_id = observation_id or f"OBS_{uuid.uuid4().hex[:12].upper()}"
        ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        slot_results = [
            {"slot_id": sid, **pred}
            for sid, pred in zip(slot_ids, preds)
        ]
        return {
            "camera_id": camera_id,
            "observation_id": obs_id,
            "timestamp": ts,
            "model": self.model_name,
            "inference_ms": round(elapsed_ms, 3),
            "slots": slot_results,
        }
