#!/usr/bin/env python3
"""
Tests for the Issue #608 P1 slim CV engine.

The suite pins the single serving contract: ONNX Runtime CPU, YOLOv8n detect,
`POST /predict` v2, and honest `UNKNOWN` when the frame cannot be measured.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from io import BytesIO
from pathlib import Path

SERVICE_DIR = str(Path(__file__).resolve().parent)
if SERVICE_DIR not in sys.path:
    sys.path.insert(0, SERVICE_DIR)

try:
    import numpy as np
    from PIL import Image

    HAS_CV_DEPS = True
except ImportError:  # pragma: no cover
    HAS_CV_DEPS = False
    np = None
    Image = None

import server
from server import (
    CVRequestHandler,
    CVServer,
    DEFAULT_INPUT_RESOLUTION,
    classify_traffic,
    compute_blur_score,
    compute_detector_coverage,
    compute_quality,
    decode_detections,
    letterbox,
    nms_cpu,
    resolve_feed_resolution,
    resolve_input_resolution,
    resolve_onnx_model_path,
)

FORBIDDEN_V2_KEYS = {
    "flood_severity",
    "water_ratio",
    "depth_estimated_cm",
    "flood_depth_cm",
    "flood_hazard_level",
    "flood_hazard_basis",
    "flood_depth_confidence",
    "calibration_ref",
    "flood_assessment",
    "regions",
    "saturation_index",
    "pcu_total",
    "directions",
}


def isolate_input_resolution_env(testcase: unittest.TestCase) -> None:
    saved = os.environ.pop("CV_INPUT_RESOLUTION", None)

    def restore() -> None:
        os.environ.pop("CV_INPUT_RESOLUTION", None)
        if saved is not None:
            os.environ["CV_INPUT_RESOLUTION"] = saved

    testcase.addCleanup(restore)


def noise_image(width: int = 640, height: int = 480, base: int = 0) -> "Image.Image":
    rng = np.random.default_rng(608)
    blocks = rng.integers(base, 255, (height // 16 + 1, width // 16 + 1, 3), dtype=np.uint8)
    arr = np.kron(blocks, np.ones((16, 16, 1), dtype=np.uint8))[:height, :width]
    return Image.fromarray(arr)


def jpeg_bytes(image: "Image.Image") -> bytes:
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class FakeInferRequest:
    def __init__(self, output):
        self._output = output

    def infer(self, _feeds):
        return [self._output]


class FakeModel:
    def __init__(self, output, shape=(1, 3, 640, 640)):
        self._output = output
        self.input_shape = list(shape)
        self.resolution_mode = "static" if shape[2] > 0 and shape[3] > 0 else "dynamic"

    def create_infer_request(self):
        return FakeInferRequest(self._output)


class ExplodingModel:
    """Model whose inference must never run; used to prove a pre-inference reject."""

    def __init__(self, shape=(1, 3, 640, 640)):
        self.input_shape = list(shape)
        self.resolution_mode = "static" if shape[2] > 0 and shape[3] > 0 else "dynamic"

    def create_infer_request(self):
        raise AssertionError("inference ran for a request that should have been rejected earlier")


def detection_output(
    class_counts: dict,
    num_anchors: int = 20,
    duplicate_first: bool = False,
) -> "np.ndarray":
    """Build a (1, 84, N) YOLO detect tensor with the requested per-class counts."""
    data = np.zeros((1, 84, num_anchors), dtype=np.float32)
    class_rows = {"car": 6, "motorcycle": 7, "bus": 9, "truck": 11}
    slot = 0
    for cls_name, count in class_counts.items():
        row = class_rows[cls_name]
        for i in range(count):
            x = 50.0 + 20.0 * slot
            data[0, 0, slot] = x
            data[0, 1, slot] = 200.0
            data[0, 2, slot] = 24.0
            data[0, 3, slot] = 48.0
            data[0, row, slot] = 0.8
            slot += 1
            if duplicate_first and i == 0:
                data[0, 0, slot] = x + 1.0
                data[0, 1, slot] = 200.0
                data[0, 2, slot] = 24.0
                data[0, 3, slot] = 48.0
                data[0, row, slot] = 0.7
                slot += 1
    return data


class TestServingContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = CVServer(("127.0.0.1", 0), CVRequestHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        isolate_input_resolution_env(self)
        server.queue_manager.reset()
        previous_gate = server.frame_diff_gate
        server.frame_diff_gate = server.FrameDiffGate()
        self.addCleanup(setattr, server, "frame_diff_gate", previous_gate)
        self._saved_model = (
            server.compiled_model,
            server.resolution_mode,
            server.compiled_input_shape,
            server.loaded_model_file,
        )
        self.addCleanup(self._restore_model)

    def _restore_model(self):
        (
            server.compiled_model,
            server.resolution_mode,
            server.compiled_input_shape,
            server.loaded_model_file,
        ) = self._saved_model

    def install_model(self, output, shape=(1, 3, 640, 640)):
        server.compiled_model = FakeModel(output, shape=shape)
        server.compiled_input_shape = list(shape)
        server.resolution_mode = server.compiled_model.resolution_mode
        server.loaded_model_file = "/app/models/yolov8n_640.onnx"

    def request(self, path: str, data: bytes | None = None, headers: dict | None = None, method: str = "GET"):
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers or {}, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                payload = {"raw": body}
            return exc.code, dict(exc.headers), payload

    def post_predict(self, image: "Image.Image", headers: dict | None = None):
        return self.request(
            "/predict",
            data=jpeg_bytes(image),
            headers={"Content-Type": "application/octet-stream", **(headers or {})},
            method="POST",
        )

    def test_health_and_head(self):
        status, _, body = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["service"], "cv-engine")
        self.assertEqual(body["backend"], "ort")
        self.assertIn("model_loaded", body)
        req = urllib.request.Request(f"{self.base_url}/healthz", method="HEAD")
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            self.assertEqual(resp.status, 200)

    def test_info_reports_ort_cpu_and_model_state(self):
        self.install_model(detection_output({}))
        status, _, body = self.request("/info")
        self.assertEqual(status, 200)
        self.assertEqual(body["backend"], "ort")
        self.assertEqual(body["model_file"], "/app/models/yolov8n_640.onnx")
        self.assertEqual(body["resolution_mode"], "static")
        self.assertEqual(body["input_shape"], [1, 3, 640, 640])
        self.assertTrue(body["model_loaded"])

    def test_metrics_are_prometheus_text(self):
        with urllib.request.urlopen(f"{self.base_url}/metrics", timeout=10.0) as resp:
            status = resp.status
            headers = dict(resp.headers)
            text = resp.read().decode("utf-8")
        self.assertEqual(status, 200)
        self.assertIn("text/plain", headers.get("Content-Type", ""))
        self.assertIn("cv_model_loaded", text)
        self.assertIn("cv_queue_shed_total", text)

    def test_standby_returns_503_with_source_and_header(self):
        server.compiled_model = None
        status, headers, body = self.post_predict(noise_image())
        self.assertEqual(status, 503)
        self.assertEqual(headers.get("X-CV-Reject-Reason"), "no_model")
        self.assertEqual(body["status"], "standby")
        self.assertEqual(body["source"], "standby_dummy")
        self.assertEqual(body["schema_version"], 2)

    def test_v2_payload_has_exactly_the_contract_keys(self):
        self.install_model(
            detection_output(
                {"motorcycle": 2, "car": 1, "bus": 1, "truck": 1},
                duplicate_first=True,
            )
        )
        status, headers, body = self.post_predict(noise_image(), headers={"X-Camera-ID": "cam-v2"})
        self.assertEqual(status, 200)
        self.assertNotIn("X-CV-Reject-Reason", headers)
        self.assertEqual(
            set(body),
            {
                "schema_version",
                "status",
                "policy_version",
                "camera_policy_status",
                "model",
                "input_resolution",
                "latency_ms",
                "traffic_severity",
                "confidence",
                "vehicles_detected",
                "vehicle_counts",
                "quality",
            },
        )
        self.assertEqual(body["schema_version"], 2)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["model"], "yolov8n_640")
        self.assertEqual(body["input_resolution"], [640, 640])
        self.assertEqual(body["vehicle_counts"], {"motorcycle": 2, "car": 1, "bus": 1, "truck": 1})
        self.assertEqual(body["vehicles_detected"], 5)
        self.assertEqual(body["traffic_severity"], "CLEAR")
        self.assertGreater(body["confidence"], 0.0)
        self.assertEqual(set(body["quality"]), {"night", "rain", "blur", "detector_coverage"})
        self.assertIsNone(body["quality"]["rain"])
        self.assertGreater(body["quality"]["detector_coverage"], 0.0)
        self.assertTrue(FORBIDDEN_V2_KEYS.isdisjoint(body))

    def test_nms_suppresses_duplicate_boxes_before_counting(self):
        self.install_model(detection_output({"car": 1}, duplicate_first=True))
        status, _, body = self.post_predict(noise_image())
        self.assertEqual(status, 200)
        self.assertEqual(body["vehicle_counts"]["car"], 1)

    def test_zero_detections_is_unknown_never_clear(self):
        self.install_model(detection_output({}))
        status, _, body = self.post_predict(noise_image())
        self.assertEqual(status, 200)
        self.assertEqual(body["traffic_severity"], "UNKNOWN")
        self.assertEqual(body["confidence"], 0.0)
        self.assertEqual(body["vehicles_detected"], 0)

    def test_night_is_reported_without_becoming_a_rejection(self):
        self.install_model(detection_output({"car": 1}))
        dark = np.full((480, 640, 3), 30, dtype=np.uint8)
        rng = np.random.default_rng(1)
        dark = np.clip(dark.astype(np.int16) + rng.integers(0, 30, dark.shape), 0, 255).astype(np.uint8)
        status, _, body = self.post_predict(Image.fromarray(dark))
        self.assertEqual(status, 200)
        self.assertTrue(body["quality"]["night"])
        self.assertEqual(body["status"], "ok")

    def test_flat_blurred_frame_is_degraded_unknown(self):
        self.install_model(detection_output({"car": 3}))
        gradient = np.tile(np.linspace(0, 255, 640, dtype=np.uint8), (480, 1))
        gradient = np.repeat(gradient[:, :, None], 3, axis=2)
        status, headers, body = self.post_predict(Image.fromarray(gradient))
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-CV-Reject-Reason"), "low_quality_blur")
        self.assertEqual(body["status"], "degraded")
        self.assertEqual(body["traffic_severity"], "UNKNOWN")
        self.assertEqual(body["vehicles_detected"], 0)
        self.assertTrue(FORBIDDEN_V2_KEYS.isdisjoint(body))

    def test_blackout_is_rejected_before_inference(self):
        self.install_model(detection_output({"car": 3}))
        black = Image.new("RGB", (640, 480), (0, 0, 0))
        status, headers, body = self.post_predict(black, headers={"X-Camera-ID": "cam-black"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("X-CV-Reject-Reason"), "blackout_or_fog")
        self.assertEqual(body["traffic_severity"], "UNKNOWN")
        self.assertEqual(body["status"], "degraded")

    def test_stale_frame_is_shed_but_corridor_is_exempt(self):
        self.install_model(detection_output({"car": 1}))
        headers = {
            "X-Camera-ID": "cam-stale",
            "X-Capture-Timestamp": str(int(time.time()) - 600),
        }
        status, resp_headers, body = self.post_predict(noise_image(), headers=headers)
        self.assertEqual(status, 429)
        self.assertEqual(resp_headers.get("X-CV-Reject-Reason"), "stale_frame_dropped")
        self.assertEqual(body["status"], "shed")

        status, _, body = self.post_predict(
            noise_image(), headers={**headers, "X-Corridor": "1"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")

    def test_queue_backpressure_sheds_with_429(self):
        self.install_model(detection_output({"car": 1}))
        previous = server.queue_manager
        server.queue_manager = server.InferenceQueueManager(
            max_queue_depth=0, concurrency_limit=1
        )
        self.addCleanup(setattr, server, "queue_manager", previous)
        status, headers, body = self.post_predict(noise_image(), headers={"X-Camera-ID": "cam-q"})
        self.assertEqual(status, 429)
        self.assertEqual(headers.get("X-CV-Reject-Reason"), "queue_full_backpressure")
        self.assertEqual(body["reason"], "queue_full_backpressure")

    def test_static_frame_is_served_from_cache(self):
        self.install_model(detection_output({"car": 2}))
        headers = {"X-Camera-ID": "cam-cache"}
        first_status, _, first = self.post_predict(noise_image(), headers=headers)
        second_status, second_headers, second = self.post_predict(
            Image.fromarray(np.array(noise_image())), headers=headers
        )
        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertEqual(second_headers.get("X-CV-Cache-Hit"), "1")
        self.assertEqual(second["vehicles_detected"], first["vehicles_detected"])

    def test_multipart_regions_only_mask_the_frame(self):
        self.install_model(detection_output({"car": 1}))
        image = noise_image()
        boundary = "----cvtest"
        regions = [{"region_id": "r1", "polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]}]
        body_bytes = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="frame"; filename="frame.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n"
        ).encode() + jpeg_bytes(image) + (
            f"\r\n--{boundary}\r\n"
            'Content-Disposition: form-data; name="meta"\r\n\r\n'
            + json.dumps({"regions": regions})
            + f"\r\n--{boundary}--\r\n"
        ).encode()
        status, _, body = self.request(
            "/predict",
            data=body_bytes,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "X-Camera-ID": "cam-mp",
            },
            method="POST",
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertNotIn("regions", body)

    def test_static_model_reports_baked_shape_and_ignores_640_header(self):
        self.install_model(detection_output({"car": 1}), shape=(1, 3, 640, 640))
        os.environ["CV_INPUT_RESOLUTION"] = "320"
        status, _, body = self.post_predict(
            noise_image(), headers={"X-Target-Resolution": "320"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["input_resolution"], [640, 640])

    def test_dynamic_model_honours_contract_resolution_header(self):
        self.install_model(detection_output({"car": 1}), shape=(1, 3, -1, -1))
        status, _, body = self.post_predict(
            noise_image(), headers={"X-Target-Resolution": "416"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["input_resolution"], [416, 416])

        status, _, body = self.post_predict(
            noise_image(), headers={"X-Target-Resolution": "640"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["input_resolution"], [DEFAULT_INPUT_RESOLUTION] * 2)


class TestDetectionDecoding(unittest.TestCase):
    def test_coco_layout_maps_the_four_vehicle_classes(self):
        counts, scores, boxes = decode_detections(detection_output({"car": 2, "truck": 1}))
        self.assertEqual(counts, {"motorcycle": 0, "car": 2, "bus": 0, "truck": 1})
        self.assertEqual(len(scores), 3)
        self.assertEqual(len(boxes), 3)

    def test_anchors_first_layout_is_decoded(self):
        output = detection_output({"car": 1}).transpose(0, 2, 1)
        counts, _, _ = decode_detections(output)
        self.assertEqual(counts["car"], 1)

    def test_segmentation_head_is_not_a_serving_contract(self):
        output = np.zeros((1, 42, 10), dtype=np.float32)
        counts, scores, boxes = decode_detections(output)
        self.assertEqual(sum(counts.values()), 0)
        self.assertEqual(scores, [])
        self.assertEqual(boxes, [])

    def test_four_class_vn_layout(self):
        output = np.zeros((1, 8, 10), dtype=np.float32)
        output[0, 0, 0], output[0, 1, 0], output[0, 2, 0], output[0, 3, 0] = 100, 100, 20, 40
        output[0, 4, 0] = 0.9  # motorcycle
        counts, _, _ = decode_detections(output)
        self.assertEqual(counts["motorcycle"], 1)

    def test_detector_coverage_excludes_padding(self):
        boxes = [np.array([320.0, 320.0, 100.0, 100.0])]
        self.assertAlmostEqual(compute_detector_coverage(boxes, 640, 640, 0, 0), 0.024, places=3)
        self.assertAlmostEqual(compute_detector_coverage(boxes, 640, 640, 160, 0), 0.049, places=3)


class TestQualityAndSeverity(unittest.TestCase):
    def test_blur_score_separates_flat_and_textured_frames(self):
        flat = np.full((320, 320), 128, dtype=np.uint8)
        rng = np.random.default_rng(9)
        textured = rng.integers(0, 255, (320, 320), dtype=np.uint8)
        self.assertEqual(compute_blur_score(flat), 1.0)
        self.assertLess(compute_blur_score(textured), 0.5)

    def test_quality_reports_night_and_unassessed_rain(self):
        quality = compute_quality(Image.new("RGB", (320, 320), (10, 10, 10)))
        self.assertTrue(quality["night"])
        self.assertIsNone(quality["rain"])
        self.assertIn("blur", quality)
        self.assertEqual(quality["detector_coverage"], 0.0)

    def test_zero_vehicles_always_unknown(self):
        self.assertEqual(classify_traffic(0, 0.9), ("UNKNOWN", 0.0))

    def test_severity_thresholds(self):
        self.assertEqual(classify_traffic(5, 0.8)[0], "CLEAR")
        self.assertEqual(classify_traffic(9, 0.8)[0], "MODERATE")
        self.assertEqual(classify_traffic(21, 0.8)[0], "HEAVY")
        self.assertEqual(classify_traffic(36, 0.8)[0], "CONGESTED")


class TestResolutionPolicy(unittest.TestCase):
    def setUp(self):
        isolate_input_resolution_env(self)

    def test_default_is_640(self):
        self.assertEqual(resolve_input_resolution(None, None), (640, 640))

    def test_header_cannot_select_640(self):
        self.assertEqual(resolve_input_resolution("640", None), (640, 640))

    def test_env_can_select_640(self):
        self.assertEqual(resolve_input_resolution(None, "640"), (640, 640))

    def test_header_beats_env(self):
        self.assertEqual(resolve_input_resolution("320", "416"), (320, 320))

    def test_static_model_shape_is_used_without_overrides(self):
        self.assertEqual(resolve_input_resolution(None, None, [1, 3, 320, 320]), (320, 320))

    def test_out_of_contract_values_fall_through(self):
        self.assertEqual(resolve_input_resolution("999", "abc", [1, 3, 416, 416]), (416, 416))

    def test_static_feed_resolution_returns_model_shape(self):
        self.assertEqual(resolve_feed_resolution(320, 320, "static", [1, 3, 640, 640]), (640, 640))

    def test_dynamic_feed_resolution_returns_request(self):
        self.assertEqual(resolve_feed_resolution(416, 416, "dynamic", [1, 3, -1, -1]), (416, 416))


class TestModelResolution(unittest.TestCase):
    def test_explicit_path_wins_even_when_missing(self):
        path = resolve_onnx_model_path("/nope/custom.onnx", "/tmp")
        self.assertEqual(path, "/nope/custom.onnx")

    def test_searches_640_export_before_generic(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "yolov8n.onnx"), "wb").write(b"x")
            open(os.path.join(tmp, "yolov8n_640.onnx"), "wb").write(b"x")
            self.assertEqual(
                resolve_onnx_model_path(None, tmp), os.path.join(tmp, "yolov8n_640.onnx")
            )

    def test_search_is_deterministic_for_unconventional_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "yolov8n_b.onnx"), "wb").write(b"x")
            open(os.path.join(tmp, "yolov8n_a.onnx"), "wb").write(b"x")
            self.assertEqual(
                resolve_onnx_model_path(None, tmp), os.path.join(tmp, "yolov8n_a.onnx")
            )


class TestPreprocessing(unittest.TestCase):
    def test_letterbox_preserves_aspect_ratio_and_pads(self):
        image = Image.new("RGB", (800, 400), (255, 0, 0))
        out, scale, pad_x, pad_y = letterbox(image, (640, 640))
        self.assertEqual(out.size, (640, 640))
        self.assertAlmostEqual(scale, 0.8)
        self.assertEqual(pad_x, 0)
        self.assertEqual(pad_y, 160)
        self.assertEqual(out.getpixel((5, 5)), (114, 114, 114))
        self.assertEqual(out.getpixel((320, 320)), (255, 0, 0))

    def test_nms_suppresses_overlapping_boxes(self):
        boxes = np.array([[100, 100, 50, 50], [102, 101, 50, 50], [300, 300, 50, 50]], dtype=float)
        scores = np.array([0.9, 0.8, 0.7])
        keep = nms_cpu(boxes, scores, 0.45)
        self.assertEqual(keep, [0, 2])

    def test_nms_keeps_distinct_boxes(self):
        boxes = np.array([[50, 50, 20, 20], [300, 300, 20, 20]], dtype=float)
        self.assertEqual(nms_cpu(boxes, np.array([0.9, 0.8]), 0.45), [0, 1])

    def test_roi_mask_fills_outside_polygon(self):
        image = Image.new("RGB", (100, 100), (0, 255, 0))
        regions = [{"polygon": [[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5]]}]
        masked = server.apply_roi_mask(image, regions)
        self.assertEqual(masked.getpixel((10, 10)), (0, 255, 0))
        self.assertEqual(masked.getpixel((90, 90)), (114, 114, 114))

    def test_corridor_and_timestamp_parsing(self):
        self.assertTrue(server.is_corridor_request("dien_bien_phu_01", {}))
        self.assertTrue(server.is_corridor_request("cam", {"X-Corridor": "1"}))
        self.assertFalse(server.is_corridor_request("cam-1", {}))
        self.assertAlmostEqual(server.parse_capture_timestamp({"X-Timestamp": "100.5"}), 100.5)
        self.assertIsNone(server.parse_capture_timestamp({"X-Timestamp": "not-a-time"}))


class TestQueueManager(unittest.TestCase):
    def test_backpressure_sheds_non_corridor_and_admits_corridor(self):
        manager = server.InferenceQueueManager(max_queue_depth=1, concurrency_limit=1)
        self.assertTrue(manager.check_admissibility(False)[0])
        self.assertFalse(manager.check_admissibility(False)[0])
        self.assertTrue(manager.check_admissibility(True)[0])
        manager.abort_admission()
        manager.abort_admission()
        manager.abort_admission()

    def test_stats_and_reset(self):
        manager = server.InferenceQueueManager(max_queue_depth=2, concurrency_limit=1)
        manager.check_admissibility(False)
        stats = manager.stats()
        self.assertEqual(stats["queued_inferences"], 1)
        manager.reset()
        self.assertEqual(manager.stats()["total_in_flight"], 0)


class TestFrameDiffGate(unittest.TestCase):
    def test_static_scene_returns_cached_verdict(self):
        gate = server.FrameDiffGate(mae_threshold_pct=2.0, heartbeat=3)
        image = jpeg_bytes(noise_image())
        self.assertEqual(gate.check("cam", image), (False, None))
        gate.record_verdict("cam", {"status": "ok"})
        skip, cached = gate.check("cam", image)
        self.assertTrue(skip)
        self.assertEqual(cached, {"status": "ok"})

    def test_gate_state_is_bounded_by_camera_count(self):
        gate = server.FrameDiffGate(mae_threshold_pct=2.0, heartbeat=3, max_cameras=2)
        image = jpeg_bytes(noise_image())
        for camera_id in ("cam-a", "cam-b", "cam-c"):
            gate.check(camera_id, image)
            gate.record_verdict(camera_id, {"status": "ok", "camera": camera_id})
        self.assertEqual(len(gate._state), 2)
        self.assertNotIn("cam-a", gate._state)
        self.assertIn("cam-c", gate._state)


POLICY_DOCUMENT = {
    "schema_version": 1,
    "policy_version": "unit-policy",
    "default_thresholds": {"clear_max": 8, "moderate_max": 20, "heavy_max": 35},
    "cameras": [
        {
            "camera_id": "cam-listed",
            "thresholds": {"clear_max": 2, "moderate_max": 4, "heavy_max": 6},
        }
    ],
}


class TestCameraPolicyState(unittest.TestCase):
    def setUp(self):
        self._saved = (
            server.camera_policy,
            server.camera_policy_status,
            server.camera_policy_path,
            server.camera_policy_error,
        )
        self.addCleanup(self._restore)
        self._saved_env = os.environ.pop("CV_CAMERA_POLICY", None)
        self.addCleanup(self._restore_env)
        server.camera_policy = None
        server.camera_policy_status = "unconfigured"
        server.camera_policy_path = ""
        server.camera_policy_error = ""

    def _restore(self):
        (
            server.camera_policy,
            server.camera_policy_status,
            server.camera_policy_path,
            server.camera_policy_error,
        ) = self._saved

    def _restore_env(self):
        os.environ.pop("CV_CAMERA_POLICY", None)
        if self._saved_env is not None:
            os.environ["CV_CAMERA_POLICY"] = self._saved_env

    def test_unconfigured_policy_keeps_development_serving(self):
        server.load_camera_policy()
        allowed, thresholds, reason = server.evaluate_camera_policy("any-camera")
        self.assertTrue(allowed)
        self.assertIsNone(thresholds)
        self.assertEqual(reason, "policy_unconfigured")

    def test_configured_policy_allows_only_listed_cameras(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(POLICY_DOCUMENT), encoding="utf-8")
            os.environ["CV_CAMERA_POLICY"] = str(path)
            server.load_camera_policy()
        self.assertEqual(server.camera_policy_status, "loaded")
        allowed, thresholds, reason = server.evaluate_camera_policy("CAM-LISTED")
        self.assertTrue(allowed)
        self.assertEqual(reason, "listed")
        self.assertEqual(thresholds["clear_max"], 2)
        allowed, thresholds, reason = server.evaluate_camera_policy("cam-other")
        self.assertFalse(allowed)
        self.assertIsNone(thresholds)
        self.assertEqual(reason, "camera_not_in_allowlist")

    def test_missing_camera_id_is_refused_under_a_policy(self):
        server.camera_policy = {"policy_version": "p", "cameras": {"cam-listed": {}}}
        server.camera_policy_status = "loaded"
        allowed, _thresholds, reason = server.evaluate_camera_policy("")
        self.assertFalse(allowed)
        self.assertEqual(reason, "camera_id_required")

    def test_broken_policy_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text("{not json", encoding="utf-8")
            os.environ["CV_CAMERA_POLICY"] = str(path)
            server.load_camera_policy()
        self.assertEqual(server.camera_policy_status, "error")
        allowed, _thresholds, reason = server.evaluate_camera_policy("cam-listed")
        self.assertFalse(allowed)
        self.assertEqual(reason, "camera_policy_error")

    def test_policy_file_with_wrong_threshold_order_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            document = json.loads(json.dumps(POLICY_DOCUMENT))
            document["default_thresholds"] = {
                "clear_max": 30,
                "moderate_max": 10,
                "heavy_max": 5,
            }
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            os.environ["CV_CAMERA_POLICY"] = str(path)
            server.load_camera_policy()
        self.assertEqual(server.camera_policy_status, "error")

    def test_per_camera_thresholds_change_severity(self):
        thresholds = {"clear_max": 2, "moderate_max": 4, "heavy_max": 6}
        self.assertEqual(server.classify_traffic(3, 0.8, thresholds)[0], "MODERATE")
        self.assertEqual(server.classify_traffic(8, 0.8, thresholds)[0], "CONGESTED")
        self.assertEqual(server.classify_traffic(3, 0.8)[0], "CLEAR")

    def test_require_policy_refuses_to_start_unconfigured(self):
        self.addCleanup(server.__dict__.__setitem__, "CV_REQUIRE_POLICY", server.CV_REQUIRE_POLICY)
        server.CV_REQUIRE_POLICY = True
        with self.assertRaises(SystemExit) as ctx:
            server.load_camera_policy()
        self.assertIn("CV_REQUIRE_POLICY", str(ctx.exception))
        self.assertEqual(server.camera_policy_status, "unconfigured")

    def test_require_policy_refuses_to_start_on_a_broken_policy(self):
        self.addCleanup(server.__dict__.__setitem__, "CV_REQUIRE_POLICY", server.CV_REQUIRE_POLICY)
        server.CV_REQUIRE_POLICY = True
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text("{not json", encoding="utf-8")
            os.environ["CV_CAMERA_POLICY"] = str(path)
            with self.assertRaises(SystemExit):
                server.load_camera_policy()
        self.assertEqual(server.camera_policy_status, "error")

    def test_require_policy_default_is_off_for_development(self):
        self.addCleanup(server.__dict__.__setitem__, "CV_REQUIRE_POLICY", server.CV_REQUIRE_POLICY)
        server.CV_REQUIRE_POLICY = False
        server.load_camera_policy()
        allowed, _thresholds, reason = server.evaluate_camera_policy("any-camera")
        self.assertTrue(allowed)
        self.assertEqual(reason, "policy_unconfigured")


class TestCameraPolicyServing(unittest.TestCase):
    """HTTP-level checks for the allowlist, on a dedicated server instance."""

    @classmethod
    def setUpClass(cls):
        cls.httpd = CVServer(("127.0.0.1", 0), CVRequestHandler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self._saved_policy = (
            server.camera_policy,
            server.camera_policy_status,
            server.camera_policy_path,
            server.camera_policy_error,
        )
        self.addCleanup(self._restore_policy)
        self._saved_model = (
            server.compiled_model,
            server.resolution_mode,
            server.compiled_input_shape,
            server.loaded_model_file,
        )
        self.addCleanup(self._restore_model)
        server.camera_policy = {
            "policy_version": "unit-policy",
            "cameras": {
                "cam-listed": {
                    "camera_id": "cam-listed",
                    "thresholds": {"clear_max": 2, "moderate_max": 4, "heavy_max": 6},
                }
            },
        }
        server.camera_policy_status = "loaded"
        server.camera_policy_path = "unit"

    def _restore_policy(self):
        (
            server.camera_policy,
            server.camera_policy_status,
            server.camera_policy_path,
            server.camera_policy_error,
        ) = self._saved_policy

    def _restore_model(self):
        (
            server.compiled_model,
            server.resolution_mode,
            server.compiled_input_shape,
            server.loaded_model_file,
        ) = self._saved_model

    def install_model(self, output, shape=(1, 3, 640, 640)):
        server.compiled_model = FakeModel(output, shape=shape)
        server.compiled_input_shape = list(shape)
        server.resolution_mode = server.compiled_model.resolution_mode
        server.loaded_model_file = "/app/models/yolov8n_640.onnx"

    def request(self, path, data=None, headers=None, method="GET"):
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=headers or {}, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=10.0) as resp:
                return resp.status, dict(resp.headers), json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8")
            try:
                payload = json.loads(body)
            except json.JSONDecodeError:
                payload = {"raw": body}
            return exc.code, dict(exc.headers), payload

    def post_predict(self, image, headers=None):
        return self.request(
            "/predict",
            data=jpeg_bytes(image),
            headers={"Content-Type": "application/octet-stream", **(headers or {})},
            method="POST",
        )

    def test_unlisted_camera_returns_unknown_without_running_inference(self):
        # A policy reject must happen before the graph executes: the model raises
        # if anyone creates an inference request, so a passing test proves the
        # engine never reached ONNX Runtime for this frame.
        self.install_model(ExplodingModel())
        status, headers, payload = self.post_predict(
            noise_image(), headers={"X-Camera-ID": "cam-unlisted"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["traffic_severity"], "UNKNOWN")
        self.assertEqual(payload["reason"], "camera_not_in_allowlist")
        self.assertEqual(payload["vehicles_detected"], 0)
        self.assertEqual(headers.get("X-CV-Reject-Reason"), "camera_not_in_allowlist")
        for key in FORBIDDEN_V2_KEYS:
            self.assertNotIn(key, payload)

    def test_listed_camera_uses_its_own_thresholds(self):
        self.install_model(detection_output({"car": 3}))
        status, _headers, payload = self.post_predict(
            noise_image(), headers={"X-Camera-ID": "cam-listed"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["traffic_severity"], "MODERATE")
        self.assertEqual(payload["vehicles_detected"], 3)

    def test_missing_camera_id_is_unknown_under_a_policy(self):
        self.install_model(detection_output({"car": 3}))
        status, _headers, payload = self.post_predict(noise_image())
        self.assertEqual(status, 200)
        self.assertEqual(payload["traffic_severity"], "UNKNOWN")
        self.assertEqual(payload["reason"], "camera_id_required")

    def test_info_reports_policy_state(self):
        status, _headers, payload = self.request("/info")
        self.assertEqual(status, 200)
        self.assertEqual(payload["camera_policy_status"], "loaded")
        self.assertEqual(payload["policy_version"], "unit-policy")
        self.assertEqual(payload["cameras_allowlisted"], 1)

    def test_every_response_states_the_policy_that_answered(self):
        self.install_model(detection_output({"car": 3}))
        for headers, expected_reason in (
            ({"X-Camera-ID": "cam-listed"}, None),
            ({"X-Camera-ID": "cam-unlisted"}, "camera_not_in_allowlist"),
        ):
            status, _headers, payload = self.post_predict(noise_image(), headers=headers)
            self.assertEqual(status, 200)
            self.assertEqual(payload["policy_version"], "unit-policy")
            self.assertEqual(payload["camera_policy_status"], "loaded")
            self.assertEqual(payload.get("reason"), expected_reason)

    def test_standby_response_carries_policy_state(self):
        server.compiled_model = None
        status, _headers, payload = self.post_predict(
            noise_image(), headers={"X-Camera-ID": "cam-listed"}
        )
        self.assertEqual(status, 503)
        self.assertEqual(payload["policy_version"], "unit-policy")
        self.assertEqual(payload["camera_policy_status"], "loaded")

    def test_health_reports_a_broken_policy_as_degraded(self):
        server.compiled_model = None
        server.camera_policy = None
        server.camera_policy_status = "error"
        server.camera_policy_error = "policy document must be a mapping"
        self.addCleanup(server.__dict__.__setitem__, "camera_policy_error", "")
        status, _headers, payload = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "degraded")
        self.assertEqual(payload["camera_policy_status"], "error")
        self.assertIn("mapping", payload["error"])
        self.assertIsNone(payload["policy_version"])
        self.assertEqual(payload["cameras_allowlisted"], 0)

    def test_health_is_healthy_when_policy_loaded(self):
        server.compiled_model = None
        status, _headers, payload = self.request("/health")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "healthy")
        self.assertEqual(payload["camera_policy_status"], "loaded")
        self.assertEqual(payload["policy_version"], "unit-policy")
        self.assertIsNone(payload["error"])


if __name__ == "__main__":
    unittest.main()
