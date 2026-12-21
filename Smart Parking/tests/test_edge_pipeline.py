"""Uji pipeline Edge AI & IR Sensor sesuai 10 skenario Bagian 8 PLAN.md.

Catatan: data uji di file ini adalah data simulasi untuk memvalidasi logika program,
debounce, rule fallback, training pipeline, dan ekspor C/C++ — bukan klaim performa model final.
"""
from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from edge_common import EDGE_CSV_FIELDS, EdgeConfig
from edge_runtime import EdgeValidator
from ir_processor import IRProcessor
from log_edge_dataset import append_edge_rows, build_edge_rows, parse_ground_truth
from train_edge_tree import train_and_export


def make_sim_csv(path: Path) -> None:
    """Buat CSV simulasi sementara untuk menguji pipeline training + ekspor C/C++."""
    rows = []
    # Pola stabil EMPTY & OCCUPIED, confidence rendah, stale, dan inkonsisten
    for i in range(25):
        rows.append(["EMPTY", "0.94", "1.5", "EMPTY", "0", "0", "CAM_01", "EMPTY"])
        rows.append(["OCCUPIED", "0.95", "1.5", "OCCUPIED", "0", "0", "CAM_01", "OCCUPIED"])
        rows.append(["OCCUPIED", "0.91", "2.0", "EMPTY", "1", "0", "CAM_01", "OCCUPIED"])
        rows.append(["EMPTY", "0.90", "2.0", "OCCUPIED", "0", "1", "CAM_01", "EMPTY"])
        rows.append(["OCCUPIED", "0.45", "2.0", "EMPTY", "0", "0", "CAM_01", "UNCERTAIN"])
        rows.append(["EMPTY", "0.88", "25.0", "EMPTY", "0", "0", "CAM_01", "UNCERTAIN"])
        rows.append(["EMPTY", "0.85", "1.0", "EMPTY", "1", "0", "CAM_01", "UNCERTAIN"])

    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(EDGE_CSV_FIELDS)
        w.writerows(rows)


class EdgePipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp_dir = Path(self._tmp.name)
        csv_path = tmp_dir / "sim_edge.csv"
        make_sim_csv(csv_path)
        self.out_dir = tmp_dir / "exp"
        self.cpp_path = tmp_dir / "edge_decision_tree.h"
        self.metrics = train_and_export(csv_path, self.out_dir, self.cpp_path)

        import joblib, json
        clf = joblib.load(self.out_dir / "edge_tree.joblib")
        meta = json.loads((self.out_dir / "edge_model_meta.json").read_text(encoding="utf-8"))
        self.validator = EdgeValidator(clf, meta["camera_map"], EdgeConfig(**meta["edge_config"]))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_10_scenarios_and_export(self) -> None:
        # 1. Slot kosong tanpa event IR
        d1 = self.validator.validate("A01", {
            "cloud_prediction": "EMPTY", "confidence": 0.96, "observation_age": 1.0,
            "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01",
        })
        self.assertEqual((d1.output, d1.system_state), ("EMPTY", "NORMAL"))

        # 2. Slot terisi tanpa event IR
        d2 = self.validator.validate("A02", {
            "cloud_prediction": "OCCUPIED", "confidence": 0.96, "observation_age": 1.0,
            "previous_state": "OCCUPIED", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01",
        })
        self.assertEqual((d2.output, d2.system_state), ("OCCUPIED", "NORMAL"))

        # 3. Kendaraan melewati sensor masuk + konfirmasi temporal kamera OCCUPIED
        obs_enter = {
            "cloud_prediction": "OCCUPIED", "confidence": 0.93, "observation_age": 1.2,
            "previous_state": "EMPTY", "ir_entry_event": 1, "ir_exit_event": 0, "camera_id": "CAM_01",
        }
        d3_first = self.validator.validate("A03", obs_enter)
        self.assertEqual(d3_first.output, "UNCERTAIN")  # belum 2 langkah konfirmasi
        d3_second = self.validator.validate("A03", obs_enter)
        self.assertEqual((d3_second.output, d3_second.system_state), ("OCCUPIED", "NORMAL"))

        # 4. Kendaraan melewati sensor keluar + konfirmasi temporal kamera EMPTY
        obs_exit = {
            "cloud_prediction": "EMPTY", "confidence": 0.92, "observation_age": 1.2,
            "previous_state": "OCCUPIED", "ir_entry_event": 0, "ir_exit_event": 1, "camera_id": "CAM_01",
        }
        self.assertEqual(self.validator.validate("A04", obs_exit).output, "UNCERTAIN")
        d4_second = self.validator.validate("A04", obs_exit)
        self.assertEqual((d4_second.output, d4_second.system_state), ("EMPTY", "NORMAL"))

        # 5. Event IR terdeteksi tetapi hasil kamera belum berubah (tidak boleh paksa OCCUPIED)
        d5 = self.validator.validate("A05", {
            "cloud_prediction": "EMPTY", "confidence": 0.95, "observation_age": 1.0,
            "previous_state": "EMPTY", "ir_entry_event": 1, "ir_exit_event": 0, "camera_id": "CAM_01",
        })
        self.assertEqual((d5.output, d5.system_state), ("UNCERTAIN", "UNCERTAIN"))

        # 6. Hasil Cloud AI confidence rendah
        d6 = self.validator.validate("A06", {
            "cloud_prediction": "OCCUPIED", "confidence": 0.42, "observation_age": 1.0,
            "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01",
        })
        self.assertEqual((d6.output, d6.system_state), ("UNCERTAIN", "UNCERTAIN"))

        # 7. Data Cloud AI kedaluwarsa
        d7 = self.validator.validate("A01", {
            "cloud_prediction": "EMPTY", "confidence": 0.95, "observation_age": 25.0,
            "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01",
        })
        self.assertEqual((d7.output, d7.system_state), ("UNCERTAIN", "DEGRADED"))

        # 8. Koneksi Cloud AI terputus
        d8 = self.validator.validate("A01", {
            "cloud_prediction": None, "confidence": 0.0, "observation_age": 0.0,
            "previous_state": "EMPTY", "ir_entry_event": 1, "ir_exit_event": 0, "camera_id": "CAM_01",
        }, cloud_available=False)
        self.assertEqual((d8.output, d8.system_state), ("UNCERTAIN", "DEGRADED"))

        # 9. Sensor IR menghasilkan trigger berulang (debounce)
        ir = IRProcessor(debounce_s=2.0, window_s=30.0)
        self.assertTrue(ir.ingest({
            "event_id": 101, "event_type": "ENTRY", "sensor_id": "IR_ENTRY_01",
            "timestamp": "2026-12-05T10:00:00", "status": "DETECTED",
        }))
        self.assertFalse(ir.ingest({
            "event_id": 102, "event_type": "ENTRY", "sensor_id": "IR_ENTRY_01",
            "timestamp": "2026-12-05T10:00:00.500", "status": "DETECTED",
        }))
        self.assertEqual(ir.accepted_count, 1)
        self.assertEqual(ir.debounced_count, 1)
        self.assertEqual(ir.features_at("2026-12-05T10:00:10"), (1, 0))

        # 10. Hasil kamera dan event sensor tidak konsisten (kamera jadi OCCUPIED saat hanya EXIT)
        d10 = self.validator.validate("A01", {
            "cloud_prediction": "OCCUPIED", "confidence": 0.93, "observation_age": 1.0,
            "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 1, "camera_id": "CAM_01",
        })
        self.assertEqual((d10.output, d10.system_state), ("UNCERTAIN", "UNCERTAIN"))

        # Verifikasi artefak ekspor C/C++ dan kesamaan prediksinya terhadap scikit-learn
        cpp = self.cpp_path.read_text(encoding="utf-8")
        for sym in ("edge_tree_predict", "edge_validate_slot", "EDGE_EMPTY", "EDGE_OCCUPIED", "SYS_DEGRADED"):
            self.assertIn(sym, cpp)

        import joblib, json, re
        from edge_common import EDGE_OUTPUT_CLASSES, encode_features
        clf = joblib.load(self.out_dir / "edge_tree.joblib")
        meta = json.loads((self.out_dir / "edge_model_meta.json").read_text(encoding="utf-8"))
        body = cpp.split("edge_tree_predict(const EdgeFeatures* f) {", 1)[1].split("\n}\n", 1)[0]
        py_body = body.replace("f->", "").replace("} else {", "else:").replace(" {", ":")
        py_body = re.sub(r"if \((.+)\):", r"if \1:", py_body)
        py_body = re.sub(r"(\d+\.\d+)f\b", r"\1", py_body)
        py_body = re.sub(r"\n\s*\}", "", py_body)
        for name in EDGE_OUTPUT_CLASSES:
            py_body = py_body.replace(f"return EDGE_{name};", f"return '{name}'")
        ns = {}
        exec(
            "def _eval_cpp_tree(cloud_prediction, confidence, observation_age, previous_state, "
            "ir_entry_event, ir_exit_event, camera_id):\n" + py_body,
            ns,
        )
        for sample in [
            {"cloud_prediction": "EMPTY", "confidence": 0.95, "observation_age": 1.0,
             "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01"},
            {"cloud_prediction": "OCCUPIED", "confidence": 0.95, "observation_age": 1.0,
             "previous_state": "OCCUPIED", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01"},
            {"cloud_prediction": "OCCUPIED", "confidence": 0.40, "observation_age": 1.0,
             "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01"},
            {"cloud_prediction": "EMPTY", "confidence": 0.90, "observation_age": 25.0,
             "previous_state": "EMPTY", "ir_entry_event": 0, "ir_exit_event": 0, "camera_id": "CAM_01"},
        ]:
            vec = encode_features(sample, meta["camera_map"])
            sk_pred = EDGE_OUTPUT_CLASSES[int(clf.predict([vec])[0])]
            cpp_pred = ns["_eval_cpp_tree"](*vec)
            self.assertEqual(cpp_pred, sk_pred)

    def test_phase6_edge_dataset_logger(self) -> None:
        slots = ["A01", "A02", "A03"]
        gt = parse_ground_truth("all=E,A02=O,A03=U", slots)
        self.assertEqual(gt, {"A01": "EMPTY", "A02": "OCCUPIED", "A03": "UNCERTAIN"})

        obs = {
            "camera_id": "CAM_01",
            "timestamp": "2026-12-21T03:00:00Z",
            "slots": [
                {"slot_id": "A01", "prediction": "EMPTY", "confidence": 0.99},
                {"slot_id": "A02", "prediction": "OCCUPIED", "confidence": 0.94},
                {"slot_id": "A03", "prediction": "EMPTY", "confidence": 0.55},
            ],
        }
        now_s = 1797822003.5  # 3.5 detik setelah 2026-12-21T03:00:00Z
        rows, next_prev = build_edge_rows(obs, 1, 0, {"A01": "EMPTY"}, gt, now_s=now_s)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["ground_truth"], "OCCUPIED")
        self.assertEqual(rows[1]["ir_entry_event"], 1)
        self.assertEqual(next_prev["A02"], "OCCUPIED")

        out_csv = Path(self._tmp.name) / "edge_real.csv"
        append_edge_rows(out_csv, rows)
        with open(out_csv, newline="", encoding="utf-8") as f:
            reader = list(csv.DictReader(f))
        self.assertEqual(len(reader), 3)
        self.assertEqual(list(reader[0].keys()), EDGE_CSV_FIELDS)


if __name__ == "__main__":
    unittest.main()
