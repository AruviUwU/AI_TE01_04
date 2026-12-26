"""Modul inferensi Cloud AI untuk klasifikasi ROI slot parkir (Bagian 2 & 8 PLAN.md).

Mendukung dua backend secara otomatis:
1. ONNX Runtime (.onnx) — ringan (~17 MB), tanpa dependensi PyTorch, ideal untuk Vercel & CPU.
2. PyTorch (.pt)        — memuat checkpoint PyTorch secara lazy (hanya impor torch bila diperlukan).
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from common import crop_roi, scale_rois_to_frame

DEFAULT_MEAN = (0.485, 0.456, 0.406)
DEFAULT_STD = (0.229, 0.224, 0.225)


def _softmax(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    exps = np.exp(shifted)
    return exps / np.sum(exps, axis=1, keepdims=True)


class ParkingSlotClassifier:
    """Memuat model ONNX (.onnx) atau checkpoint PyTorch (.pt) dan menjalankan inferensi."""

    def __init__(self, checkpoint_path: Path, device: str | None = None):
        self.checkpoint_path = Path(checkpoint_path)
        if not self.checkpoint_path.is_file():
            raise FileNotFoundError(f"Model tidak ditemukan: {self.checkpoint_path}")

        self.backend = "onnx" if self.checkpoint_path.suffix.lower() == ".onnx" else "pytorch"
        if self.backend == "onnx":
            self._init_onnx()
        else:
            self._init_pytorch(device)

    def _init_onnx(self) -> None:
        import onnxruntime as ort

        meta_path = Path(str(self.checkpoint_path) + ".json")
        meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        self.model_name = str(meta.get("model_name", "MobileNetV3-Small"))
        self.classes = list(meta.get("classes", ["EMPTY", "OCCUPIED"]))
        self.crop_size = int(meta.get("crop_size", 224))
        self._mean = np.array(meta.get("mean", DEFAULT_MEAN), dtype=np.float32).reshape(1, 3, 1, 1)
        self._std = np.array(meta.get("std", DEFAULT_STD), dtype=np.float32).reshape(1, 3, 1, 1)

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self._ort_sess = ort.InferenceSession(
            str(self.checkpoint_path),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        self._ort_input_name = self._ort_sess.get_inputs()[0].name
        self.device = "onnx-cpu"

    def _init_pytorch(self, device: str | None) -> None:
        import torch
        from train_baseline import MODEL_SPECS, build_model, build_transforms

        name_to_key = {spec["display"].lower(): key for key, spec in MODEL_SPECS.items()}
        self._torch = torch
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        ckpt = torch.load(self.checkpoint_path, map_location=self.device, weights_only=True)
        self.model_name = str(ckpt.get("model_name", "MobileNetV3-Small"))
        self.classes = list(ckpt.get("classes", ["EMPTY", "OCCUPIED"]))
        self.crop_size = int(ckpt.get("crop_size", 224))

        model_key = name_to_key.get(self.model_name.lower())
        if model_key is None:
            raise ValueError(f"Arsitektur model di checkpoint tidak dikenal: {self.model_name}")
        spec = MODEL_SPECS[model_key]
        _, self.eval_tf = build_transforms(self.crop_size, mean=spec["mean"], std=spec["std"])

        self.model = build_model(model_key, len(self.classes), pretrained=False).to(self.device)
        self.model.load_state_dict(ckpt["model_state_dict"])
        self.model.eval()

    def _preprocess_onnx_batch(self, crops_bgr: list[np.ndarray]) -> np.ndarray:
        arrs = []
        size = (self.crop_size, self.crop_size)
        for crop in crops_bgr:
            if crop.shape[0] != self.crop_size or crop.shape[1] != self.crop_size:
                crop = cv2.resize(crop, size, interpolation=cv2.INTER_LINEAR)
            rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
            arrs.append(np.transpose(rgb, (2, 0, 1)))
        batch = np.stack(arrs, axis=0)
        return (batch - self._mean) / self._std

    def _predict_bgr_batch(self, crops_bgr: list[np.ndarray]) -> tuple[list[dict], float]:
        if not crops_bgr:
            return [], 0.0

        if self.backend == "onnx":
            batch = self._preprocess_onnx_batch(crops_bgr)
            t0 = time.perf_counter()
            logits = self._ort_sess.run(None, {self._ort_input_name: batch})[0]
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            probs = _softmax(np.asarray(logits, dtype=np.float32))
        else:
            from PIL import Image

            torch = self._torch
            tensors = [
                self.eval_tf(Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)))
                for crop in crops_bgr
            ]
            batch = torch.stack(tensors, dim=0).to(self.device)
            if self.device.type == "cuda":
                torch.cuda.synchronize()
            t0 = time.perf_counter()
            with torch.no_grad():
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

        scaled_rois = scale_rois_to_frame(rois, frame_bgr)
        scaled_slots = scaled_rois["slots"]
        slot_ids = list(scaled_slots.keys())
        crops = [crop_roi(frame_bgr, scaled_slots[sid], self.crop_size) for sid in slot_ids]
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
