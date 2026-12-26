"""Uji endpoint FastAPI Cloud AI menggunakan checkpoint MobileNetV3-Small terlatih."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from api_server import app
from common import crop_roi

# Koordinat ROI terverifikasi dari parking-lot-example-2.png (1672x941)
# dipakai sebagai fallback saat data/dataset_public/test/ tidak tersedia di mesin lokal.
SAMPLE_FRAME = ROOT / "parking-lot-example-2.png"
SAMPLE_EMPTY_ROI = {"x": 78, "y": 115, "w": 175, "h": 280}      # Slot A01 (EMPTY)
SAMPLE_OCCUPIED_ROI = {"x": 262, "y": 115, "w": 178, "h": 280}  # Slot A02 (OCCUPIED)


class CloudAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        # Isolasi dari kredensial Supabase live agar unit test tidak menulis ke DB produksi.
        cls._prev_env = {
            k: os.environ.get(k)
            for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "SMARTPARKING_SKIP_DOTENV")
        }
        os.environ.pop("SUPABASE_URL", None)
        os.environ.pop("SUPABASE_SERVICE_ROLE_KEY", None)
        os.environ["SMARTPARKING_SKIP_DOTENV"] = "1"

        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.empty_img, cls.occ_img = cls._resolve_sample_crops(Path(cls._tmp_dir.name))

        cls.client_cm = TestClient(app)
        cls.client = cls.client_cm.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.client_cm.__exit__(None, None, None)
        cls._tmp_dir.cleanup()
        for key, val in cls._prev_env.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    @staticmethod
    def _resolve_sample_crops(tmp_dir: Path) -> tuple[Path, Path]:
        empty_dir = ROOT / "data/dataset_public/test/EMPTY"
        occ_dir = ROOT / "data/dataset_public/test/OCCUPIED"
        if empty_dir.is_dir() and occ_dir.is_dir():
            empty_match = next(empty_dir.glob("*.jpg"), None)
            occ_match = next(occ_dir.glob("*.jpg"), None)
            if empty_match is not None and occ_match is not None:
                return empty_match, occ_match

        if not SAMPLE_FRAME.is_file():
            raise FileNotFoundError(
                f"Gambar contoh tidak ditemukan di {SAMPLE_FRAME} maupun data/dataset_public/test/"
            )
        frame = cv2.imread(str(SAMPLE_FRAME))
        if frame is None:
            raise RuntimeError(f"Gagal membaca gambar contoh: {SAMPLE_FRAME}")

        empty_path = tmp_dir / "sample_empty.jpg"
        occ_path = tmp_dir / "sample_occupied.jpg"
        cv2.imwrite(str(empty_path), crop_roi(frame, SAMPLE_EMPTY_ROI, 224))
        cv2.imwrite(str(occ_path), crop_roi(frame, SAMPLE_OCCUPIED_ROI, 224))
        return empty_path, occ_path

    def test_health(self) -> None:
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["model"], "MobileNetV3-Small")
        self.assertEqual(body["backend"], "onnx")
        self.assertFalse(body["supabase_configured"])

    def test_onnx_vs_pytorch_parity_and_vercel_entry(self) -> None:
        from cloud_inference import ParkingSlotClassifier

        onnx_clf = ParkingSlotClassifier(ROOT / "experiments/task3_mobilenetv3_small_public/best.onnx")
        pt_clf = ParkingSlotClassifier(ROOT / "experiments/task3_mobilenetv3_small_public/best.pt", device="cpu")
        for path in (self.empty_img, self.occ_img):
            img = cv2.imread(str(path))
            r_onnx = onnx_clf.predict_crop(img)
            r_pt = pt_clf.predict_crop(img)
            self.assertEqual(r_onnx["prediction"], r_pt["prediction"])
            self.assertLess(abs(r_onnx["confidence"] - r_pt["confidence"]), 0.02)

        # Pastikan entrypoint Vercel (api/index.py) dapat diimpor dan mengekspor ASGI app
        sys.path.insert(0, str(ROOT))
        import api.index as vercel_entry
        self.assertIsNotNone(vercel_entry.app)

    def test_supabase_check_unconfigured(self) -> None:
        r = self.client.get("/supabase/check")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["configured"])
        self.assertFalse(body["connected"])

    def test_predict_slot_real_crops(self) -> None:
        for path, expected in [(self.empty_img, "EMPTY"), (self.occ_img, "OCCUPIED")]:
            with open(path, "rb") as f:
                r = self.client.post("/predict/slot", files={"file": (path.name, f, "image/jpeg")})
            self.assertEqual(r.status_code, 200)
            data = r.json()
            self.assertEqual(data["prediction"], expected)
            self.assertGreater(data["confidence"], 0.5)
            self.assertAlmostEqual(sum(data["probabilities"].values()), 1.0, places=3)

    def test_predict_frame_with_rois_and_latest(self) -> None:
        img_a = cv2.imread(str(self.empty_img))
        img_b = cv2.imread(str(self.occ_img))
        frame = np.hstack([img_a, img_b])
        ok, buf = cv2.imencode(".jpg", frame)
        self.assertTrue(ok)

        rois = {
            "image_size": [frame.shape[1], frame.shape[0]],
            "slots": {
                "A01": {"x": 0, "y": 0, "w": img_a.shape[1], "h": img_a.shape[0]},
                "A02": {"x": img_a.shape[1], "y": 0, "w": img_b.shape[1], "h": img_b.shape[0]},
            },
        }
        r = self.client.post(
            "/predict/frame",
            files={"file": ("frame.jpg", buf.tobytes(), "image/jpeg")},
            data={"camera_id": "CAM_01", "observation_id": "OBS_TEST_01", "rois_json": json.dumps(rois)},
        )
        self.assertEqual(r.status_code, 200)
        obs = r.json()
        self.assertEqual(obs["camera_id"], "CAM_01")
        self.assertEqual(obs["observation_id"], "OBS_TEST_01")
        preds = {s["slot_id"]: s["prediction"] for s in obs["slots"]}
        self.assertEqual(preds, {"A01": "EMPTY", "A02": "OCCUPIED"})

        latest = self.client.get("/observations/latest", params={"camera_id": "CAM_01"})
        self.assertEqual(latest.status_code, 200)
        self.assertEqual(latest.json()["observation_id"], "OBS_TEST_01")

    def test_ir_event_endpoint_debounce(self) -> None:
        r1 = self.client.post("/events/ir", json={
            "event_id": 101, "event_type": "ENTRY", "sensor_id": "IR_ENTRY_01",
            "timestamp": "2026-12-05T10:00:00", "status": "DETECTED",
        })
        self.assertEqual(r1.status_code, 200)
        self.assertTrue(r1.json()["accepted"])
        self.assertEqual(r1.json()["ir_entry_event"], 1)

        r2 = self.client.post("/events/ir", json={
            "event_id": 102, "event_type": "ENTRY", "sensor_id": "IR_ENTRY_01",
            "timestamp": "2026-12-05T10:00:00.400", "status": "DETECTED",
        })
        self.assertEqual(r2.status_code, 200)
        self.assertFalse(r2.json()["accepted"])
        self.assertEqual(r2.json()["debounced_total"], 1)

        r_st = self.client.get("/events/ir/status")
        self.assertEqual(r_st.status_code, 200)
        st = r_st.json()
        self.assertIn("ir_entry_event", st)
        self.assertGreaterEqual(len(st["recent_events"]), 2)

    def test_edge_telemetry_endpoint(self) -> None:
        payload = {
            "device_id": "ESP32_MAIN_01",
            "camera_id": "CAM_01",
            "occupied_count": 2,
            "total_slots": 6,
            "valid": True,
            "system_state": "NORMAL",
            "parking_status": "TERSEDIA",
            "emergency": False,
            "gate_open": False,
            "ir_entry_event": 1,
            "ir_exit_event": 0,
            "slots": [
                {"slot_id": "A01", "output": "EMPTY", "system_state": "NORMAL"},
                {"slot_id": "A02", "output": "OCCUPIED", "system_state": "NORMAL"},
            ],
        }
        r = self.client.post("/telemetry/edge", json=payload)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["received"])
        self.assertEqual(r.json()["occupied_count"], 2)

        latest = self.client.get("/telemetry/latest", params={"device_id": "ESP32_MAIN_01"})
        self.assertEqual(latest.status_code, 200)
        self.assertEqual(latest.json()["system_state"], "NORMAL")

    def test_dashboard_page_and_state(self) -> None:
        r_html = self.client.get("/dashboard")
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("Smart Parking Monitor", r_html.text)

        r_root = self.client.get("/")
        self.assertEqual(r_root.status_code, 200)
        self.assertIn("Smart Parking Monitor", r_root.text)

        r_state = self.client.get("/dashboard/state")
        self.assertEqual(r_state.status_code, 200)
        st = r_state.json()
        self.assertEqual(st["camera_id"], "CAM_01")
        self.assertIn("ir_status", st)
        self.assertIn("recent_observations", st)
        self.assertIn("recent_ir_events", st)

    def test_rois_get_and_post(self) -> None:
        from api_server import state
        prev_rois = state.rois
        prev_roi_path = state.cfg["paths"]["roi_file"]
        try:
            state.cfg["paths"]["roi_file"] = Path(self._tmp_dir.name) / "rois_test.json"
            payload = {
                "camera_id": "CAM_01",
                "image_size": [640, 480],
                "slots": {
                    "A01": {"x": 10, "y": 10, "w": 50, "h": 80},
                    "A02": {"x": 70, "y": 10, "w": 50, "h": 80},
                },
            }
            r_post = self.client.post("/rois", json=payload)
            self.assertEqual(r_post.status_code, 200)
            self.assertTrue(r_post.json()["updated"])
            self.assertEqual(r_post.json()["slots"], ["A01", "A02"])

            r_get = self.client.get("/rois")
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(r_get.json()["image_size"], [640, 480])
        finally:
            state.rois = prev_rois
            state.cfg["paths"]["roi_file"] = prev_roi_path

    def test_auto_roi_detection_and_endpoint(self) -> None:
        from auto_roi import build_grid_rois, detect_parking_slots_auto
        from api_server import state

        # 1. Uji grid splitter
        grid = build_grid_rois((40, 60, 480, 260), rows=2, cols=4, image_size=(640, 480), lane_gap_ratio=0.2)
        self.assertEqual(len(grid["slots"]), 8)
        self.assertIn("A01", grid["slots"])
        self.assertIn("B04", grid["slots"])

        # 2. Uji auto-detect pada maket kertas putih + garis hitam (6 slot)
        paper = np.full((480, 640, 3), 240, dtype=np.uint8)
        for x in range(70, 560, 80):
            cv2.line(paper, (x, 120), (x, 290), (25, 25, 25), 4)
        cv2.line(paper, (70, 120), (550, 120), (25, 25, 25), 4)
        rois_p, meta_p = detect_parking_slots_auto(paper)
        self.assertEqual(meta_p["mode"], "dark")
        self.assertEqual(len(rois_p["slots"]), 6)

        # 3. Uji endpoint POST /rois/auto pada parking-lot-example-2.png (16 slot)
        prev_rois = state.rois
        prev_roi_path = state.cfg["paths"]["roi_file"]
        try:
            state.cfg["paths"]["roi_file"] = Path(self._tmp_dir.name) / "rois_auto.json"
            with open(SAMPLE_FRAME, "rb") as f:
                r = self.client.post("/rois/auto", files={"file": (SAMPLE_FRAME.name, f, "image/png")})
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertTrue(body["detected"])
            self.assertEqual(len(body["slots"]), 16)
            preds = {s["slot_id"]: s["prediction"] for s in body["observation"]["slots"]}
            occ = [sid for sid, p in preds.items() if p == "OCCUPIED"]
            self.assertEqual(sorted(occ), ["A02", "A05", "A06", "B03", "B05", "B07"])
        finally:
            state.rois = prev_rois
            state.cfg["paths"]["roi_file"] = prev_roi_path

    def test_live_scan_throttle_and_cloud_mode(self) -> None:
        from api_server import state

        img_a = cv2.imread(str(self.empty_img))
        img_b = cv2.imread(str(self.occ_img))
        frame = np.hstack([img_a, img_b])
        ok, buf = cv2.imencode(".jpg", frame)
        self.assertTrue(ok)
        rois = {
            "image_size": [frame.shape[1], frame.shape[0]],
            "slots": {
                "A01": {"x": 0, "y": 0, "w": img_a.shape[1], "h": img_a.shape[0]},
                "A02": {"x": img_a.shape[1], "y": 0, "w": img_b.shape[1], "h": img_b.shape[0]},
            },
        }
        r = self.client.post(
            "/predict/frame?skip_db_if_unchanged=true",
            files={"file": ("frame.jpg", buf.tobytes(), "image/jpeg")},
            data={"camera_id": "CAM_01", "observation_id": "OBS_LIVE_01", "rois_json": json.dumps(rois)},
        )
        self.assertEqual(r.status_code, 200)
        st = self.client.get("/dashboard/state").json()
        self.assertTrue(st["has_latest_frame"])
        self.assertEqual(st["latest_frame_id"], "OBS_LIVE_01")

        # Raw frame endpoint untuk Web ROI Editor
        r_raw = self.client.get("/camera/latest.jpg", params={"camera_id": "CAM_01", "raw": "true"})
        self.assertEqual(r_raw.status_code, 200)
        self.assertEqual(r_raw.headers["content-type"], "image/jpeg")

        # Simpan ROI dari Web ROI Editor dengan repredict=true langsung menghasilkan observasi baru
        prev_rois = state.rois
        prev_roi_path = state.cfg["paths"]["roi_file"]
        try:
            state.cfg["paths"]["roi_file"] = Path(self._tmp_dir.name) / "rois_repredict.json"
            r_rep = self.client.post(
                "/rois?repredict=true",
                json={"camera_id": "CAM_01", **rois},
            )
            self.assertEqual(r_rep.status_code, 200)
            rep_body = r_rep.json()
            self.assertTrue(rep_body["updated"])
            self.assertIsNotNone(rep_body["observation"])
            preds = {s["slot_id"]: s["prediction"] for s in rep_body["observation"]["slots"]}
            self.assertEqual(preds, {"A01": "EMPTY", "A02": "OCCUPIED"})
        finally:
            state.rois = prev_rois
            state.cfg["paths"]["roi_file"] = prev_roi_path

        # Simulasikan lingkungan Vercel Fluid Compute
        prev_vercel = os.environ.get("VERCEL")
        prev_raw_map = dict(state.latest_raw_jpeg)
        os.environ["VERCEL"] = "1"
        try:
            h = self.client.get("/health").json()
            self.assertTrue(h["is_cloud_hosted"])
            self.assertEqual(h["backend"], "onnx")

            cap = self.client.post("/capture/predict")
            self.assertEqual(cap.status_code, 400)
            self.assertIn("cloud", cap.json()["detail"].lower())

            # Jika belum ada frame raw di cloud, auto-detect tanpa file mengembalikan 400
            state.latest_raw_jpeg.clear()
            auto = self.client.post("/rois/auto")
            self.assertEqual(auto.status_code, 400)
            self.assertIn("cloud", auto.json()["detail"].lower())

            # Jika belum ada ROI sama sekali, frame ESP32-CAM tetap diterima & disimpan agar bisa ditandai di Web ROI Editor
            prev_rois2 = state.rois
            state.rois = None
            try:
                r_wait = self.client.post(
                    "/predict/frame",
                    files={"file": ("esp32.jpg", buf.tobytes(), "image/jpeg")},
                    data={"camera_id": "CAM_01"},
                )
                self.assertEqual(r_wait.status_code, 200)
                self.assertTrue(r_wait.json().get("awaiting_roi"))
                r_raw2 = self.client.get("/camera/latest.jpg", params={"camera_id": "CAM_01", "raw": "true"})
                self.assertEqual(r_raw2.status_code, 200)
            finally:
                state.rois = prev_rois2
        finally:
            state.latest_raw_jpeg = prev_raw_map
            if prev_vercel is None:
                os.environ.pop("VERCEL", None)
            else:
                os.environ["VERCEL"] = prev_vercel

    def test_predict_frame_different_resolution_rescales_rois(self) -> None:
        """Pastikan frame beresolusi berbeda (mis. 960x540 atau ESP32-CAM 640x480) tidak 500 saat ROI 1672x941."""
        orig = cv2.imread(str(SAMPLE_FRAME))
        self.assertIsNotNone(orig)
        h_orig, w_orig = orig.shape[:2]

        rois_hd = {
            "image_size": [w_orig, h_orig],
            "slots": {
                "A01": SAMPLE_EMPTY_ROI,
                "A02": SAMPLE_OCCUPIED_ROI,
                "A08": {"x": w_orig - 220, "y": 115, "w": 175, "h": 280},
            },
        }
        # Kecilkan ke 640x480 (resolusi ESP32-CAM) sehingga x=1452 jauh di luar lebar 640 jika tidak di-rescale
        small = cv2.resize(orig, (640, 480), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", small)
        self.assertTrue(ok)
        r = self.client.post(
            "/predict/frame",
            files={"file": ("esp32_vga.jpg", buf.tobytes(), "image/jpeg")},
            data={"camera_id": "CAM_01", "rois_json": json.dumps(rois_hd)},
        )
        self.assertEqual(r.status_code, 200)
        preds = {s["slot_id"]: s["prediction"] for s in r.json()["slots"]}
        self.assertEqual(preds["A01"], "EMPTY")
        self.assertEqual(preds["A02"], "OCCUPIED")

        # Pastikan juga foto HD 1672x941 dikompresi <= 260 KB sehingga selalu persisten di Supabase Vercel
        from api_server import _encode_bounded_jpeg
        hd_jpg = _encode_bounded_jpeg(orig, max_bytes=240_000)
        self.assertGreater(len(hd_jpg), 1000)
        self.assertLessEqual(len(hd_jpg), 240_000)


if __name__ == "__main__":
    unittest.main()
