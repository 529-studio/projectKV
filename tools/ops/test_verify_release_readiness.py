#!/usr/bin/env python3
"""
Unit tests for tools/ops/verify_release_readiness.py (Issue #581 Track 1).

Coverage:
  - OpenMetrics exposition parsing (labels, +Inf buckets, malformed lines).
  - Dashboard metric parity against the real Grafana JSON.
  - Percentile / latency-summary math.
  - Genuine frame loading and JPEG dimension parsing against committed frames.
  - End-to-end probing against live local HTTP test servers, including a
    standby CV engine that must be reported as 503/no_model, bearer token
    forwarding, Prometheus querying, and the staging loopback guard.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import verify_release_readiness as vrr  # noqa: E402


EXPECTED_DASHBOARD_METRICS = {
    "warded_corridor_active_count",
    "warded_camera_offline_count",
    "warded_uptime_seconds",
    "warded_ingest_queue_depth",
    "warded_cv_inference_latency_ms",
    "warded_litestream_lag_seconds",
    "warded_http_requests_total",
    "warded_http_request_duration_seconds_bucket",
}


# ---------------------------------------------------------------------------
# Live test server scaffolding
# ---------------------------------------------------------------------------


def backend_metrics_text() -> str:
    """Build a realistic backend exposition covering every dashboard metric."""
    required = vrr.dashboard_required_metrics(vrr.load_dashboard())
    lines: List[str] = []
    for name in required:
        if name == "warded_http_requests_total":
            lines.append(f"# HELP {name} Total HTTP requests handled")
            lines.append(f"# TYPE {name} counter")
            lines.append(f'{name}{{method="GET",path="/api/x",status="200"}} 5')
        elif name == "warded_http_request_duration_seconds_bucket":
            lines.append(
                "# HELP warded_http_request_duration_seconds HTTP request latency distributions"
            )
            lines.append("# TYPE warded_http_request_duration_seconds histogram")
            lines.append(f'{name}{{le="0.25"}} 3')
            lines.append(f'{name}{{le="+Inf"}} 5')
            lines.append("warded_http_request_duration_seconds_sum 0.5")
            lines.append("warded_http_request_duration_seconds_count 5")
        else:
            lines.append(f"# HELP {name} test exposition")
            lines.append(f"# TYPE {name} gauge")
            lines.append(f"{name} 1")
    return "\n".join(lines) + "\n"


def cv_metrics_text() -> str:
    lines: List[str] = []
    for name in vrr.CV_EXPECTED_METRICS:
        metric_type = "counter" if name.endswith("_total") else "gauge"
        lines.append(f"# HELP {name} test exposition")
        lines.append(f"# TYPE {name} {metric_type}")
        lines.append(f"{name} 0")
    return "\n".join(lines) + "\n"


@dataclass
class FakeService:
    role: str
    mode: str = "healthy"
    expected_token: str = "test-token-value"
    requests: List[Dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, method: str, path: str, headers: Any) -> None:
        with self.lock:
            self.requests.append(
                {
                    "method": method,
                    "path": path,
                    "headers": {k.lower(): v for k, v in headers.items()},
                }
            )


def make_handler(service: FakeService):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002 - stdlib signature
            return

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str = "application/json",
            extra_headers: Dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 - stdlib signature
            service.record("GET", self.path, self.headers)
            if service.role == "prometheus" and self.path.startswith("/api/v1/query"):
                result = []
                if service.mode == "with_series":
                    result = [{"metric": {"__name__": "up"}, "value": [0, "1"]}]
                payload = {"status": "success", "data": {"resultType": "vector", "result": result}}
                self._send(200, json.dumps(payload).encode("utf-8"))
                return
            if service.role == "backend" and self.path == "/metrics":
                authorization = self.headers.get("Authorization", "")
                if (
                    service.mode == "auth_required"
                    and authorization != f"Bearer {service.expected_token}"
                ):
                    self._send(403, json.dumps({"error": "forbidden"}).encode("utf-8"))
                    return
                if service.mode == "empty_metrics":
                    body = b""
                elif service.mode == "partial_metrics":
                    subset = vrr.dashboard_required_metrics(vrr.load_dashboard())[:2]
                    body = "".join(
                        f"# TYPE {name} gauge\n{name} 1\n" for name in subset
                    ).encode("utf-8")
                else:
                    body = backend_metrics_text().encode("utf-8")
                self._send(
                    200,
                    body,
                    "text/plain; version=0.0.4; charset=utf-8",
                )
                return
            if service.role == "cv":
                if self.path in ("/healthz", "/health"):
                    payload = {
                        "status": "healthy",
                        "service": "cv-engine",
                        "backend": "ort",
                        "model_loaded": service.mode != "standby",
                        "camera_policy_status": "unconfigured",
                        "policy_version": None,
                        "cameras_allowlisted": 0,
                        "error": None,
                    }
                    self._send(200, json.dumps(payload).encode("utf-8"))
                    return
                if self.path == "/metrics":
                    self._send(
                        200,
                        cv_metrics_text().encode("utf-8"),
                        "text/plain; version=0.0.4; charset=utf-8",
                    )
                    return
            self._send(404, json.dumps({"error": "not found"}).encode("utf-8"))

        def do_POST(self):  # noqa: N802 - stdlib signature
            service.record("POST", self.path, self.headers)
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            if service.role == "cv" and self.path == "/predict":
                if not body.startswith(b"\xff\xd8\xff"):
                    self._send(400, json.dumps({"error": "not a jpeg"}).encode("utf-8"))
                    return
                if service.mode == "standby":
                    payload = {
                        "schema_version": 2,
                        "status": "standby",
                        "reason": "no_model",
                        "latency_ms": 0.5,
                    }
                    self._send(
                        503,
                        json.dumps(payload).encode("utf-8"),
                        extra_headers={"X-CV-Reject-Reason": "no_model"},
                    )
                    return
                payload = {
                    "schema_version": 2,
                    "status": "ok",
                    "model": "yolov8n_640",
                    "traffic_severity": "UNKNOWN",
                    "latency_ms": 1.5,
                }
                self._send(200, json.dumps(payload).encode("utf-8"))
                return
            self._send(404, json.dumps({"error": "not found"}).encode("utf-8"))

    return Handler


@contextlib.contextmanager
def serve(service: FakeService):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[0], server.server_address[1]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def parse_utc(timestamp: str) -> datetime:
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise AssertionError(f"timestamp lacks UTC offset: {timestamp}")
    return parsed.astimezone(timezone.utc)


def load_probe_for_outcomes(outcomes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Run the real load aggregation with deterministic per-request outcomes."""
    frames = [{"name": "frame_0.jpg", "camera_id": "camera-0"}]

    def predict_once(predict_url, frame, index, timeout):
        outcome = outcomes[index]
        response_status = outcome["response_status"]
        return {
            "index": index,
            "camera_id": frame["camera_id"],
            "frame": frame["name"],
            "http_status": outcome["http_status"],
            "latency_ms": outcome["latency_ms"],
            "reject_reason": None,
            "cache_hit": False,
            "response_status": response_status,
            "response_reason": None if response_status == "ok" else "request_failed",
            "schema_version": 2 if response_status == "ok" else None,
            "model": "yolov8n_640" if response_status == "ok" else None,
            "traffic_severity": "UNKNOWN" if response_status == "ok" else None,
            "engine_latency_ms": outcome["latency_ms"],
            "error": None,
        }

    with mock.patch.object(vrr, "_predict_once", side_effect=predict_once):
        return vrr.run_load_probe(
            cv_url="http://cv-engine.test",
            frames=frames,
            requests_count=len(outcomes),
            concurrency=min(4, len(outcomes)),
            timeout=1.0,
        )


def evaluate_load_probe(load_probe: Dict[str, Any], **overrides) -> Dict[str, Any]:
    """Evaluate one load summary against otherwise healthy probe measurements."""
    required = vrr.dashboard_required_metrics(vrr.load_dashboard())
    inputs = {
        "environment": "local_process",
        "backend_url": "http://backend.test",
        "cv_url": "http://cv-engine.test",
        "backend_metrics": {
            "http_status": 200,
            "sample_count": len(required),
            "error": None,
        },
        "backend_parity": vrr.dashboard_metric_parity(required, required),
        "cv_health": {
            "http_status": 200,
            "payload": {"model_loaded": True, "camera_policy_status": "configured"},
        },
        "cv_metrics": {"http_status": 200},
        "cv_parity": {"complete": True, "missing": []},
        "load_probe": load_probe,
        "prometheus": None,
    }
    inputs.update(overrides)
    return vrr.evaluate_readiness(**inputs)


def successful_outcome(latency_ms: float = 100.0) -> Dict[str, Any]:
    return {"http_status": 200, "response_status": "ok", "latency_ms": latency_ms}


def failed_outcome(latency_ms: float = 400.0) -> Dict[str, Any]:
    return {"http_status": 500, "response_status": "error", "latency_ms": latency_ms}


# ---------------------------------------------------------------------------
# OpenMetrics parsing
# ---------------------------------------------------------------------------


class TestOpenMetricsParsing(unittest.TestCase):
    def test_parses_gauges_counters_labels_and_buckets(self):
        text = "\n".join(
            [
                "# HELP warded_uptime_seconds Process uptime in seconds",
                "# TYPE warded_uptime_seconds gauge",
                "warded_uptime_seconds 123.5",
                "# TYPE warded_http_requests_total counter",
                'warded_http_requests_total{method="GET",path="/api/health",status="200"} 7',
                'warded_http_request_duration_seconds_bucket{le="+Inf"} 5',
                "# EOF",
            ]
        )
        samples = vrr.parse_open_metrics(text)
        self.assertEqual(vrr.metric_names(samples), {
            "warded_uptime_seconds",
            "warded_http_requests_total",
            "warded_http_request_duration_seconds_bucket",
        })
        self.assertEqual(samples["warded_uptime_seconds"][0].value, 123.5)
        counter = samples["warded_http_requests_total"][0]
        self.assertEqual(counter.labels["method"], "GET")
        self.assertEqual(counter.labels["status"], "200")
        bucket = samples["warded_http_request_duration_seconds_bucket"][0]
        self.assertEqual(bucket.labels["le"], "+Inf")
        self.assertEqual(bucket.value, 5.0)

    def test_parses_optional_timestamp_and_escaped_labels(self):
        text = 'cv_queue_processed_total{note="quote\\"slash\\\\"} 12 1700000000\n'
        samples = vrr.parse_open_metrics(text)
        sample = samples["cv_queue_processed_total"][0]
        self.assertEqual(sample.value, 12.0)
        self.assertEqual(sample.labels["note"], 'quote"slash\\')

    def test_ignores_comments_and_blank_lines(self):
        samples = vrr.parse_open_metrics("\n# HELP x y\n\n# TYPE x gauge\nx 1\n")
        self.assertEqual(samples["x"][0].value, 1.0)

    def test_rejects_malformed_sample_line(self):
        with self.assertRaises(ValueError):
            vrr.parse_open_metrics("this is not a metric line\n")

    def test_rejects_non_numeric_value(self):
        with self.assertRaises(ValueError):
            vrr.parse_open_metrics("warded_uptime_seconds not_a_number\n")


# ---------------------------------------------------------------------------
# Dashboard parity
# ---------------------------------------------------------------------------


class TestDashboardParity(unittest.TestCase):
    def test_real_dashboard_requires_exactly_eight_metrics(self):
        required = vrr.dashboard_required_metrics(vrr.load_dashboard())
        self.assertEqual(len(required), 8)
        self.assertEqual(set(required), EXPECTED_DASHBOARD_METRICS)

    def test_parity_detects_missing_histogram_bucket(self):
        required = vrr.dashboard_required_metrics(vrr.load_dashboard())
        present = {name for name in required if name != "warded_http_request_duration_seconds_bucket"}
        parity = vrr.dashboard_metric_parity(required, present)
        self.assertFalse(parity["complete"])
        self.assertEqual(parity["missing"], ["warded_http_request_duration_seconds_bucket"])

    def test_histogram_family_satisfies_bare_base_name(self):
        parity = vrr.dashboard_metric_parity(
            ["warded_http_request_duration_seconds"],
            {"warded_http_request_duration_seconds_bucket"},
        )
        self.assertTrue(parity["complete"])

    def test_extract_promql_ignores_functions_and_keywords(self):
        expr = (
            "histogram_quantile(0.95, sum by (le) "
            "(rate(warded_http_request_duration_seconds_bucket[5m])))"
        )
        self.assertEqual(
            vrr.extract_promql_metrics(expr),
            ["warded_http_request_duration_seconds_bucket"],
        )
        self.assertEqual(vrr.extract_promql_metrics("sum by (status, method) (rate(x[5m]))"), [])


# ---------------------------------------------------------------------------
# Percentile math
# ---------------------------------------------------------------------------


class TestPercentileMath(unittest.TestCase):
    def test_linear_interpolation_on_full_range(self):
        values = list(range(1, 101))
        self.assertAlmostEqual(vrr.percentile(values, 0), 1.0, places=6)
        self.assertAlmostEqual(vrr.percentile(values, 50), 50.5, places=6)
        self.assertAlmostEqual(vrr.percentile(values, 90), 90.1, places=6)
        self.assertAlmostEqual(vrr.percentile(values, 95), 95.05, places=6)
        self.assertAlmostEqual(vrr.percentile(values, 99), 99.01, places=6)
        self.assertAlmostEqual(vrr.percentile(values, 100), 100.0, places=6)

    def test_odd_length_median_is_an_observed_value(self):
        self.assertAlmostEqual(vrr.percentile([10, 20, 30], 50), 20.0, places=6)

    def test_single_value_and_empty_series(self):
        self.assertEqual(vrr.percentile([42.0], 95), 42.0)
        self.assertIsNone(vrr.percentile([], 95))

    def test_out_of_range_percentile_rejected(self):
        with self.assertRaises(ValueError):
            vrr.percentile([1, 2, 3], 101)

    def test_latency_summary_fields(self):
        summary = vrr.latency_summary([10.0, 20.0, 30.0, 40.0])
        self.assertEqual(summary["sample_count"], 4)
        self.assertEqual(summary["min"], 10.0)
        self.assertEqual(summary["max"], 40.0)
        self.assertEqual(summary["mean"], 25.0)
        self.assertAlmostEqual(summary["p50"], 25.0, places=6)
        self.assertAlmostEqual(summary["p90"], 37.0, places=6)
        self.assertAlmostEqual(summary["p95"], 38.5, places=6)
        self.assertAlmostEqual(summary["p99"], 39.7, places=6)
        self.assertIsNone(vrr.latency_summary([])["p50"])


# ---------------------------------------------------------------------------
# Genuine frames
# ---------------------------------------------------------------------------


class TestFrames(unittest.TestCase):
    def test_real_committed_frames_load_with_dimensions(self):
        frames = vrr.load_frames(vrr.resolve_path(vrr.DEFAULT_FRAMES_DIR))
        self.assertGreaterEqual(len(frames), 1)
        for frame in frames:
            self.assertTrue(frame["bytes"].startswith(b"\xff\xd8\xff"))
            self.assertGreater(frame["width"], 0)
            self.assertGreater(frame["height"], 0)
            self.assertEqual(len(frame["sha256"]), 64)
        first = frames[0]
        self.assertEqual((first["width"], first["height"]), (512, 288))

    def test_non_jpeg_payload_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "frame_fake.jpg"
            bad.write_bytes(b"\x89PNG\r\n\x1a\nnot-a-jpeg")
            with self.assertRaises(ValueError):
                vrr.load_frames(Path(tmp))

    def test_fixtures_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixtures = Path(tmp) / "fixtures"
            fixtures.mkdir()
            real = vrr.resolve_path(vrr.DEFAULT_FRAMES_DIR)
            source = sorted(real.glob("frame_*.jpg"))[0]
            shutil.copyfile(source, fixtures / source.name)
            with self.assertRaises(ValueError):
                vrr.load_frames(fixtures)

    def test_empty_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                vrr.load_frames(Path(tmp))


# ---------------------------------------------------------------------------
# CLI contract
# ---------------------------------------------------------------------------


class TestCli(unittest.TestCase):
    def test_defaults_match_issue_contract(self):
        with mock.patch.dict(os.environ, {"METRICS_BEARER_TOKEN": ""}):
            args = vrr.parse_args([])
        self.assertEqual(args.backend_url, "http://127.0.0.1:3000")
        self.assertEqual(args.cv_url, "http://127.0.0.1:8000")
        self.assertIsNone(args.prometheus_url)
        self.assertEqual(args.bearer_token, "")
        self.assertEqual(args.frames_dir, "docs/proofs/s12_t3")
        self.assertEqual(args.concurrency, 10)
        self.assertEqual(args.requests, 30)
        self.assertEqual(args.environment, "local_process")
        self.assertEqual(args.min_success_ratio, 0.95)
        self.assertIsNone(args.output_json)

    def test_bearer_token_defaults_to_environment(self):
        with mock.patch.dict(os.environ, {"METRICS_BEARER_TOKEN": "env-token"}):
            args = vrr.parse_args([])
        self.assertEqual(args.bearer_token, "env-token")

    def test_environment_choice_is_enforced(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                vrr.parse_args(["--environment", "production"])

    def test_probe_version_reflects_new_readiness_contract(self):
        self.assertEqual(vrr.PROBE_VERSION, "1.1.0")

    def test_invalid_min_success_ratio_returns_exit_code_2(self):
        for value in ("0", "1.5", "-0.1"):
            with self.subTest(value=value):
                with mock.patch("sys.stderr", new_callable=io.StringIO):
                    code = vrr.main(["--min-success-ratio", value])
                self.assertEqual(code, 2)

    def test_invalid_min_success_ratio_on_config_raises_value_error(self):
        with self.assertRaises(ValueError):
            vrr.run_probe(vrr.ProbeConfig(min_success_ratio=0.0))


# ---------------------------------------------------------------------------
# Readiness evaluation (ratio thresholds and latency isolation)
# ---------------------------------------------------------------------------


class TestReadinessEvaluation(unittest.TestCase):
    def test_one_success_out_of_thirty_fails_success_ratio(self):
        load = load_probe_for_outcomes(
            [successful_outcome(latency_ms=120.0)] + [failed_outcome()] * 29
        )
        self.assertEqual(load["requests"], 30)
        self.assertEqual(load["ok_responses"], 1)
        self.assertEqual(load["success_ratio"], 0.0333)

        readiness = evaluate_load_probe(load)
        self.assertEqual(readiness["status"], "not_ready")
        self.assertIn("predict_success_ratio", readiness["failed_checks"])
        # The legacy "at least one success" signal still holds on its own.
        self.assertNotIn("predict_ok_responses", readiness["failed_checks"])
        check = next(
            item for item in readiness["checks"] if item["name"] == "predict_success_ratio"
        )
        self.assertIn("1/30", check["detail"])
        self.assertIn("threshold=0.95", check["detail"])

    def test_success_ratio_passes_and_p95_ignores_failed_responses(self):
        all_ok = load_probe_for_outcomes([successful_outcome()] * 30)
        self.assertEqual(all_ok["success_ratio"], 1.0)
        readiness = evaluate_load_probe(all_ok)
        self.assertEqual(readiness["status"], "ready", readiness)
        ratio_check = next(
            item for item in readiness["checks"] if item["name"] == "predict_success_ratio"
        )
        self.assertTrue(ratio_check["ok"])
        self.assertIn("30/30", ratio_check["detail"])

        mixed = load_probe_for_outcomes([successful_outcome()] * 29 + [failed_outcome(400.0)])
        self.assertEqual(mixed["requests"], 30)
        self.assertEqual(mixed["success_ratio"], 0.9667)
        self.assertEqual(
            mixed["latency_ms"]["sample_count"],
            30,
            "the all-response summary must keep counting failed responses",
        )
        self.assertEqual(
            mixed["latency_ms"]["max"],
            400.0,
            "the failed response must remain visible in the all-response diagnostics",
        )
        self.assertGreater(
            mixed["latency_ms"]["p99"],
            mixed["ok_latency_ms"]["p99"],
            "the slow failed response must lift only the all-response tail",
        )
        self.assertEqual(mixed["ok_latency_ms"]["sample_count"], 29)
        self.assertEqual(mixed["ok_latency_ms"]["p95"], 100.0)

        readiness = evaluate_load_probe(mixed)
        self.assertEqual(readiness["status"], "ready", readiness)
        p95_check = next(
            item
            for item in readiness["checks"]
            if item["name"] == "predict_p95_latency_under_250ms"
        )
        self.assertTrue(
            p95_check["ok"],
            "a slow failed response must not push the ok-only p95 over the SLO",
        )
        self.assertIn("p95=100.0", p95_check["detail"])

    def test_incomplete_dashboard_parity_does_not_gate_evaluation(self):
        required = vrr.dashboard_required_metrics(vrr.load_dashboard())
        present = [name for name in required if name != "warded_litestream_lag_seconds"]
        parity = vrr.dashboard_metric_parity(required, present)
        self.assertFalse(parity["complete"])

        load = load_probe_for_outcomes([successful_outcome()] * 30)
        readiness = evaluate_load_probe(load, backend_parity=parity)
        self.assertEqual(readiness["status"], "ready", readiness)
        self.assertNotIn("backend_dashboard_metrics_complete", readiness["failed_checks"])
        self.assertNotIn("backend_dashboard_metric_count", readiness["failed_checks"])

    def test_custom_success_ratio_threshold_is_enforced(self):
        load = load_probe_for_outcomes([successful_outcome()] * 9 + [failed_outcome()])
        self.assertEqual(load["success_ratio"], 0.9)
        default_readiness = evaluate_load_probe(load)
        self.assertEqual(default_readiness["status"], "not_ready")
        relaxed = evaluate_load_probe(load, min_success_ratio=0.9)
        self.assertEqual(relaxed["status"], "ready", relaxed)


# ---------------------------------------------------------------------------
# Live HTTP probing
# ---------------------------------------------------------------------------


class TestLiveProbe(unittest.TestCase):
    def probe(self, backend_url: str, cv_url: str, **overrides) -> Dict[str, Any]:
        config = vrr.ProbeConfig(
            backend_url=backend_url,
            cv_url=cv_url,
            requests=overrides.pop("requests", 4),
            concurrency=overrides.pop("concurrency", 2),
            timeout=overrides.pop("timeout", 5.0),
            **overrides,
        )
        return vrr.run_probe(config)

    def test_healthy_stack_reports_ready_with_real_frames(self):
        backend = FakeService("backend")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url)

        self.assertEqual(report["readiness"]["status"], "ready", report["readiness"])
        self.assertTrue(report["backend"]["dashboard_parity"]["complete"])
        self.assertEqual(len(report["backend"]["dashboard_parity"]["required"]), 8)
        contract = report["dashboard_contract"]
        self.assertTrue(contract["complete"])
        self.assertEqual(contract["required"], report["backend"]["dashboard_parity"]["required"])
        self.assertFalse(contract["used_for_readiness"])
        self.assertTrue(report["cv_engine"]["metric_parity"]["complete"])
        self.assertGreaterEqual(report["backend"]["metrics"]["sample_count"], 8)
        self.assertGreaterEqual(len(report["frames"]), 1)

        load = report["load_probe"]
        self.assertEqual(load["status_codes"], {"200": 4})
        self.assertEqual(load["ok_responses"], 4)
        self.assertEqual(load["success_ratio"], 1.0)
        self.assertEqual(load["reject_reason_counts"], {})
        self.assertEqual(load["schema_versions"], ["2"])
        self.assertGreater(load["latency_ms"]["p50"], 0)
        self.assertGreaterEqual(load["latency_ms"]["p99"], load["latency_ms"]["p95"])
        self.assertGreaterEqual(load["ok_latency_ms"]["sample_count"], 1)
        self.assertGreaterEqual(load["latency_ms"]["p99"], load["ok_latency_ms"]["p99"])

        self.assertEqual(report["environment"], "local_process")
        self.assertIn("not a staging deployment", report["environment_scope"])
        window_start = parse_utc(report["window"]["start"])
        window_end = parse_utc(report["window"]["end"])
        generated_at = parse_utc(report["generated_at"])
        self.assertLessEqual(window_start, window_end)
        self.assertGreaterEqual(generated_at, window_end)

        serialized = json.dumps(report).lower()
        for token in ("synthetic", "simulated", "mock", "dummy", "fixture"):
            self.assertNotIn(token, serialized)

        self.assertTrue(all(item["method"] == "POST" for item in cv.requests if item["path"] == "/predict"))
        self.assertEqual(sum(1 for item in cv.requests if item["path"] == "/predict"), 4)

    def test_standby_cv_engine_is_reported_honestly(self):
        backend = FakeService("backend")
        cv = FakeService("cv", mode="standby")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url)

        load = report["load_probe"]
        self.assertEqual(load["status_codes"], {"503": 4})
        self.assertEqual(load["reject_reason_counts"], {"no_model": 4})
        self.assertEqual(load["response_status_counts"], {"standby": 4})
        self.assertEqual(load["ok_responses"], 0)
        self.assertEqual(load["success_ratio"], 0.0)
        self.assertIsNone(load["ok_latency_ms"]["p95"])

        self.assertEqual(report["readiness"]["status"], "not_ready")
        self.assertIn("cv_model_loaded", report["readiness"]["failed_checks"])
        self.assertIn("predict_ok_responses", report["readiness"]["failed_checks"])
        self.assertIn("predict_success_ratio", report["readiness"]["failed_checks"])
        cv_model_check = next(
            check
            for check in report["readiness"]["checks"]
            if check["name"] == "cv_model_loaded"
        )
        self.assertIn("False", cv_model_check["detail"])
        latency_check = next(
            check
            for check in report["readiness"]["checks"]
            if check["name"] == "predict_p95_latency_under_250ms"
        )
        self.assertIsNone(latency_check["ok"], "SLO check must be skipped without a real inference")

        health = report["cv_engine"]["healthz"]
        self.assertEqual(health["http_status"], 200)
        self.assertFalse(health["payload"]["model_loaded"])

    def test_bearer_token_is_forwarded_to_backend_metrics(self):
        backend = FakeService("backend", mode="auth_required")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url, bearer_token="test-token-value")

        self.assertEqual(report["backend"]["metrics"]["http_status"], 200)
        self.assertEqual(report["readiness"]["status"], "ready")
        auth_headers = [r["headers"].get("authorization") for r in backend.requests]
        self.assertTrue(all(h == "Bearer test-token-value" for h in auth_headers))
        cv_auth_headers = [r["headers"].get("authorization") for r in cv.requests]
        self.assertTrue(
            all(h is None for h in cv_auth_headers),
            "METRICS_BEARER_TOKEN must stay scoped to the backend /metrics gate",
        )
        self.assertTrue(report["provenance"]["bearer_token_configured"])
        self.assertNotIn("test-token-value", json.dumps(report), "token must never be recorded")

    def test_missing_bearer_token_surfaces_403(self):
        backend = FakeService("backend", mode="auth_required")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url)

        self.assertEqual(report["backend"]["metrics"]["http_status"], 403)
        self.assertEqual(
            set(report["backend"]["dashboard_parity"]["missing"]),
            EXPECTED_DASHBOARD_METRICS,
        )
        self.assertEqual(
            set(report["dashboard_contract"]["missing"]),
            EXPECTED_DASHBOARD_METRICS,
        )
        self.assertFalse(report["dashboard_contract"]["used_for_readiness"])
        self.assertIn("backend_metrics_reachable", report["readiness"]["failed_checks"])
        self.assertIn("backend_metrics_nonempty", report["readiness"]["failed_checks"])
        self.assertEqual(report["readiness"]["status"], "not_ready")

    def test_staging_claim_rejected_on_loopback_targets(self):
        backend = FakeService("backend")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url, environment="staging")

        self.assertEqual(report["environment"], "staging")
        self.assertIn("staging_targets_not_loopback", report["readiness"]["failed_checks"])
        self.assertEqual(report["readiness"]["status"], "not_ready")

    def test_prometheus_empty_result_is_not_ok_and_blocks_readiness(self):
        backend = FakeService("backend")
        cv = FakeService("cv")
        prometheus = FakeService("prometheus")
        with serve(backend) as backend_url, serve(cv) as cv_url, serve(prometheus) as prom_url:
            report = self.probe(backend_url, cv_url, prometheus_url=prom_url)

        self.assertIsNotNone(report["prometheus"])
        self.assertFalse(report["prometheus"]["ok"])
        self.assertEqual(len(report["prometheus"]["queries"]), len(vrr.PROMETHEUS_PROBE_EXPRESSIONS))
        for query in report["prometheus"]["queries"]:
            self.assertEqual(query["http_status"], 200)
            self.assertEqual(query["series_count"], 0)
            self.assertEqual(query["error"], "no series returned")
            self.assertFalse(query["ok"])
        self.assertEqual(report["readiness"]["status"], "not_ready")
        self.assertIn("prometheus_series_present", report["readiness"]["failed_checks"])
        detail = next(
            check["detail"]
            for check in report["readiness"]["checks"]
            if check["name"] == "prometheus_series_present"
        )
        self.assertIn("-> 0 series", detail)

    def test_prometheus_with_series_keeps_readiness_ready(self):
        backend = FakeService("backend")
        cv = FakeService("cv")
        prometheus = FakeService("prometheus", mode="with_series")
        with serve(backend) as backend_url, serve(cv) as cv_url, serve(prometheus) as prom_url:
            report = self.probe(backend_url, cv_url, prometheus_url=prom_url)

        self.assertTrue(report["prometheus"]["ok"])
        for query in report["prometheus"]["queries"]:
            self.assertEqual(query["series_count"], 1)
            self.assertTrue(query["ok"])
        self.assertEqual(report["readiness"]["status"], "ready", report["readiness"])
        detail = next(
            check["detail"]
            for check in report["readiness"]["checks"]
            if check["name"] == "prometheus_series_present"
        )
        self.assertIn("-> 1 series", detail)

    def test_backend_metrics_200_with_empty_body_is_not_ready(self):
        backend = FakeService("backend", mode="empty_metrics")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url)

        self.assertEqual(report["backend"]["metrics"]["http_status"], 200)
        self.assertEqual(report["backend"]["metrics"]["sample_count"], 0)
        self.assertEqual(report["readiness"]["status"], "not_ready")
        self.assertIn("backend_metrics_nonempty", report["readiness"]["failed_checks"])
        self.assertNotIn("backend_metrics_reachable", report["readiness"]["failed_checks"])

    def test_incomplete_dashboard_metrics_are_informational_only(self):
        backend = FakeService("backend", mode="partial_metrics")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            report = self.probe(backend_url, cv_url)

        contract = report["dashboard_contract"]
        self.assertFalse(contract["complete"])
        self.assertTrue(contract["missing"])
        self.assertFalse(contract["used_for_readiness"])
        self.assertEqual(report["readiness"]["status"], "ready", report["readiness"])
        check_names = [check["name"] for check in report["readiness"]["checks"]]
        self.assertNotIn("backend_dashboard_metrics_complete", check_names)
        self.assertNotIn("backend_dashboard_metric_count", check_names)

    def test_main_writes_artifact_and_exit_code(self):
        backend = FakeService("backend")
        cv = FakeService("cv")
        with serve(backend) as backend_url, serve(cv) as cv_url:
            with tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "readiness.json"
                code = vrr.main(
                    [
                        "--backend-url",
                        backend_url,
                        "--cv-url",
                        cv_url,
                        "--requests",
                        "2",
                        "--concurrency",
                        "2",
                        "--output-json",
                        str(output),
                    ]
                )
                self.assertEqual(code, 0)
                artifact = json.loads(output.read_text(encoding="utf-8"))
                self.assertEqual(artifact["readiness"]["status"], "ready")
                self.assertEqual(artifact["environment"], "local_process")


if __name__ == "__main__":
    unittest.main()
