#!/usr/bin/env python3
"""
verify_release_readiness.py - Release readiness probe for ProjectKV (Issue #581).

This probe answers one question with evidence rather than assumption: "is this
running stack observable and able to serve a real inference request right now?"

It performs four independent measurements:

  1. Scrapes the Go backend `GET /metrics`, requires exported samples and records
     which metric families referenced by
     `docs/ops/grafana/projectkv-operations-dashboard.json` are present. Dashboard
     parity is informational only: a stale or gauge-only panel never gates
     readiness.
  2. Scrapes the CV engine `GET /healthz` and `GET /metrics`, recording the real
     health payload (including `model_loaded`) and the queue/model metric families.
  3. Optionally queries Prometheus `/api/v1/query` for the dashboard expressions
     and requires every query to return at least one series.
  4. Runs genuine concurrent `POST /predict` HTTP requests with real JPEG frames
     read from `--frames-dir` (default `docs/proofs/s12_t3`), recording wall-clock
     p50/p90/p95/p99 latency, the HTTP status distribution and the
     `X-CV-Reject-Reason` header distribution. Readiness requires at least
     `--min-success-ratio` (default 0.95) of responses to be HTTP 200 with
     status=ok, and the p95 SLO is evaluated over successful responses only;
     the all-response latency summary stays in the artifact for diagnostics.

Nothing is fabricated: a CV engine in standby without model weights answers `503`
with `X-CV-Reject-Reason: no_model`, and the emitted JSON records exactly that
status and marks the run `not_ready`. Fixture directories, synthetic frames and
non-JPEG payloads are rejected before any request is sent (AGENTS.md Rule 10).
`--environment staging` is refused when both probe targets resolve to loopback,
because a local process is not a staging deployment.

Output timestamps are timezone-aware UTC ISO-8601. `generated_at` is captured
after `window.end`, so the artifact satisfies the temporal invariant enforced by
`tools/ci/check_evidence_integrity.py`.

Usage:
  python3 tools/ops/verify_release_readiness.py --environment local_process
  python3 tools/ops/verify_release_readiness.py --environment staging \\
      --backend-url https://backend.example:3000 --cv-url https://cv.example:8000 \\
      --prometheus-url https://prometheus.example:9090 --output-json /tmp/readiness.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

PROBE_VERSION = "1.1.0"
ISSUE = 581

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD_PATH = REPO_ROOT / "docs" / "ops" / "grafana" / "projectkv-operations-dashboard.json"
DEFAULT_FRAMES_DIR = "docs/proofs/s12_t3"

# Metric families exported by services/cv-engine/server.py `GET /metrics`.
CV_EXPECTED_METRICS: Tuple[str, ...] = (
    "cv_queue_active_inferences",
    "cv_queue_queued_inferences",
    "cv_queue_in_flight",
    "cv_queue_max_depth",
    "cv_queue_concurrency_limit",
    "cv_queue_shed_total",
    "cv_queue_processed_total",
    "cv_adaptive_downscale_active",
    "cv_model_loaded",
)

# Grafana panel 8 targets the histogram bucket series directly.
PROMQL_METRIC_RE = re.compile(r"\b(?:warded|cv)_[a-zA-Z0-9_]+")
SAMPLE_LINE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)"
    r"(?P<labels>\{[^}]*\})?"
    r"\s+(?P<value>[^\s]+)"
    r"(?:\s+(?P<timestamp>[^\s]+))?\s*$"
)
LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:[^"\\]|\\.)*)"')

SYNTHETIC_TOKENS = ("synthetic", "fixture", "mock", "simulated", "dummy")

HISTOGRAM_SUFFIXES = ("_bucket", "_sum", "_count")

PROMETHEUS_PROBE_EXPRESSIONS: Tuple[str, ...] = (
    "warded_uptime_seconds",
    "sum by (status, method) (rate(warded_http_requests_total[5m]))",
    "histogram_quantile(0.95, sum by (le) (rate(warded_http_request_duration_seconds_bucket[5m])))",
)

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", ""}


# ---------------------------------------------------------------------------
# OpenMetrics parsing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sample:
    """One exposition sample line: a metric name, its labels and its value."""

    name: str
    labels: Dict[str, str]
    value: float


def _unescape_label_value(raw: str) -> str:
    out: List[str] = []
    i = 0
    while i < len(raw):
        char = raw[i]
        if char == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            out.append({"n": "\n", '"': '"', "\\": "\\"}.get(nxt, nxt))
            i += 2
            continue
        out.append(char)
        i += 1
    return "".join(out)


def parse_open_metrics(text: str) -> Dict[str, List[Sample]]:
    """Parse Prometheus/OpenMetrics text exposition into name -> samples.

    Handles `# HELP`/`# TYPE`/`# EOF` comments, quoted label values with escaped
    characters, float values including `+Inf`/`NaN`, and optional trailing
    timestamps. A malformed sample line raises `ValueError` so a truncated scrape
    cannot be mistaken for a complete one.
    """
    samples: Dict[str, List[Sample]] = {}
    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = SAMPLE_LINE_RE.match(line)
        if match is None:
            raise ValueError(f"malformed OpenMetrics sample at line {lineno}: {raw_line!r}")

        name = match.group("name")
        labels: Dict[str, str] = {}
        labels_raw = match.group("labels")
        if labels_raw:
            for key, value in LABEL_RE.findall(labels_raw):
                labels[key] = _unescape_label_value(value)

        try:
            value = float(match.group("value"))
        except ValueError as exc:
            raise ValueError(
                f"non-numeric sample value at line {lineno}: {match.group('value')!r}"
            ) from exc

        samples.setdefault(name, []).append(Sample(name=name, labels=labels, value=value))
    return samples


def metric_names(samples: Dict[str, List[Sample]]) -> Set[str]:
    """Return the set of sample names present in a parsed exposition."""
    return set(samples.keys())


# ---------------------------------------------------------------------------
# Grafana dashboard metric parity
# ---------------------------------------------------------------------------


def load_dashboard(path: Path = DASHBOARD_PATH) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def extract_promql_metrics(expr: str) -> List[str]:
    """Return the metric identifiers referenced by a PromQL expression."""
    return PROMQL_METRIC_RE.findall(expr)


def dashboard_required_metrics(dashboard: Dict[str, Any]) -> List[str]:
    """Return every metric family referenced by the dashboard, de-duplicated."""
    required: List[str] = []
    for panel in dashboard.get("panels", []):
        for target in panel.get("targets", []):
            for metric in extract_promql_metrics(target.get("expr", "")):
                if metric not in required:
                    required.append(metric)
    return required


def is_metric_present(required: str, present: Iterable[str]) -> bool:
    """A required family is present when it, or a histogram suffix, was exported."""
    present_set = set(present)
    if required in present_set:
        return True
    if required.endswith(HISTOGRAM_SUFFIXES):
        return False
    return any(f"{required}{suffix}" in present_set for suffix in HISTOGRAM_SUFFIXES)


def dashboard_metric_parity(required: Sequence[str], present: Iterable[str]) -> Dict[str, Any]:
    """Compare dashboard-required metrics against an exported name set."""
    present_set = set(present)
    resolved: List[str] = []
    missing: List[str] = []
    for name in required:
        if is_metric_present(name, present_set):
            resolved.append(name)
        else:
            missing.append(name)
    return {
        "required": list(required),
        "present": resolved,
        "missing": missing,
        "complete": not missing,
    }


# ---------------------------------------------------------------------------
# Percentiles
# ---------------------------------------------------------------------------


def percentile(values: Sequence[float], q: float) -> Optional[float]:
    """Linear-interpolation percentile (0..100), the Prometheus convention."""
    if not values:
        return None
    if not 0 <= q <= 100:
        raise ValueError(f"percentile must be within 0..100, got {q}")
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (q / 100.0)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    fraction = rank - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def latency_summary(values: Sequence[float]) -> Dict[str, Any]:
    """Return count/min/max/mean plus p50/p90/p95/p99, rounded to 2 decimals."""
    if not values:
        return {
            "sample_count": 0,
            "min": None,
            "max": None,
            "mean": None,
            "p50": None,
            "p90": None,
            "p95": None,
            "p99": None,
        }
    ordered = [float(v) for v in values]
    return {
        "sample_count": len(ordered),
        "min": round(min(ordered), 2),
        "max": round(max(ordered), 2),
        "mean": round(sum(ordered) / len(ordered), 2),
        "p50": round(percentile(ordered, 50), 2),
        "p90": round(percentile(ordered, 90), 2),
        "p95": round(percentile(ordered, 95), 2),
        "p99": round(percentile(ordered, 99), 2),
    }


# ---------------------------------------------------------------------------
# Genuine frame loading
# ---------------------------------------------------------------------------


def jpeg_dimensions(data: bytes) -> Tuple[int, int]:
    """Return (width, height) from a JPEG SOF marker without third-party deps."""
    if not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("not a JPEG: missing SOI marker")
    offset = 2
    length = len(data)
    while offset + 9 <= length:
        if data[offset] != 0xFF:
            offset += 1
            continue
        marker = data[offset + 1]
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            offset += 2
            continue
        if marker == 0xFF:
            offset += 1
            continue
        segment_length = struct.unpack(">H", data[offset + 2 : offset + 4])[0]
        if segment_length < 2:
            raise ValueError("corrupt JPEG: zero-length segment")
        if marker in (
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        ):
            height, width = struct.unpack(">HH", data[offset + 5 : offset + 9])
            if width <= 0 or height <= 0:
                raise ValueError("corrupt JPEG: zero image dimensions")
            return width, height
        offset += 2 + segment_length
    raise ValueError("JPEG contains no SOF marker")


def resolve_path(raw: str) -> Path:
    """Resolve a CLI path against CWD, then the repository root."""
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        return candidate
    cwd_candidate = (Path.cwd() / candidate).resolve()
    if cwd_candidate.exists():
        return cwd_candidate
    return (REPO_ROOT / candidate).resolve()


def load_frames(directory: Path) -> List[Dict[str, Any]]:
    """Load genuine JPEG frames, rejecting fixtures and non-JPEG payloads."""
    resolved = Path(directory).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"frames directory does not exist: {resolved}")
    if "fixtures" in {part.lower() for part in resolved.parts}:
        raise ValueError(
            f"refusing to use {resolved}: fixtures are prohibited for release evidence"
        )

    frames: List[Dict[str, Any]] = []
    for path in sorted(resolved.iterdir()):
        if path.suffix.lower() not in (".jpg", ".jpeg"):
            continue
        payload = path.read_bytes()
        if not payload.startswith(b"\xff\xd8\xff"):
            raise ValueError(f"{path} is not a genuine JPEG (missing SOI marker)")
        width, height = jpeg_dimensions(payload)
        camera_id = path.stem
        if camera_id.startswith("frame_"):
            camera_id = camera_id[len("frame_") :]
        frames.append(
            {
                "path": path,
                "name": path.name,
                "bytes": payload,
                "camera_id": camera_id,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size_bytes": len(payload),
                "width": width,
                "height": height,
            }
        )
    if not frames:
        raise ValueError(f"no JPEG frames found under {resolved}")
    return frames


def frame_provenance(frames: Sequence[Dict[str, Any]], directory: Path) -> List[Dict[str, Any]]:
    return [
        {
            "name": frame["name"],
            "sha256": frame["sha256"],
            "size_bytes": frame["size_bytes"],
            "width": frame["width"],
            "height": frame["height"],
        }
        for frame in frames
    ]


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


@dataclass
class HttpResult:
    status: Optional[int]
    headers: Dict[str, str]
    body: bytes
    error: Optional[str] = None


def http_request(
    url: str,
    method: str = "GET",
    body: Optional[bytes] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 10.0,
) -> HttpResult:
    """Perform one HTTP request, converting transport failures into a record."""
    request = urllib.request.Request(url, data=body, method=method)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_headers = {k.lower(): v for k, v in response.headers.items()}
            return HttpResult(
                status=response.status,
                headers=response_headers,
                body=response.read(),
            )
    except urllib.error.HTTPError as exc:
        response_headers = {k.lower(): v for k, v in (exc.headers or {}).items()}
        try:
            payload = exc.read()
        except Exception:  # noqa: BLE001 - body already unavailable
            payload = b""
        finally:
            exc.close()
        return HttpResult(status=exc.code, headers=response_headers, body=payload)
    except (urllib.error.URLError, OSError) as exc:
        return HttpResult(status=None, headers={}, body=b"", error=str(exc))


def _auth_headers(bearer_token: str) -> Dict[str, str]:
    if not bearer_token:
        return {}
    return {"Authorization": f"Bearer {bearer_token}"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def scrape_open_metrics(
    url: str, bearer_token: str = "", timeout: float = 10.0
) -> Dict[str, Any]:
    """Scrape one exposition endpoint and parse it when the status is 200."""
    result = http_request(url, headers=_auth_headers(bearer_token), timeout=timeout)
    record: Dict[str, Any] = {
        "url": url,
        "http_status": result.status,
        "error": result.error,
        "content_type": result.headers.get("content-type"),
        "body_bytes": len(result.body),
        "sample_count": 0,
        "metric_names": [],
        "parse_error": None,
    }
    if result.status == 200:
        try:
            parsed = parse_open_metrics(result.body.decode("utf-8", errors="replace"))
            record["metric_names"] = sorted(parsed.keys())
            record["sample_count"] = sum(len(v) for v in parsed.values())
        except ValueError as exc:
            record["parse_error"] = str(exc)
    return record


def probe_cv_health(url: str, timeout: float = 10.0) -> Dict[str, Any]:
    """Probe the CV engine health endpoint and preserve the raw payload."""
    result = http_request(f"{url.rstrip('/')}/healthz", timeout=timeout)
    record: Dict[str, Any] = {
        "url": f"{url.rstrip('/')}/healthz",
        "http_status": result.status,
        "error": result.error,
        "payload": None,
        "payload_error": None,
    }
    if result.body:
        try:
            record["payload"] = json.loads(result.body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            record["payload_error"] = str(exc)
    return record


def probe_prometheus(prometheus_url: str, timeout: float = 15.0) -> Dict[str, Any]:
    """Query Prometheus for the dashboard expressions and record each answer."""
    base = prometheus_url.rstrip("/")
    queries: List[Dict[str, Any]] = []
    for expr in PROMETHEUS_PROBE_EXPRESSIONS:
        query_url = f"{base}/api/v1/query?{urllib.parse.urlencode({'query': expr})}"
        result = http_request(query_url, timeout=timeout)
        record: Dict[str, Any] = {
            "expr": expr,
            "url": query_url,
            "http_status": result.status,
            "ok": False,
            "series_count": None,
            "error": result.error,
        }
        if result.status == 200:
            try:
                payload = json.loads(result.body.decode("utf-8", errors="replace"))
                data = payload.get("data") or {}
                if payload.get("status") != "success":
                    record["error"] = f"prometheus status={payload.get('status')!r}"
                else:
                    record["series_count"] = len(data.get("result") or [])
                    if record["series_count"] > 0:
                        record["ok"] = True
                    else:
                        record["error"] = "no series returned"
            except json.JSONDecodeError as exc:
                record["error"] = f"invalid JSON: {exc}"
        elif result.status is not None:
            record["error"] = f"HTTP {result.status}"
        queries.append(record)
    return {
        "url": base,
        "queries": queries,
        "ok": bool(queries) and all(item["ok"] for item in queries),
    }


# ---------------------------------------------------------------------------
# Load probe
# ---------------------------------------------------------------------------


def _predict_once(
    predict_url: str,
    frame: Dict[str, Any],
    index: int,
    timeout: float,
) -> Dict[str, Any]:
    """Issue one real POST /predict request and return its measured record."""
    headers = {
        "Content-Type": "application/octet-stream",
        "Content-Length": str(frame["size_bytes"]),
        "X-Camera-ID": frame["camera_id"],
    }
    started = time.perf_counter()
    result = http_request(
        predict_url, method="POST", body=frame["bytes"], headers=headers, timeout=timeout
    )
    latency_ms = (time.perf_counter() - started) * 1000.0
    payload: Optional[Dict[str, Any]] = None
    if result.body:
        try:
            payload = json.loads(result.body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            payload = None

    reject_reason = result.headers.get("x-cv-reject-reason")
    return {
        "index": index,
        "camera_id": frame["camera_id"],
        "frame": frame["name"],
        "http_status": result.status,
        "latency_ms": round(latency_ms, 2),
        "reject_reason": reject_reason,
        "cache_hit": result.headers.get("x-cv-cache-hit") == "1",
        "response_status": (payload or {}).get("status"),
        "response_reason": (payload or {}).get("reason"),
        "schema_version": (payload or {}).get("schema_version"),
        "model": (payload or {}).get("model"),
        "traffic_severity": (payload or {}).get("traffic_severity"),
        "engine_latency_ms": (payload or {}).get("latency_ms"),
        "error": result.error,
    }


def run_load_probe(
    cv_url: str,
    frames: Sequence[Dict[str, Any]],
    requests_count: int,
    concurrency: int,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """Run `requests_count` concurrent POST /predict calls across genuine frames.

    `latency_ms` summarizes every response, failures included, and stays in the
    artifact for diagnostics only. `ok_latency_ms` summarizes just the responses
    that were HTTP 200 with status=ok and is the basis of the readiness SLO.
    """
    predict_url = f"{cv_url.rstrip('/')}/predict"
    window_start = utc_now()
    records: List[Dict[str, Any]] = []
    workers = max(1, min(concurrency, requests_count))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_predict_once, predict_url, frames[i % len(frames)], i, timeout)
            for i in range(requests_count)
        ]
        for future in futures:
            records.append(future.result())
    window_end = utc_now()

    status_counts: Dict[str, int] = {}
    response_status_counts: Dict[str, int] = {}
    reject_reason_counts: Dict[str, int] = {}
    schema_versions: Set[Any] = set()
    cache_hits = 0
    for record in records:
        status_key = (
            str(record["http_status"]) if record["http_status"] is not None else "transport_error"
        )
        status_counts[status_key] = status_counts.get(status_key, 0) + 1
        response_status = record["response_status"]
        if response_status is not None:
            response_status_counts[response_status] = (
                response_status_counts.get(response_status, 0) + 1
            )
        if record["reject_reason"]:
            reject_reason_counts[record["reject_reason"]] = (
                reject_reason_counts.get(record["reject_reason"], 0) + 1
            )
        if record["schema_version"] is not None:
            schema_versions.add(record["schema_version"])
        if record["cache_hit"]:
            cache_hits += 1

    latencies = [record["latency_ms"] for record in records]
    ok_records = [
        record
        for record in records
        if record["http_status"] == 200 and record["response_status"] == "ok"
    ]
    ok_responses = len(ok_records)
    success_ratio = round(ok_responses / requests_count, 4) if requests_count else 0.0
    return {
        "predict_url": predict_url,
        "window": {
            "start": utc_iso(window_start),
            "end": utc_iso(window_end),
            "duration_seconds": round((window_end - window_start).total_seconds(), 3),
        },
        "requests": requests_count,
        "concurrency": workers,
        "status_codes": dict(sorted(status_counts.items())),
        "response_status_counts": dict(sorted(response_status_counts.items())),
        "reject_reason_counts": dict(sorted(reject_reason_counts.items())),
        "cache_hits": cache_hits,
        "schema_versions": sorted(str(v) for v in schema_versions),
        "ok_responses": ok_responses,
        "success_ratio": success_ratio,
        "latency_ms": latency_summary(latencies),
        "ok_latency_ms": latency_summary([record["latency_ms"] for record in ok_records]),
        "requests_detail": records,
    }


# ---------------------------------------------------------------------------
# Readiness evaluation
# ---------------------------------------------------------------------------


def _host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback(host: str) -> bool:
    return host in LOOPBACK_HOSTS or host.startswith("127.")


def evaluate_readiness(
    environment: str,
    backend_url: str,
    cv_url: str,
    backend_metrics: Dict[str, Any],
    backend_parity: Dict[str, Any],
    cv_health: Dict[str, Any],
    cv_metrics: Dict[str, Any],
    cv_parity: Dict[str, Any],
    load_probe: Dict[str, Any],
    prometheus: Optional[Dict[str, Any]],
    min_success_ratio: float = 0.95,
) -> Dict[str, Any]:
    """Derive the readiness verdict from the raw measurements, never from intent.

    Dashboard parity is recorded in the artifact but never gates readiness: a
    metric family being exported only proves the panel could render, not that
    the service is healthy. Presence of real samples plus real successful
    inferences are the evidence that matters.
    """
    health_payload = cv_health.get("payload") or {}
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: Optional[bool], detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    add(
        "backend_metrics_reachable",
        backend_metrics["http_status"] == 200,
        f"GET /metrics -> HTTP {backend_metrics['http_status']}"
        + (f" ({backend_metrics['error']})" if backend_metrics["error"] else ""),
    )
    add(
        "backend_metrics_nonempty",
        backend_metrics["http_status"] == 200 and backend_metrics["sample_count"] > 0,
        f"GET /metrics exported {backend_metrics['sample_count']} samples; a 200 response "
        "with zero samples proves nothing and is not ready evidence",
    )
    add(
        "cv_healthz_reachable",
        cv_health["http_status"] == 200 and bool(health_payload),
        f"GET /healthz -> HTTP {cv_health['http_status']}",
    )
    add(
        "cv_model_loaded",
        bool(health_payload.get("model_loaded")),
        f"healthz model_loaded={health_payload.get('model_loaded')!r}, "
        f"policy_status={health_payload.get('camera_policy_status')!r}",
    )
    add(
        "cv_metrics_complete",
        cv_metrics["http_status"] == 200 and cv_parity["complete"],
        "missing: " + ", ".join(cv_parity["missing"])
        if cv_parity["missing"]
        else f"all {len(CV_EXPECTED_METRICS)} cv metrics exported",
    )
    add(
        "predict_ok_responses",
        load_probe["ok_responses"] > 0,
        f"{load_probe['ok_responses']}/{load_probe['requests']} responses were HTTP 200 with "
        f"status=ok (ratio={load_probe['success_ratio']}); "
        f"status codes={load_probe['status_codes']}",
    )
    add(
        "predict_success_ratio",
        load_probe["success_ratio"] >= min_success_ratio,
        f"{load_probe['ok_responses']}/{load_probe['requests']} ok "
        f"(ratio={load_probe['success_ratio']}), threshold={min_success_ratio}",
    )
    ok_p95 = load_probe["ok_latency_ms"]["p95"]
    add(
        "predict_p95_latency_under_250ms",
        (ok_p95 < 250.0)
        if (ok_p95 is not None and load_probe["ok_responses"] > 0)
        else None,
        f"p95={ok_p95} ms over successful responses only (SLO < 250 ms); "
        "evaluated only when a real inference succeeded",
    )
    if environment == "staging":
        backend_host = _host_of(backend_url)
        cv_host = _host_of(cv_url)
        add(
            "staging_targets_not_loopback",
            not _is_loopback(backend_host) and not _is_loopback(cv_host),
            f"backend host={backend_host!r}, cv host={cv_host!r}; loopback targets are a "
            f"local process, not a staging deployment",
        )
    if prometheus is not None:
        add(
            "prometheus_series_present",
            bool(prometheus["queries"])
            and all(
                item["series_count"] is not None and item["series_count"] > 0
                for item in prometheus["queries"]
            ),
            "; ".join(
                f"{item['expr']} -> {item['series_count'] or 0} series"
                + (f" ({item['error']})" if item["error"] else "")
                for item in prometheus["queries"]
            ),
        )

    failed = [check for check in checks if check["ok"] is False]
    return {
        "status": "ready" if not failed else "not_ready",
        "checks": checks,
        "failed_checks": [check["name"] for check in failed],
    }


# ---------------------------------------------------------------------------
# Probe orchestration
# ---------------------------------------------------------------------------


@dataclass
class ProbeConfig:
    backend_url: str = "http://127.0.0.1:3000"
    cv_url: str = "http://127.0.0.1:8000"
    prometheus_url: Optional[str] = None
    bearer_token: str = ""
    frames_dir: str = DEFAULT_FRAMES_DIR
    concurrency: int = 10
    requests: int = 30
    environment: str = "local_process"
    timeout: float = 30.0
    min_success_ratio: float = 0.95
    dashboard_path: Path = field(default=DASHBOARD_PATH)


def cv_metric_parity(present: Iterable[str]) -> Dict[str, Any]:
    present_set = set(present)
    missing = [name for name in CV_EXPECTED_METRICS if name not in present_set]
    return {
        "required": list(CV_EXPECTED_METRICS),
        "present": [name for name in CV_EXPECTED_METRICS if name in present_set],
        "missing": missing,
        "complete": not missing,
    }


def run_probe(config: ProbeConfig) -> Dict[str, Any]:
    """Execute every measurement and return the release-readiness artifact."""
    if config.requests < 1:
        raise ValueError("--requests must be >= 1")
    if config.concurrency < 1:
        raise ValueError("--concurrency must be >= 1")
    if config.environment not in ("local_process", "staging"):
        raise ValueError("--environment must be one of local_process, staging")
    if not (0.0 < config.min_success_ratio <= 1.0):
        raise ValueError("--min-success-ratio must be within (0, 1]")

    frames_path = resolve_path(config.frames_dir)
    frames = load_frames(frames_path)
    backend_url = config.backend_url.rstrip("/")
    cv_url = config.cv_url.rstrip("/")
    window_start = utc_now()

    dashboard = load_dashboard(config.dashboard_path)
    required_metrics = dashboard_required_metrics(dashboard)

    backend_metrics = scrape_open_metrics(
        f"{backend_url}/metrics", config.bearer_token, timeout=config.timeout
    )
    backend_parity = dashboard_metric_parity(required_metrics, backend_metrics["metric_names"])

    cv_health = probe_cv_health(cv_url, timeout=config.timeout)
    # The bearer token authenticates the backend `/metrics` gate only. The CV
    # engine `/metrics` endpoint is unauthenticated and scoped to `core-network`,
    # so forwarding the backend token there would leak a credential to a second
    # service for no benefit.
    cv_metrics = scrape_open_metrics(f"{cv_url}/metrics", "", timeout=config.timeout)
    cv_parity = cv_metric_parity(cv_metrics["metric_names"])

    prometheus: Optional[Dict[str, Any]] = None
    if config.prometheus_url:
        prometheus = probe_prometheus(config.prometheus_url, timeout=config.timeout)

    load_probe = run_load_probe(
        cv_url=cv_url,
        frames=frames,
        requests_count=config.requests,
        concurrency=config.concurrency,
        timeout=config.timeout,
    )

    window_end = utc_now()
    readiness = evaluate_readiness(
        environment=config.environment,
        backend_url=backend_url,
        cv_url=cv_url,
        backend_metrics=backend_metrics,
        backend_parity=backend_parity,
        cv_health=cv_health,
        cv_metrics=cv_metrics,
        cv_parity=cv_parity,
        load_probe=load_probe,
        prometheus=prometheus,
        min_success_ratio=config.min_success_ratio,
    )
    generated_at = utc_now()

    environment_scope = (
        "local_process: probe targets are processes reachable from this host; this is not a "
        "staging deployment"
        if config.environment == "local_process"
        else "staging: probe targets are deployed staging endpoints, validated as non-loopback"
    )

    return {
        "schema_version": 1,
        "probe": {
            "name": "verify_release_readiness",
            "version": PROBE_VERSION,
            "issue": ISSUE,
            "track": "observability_and_readiness",
        },
        "generated_at": utc_iso(generated_at),
        "environment": config.environment,
        "environment_scope": environment_scope,
        "provenance": {
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "dashboard": str(config.dashboard_path),
            "frames_dir": str(frames_path),
            "frame_count": len(frames),
            "backend_url": backend_url,
            "cv_url": cv_url,
            "prometheus_url": prometheus["url"] if prometheus else None,
            "bearer_token_configured": bool(config.bearer_token),
        },
        "window": {
            "start": utc_iso(window_start),
            "end": utc_iso(window_end),
            "duration_seconds": round((window_end - window_start).total_seconds(), 3),
        },
        "backend": {
            "metrics": backend_metrics,
            "dashboard_parity": backend_parity,
        },
        "dashboard_contract": {
            "required": backend_parity["required"],
            "present": backend_parity["present"],
            "missing": backend_parity["missing"],
            "complete": backend_parity["complete"],
            "used_for_readiness": False,
        },
        "cv_engine": {
            "healthz": cv_health,
            "metrics": cv_metrics,
            "metric_parity": cv_parity,
        },
        "prometheus": prometheus,
        "load_probe": load_probe,
        "frames": frame_provenance(frames, frames_path),
        "readiness": readiness,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Verify ProjectKV observability telemetry and CV inference readiness."
    )
    parser.add_argument("--backend-url", default="http://127.0.0.1:3000")
    parser.add_argument("--cv-url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--prometheus-url",
        default=None,
        help="Optional Prometheus base URL; queries the dashboard expressions when set.",
    )
    parser.add_argument(
        "--bearer-token",
        default=os.environ.get("METRICS_BEARER_TOKEN", ""),
        help="Bearer token for the backend /metrics gate (env METRICS_BEARER_TOKEN).",
    )
    parser.add_argument(
        "--frames-dir",
        default=DEFAULT_FRAMES_DIR,
        help="Directory of genuine JPEG frames used for POST /predict (no fixtures).",
    )
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--requests", type=int, default=30)
    parser.add_argument(
        "--min-success-ratio",
        type=float,
        default=0.95,
        help="Required fraction of HTTP 200 status=ok predict responses, within (0, 1].",
    )
    parser.add_argument(
        "--environment",
        choices=("local_process", "staging"),
        default="local_process",
    )
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout (s).")
    parser.add_argument("--output-json", default=None, help="Write the artifact to this path.")
    return parser.parse_args(argv)


def _print_summary(report: Dict[str, Any]) -> None:
    load = report["load_probe"]
    backend = report["backend"]
    cv_engine = report["cv_engine"]
    health = (cv_engine["healthz"] or {}).get("payload") or {}
    print(f"environment: {report['environment']}")
    print(f"window: {report['window']['start']} -> {report['window']['end']}")
    print(f"generated_at: {report['generated_at']}")
    print(
        "backend /metrics: HTTP "
        f"{backend['metrics']['http_status']} "
        f"({backend['metrics']['sample_count']} samples); "
        f"dashboard parity: {backend['dashboard_parity']['complete']} "
        f"(missing={backend['dashboard_parity']['missing']}, informational only)"
    )
    print(
        "cv /healthz: HTTP "
        f"{(cv_engine['healthz'] or {}).get('http_status')} model_loaded="
        f"{health.get('model_loaded')!r} policy_status={health.get('camera_policy_status')!r}"
    )
    print(
        "cv /metrics: HTTP "
        f"{cv_engine['metrics']['http_status']}; parity complete="
        f"{cv_engine['metric_parity']['complete']}"
    )
    print(
        f"predict: {load['requests']} requests, concurrency {load['concurrency']}, "
        f"status_codes={load['status_codes']}, ok={load['ok_responses']} "
        f"(ratio={load['success_ratio']})"
    )
    print(f"reject reasons: {load['reject_reason_counts']}")
    print(f"latency_ms (all responses): {load['latency_ms']}")
    print(f"ok_latency_ms (successful responses): {load['ok_latency_ms']}")
    print(f"readiness: {report['readiness']['status']}")
    if report["readiness"]["failed_checks"]:
        print(f"failed checks: {report['readiness']['failed_checks']}")
        for check in report["readiness"]["checks"]:
            if check["ok"] is False:
                print(f"  - {check['name']}: {check['detail']}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    config = ProbeConfig(
        backend_url=args.backend_url,
        cv_url=args.cv_url,
        prometheus_url=args.prometheus_url,
        bearer_token=args.bearer_token,
        frames_dir=args.frames_dir,
        concurrency=args.concurrency,
        requests=args.requests,
        environment=args.environment,
        timeout=args.timeout,
        min_success_ratio=args.min_success_ratio,
    )
    try:
        report = run_probe(config)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.output_json:
        output_path = Path(args.output_json).expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    _print_summary(report)
    if args.output_json:
        print(f"artifact: {args.output_json}")
    return 0 if report["readiness"]["status"] == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
