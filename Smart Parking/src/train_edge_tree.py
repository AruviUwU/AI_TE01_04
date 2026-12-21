"""Training, evaluasi, dan ekspor C/C++ Decision Tree untuk Edge AI (Bagian 3 & 5 PLAN.md).

Skema CSV yang diharapkan:
  cloud_prediction,confidence,observation_age,previous_state,ir_entry_event,ir_exit_event,camera_id,ground_truth
"""
from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict
from pathlib import Path

import joblib
import numpy as np
from sklearn.metrics import accuracy_score, confusion_matrix, precision_recall_fscore_support
from sklearn.model_selection import train_test_split
from sklearn.tree import DecisionTreeClassifier, export_text

from edge_common import (
    EDGE_CSV_FIELDS,
    EDGE_OUTPUT_CLASSES,
    EDGE_OUTPUT_MAP,
    FEATURE_NAMES,
    EdgeConfig,
    build_camera_map,
    encode_features,
)
from export_edge_cpp import generate_cpp_header


def load_edge_csv(csv_path: Path) -> list[dict]:
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or any(col not in reader.fieldnames for col in EDGE_CSV_FIELDS):
            raise ValueError(f"Kolom CSV harus memuat: {EDGE_CSV_FIELDS}, ditemukan: {reader.fieldnames}")
        return list(reader)


def train_and_export(
    csv_path: Path,
    out_dir: Path,
    cpp_out: Path,
    max_depth: int = 4,
    min_samples_leaf: int = 5,
    test_size: float = 0.2,
    random_state: int = 42,
    edge_cfg: EdgeConfig | None = None,
) -> dict:
    rows = load_edge_csv(csv_path)
    if len(rows) < 10:
        raise ValueError(f"Dataset terlalu kecil ({len(rows)} baris); butuh minimal 10 baris.")

    camera_map = build_camera_map([r["camera_id"] for r in rows])
    X = np.array([encode_features(r, camera_map) for r in rows], dtype=np.float32)
    y = np.array([EDGE_OUTPUT_MAP[str(r["ground_truth"]).strip().upper()] for r in rows], dtype=np.int64)

    unique, counts = np.unique(y, return_counts=True)
    stratify = y if len(unique) > 1 and int(counts.min()) >= 2 else None
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=test_size, random_state=random_state, stratify=stratify
    )

    clf = DecisionTreeClassifier(
        criterion="gini",
        max_depth=max_depth,
        min_samples_leaf=min_samples_leaf,
        random_state=random_state,
    )
    clf.fit(X_train, y_train)
    y_pred = clf.predict(X_test)

    labels = list(range(len(EDGE_OUTPUT_CLASSES)))
    acc = float(accuracy_score(y_test, y_pred))
    p_mac, r_mac, f1_mac, _ = precision_recall_fscore_support(
        y_test, y_pred, labels=labels, average="macro", zero_division=0
    )
    cm = confusion_matrix(y_test, y_pred, labels=labels).tolist()

    cfg = edge_cfg or EdgeConfig()
    out_dir.mkdir(parents=True, exist_ok=True)
    joblib.dump(clf, out_dir / "edge_tree.joblib")
    meta = {
        "algorithm": "DecisionTreeClassifier",
        "criterion": "gini",
        "max_depth": max_depth,
        "min_samples_leaf": min_samples_leaf,
        "random_state": random_state,
        "classes": list(EDGE_OUTPUT_CLASSES),
        "features": FEATURE_NAMES,
        "camera_map": camera_map,
        "edge_config": asdict(cfg),
    }
    (out_dir / "edge_model_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (out_dir / "tree_rules.txt").write_text(
        export_text(clf, feature_names=FEATURE_NAMES), encoding="utf-8"
    )

    metrics = {
        "dataset": str(csv_path),
        "total_rows": len(rows),
        "train_rows": int(len(X_train)),
        "test_rows": int(len(X_test)),
        "tree_depth": int(clf.get_depth()),
        "tree_leaves": int(clf.get_n_leaves()),
        "accuracy": acc,
        "precision_macro": float(p_mac),
        "recall_macro": float(r_mac),
        "f1_macro": float(f1_mac),
        "confusion_matrix_labels": list(EDGE_OUTPUT_CLASSES),
        "confusion_matrix": cm,
    }
    (out_dir / "edge_metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    cpp_out.parent.mkdir(parents=True, exist_ok=True)
    cpp_out.write_text(generate_cpp_header(clf, camera_map, cfg), encoding="utf-8")
    return metrics


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True, help="Path ke dataset CSV Edge AI")
    ap.add_argument("--out-dir", default="experiments/task5_edge_tree")
    ap.add_argument("--cpp-out", default="firmware/esp32_edge_ai/edge_decision_tree.h")
    ap.add_argument("--max-depth", type=int, default=4, help="Max depth (rekomendasi awal 3-5)")
    ap.add_argument("--min-samples-leaf", type=int, default=5)
    ap.add_argument("--test-size", type=float, default=0.2)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    metrics = train_and_export(
        csv_path=Path(args.csv),
        out_dir=Path(args.out_dir),
        cpp_out=Path(args.cpp_out),
        max_depth=args.max_depth,
        min_samples_leaf=args.min_samples_leaf,
        test_size=args.test_size,
        random_state=args.seed,
    )
    print(json.dumps(metrics, indent=2))
    print(f"Model & header C/C++ tersimpan di {args.out_dir} dan {args.cpp_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
