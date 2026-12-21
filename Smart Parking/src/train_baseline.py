"""Task 3: Baseline training dan evaluasi MobileNetV3-Small untuk klasifikasi slot parkir.

Mengikuti konfigurasi awal dan aturan eksperimen di PLAN.md (Bagian 3.4, 5, 6):
- Input 224x224, 2 kelas (EMPTY=0, OCCUPIED=1), batch_size=16, epochs=50,
  AdamW (lr=0.001), CrossEntropyLoss, early stopping (patience=8).
- Pemilihan checkpoint terbaik menggunakan validation set; test set hanya dievaluasi
  sekali di akhir pada checkpoint terbaik.
- Jika dataset memiliki dataset_manifest.csv (mis. data/dataset_hybrid), metrik test
  juga dipecah per sumber (source: prototype vs public).
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from PIL import Image
import timm
from sklearn.metrics import accuracy_score, confusion_matrix, precision_recall_fscore_support
from torch.utils.data import DataLoader, Dataset
from torchvision import models, transforms

from common import load_config


def set_seed(seed: int) -> None:
    """Tetapkan seed acak untuk reproduksibilitas eksperimen."""
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


class SlotDataset(Dataset):
    """Dataset gambar slot parkir dengan pemetaan kelas tetap dari config.json."""

    def __init__(self, samples: list[tuple[Path, int, str]], transform=None):
        self.samples = samples
        self.transform = transform

    def __len__(self) -> int:
        return len(self.samples)

    def __getitem__(self, idx: int):
        path, label_idx, source = self.samples[idx]
        with Image.open(path) as img:
            img = img.convert("RGB")
            if self.transform is not None:
                img = self.transform(img)
        return img, label_idx, source


def load_split_samples(
    ds_root: Path, split: str, classes: list[str], manifest_sources: dict[str, str]
) -> list[tuple[Path, int, str]]:
    """Muat daftar (path, label_idx, source) untuk satu split (train/validation/test)."""
    samples: list[tuple[Path, int, str]] = []
    for idx, cls_name in enumerate(classes):
        cls_dir = ds_root / split / cls_name
        if not cls_dir.is_dir():
            continue
        for p in sorted(cls_dir.glob("*")):
            if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
                continue
            rel = f"{split}/{cls_name}/{p.name}"
            samples.append((p, idx, manifest_sources.get(rel, "unknown")))
    return samples


def read_manifest_sources(ds_root: Path) -> dict[str, str]:
    """Baca kolom source dari dataset_manifest.csv jika tersedia."""
    manifest_path = ds_root / "dataset_manifest.csv"
    if not manifest_path.is_file():
        return {}
    sources: dict[str, str] = {}
    with open(manifest_path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            rel = row.get("path", "").replace("\\", "/")
            if rel:
                sources[rel] = row.get("source") or "unknown"
    return sources


def build_transforms(
    size: int, mean: tuple[float, ...] = (0.485, 0.456, 0.406), std: tuple[float, ...] = (0.229, 0.224, 0.225)
) -> tuple[transforms.Compose, transforms.Compose]:
    """Augmentasi realistis untuk training (Bagian 3.4) dan transform deterministik untuk eval."""
    train_tf = transforms.Compose([
        transforms.RandomResizedCrop(size, scale=(0.85, 1.0), ratio=(0.9, 1.1)),
        transforms.RandomHorizontalFlip(p=0.5),
        transforms.RandomRotation(degrees=10),
        transforms.ColorJitter(brightness=0.25, contrast=0.25),
        transforms.ToTensor(),
        transforms.Normalize(mean, std),
    ])
    eval_tf = transforms.Compose([
        transforms.Resize((size, size)),
        transforms.ToTensor(),
        transforms.Normalize(mean, std),
    ])
    return train_tf, eval_tf


MODEL_SPECS = {
    "mobilenetv3_small": {
        "display": "MobileNetV3-Small",
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "efficientnet_b0": {
        "display": "EfficientNet-B0",
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "resnet18": {
        "display": "ResNet18",
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "densenet121": {
        "display": "DenseNet121",
        "mean": (0.485, 0.456, 0.406),
        "std": (0.229, 0.224, 0.225),
    },
    "vit_tiny": {
        "display": "ViT-Tiny",
        "mean": (0.5, 0.5, 0.5),
        "std": (0.5, 0.5, 0.5),
    },
}


def build_model(model_key: str, num_classes: int, pretrained: bool = True) -> nn.Module:
    """Inisialisasi salah satu dari 5 arsitektur kandidat PLAN.md untuk 2 kelas."""
    if model_key == "mobilenetv3_small":
        weights = models.MobileNet_V3_Small_Weights.DEFAULT if pretrained else None
        model = models.mobilenet_v3_small(weights=weights)
        model.classifier[-1] = nn.Linear(model.classifier[-1].in_features, num_classes)
        return model
    if model_key == "efficientnet_b0":
        weights = models.EfficientNet_B0_Weights.DEFAULT if pretrained else None
        model = models.efficientnet_b0(weights=weights)
        model.classifier[-1] = nn.Linear(model.classifier[-1].in_features, num_classes)
        return model
    if model_key == "resnet18":
        weights = models.ResNet18_Weights.DEFAULT if pretrained else None
        model = models.resnet18(weights=weights)
        model.fc = nn.Linear(model.fc.in_features, num_classes)
        return model
    if model_key == "densenet121":
        weights = models.DenseNet121_Weights.DEFAULT if pretrained else None
        model = models.densenet121(weights=weights)
        model.classifier = nn.Linear(model.classifier.in_features, num_classes)
        return model
    if model_key == "vit_tiny":
        return timm.create_model("vit_tiny_patch16_224", pretrained=pretrained, num_classes=num_classes)
    raise ValueError(f"Model tidak dikenal: {model_key}")


def compute_metrics(y_true: list[int], y_pred: list[int], classes: list[str]) -> dict:
    """Hitung Accuracy, Precision/Recall/F1 (macro & per kelas), dan Confusion Matrix."""
    labels = list(range(len(classes)))
    acc = float(accuracy_score(y_true, y_pred))
    p_mac, r_mac, f1_mac, _ = precision_recall_fscore_support(
        y_true, y_pred, labels=labels, average="macro", zero_division=0
    )
    p_cls, r_cls, f1_cls, sup_cls = precision_recall_fscore_support(
        y_true, y_pred, labels=labels, average=None, zero_division=0
    )
    cm = confusion_matrix(y_true, y_pred, labels=labels).tolist()
    per_class = {
        cls_name: {
            "precision": float(p_cls[i]),
            "recall": float(r_cls[i]),
            "f1": float(f1_cls[i]),
            "support": int(sup_cls[i]),
        }
        for i, cls_name in enumerate(classes)
    }
    return {
        "accuracy": acc,
        "precision_macro": float(p_mac),
        "recall_macro": float(r_mac),
        "f1_macro": float(f1_mac),
        "per_class": per_class,
        "confusion_matrix": cm,
        "num_samples": len(y_true),
    }


@torch.no_grad()
def evaluate(model: nn.Module, loader: DataLoader, criterion: nn.Module, device: torch.device, classes: list[str]):
    """Evaluasi model pada validation atau test loader."""
    model.eval()
    total_loss, n_items = 0.0, 0
    y_true: list[int] = []
    y_pred: list[int] = []
    sources: list[str] = []

    for imgs, labels, srcs in loader:
        imgs = imgs.to(device, non_blocking=True)
        labels = labels.to(device, non_blocking=True)
        logits = model(imgs)
        loss = criterion(logits, labels)
        bs = labels.size(0)
        total_loss += float(loss.item()) * bs
        n_items += bs
        preds = logits.argmax(dim=1)
        y_true.extend(labels.cpu().tolist())
        y_pred.extend(preds.cpu().tolist())
        sources.extend(srcs)

    metrics = compute_metrics(y_true, y_pred, classes)
    metrics["loss"] = total_loss / max(1, n_items)
    return metrics, y_true, y_pred, sources


@torch.no_grad()
def benchmark_inference(model: nn.Module, device: torch.device, size: int, batch_size: int = 16) -> dict:
    """Ukur latency (ms/gambar) dan throughput (img/s) untuk batch=1 dan batch=N."""
    model.eval()
    results = {}
    for label, bs, iters in [("batch1", 1, 100), (f"batch{batch_size}", batch_size, 40)]:
        x = torch.randn(bs, 3, size, size, device=device)
        for _ in range(10):
            _ = model(x)
        if device.type == "cuda":
            torch.cuda.synchronize()
        t0 = time.perf_counter()
        for _ in range(iters):
            _ = model(x)
        if device.type == "cuda":
            torch.cuda.synchronize()
        elapsed = time.perf_counter() - t0
        total_imgs = bs * iters
        results[label] = {
            "latency_ms_per_image": (elapsed / total_imgs) * 1000.0,
            "images_per_second": total_imgs / elapsed,
        }
    return results


def train_one_epoch(
    model: nn.Module, loader: DataLoader, optimizer: torch.optim.Optimizer,
    criterion: nn.Module, device: torch.device
) -> tuple[float, float]:
    model.train()
    total_loss, correct, n_items = 0.0, 0, 0
    for imgs, labels, _ in loader:
        imgs = imgs.to(device, non_blocking=True)
        labels = labels.to(device, non_blocking=True)
        optimizer.zero_grad(set_to_none=True)
        logits = model(imgs)
        loss = criterion(logits, labels)
        loss.backward()
        optimizer.step()
        bs = labels.size(0)
        total_loss += float(loss.item()) * bs
        correct += int((logits.argmax(dim=1) == labels).sum().item())
        n_items += bs
    return total_loss / max(1, n_items), correct / max(1, n_items)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None)
    ap.add_argument("--model", default="mobilenetv3_small", choices=list(MODEL_SPECS),
                    help="Arsitektur model dari PLAN.md")
    ap.add_argument("--dataset", default=None, help="Folder dataset split (default paths.dataset dari config)")
    ap.add_argument("--out-dir", default=None, help="Folder output checkpoint & log")
    ap.add_argument("--epochs", type=int, default=50)
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--lr", type=float, default=0.001)
    ap.add_argument("--patience", type=int, default=8, help="Early stopping patience (7-10 sesuai PLAN.md)")
    ap.add_argument("--workers", type=int, default=2, help="DataLoader num_workers")
    ap.add_argument("--no-pretrained", action="store_true", help="Latih tanpa pretrained weights")
    args = ap.parse_args()

    spec = MODEL_SPECS[args.model]
    model_display = spec["display"]
    cfg = load_config(args.config)
    seed = int(cfg["split"]["seed"])
    set_seed(seed)

    classes = list(cfg["classes"])
    size = int(cfg["crop_size"])
    ds_root = Path(args.dataset).resolve() if args.dataset else cfg["paths"]["dataset"]
    default_out = f"experiments/task3_{args.model}" if args.model == "mobilenetv3_small" else f"experiments/task4_{args.model}"
    out_dir = Path(args.out_dir or default_out)
    if not out_dir.is_absolute():
        out_dir = cfg["_root"] / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_sources = read_manifest_sources(ds_root)
    splits = {s: load_split_samples(ds_root, s, classes, manifest_sources) for s in ("train", "validation", "test")}
    for s, items in splits.items():
        if not items:
            print(f"Split '{s}' kosong atau tidak ditemukan di {ds_root}.")
            return 1

    train_tf, eval_tf = build_transforms(size, mean=spec["mean"], std=spec["std"])
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    pin = device.type == "cuda"

    gen = torch.Generator().manual_seed(seed)
    persist = args.workers > 0
    loaders = {
        "train": DataLoader(SlotDataset(splits["train"], train_tf), batch_size=args.batch_size,
                            shuffle=True, num_workers=args.workers, pin_memory=pin,
                            persistent_workers=persist, generator=gen),
        "validation": DataLoader(SlotDataset(splits["validation"], eval_tf), batch_size=args.batch_size,
                                 shuffle=False, num_workers=args.workers, pin_memory=pin,
                                 persistent_workers=persist),
        "test": DataLoader(SlotDataset(splits["test"], eval_tf), batch_size=args.batch_size,
                           shuffle=False, num_workers=args.workers, pin_memory=pin),
    }

    model = build_model(args.model, len(classes), pretrained=not args.no_pretrained).to(device)
    criterion = nn.CrossEntropyLoss()
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr)

    total_params = sum(p.numel() for p in model.parameters())
    trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
    hw_name = torch.cuda.get_device_name(0) if device.type == "cuda" else "CPU"
    print(f"Device: {device} ({hw_name}) | Dataset: {ds_root}")
    print(f"Samples -> train: {len(splits['train'])}, val: {len(splits['validation'])}, test: {len(splits['test'])}")
    print(f"Model: {model_display} | Params: {total_params:,} (trainable: {trainable_params:,})")

    run_config = {
        "task": "Task 3 - Baseline Training" if args.model == "mobilenetv3_small" else "Task 4 - Five Model Experiment",
        "model": model_display,
        "model_key": args.model,
        "pretrained": not args.no_pretrained,
        "norm_mean": list(spec["mean"]),
        "norm_std": list(spec["std"]),
        "classes": classes,
        "crop_size": size,
        "dataset": str(ds_root),
        "split_counts": {k: len(v) for k, v in splits.items()},
        "epochs_max": args.epochs,
        "batch_size": args.batch_size,
        "optimizer": "AdamW",
        "learning_rate": args.lr,
        "loss": "CrossEntropyLoss",
        "early_stopping_patience": args.patience,
        "seed": seed,
        "device": str(device),
        "hardware": hw_name,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    (out_dir / "run_config.json").write_text(json.dumps(run_config, indent=2), encoding="utf-8")

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats()

    best_val_loss = float("inf")
    best_epoch = 0
    no_improve = 0
    best_ckpt = out_dir / "best.pt"
    history_rows = []
    t_start = time.perf_counter()

    for epoch in range(1, args.epochs + 1):
        ep_t0 = time.perf_counter()
        train_loss, train_acc = train_one_epoch(model, loaders["train"], optimizer, criterion, device)
        val_metrics, _, _, _ = evaluate(model, loaders["validation"], criterion, device, classes)
        ep_sec = time.perf_counter() - ep_t0

        occ_recall = val_metrics["per_class"].get("OCCUPIED", {}).get("recall", 0.0)
        row = {
            "epoch": epoch,
            "train_loss": round(train_loss, 6),
            "train_acc": round(train_acc, 6),
            "val_loss": round(val_metrics["loss"], 6),
            "val_acc": round(val_metrics["accuracy"], 6),
            "val_precision_macro": round(val_metrics["precision_macro"], 6),
            "val_recall_macro": round(val_metrics["recall_macro"], 6),
            "val_f1_macro": round(val_metrics["f1_macro"], 6),
            "val_occupied_recall": round(occ_recall, 6),
            "epoch_time_s": round(ep_sec, 2),
        }
        history_rows.append(row)

        improved = val_metrics["loss"] < best_val_loss - 1e-5
        if improved:
            best_val_loss = val_metrics["loss"]
            best_epoch = epoch
            no_improve = 0
            torch.save({
                "epoch": epoch,
                "model_name": model_display,
                "classes": classes,
                "crop_size": size,
                "model_state_dict": model.state_dict(),
                "val_metrics": val_metrics,
            }, best_ckpt)
        else:
            no_improve += 1

        mark = "*" if improved else ""
        print(f"Epoch {epoch:02d}/{args.epochs} | "
              f"train_loss={train_loss:.4f} acc={train_acc:.4f} | "
              f"val_loss={val_metrics['loss']:.4f} acc={val_metrics['accuracy']:.4f} "
              f"f1={val_metrics['f1_macro']:.4f} occ_rec={occ_recall:.4f} ({ep_sec:.1f}s) {mark}")

        if no_improve >= args.patience:
            print(f"Early stopping di epoch {epoch} (tidak membaik selama {args.patience} epoch; terbaik: epoch {best_epoch}).")
            break

    total_train_time_s = time.perf_counter() - t_start
    torch.save({"epoch": epoch, "model_state_dict": model.state_dict()}, out_dir / "last.pt")

    with open(out_dir / "history.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(history_rows[0].keys()))
        writer.writeheader()
        writer.writerows(history_rows)

    # Uji akhir sekali pada test set menggunakan checkpoint terbaik
    ckpt = torch.load(best_ckpt, map_location=device, weights_only=True)
    model.load_state_dict(ckpt["model_state_dict"])
    test_metrics, y_true, y_pred, test_sources = evaluate(model, loaders["test"], criterion, device, classes)

    by_source = {}
    unique_sources = sorted(set(test_sources))
    if unique_sources != ["unknown"]:
        grouped = defaultdict(lambda: ([], []))
        for yt, yp, src in zip(y_true, y_pred, test_sources):
            grouped[src][0].append(yt)
            grouped[src][1].append(yp)
        for src, (yt_s, yp_s) in sorted(grouped.items()):
            by_source[src] = compute_metrics(yt_s, yp_s, classes)

    bench = benchmark_inference(model, device, size, batch_size=args.batch_size)
    peak_vram_mb = (torch.cuda.max_memory_allocated() / (1024 ** 2)) if device.type == "cuda" else None
    model_size_mb = best_ckpt.stat().st_size / (1024 ** 2)

    final_report = {
        "model": model_display,
        "best_epoch": best_epoch,
        "epochs_ran": len(history_rows),
        "total_train_time_s": round(total_train_time_s, 2),
        "model_size_mb": round(model_size_mb, 3),
        "total_parameters": total_params,
        "trainable_parameters": trainable_params,
        "hardware": hw_name,
        "device": str(device),
        "peak_gpu_memory_mb": round(peak_vram_mb, 2) if peak_vram_mb is not None else None,
        "inference_benchmark": bench,
        "validation_best": ckpt["val_metrics"],
        "test_metrics": test_metrics,
        "test_metrics_by_source": by_source,
    }
    (out_dir / "test_metrics.json").write_text(json.dumps(final_report, indent=2), encoding="utf-8")

    print("\n=== Hasil Test Set (Checkpoint Terbaik) ===")
    print(f"Best Epoch      : {best_epoch}/{len(history_rows)} (train time: {total_train_time_s:.1f}s)")
    print(f"Accuracy        : {test_metrics['accuracy']:.4f}")
    print(f"Precision(macro): {test_metrics['precision_macro']:.4f}")
    print(f"Recall(macro)   : {test_metrics['recall_macro']:.4f}")
    print(f"F1-Score(macro) : {test_metrics['f1_macro']:.4f}")
    for cls_name, m in test_metrics["per_class"].items():
        print(f"  {cls_name:<10} -> P={m['precision']:.4f} R={m['recall']:.4f} F1={m['f1']:.4f} (n={m['support']})")
    print(f"Confusion Matrix {classes}: {test_metrics['confusion_matrix']}")
    print(f"Model Size      : {model_size_mb:.2f} MB")
    print(f"Latency (bs=1)  : {bench['batch1']['latency_ms_per_image']:.2f} ms/img "
          f"({bench['batch1']['images_per_second']:.1f} img/s)")
    print(f"Hasil tersimpan : {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
