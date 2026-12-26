r"""Ekspor checkpoint PyTorch Cloud AI (best.pt) ke ONNX (best.onnx) untuk deploy ringan di Vercel.

Menghasilkan:
- <out>.onnx       : graf model ONNX (opset 17, dynamic batch size)
- <out>.onnx.json  : metadata kelas, crop_size, mean/std normalisasi, & nama model

Contoh:
  .\.venv\Scripts\python.exe src/export_cloud_onnx.py
  .\.venv\Scripts\python.exe src/export_cloud_onnx.py --ckpt experiments/task3_mobilenetv3_small_public/best.pt
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import torch

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from train_baseline import MODEL_SPECS, build_model

NAME_TO_KEY = {spec["display"].lower(): key for key, spec in MODEL_SPECS.items()}


def export_to_onnx(ckpt_path: Path, out_path: Path) -> dict:
    import onnxruntime as ort

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model_name = str(ckpt.get("model_name", "MobileNetV3-Small"))
    classes = list(ckpt.get("classes", ["EMPTY", "OCCUPIED"]))
    crop_size = int(ckpt.get("crop_size", 224))

    model_key = NAME_TO_KEY.get(model_name.lower())
    if model_key is None:
        raise ValueError(f"Arsitektur model tidak dikenal: {model_name}")
    spec = MODEL_SPECS[model_key]

    model = build_model(model_key, len(classes), pretrained=False)
    model.load_state_dict(ckpt["model_state_dict"])
    model.eval()

    dummy = torch.randn(2, 3, crop_size, crop_size, dtype=torch.float32)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Gunakan exporter legacy TorchScript agar 1 file .onnx tunggal tanpa file external .data
    export_kwargs = dict(
        input_names=["input"],
        output_names=["logits"],
        dynamic_axes={"input": {0: "batch"}, "logits": {0: "batch"}},
        opset_version=17,
        do_constant_folding=True,
    )
    try:
        torch.onnx.export(model, (dummy,), str(out_path), dynamo=False, **export_kwargs)
    except TypeError:
        torch.onnx.export(model, dummy, str(out_path), **export_kwargs)

    # Verifikasi paritas numerik PyTorch vs ONNX Runtime pada 2 batch berbeda (batch=1 dan batch=3)
    sess = ort.InferenceSession(str(out_path), providers=["CPUExecutionProvider"])
    max_abs_diff = 0.0
    for bs in (1, 3):
        x_np = np.random.default_rng(42 + bs).standard_normal((bs, 3, crop_size, crop_size)).astype(np.float32)
        with torch.no_grad():
            pt_probs = torch.softmax(model(torch.from_numpy(x_np)), dim=1).numpy()
        ort_logits = sess.run(["logits"], {"input": x_np})[0]
        exp_l = np.exp(ort_logits - np.max(ort_logits, axis=1, keepdims=True))
        ort_probs = exp_l / np.sum(exp_l, axis=1, keepdims=True)
        max_abs_diff = max(max_abs_diff, float(np.max(np.abs(pt_probs - ort_probs))))

    meta = {
        "model_name": model_name,
        "model_key": model_key,
        "classes": classes,
        "crop_size": crop_size,
        "mean": list(spec["mean"]),
        "std": list(spec["std"]),
        "source_checkpoint": ckpt_path.name,
        "max_prob_abs_diff": round(max_abs_diff, 8),
    }
    meta_path = Path(str(out_path) + ".json")
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    return {
        "onnx_path": str(out_path),
        "meta_path": str(meta_path),
        "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
        "max_prob_abs_diff": max_abs_diff,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument(
        "--ckpt",
        default="experiments/task3_mobilenetv3_small_public/best.pt",
        help="Path checkpoint PyTorch (.pt)",
    )
    ap.add_argument(
        "--out",
        default=None,
        help="Path output ONNX (default: sama dengan --ckpt berakhiran .onnx)",
    )
    args = ap.parse_args()

    root = SRC_DIR.parent
    ckpt_path = Path(args.ckpt) if Path(args.ckpt).is_absolute() else (root / args.ckpt)
    out_path = Path(args.out) if args.out else ckpt_path.with_suffix(".onnx")
    if not out_path.is_absolute():
        out_path = root / out_path

    info = export_to_onnx(ckpt_path, out_path)
    print(json.dumps(info, indent=2))
    assert info["max_prob_abs_diff"] < 1e-4, f"Selisih ONNX terlalu besar: {info['max_prob_abs_diff']}"
    print("[OK] Ekspor & verifikasi paritas ONNX lulus.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
