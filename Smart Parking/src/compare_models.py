"""Task 4: Bandingkan hasil eksperimen 5 model Deep Learning dan buat grafik serta matriks perbandingan.

Membaca run_config.json, history.csv, dan test_metrics.json dari direktori eksperimen
masing-masing model, lalu menghasilkan:
- comparison_table.csv & comparison_table.md
- comparison_summary.json
- confusion_matrices.png
- metrics_comparison.png
- efficiency_tradeoff.png
- training_curves.png
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from common import load_config


DEFAULT_EXP_DIRS = [
    "experiments/task3_mobilenetv3_small_public",
    "experiments/task4_efficientnet_b0_public",
    "experiments/task4_resnet18_public",
    "experiments/task4_densenet121_public",
    "experiments/task4_vit_tiny_public",
]


def load_experiments(exp_dirs: list[Path]) -> list[dict]:
    items = []
    for d in exp_dirs:
        tm_path = d / "test_metrics.json"
        rc_path = d / "run_config.json"
        hist_path = d / "history.csv"
        if not tm_path.is_file():
            raise FileNotFoundError(f"test_metrics.json tidak ditemukan di {d}")
        tm = json.loads(tm_path.read_text(encoding="utf-8"))
        rc = json.loads(rc_path.read_text(encoding="utf-8")) if rc_path.is_file() else {}
        history = []
        if hist_path.is_file():
            with open(hist_path, newline="", encoding="utf-8") as f:
                history = list(csv.DictReader(f))
        items.append({"dir": d, "metrics": tm, "config": rc, "history": history})
    return items


def build_summary_rows(items: list[dict]) -> list[dict]:
    rows = []
    for it in items:
        m = it["metrics"]
        rc = it["config"]
        tm = m["test_metrics"]
        occ = tm["per_class"]["OCCUPIED"]
        emp = tm["per_class"]["EMPTY"]
        b1 = m["inference_benchmark"]["batch1"]
        cm = tm["confusion_matrix"]
        fp = cm[0][1]
        fn = cm[1][0]
        rows.append({
            "model": m["model"],
            "lr": rc.get("learning_rate", ""),
            "best_epoch": m["best_epoch"],
            "epochs_ran": m["epochs_ran"],
            "train_time_s": m["total_train_time_s"],
            "params": m["total_parameters"],
            "size_mb": m["model_size_mb"],
            "accuracy": tm["accuracy"],
            "precision_macro": tm["precision_macro"],
            "recall_macro": tm["recall_macro"],
            "f1_macro": tm["f1_macro"],
            "empty_recall": emp["recall"],
            "occupied_precision": occ["precision"],
            "occupied_recall": occ["recall"],
            "occupied_f1": occ["f1"],
            "false_positives": fp,
            "false_negatives": fn,
            "total_errors": fp + fn,
            "latency_bs1_ms": b1["latency_ms_per_image"],
            "throughput_bs1_img_s": b1["images_per_second"],
            "peak_vram_mb": m.get("peak_gpu_memory_mb"),
            "confusion_matrix": cm,
        })
    return rows


def save_tables(rows: list[dict], out_dir: Path) -> None:
    csv_fields = [k for k in rows[0] if k != "confusion_matrix"]
    with open(out_dir / "comparison_table.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=csv_fields)
        w.writeheader()
        for r in rows:
            w.writerow({k: r[k] for k in csv_fields})

    lines = [
        "| Model | LR | Accuracy | Precision | Recall | F1-Score | OCCUPIED Recall | Errors (FP/FN) | Latency bs=1 (ms) | Size (MB) |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            f"| {r['model']} | {r['lr']} | {r['accuracy']:.4f} | {r['precision_macro']:.4f} | "
            f"{r['recall_macro']:.4f} | {r['f1_macro']:.4f} | {r['occupied_recall']:.4f} | "
            f"{r['total_errors']} ({r['false_positives']}/{r['false_negatives']}) | "
            f"{r['latency_bs1_ms']:.2f} | {r['size_mb']:.2f} |"
        )
    (out_dir / "comparison_table.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def plot_confusion_matrices(rows: list[dict], out_dir: Path) -> None:
    n = len(rows)
    fig, axes = plt.subplots(1, n, figsize=(3.6 * n, 3.8), dpi=160)
    if n == 1:
        axes = [axes]
    labels = ["EMPTY", "OCCUPIED"]
    for ax, r in zip(axes, rows):
        cm = np.array(r["confusion_matrix"], dtype=float)
        row_sums = cm.sum(axis=1, keepdims=True)
        pct = np.divide(cm, row_sums, out=np.zeros_like(cm), where=row_sums > 0) * 100.0
        ax.imshow(pct, cmap="Blues", vmin=0, vmax=100)
        ax.set_xticks([0, 1])
        ax.set_yticks([0, 1])
        ax.set_xticklabels(labels, fontsize=8)
        ax.set_yticklabels(labels, fontsize=8)
        ax.set_xlabel("Predicted", fontsize=8)
        if ax is axes[0]:
            ax.set_ylabel("Actual", fontsize=8)
        ax.set_title(f"{r['model']}\nAcc={r['accuracy']*100:.2f}% | OccR={r['occupied_recall']*100:.2f}%", fontsize=9)
        for i in range(2):
            for j in range(2):
                color = "white" if pct[i, j] > 55 else "black"
                ax.text(j, i, f"{int(cm[i, j])}\n({pct[i, j]:.1f}%)",
                        ha="center", va="center", color=color, fontsize=8.5, fontweight="bold")
    fig.suptitle("Confusion Matrix Perbandingan 5 Model (Test Set)", fontsize=11, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_dir / "confusion_matrices.png", bbox_inches="tight")
    plt.close(fig)


def plot_metrics_bar(rows: list[dict], out_dir: Path) -> None:
    models_names = [r["model"] for r in rows]
    x = np.arange(len(models_names))
    w = 0.2
    series = [
        ("Accuracy", [r["accuracy"] * 100 for r in rows], "#2563eb"),
        ("F1-Score", [r["f1_macro"] * 100 for r in rows], "#16a34a"),
        ("OCCUPIED Recall", [r["occupied_recall"] * 100 for r in rows], "#ea580c"),
        ("EMPTY Recall", [r["empty_recall"] * 100 for r in rows], "#64748b"),
    ]
    all_vals = [v for _, vals, _ in series for v in vals]
    y_min = max(0.0, min(all_vals) - 2.0)

    fig, ax = plt.subplots(figsize=(10.5, 4.8), dpi=160)
    for idx, (label, vals, color) in enumerate(series):
        bars = ax.bar(x + (idx - 1.5) * w, vals, width=w, label=label, color=color)
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v + 0.08, f"{v:.2f}",
                    ha="center", va="bottom", fontsize=7, rotation=90)
    ax.set_xticks(x)
    ax.set_xticklabels(models_names, fontsize=9)
    ax.set_ylim(y_min, 101.4)
    ax.set_ylabel("Persentase (%)", fontsize=9)
    ax.set_title("Perbandingan Metrik Klasifikasi 5 Model (Test Set)", fontsize=11, fontweight="bold")
    ax.grid(axis="y", linestyle="--", alpha=0.4)
    ax.legend(loc="lower right", fontsize=8)
    fig.tight_layout()
    fig.savefig(out_dir / "metrics_comparison.png", bbox_inches="tight")
    plt.close(fig)


def plot_efficiency_tradeoff(rows: list[dict], out_dir: Path) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.5), dpi=160)
    colors = ["#2563eb", "#16a34a", "#dc2626", "#9333ea", "#ea580c"]

    for r, c in zip(rows, colors):
        acc = r["accuracy"] * 100
        ax1.scatter(r["latency_bs1_ms"], acc, s=110, color=c, zorder=3)
        ax1.annotate(r["model"], (r["latency_bs1_ms"], acc), textcoords="offset points",
                     xytext=(6, 4), fontsize=8)
        ax2.scatter(r["size_mb"], acc, s=110, color=c, zorder=3)
        ax2.annotate(r["model"], (r["size_mb"], acc), textcoords="offset points",
                     xytext=(6, 4), fontsize=8)

    ax1.set_xlabel("Inference Latency bs=1 (ms/gambar) - lebih kecil lebih cepat", fontsize=8.5)
    ax1.set_ylabel("Test Accuracy (%)", fontsize=9)
    ax1.set_title("Akurasi vs Kecepatan Inferensi", fontsize=10, fontweight="bold")
    ax1.grid(True, linestyle="--", alpha=0.4)

    ax2.set_xlabel("Ukuran Model Checkpoint (MB) - lebih kecil lebih ringan", fontsize=8.5)
    ax2.set_ylabel("Test Accuracy (%)", fontsize=9)
    ax2.set_title("Akurasi vs Ukuran Model", fontsize=10, fontweight="bold")
    ax2.grid(True, linestyle="--", alpha=0.4)

    fig.suptitle("Trade-off Performa dan Efisiensi Komputasi", fontsize=11, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_dir / "efficiency_tradeoff.png", bbox_inches="tight")
    plt.close(fig)


def plot_training_curves(items: list[dict], out_dir: Path) -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11.5, 4.5), dpi=160)
    colors = ["#2563eb", "#16a34a", "#dc2626", "#9333ea", "#ea580c"]

    for it, c in zip(items, colors):
        hist = it["history"]
        if not hist:
            continue
        name = it["metrics"]["model"]
        epochs = [int(h["epoch"]) for h in hist]
        val_loss = [float(h["val_loss"]) for h in hist]
        val_acc = [float(h["val_acc"]) * 100 for h in hist]
        best_ep = int(it["metrics"]["best_epoch"])
        ax1.plot(epochs, val_loss, marker="o", markersize=3, label=f"{name} (best@{best_ep})", color=c)
        ax2.plot(epochs, val_acc, marker="o", markersize=3, label=name, color=c)

    ax1.set_xlabel("Epoch", fontsize=9)
    ax1.set_ylabel("Validation Loss", fontsize=9)
    ax1.set_title("Validation Loss per Epoch", fontsize=10, fontweight="bold")
    ax1.grid(True, linestyle="--", alpha=0.4)
    ax1.legend(fontsize=7.5)

    ax2.set_xlabel("Epoch", fontsize=9)
    ax2.set_ylabel("Validation Accuracy (%)", fontsize=9)
    ax2.set_title("Validation Accuracy per Epoch", fontsize=10, fontweight="bold")
    ax2.grid(True, linestyle="--", alpha=0.4)
    ax2.legend(fontsize=7.5)

    fig.suptitle("Kurva Validasi Training 5 Model", fontsize=11, fontweight="bold")
    fig.tight_layout()
    fig.savefig(out_dir / "training_curves.png", bbox_inches="tight")
    plt.close(fig)


def select_best_model(rows: list[dict]) -> dict:
    """Rekomendasi model terbaik sesuai kriteria Bagian 6.4 PLAN.md."""
    by_f1 = max(rows, key=lambda r: (r["f1_macro"], r["occupied_recall"], -r["latency_bs1_ms"]))
    by_eff = max(
        rows,
        key=lambda r: (r["f1_macro"] >= by_f1["f1_macro"] - 0.01, -r["latency_bs1_ms"], -r["size_mb"]),
    )
    return {
        "best_classification": by_f1["model"],
        "best_efficiency_within_1pct_f1": by_eff["model"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", default=None)
    ap.add_argument("--exp-dirs", nargs="+", default=DEFAULT_EXP_DIRS)
    ap.add_argument("--out-dir", default="data/reports/task4_comparison_public")
    args = ap.parse_args()

    cfg = load_config(args.config)
    root = cfg["_root"]
    exp_dirs = [Path(d) if Path(d).is_absolute() else root / d for d in args.exp_dirs]
    out_dir = Path(args.out_dir) if Path(args.out_dir).is_absolute() else root / args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    items = load_experiments(exp_dirs)
    rows = build_summary_rows(items)
    save_tables(rows, out_dir)
    plot_confusion_matrices(rows, out_dir)
    plot_metrics_bar(rows, out_dir)
    plot_efficiency_tradeoff(rows, out_dir)
    plot_training_curves(items, out_dir)

    selection = select_best_model(rows)
    summary = {"selection": selection, "models": rows}
    (out_dir / "comparison_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print((out_dir / "comparison_table.md").read_text(encoding="utf-8"))
    print("Selection:", selection)
    print(f"Grafik & laporan tersimpan di: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
