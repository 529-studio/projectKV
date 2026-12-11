#!/usr/bin/env python3
"""
ingest_proof_archive.py - Replay proof-archive frames into hotset_verdict_history_v2.

Sprint 11 / Issue #396 (S11-T2):
  * Discovers historical proof frames stored as
    ``<archive_dir>/<camera_id>/<timestamp>_<event>.jpg``.
  * Validates JPEG magic bytes and structural integrity before analysis.
  * Takes the measured severity from the local CV engine when reachable, or the
    recorded severity from an existing Draft-07 label manifest. Issue #608
    retired the PCU/Saturation-Index and directional-capacity derivations, and
    the image-content heuristic that classified traffic from JPEG edge density,
    so a frame nothing measured is skipped instead of being given a band.
  * Persists the honest severity observation (camera, severity, confidence,
    source, observed_at) into SQLite ``hotset_verdict_history_v2``. The retired
    ``hotset_verdict_history`` table (migrations 0007/0008) is dropped by
    go-server migration 0017 and is never recreated here.
  * Emits a replay manifest that records every processed frame, its provenance,
    and the verdicts derived from it.

The tool is deliberately standard-library only: JPEG structure is parsed by the
marker reader below, so an ingest run cannot depend on an imaging stack that is
not part of the serving contract.

Adheres strictly to AGENTS.md:
  * Rule 1: English-only, zero-emoji code, docstrings, and logs.
  * Rule 2: Invalid frames, duplicate rows, partial archives, and unreachable
    services are handled explicitly instead of being silently coerced.
  * Rule 8: No credentials are stored in code. Optional environment values are
    loaded from the process environment or a local .env file.
  * Rule 10: The manifest records ``provenance="replayed"`` and the archive path
    for every frame so evidence remains auditable.

Example:
    python3 tools/eval/ingest_proof_archive.py \
        --archive-dir services/go-server/data/proofs/2026-11-03 \
        --db-path services/go-server/data/camera-view.db \
        --manifest-out docs/proofs/sprint11/proof_archive_manifest.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

LOG = logging.getLogger("proof_archive.ingest")

REPO_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_ARCHIVE_DIR = REPO_ROOT / "services" / "go-server" / "data" / "proofs" / "2026-11-03"
DEFAULT_DB_PATH = REPO_ROOT / "services" / "go-server" / "data" / "camera-view.db"
DEFAULT_MANIFEST_PATH = REPO_ROOT / "docs" / "proofs" / "sprint11" / "proof_archive_manifest.json"
DEFAULT_CV_ENGINE_URL = "http://127.0.0.1:8000"

TABLE_NAME = "hotset_verdict_history_v2"
TIMESTAMP_FIXED_LAYOUT = "%Y-%m-%dT%H:%M:%S"
TIMESTAMP_SUFFIX = ".%06d000Z"
_FRACTIONAL_SECONDS = re.compile(r"(\.\d{6})\d+")
DEFAULT_BATCH_SIZE = 500

# Minimum accepted frame resolution. 1x1 or placeholder frames cannot carry a
# defensible traffic verdict, so they are rejected before analysis.
FRAME_MIN_WIDTH = 320
FRAME_MIN_HEIGHT = 240


# ---------------------------------------------------------------------------
# Environment and timestamp helpers
# ---------------------------------------------------------------------------


def load_dotenv(candidates: Optional[Sequence[Path]] = None) -> None:
    """Load simple KEY=VALUE pairs from local .env files without overriding env."""
    paths = list(candidates) if candidates else [Path.cwd() / ".env", REPO_ROOT / ".env"]
    for env_path in paths:
        try:
            if not env_path.is_file():
                continue
            with env_path.open("r", encoding="utf-8") as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    if not key or key in os.environ:
                        continue
                    os.environ[key] = value.strip().strip("'\"")
            return
        except OSError:
            continue


def format_timestamp(value: datetime) -> str:
    """Format an aware datetime as the fixed-width UTC layout used by Go."""
    utc_value = value.astimezone(timezone.utc)
    return utc_value.strftime(TIMESTAMP_FIXED_LAYOUT) + (TIMESTAMP_SUFFIX % utc_value.microsecond)


def to_rfc3339nano(timestamp: int) -> str:
    """Convert Unix epoch seconds to a fixed-width RFC3339Nano UTC string."""
    return format_timestamp(datetime.fromtimestamp(int(timestamp), tz=timezone.utc))


def safe_observed_at(timestamp: int) -> Optional[str]:
    """Format an epoch timestamp, returning None when it is outside the calendar range."""
    try:
        return to_rfc3339nano(timestamp)
    except (OverflowError, OSError, ValueError) as exc:
        LOG.warning("Skipping frame with out-of-range timestamp %s: %s", timestamp, exc)
        return None


def utc_now_timestamp() -> str:
    """Return the current UTC time in the fixed-width RFC3339Nano layout."""
    return format_timestamp(datetime.now(timezone.utc))


def parse_timestamp(value: Any) -> Optional[datetime]:
    """Parse the timestamp encodings used by SQLite and Go into aware UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        text = text.replace("Z", "+00:00")
        if text.endswith(" UTC"):
            text = text[: -len(" UTC")] + "+00:00"
        text = _FRACTIONAL_SECONDS.sub(r"\1", text)
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            for layout in (
                "%Y-%m-%d %H:%M:%S.%f %z %Z",
                "%Y-%m-%d %H:%M:%S %z %Z",
                "%Y-%m-%d %H:%M:%S.%f %z",
                "%Y-%m-%d %H:%M:%S %z",
                "%Y-%m-%d %H:%M:%S.%f",
                "%Y-%m-%d %H:%M:%S",
            ):
                try:
                    parsed = datetime.strptime(text, layout)
                    break
                except ValueError:
                    continue
            else:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def normalize_timestamp(value: Any) -> str:
    """Normalize a stored timestamp to the fixed-width layout when possible."""
    parsed = parse_timestamp(value)
    if parsed is None:
        return str(value)
    return format_timestamp(parsed)


# ---------------------------------------------------------------------------
# Archive discovery and JPEG validation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FrameSource:
    """One proof frame discovered on disk."""

    camera_id: str
    timestamp: int
    event: str
    path: Path


_FRAME_NAME = re.compile(r"^(?P<timestamp>\d{10,})_(?P<event>[A-Za-z0-9][A-Za-z0-9_-]*)\.(?P<suffix>jpe?g)$", re.IGNORECASE)


def parse_frame_filename(name: str) -> Optional[Tuple[int, str]]:
    """Parse ``<timestamp>_<event>.jpg`` into timestamp and event tokens."""
    try:
        match = _FRAME_NAME.match(name)
        if match is None:
            return None
        timestamp = int(match.group("timestamp"))
    except (TypeError, ValueError, OverflowError) as exc:
        LOG.warning("Cannot parse frame filename %r: %s", name, exc)
        return None
    return timestamp, match.group("event")


def discover_frames(archive_dir: Path) -> Tuple[List[FrameSource], List[Dict[str, str]]]:
    """Discover proof frames and report files whose names do not match the contract."""
    if not archive_dir.is_dir():
        raise FileNotFoundError(f"archive directory not found: {archive_dir}")

    frames: List[FrameSource] = []
    unrecognized: List[Dict[str, str]] = []
    seen: set[Path] = set()

    for camera_dir in sorted(archive_dir.iterdir(), key=lambda item: item.name):
        if not camera_dir.is_dir() or camera_dir.name.startswith("."):
            continue
        camera_id = camera_dir.name
        for candidate in sorted(camera_dir.iterdir(), key=lambda item: item.name):
            if not candidate.is_file():
                continue
            if candidate.suffix.lower() not in (".jpg", ".jpeg"):
                continue
            try:
                parsed = parse_frame_filename(candidate.name)
            except (TypeError, ValueError, OverflowError) as exc:
                LOG.warning("Skipping malformed frame filename %s: %s", candidate, exc)
                unrecognized.append({"path": str(candidate.relative_to(archive_dir)), "reason": "name_parse_error"})
                continue
            if parsed is None:
                unrecognized.append({"path": str(candidate.relative_to(archive_dir)), "reason": "name_pattern"})
                continue
            timestamp, event = parsed
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            frames.append(FrameSource(camera_id=camera_id, timestamp=timestamp, event=event, path=candidate))

    frames.sort(key=lambda item: (item.timestamp, item.camera_id, item.event, str(item.path)))
    return frames, unrecognized


def validate_jpeg_bytes(data: bytes) -> Tuple[bool, str]:
    """Validate JPEG SOI/EOI markers and enforce a usable frame resolution."""
    if not data:
        return False, "empty_file"
    if len(data) < 4:
        return False, "truncated_header"
    if data[:3] != b"\xff\xd8\xff":
        return False, "invalid_magic"
    eoi_index = data.rfind(b"\xff\xd9")
    if eoi_index < 0:
        return False, "missing_eoi"
    if eoi_index < len(data) - 64:
        return False, "unexpected_trailing_data"
    dimensions = read_jpeg_dimensions(data)
    if dimensions is None:
        return False, "dimensions_unreadable"
    width, height = dimensions
    if width < FRAME_MIN_WIDTH or height < FRAME_MIN_HEIGHT:
        return False, "resolution_too_small"
    return True, ""


def read_jpeg_dimensions(data: bytes) -> Optional[Tuple[int, int]]:
    """Read JPEG width and height from the first Start-Of-Frame marker."""
    if len(data) < 4 or data[:3] != b"\xff\xd8\xff":
        return None
    index = 2
    length = len(data)
    while index < length:
        if data[index] != 0xFF:
            index += 1
            continue
        if index + 1 >= length:
            return None
        marker = data[index + 1]
        index += 2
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
            if index + 7 > length:
                return None
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            if width > 0 and height > 0:
                return width, height
            return None
        if marker in (0xD9, 0xDA):
            return None
        if index + 2 > length:
            return None
        segment_length = int.from_bytes(data[index : index + 2], "big")
        if segment_length < 2:
            return None
        index += segment_length
    return None


# ---------------------------------------------------------------------------
# Verdict construction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VerdictRecord:
    """One measured severity observation ready for persistence."""

    camera_id: str
    severity: str
    confidence: float
    source: str
    observed_at: str
    method: str

    def as_db_row(self) -> Tuple[Any, ...]:
        """Return the honest v2 columns: camera, severity, confidence, source, observed_at."""
        return (
            self.camera_id,
            self.severity,
            round(min(1.0, max(0.0, self.confidence)), 4),
            self.source,
            self.observed_at,
        )

    def as_manifest(self) -> Dict[str, Any]:
        return {
            "severity": self.severity,
            "confidence": round(self.confidence, 4),
            "method": self.method,
        }


HONEST_SEVERITIES: Tuple[str, ...] = ("CLEAR", "MODERATE", "HEAVY", "CONGESTED")

_LABEL_SEVERITY: Dict[str, str] = {
    "CLEAR": "CLEAR",
    "FREE_FLOW": "CLEAR",
    "SLIGHT": "CLEAR",
    "LOW": "CLEAR",
    "MODERATE": "MODERATE",
    "MEDIUM": "MODERATE",
    "HEAVY": "HEAVY",
    "HIGH": "HEAVY",
    "CONGESTED": "CONGESTED",
    "SEVERE": "CONGESTED",
    "GRIDLOCK": "CONGESTED",
}


def normalize_label_severity(value: Any) -> Optional[str]:
    """Normalize a recorded severity token to the canonical four-band vocabulary.

    Returns None when the token says nothing measurable (`UNKNOWN`, empty, or an
    unrecognised value). A missing measurement must never become CLEAR.
    """
    text = str(value or "").strip().upper()
    return _LABEL_SEVERITY.get(text)


def _confidence(value: Any) -> float:
    try:
        return max(0.0, min(1.0, float(value or 0.0)))
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------------------
# CV engine client
# ---------------------------------------------------------------------------

# Severity tokens the /predict v2 contract may return. Anything else (standby,
# mock, load shedding, an error payload) is rejected instead of being persisted.
VALID_CV_STATUSES = frozenset({"CLEAR", "MODERATE", "HEAVY", "CONGESTED", "UNKNOWN"})

_ERROR_DETAIL_KEYS = ("error", "errors", "detail", "error_detail")


def validate_cv_response(payload: Any) -> Tuple[bool, str]:
    """Validate a /predict payload against the v2 contract.

    Mock/standby sources, transport error details, and payloads without a
    `traffic_severity` token are rejected so they can never be persisted as
    observations.
    """
    if not isinstance(payload, Mapping):
        return False, "not_a_json_object"

    source = str(payload.get("source", "") or "").strip().lower()
    if source in {"mock", "standby_dummy"}:
        return False, f"rejected_source:{source}"

    for key in _ERROR_DETAIL_KEYS:
        if payload.get(key):
            return False, f"error_payload:{key}"

    schema_version = payload.get("schema_version")
    if schema_version is not None and str(schema_version) != "2":
        return False, f"unsupported_schema_version:{schema_version}"

    status = str(payload.get("traffic_severity") or "").strip().upper()
    if not status:
        return False, "empty_status"
    if status not in VALID_CV_STATUSES:
        return False, f"invalid_status:{status}"
    return True, ""


class CVEngineClient:
    """Small /predict client that disables itself after a transport-level failure."""

    def __init__(self, url: str, timeout: float = 10.0) -> None:
        self.url = url.rstrip("/")
        self.timeout = max(1.0, float(timeout))
        self.available = bool(self.url)

    def predict(self, image_bytes: bytes) -> Optional[Dict[str, Any]]:
        """Return a parsed /predict v2 response or None when the engine is unavailable."""
        if not self.available or not self.url:
            return None

        request = urllib.request.Request(
            f"{self.url}/predict",
            data=image_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "User-Agent": "Mozilla/5.0 (compatible; ProjectKVProofIngest/1.0)",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                if response.status != 200:
                    LOG.debug("CV engine returned HTTP %s; disabling for this run", response.status)
                    self.available = False
                    return None
                payload = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            LOG.info("CV engine unavailable at %s (%s); falling back to label manifests", self.url, exc)
            self.available = False
            return None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            LOG.warning("CV engine returned an invalid payload: %s", exc)
            return None

        if not isinstance(payload, dict):
            return None

        valid, reason = validate_cv_response(payload)
        if not valid:
            LOG.warning("CV engine response rejected (%s); falling back to label manifests", reason)
            if reason.startswith("rejected_source:"):
                self.available = False
            return None
        return payload


# ---------------------------------------------------------------------------
# Label manifest lookup
# ---------------------------------------------------------------------------


def find_label_path(labels_dir: Optional[Path], archive_dir: Path, camera_id: str, timestamp: int) -> Optional[Path]:
    """Locate a Draft-07 label manifest for a frame."""
    candidates: List[Path] = []
    if labels_dir is not None:
        candidates.append(labels_dir)
    candidates.extend(
        [
            archive_dir.parent / "labels" / archive_dir.name,
            archive_dir / "labels" / archive_dir.name,
        ]
    )
    for directory in candidates:
        if not directory.is_dir():
            continue
        for name in (f"cam_{camera_id}_{timestamp}.json", f"{camera_id}_{timestamp}.json"):
            path = directory / name
            if path.is_file():
                return path
    return None


def load_label_payload(path: Optional[Path]) -> Optional[Mapping[str, Any]]:
    """Read a label manifest, returning None when it is missing or malformed."""
    if path is None:
        return None
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        LOG.debug("Cannot read label manifest %s: %s", path, exc)
        return None
    return payload if isinstance(payload, dict) else None


def _record_from_cv_response(
    camera_id: str,
    response: Mapping[str, Any],
    observed_at: str,
    source: str,
) -> Optional[VerdictRecord]:
    """Take the engine's measured severity verbatim; this tool is not a second classifier.

    /predict v2 reports `traffic_severity` from the detector. Only that token is
    persisted: counts are not rescaled through PCU weights, no capacity constant
    is applied, and no severity band is inferred from raw vehicle totals.
    """
    severity = normalize_label_severity(response.get("traffic_severity"))
    if severity is None:
        return None
    return VerdictRecord(
        camera_id=camera_id,
        severity=severity,
        confidence=_confidence(response.get("confidence")),
        source=source,
        observed_at=observed_at,
        method="cv_engine",
    )


def _record_from_label(
    camera_id: str,
    label: Mapping[str, Any],
    observed_at: str,
    source: str,
) -> Optional[VerdictRecord]:
    """Persist a label manifest's own traffic class and explicit confidence.

    Note text is not parsed: the retired notes embedded PCU/SI values, and
    re-deriving a class from them would resurrect the retired pipeline.
    """
    labels = label.get("labels")
    if not isinstance(labels, Mapping):
        return None
    severity = normalize_label_severity(labels.get("traffic"))
    if severity is None:
        return None
    declared = label.get("confidence")
    if declared is None:
        declared = labels.get("confidence")
    confidence = _confidence(declared) if declared is not None else 0.75
    return VerdictRecord(
        camera_id=camera_id,
        severity=severity,
        confidence=confidence,
        source=source,
        observed_at=observed_at,
        method="label_manifest",
    )


def analyze_frame(
    image_bytes: bytes,
    camera_id: str,
    observed_at: str,
    cv_client: Optional[CVEngineClient] = None,
    label_payload: Optional[Mapping[str, Any]] = None,
    source: str = "proof_archive",
) -> Tuple[Optional[VerdictRecord], str]:
    """Return the single measured verdict for a frame, or None when nothing measured it."""
    if cv_client is not None:
        response = cv_client.predict(image_bytes)
        if response is not None:
            record = _record_from_cv_response(camera_id, response, observed_at, source)
            if record is not None:
                return record, "cv_engine"
            LOG.warning("CV engine returned no measured severity for %s", camera_id)

    if label_payload is not None:
        record = _record_from_label(camera_id, label_payload, observed_at, source)
        if record is not None:
            return record, "label_manifest"

    return None, "unmeasured"

# ---------------------------------------------------------------------------
# SQLite schema and persistence
# ---------------------------------------------------------------------------


CREATE_TABLE_SQL = f"""
CREATE TABLE IF NOT EXISTS {TABLE_NAME} (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id   TEXT NOT NULL,
    severity    TEXT NOT NULL,
    confidence  REAL NOT NULL DEFAULT 0.0,
    source      TEXT NOT NULL DEFAULT '',
    observed_at TIMESTAMP NOT NULL,
    recorded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
)
"""

# Required columns of the honest #608-P2 contract. This tool no longer owns the
# schema: hotset_verdict_history (0007/0008) was retired by migration 0017, and
# writing PCU/direction rows back into it would resurrect a dropped table.
REQUIRED_COLUMNS = {
    "camera_id",
    "severity",
    "confidence",
    "source",
    "observed_at",
    "recorded_at",
}

INDEX_SPECS = (
    ("uq_hotset_verdict_history_v2_camera_observed", True, ("camera_id", "observed_at")),
    ("idx_hotset_verdict_history_v2_observed", False, ("observed_at",)),
)


def configure_connection(connection: sqlite3.Connection, read_only: bool = False) -> None:
    """Apply WAL journaling and a bounded busy timeout to a SQLite connection."""
    connection.execute("PRAGMA busy_timeout = 5000")
    if read_only:
        return
    try:
        connection.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError as exc:
        LOG.warning("Cannot enable WAL journal mode: %s", exc)


def _table_columns(connection: sqlite3.Connection) -> List[str]:
    rows = connection.execute(f"PRAGMA table_info({TABLE_NAME})").fetchall()
    return [str(row[1]) for row in rows]


def ensure_history_schema(connection: sqlite3.Connection) -> Dict[str, Any]:
    """Create the honest v2 history table and its indexes if absent.

    Returns a small report so callers can log exactly what changed. The schema
    matches go-server migration 0016 so creating it here never conflicts with
    the Go migrator.
    """
    report: Dict[str, Any] = {
        "created_table": False,
        "added_columns": [],
        "dropped_indexes": [],
        "created_indexes": [],
        "synced_migrations": [],
    }

    configure_connection(connection)
    columns = _table_columns(connection)
    if not columns:
        connection.execute(CREATE_TABLE_SQL)
        report["created_table"] = True
        columns = sorted(REQUIRED_COLUMNS)

    missing = REQUIRED_COLUMNS.difference(columns)
    if missing:
        raise sqlite3.DatabaseError(f"{TABLE_NAME} is missing required columns: {sorted(missing)}")

    existing_indexes = {
        str(row[1]): bool(row[2])
        for row in connection.execute(f"PRAGMA index_list({TABLE_NAME})").fetchall()
    }

    def _index_columns(name: str) -> List[str]:
        return [str(row[2]) for row in connection.execute(f"PRAGMA index_info({name})").fetchall()]

    for index_name, unique, columns_in_index in INDEX_SPECS:
        expected = list(columns_in_index)
        if index_name in existing_indexes and _index_columns(index_name) != expected:
            connection.execute(f"DROP INDEX {index_name}")
            report["dropped_indexes"].append(index_name)
            existing_indexes.pop(index_name, None)
        if index_name not in existing_indexes:
            uniqueness = "UNIQUE " if unique else ""
            column_list = ", ".join(columns_in_index)
            connection.execute(
                f"CREATE {uniqueness}INDEX IF NOT EXISTS {index_name} "
                f"ON {TABLE_NAME}({column_list})"
            )
            report["created_indexes"].append(index_name)

    connection.commit()
    return report


def connect_database(path: Path, read_only: bool = False) -> sqlite3.Connection:
    """Open the observation database with WAL journaling and a bounded busy timeout."""
    if read_only:
        if not path.is_file():
            raise FileNotFoundError(f"SQLite database not found: {path}")
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(path), timeout=10.0)
    configure_connection(connection, read_only=read_only)
    return connection


INSERT_SQL = f"""
INSERT OR IGNORE INTO {TABLE_NAME}
    (camera_id, severity, confidence, source, observed_at, recorded_at)
VALUES (?, ?, ?, ?, ?, ?)
"""


def insert_verdict_batch(
    connection: sqlite3.Connection,
    records: Sequence[VerdictRecord],
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> Tuple[int, int]:
    """Insert records in bounded transactions. Returns (attempted, inserted)."""
    if not records:
        return 0, 0
    size = max(1, int(batch_size))
    attempted = 0
    inserted = 0
    for start in range(0, len(records), size):
        chunk = records[start : start + size]
        # recorded_at must match Go's TimestampFixedLayout, so it is written
        # explicitly instead of relying on SQLite's CURRENT_TIMESTAMP layout.
        recorded_at = utc_now_timestamp()
        rows = [record.as_db_row() + (recorded_at,) for record in chunk]
        before = connection.total_changes
        with connection:
            connection.executemany(INSERT_SQL, rows)
        inserted += connection.total_changes - before
        attempted += len(rows)
    return attempted, inserted


# ---------------------------------------------------------------------------
# Verification and manifest helpers
# ---------------------------------------------------------------------------


def load_existing_keys(connection: sqlite3.Connection) -> set[Tuple[str, str]]:
    """Load existing (camera, observed_at) keys from the honest history."""
    rows = connection.execute(
        f"SELECT camera_id, observed_at FROM {TABLE_NAME}"
    ).fetchall()
    keys: set[Tuple[str, str]] = set()
    for camera_id, observed_at in rows:
        keys.add((str(camera_id), normalize_timestamp(observed_at)))
    return keys


def verify_records(
    connection: sqlite3.Connection,
    records: Sequence[VerdictRecord],
) -> Dict[str, Any]:
    """Compare generated records with persisted rows without writing anything."""
    table_row = connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (TABLE_NAME,),
    ).fetchone()
    if table_row is None:
        return {
            "table_present": False,
            "expected_records": len(records),
            "present_records": 0,
            "missing_records": len(records),
            "missing_samples": [],
        }

    try:
        existing = load_existing_keys(connection)
    except sqlite3.OperationalError as exc:
        return {
            "table_present": False,
            "expected_records": len(records),
            "present_records": 0,
            "missing_records": len(records),
            "missing_samples": [],
            "error": str(exc),
        }
    missing: List[Tuple[str, str]] = []
    present = 0
    seen: set[Tuple[str, str]] = set()
    for record in records:
        key = (record.camera_id, normalize_timestamp(record.observed_at))
        if key in seen:
            continue
        seen.add(key)
        if key in existing:
            present += 1
        else:
            missing.append(key)
    return {
        "table_present": True,
        "expected_records": len(seen),
        "present_records": present,
        "missing_records": len(missing),
        "missing_samples": [list(key) for key in missing[:20]],
    }


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    """Write JSON through a temporary file so readers never observe a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=False)
        handle.write("\n")
    os.replace(temporary, path)


def _resolve_labels_dir(explicit: Optional[Path], archive_dir: Path) -> Optional[Path]:
    if explicit is not None:
        return explicit if explicit.is_dir() else None
    candidate = archive_dir.parent / "labels" / archive_dir.name
    if candidate.is_dir():
        return candidate
    candidate = archive_dir / "labels" / archive_dir.name
    if candidate.is_dir():
        return candidate
    return None


def _relative_path(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# Ingestion pipeline
# ---------------------------------------------------------------------------


def run_ingest(args: argparse.Namespace) -> int:
    """Execute archive validation, analysis, persistence, and manifest emission."""
    archive_dir = Path(args.archive_dir).resolve()
    db_path = Path(args.db_path).resolve()
    manifest_path = Path(args.manifest_out).resolve()
    labels_dir = _resolve_labels_dir(Path(args.labels_dir).resolve() if args.labels_dir else None, archive_dir)

    if args.verify and args.dry_run:
        LOG.error("--verify and --dry-run are mutually exclusive")
        return 2

    frames, unrecognized = discover_frames(archive_dir)
    if args.limit is not None:
        frames = frames[: max(0, int(args.limit))]

    cv_client = CVEngineClient(args.cv_engine_url, timeout=args.cv_timeout) if args.cv_engine_url else None

    connection: Optional[sqlite3.Connection] = None
    schema_report: Dict[str, Any] = {}
    if args.verify:
        connection = connect_database(db_path, read_only=True)
    elif not args.dry_run:
        connection = connect_database(db_path, read_only=False)
        schema_report = ensure_history_schema(connection)
        LOG.info(
            "Schema ready: created_table=%s added_columns=%s created_indexes=%d",
            schema_report["created_table"],
            schema_report["added_columns"],
            len(schema_report["created_indexes"]),
        )

    frame_index: List[Dict[str, Any]] = []
    all_records: List[VerdictRecord] = []
    buffered_records: List[VerdictRecord] = []
    attempted_records = 0
    inserted_records = 0
    valid_frames = 0
    invalid_frames = 0
    analyzed_frames = 0
    analysis_errors = 0
    method_counts: Counter[str] = Counter()
    invalid_reasons: Counter[str] = Counter()
    valid_cameras: set[str] = set()
    timestamp_values: List[int] = []

    try:
        for position, frame in enumerate(frames, start=1):
            observed_at = safe_observed_at(frame.timestamp)
            if observed_at is None:
                invalid_frames += 1
                invalid_reasons["timestamp_out_of_range"] += 1
                frame_index.append(
                    {
                        "camera_id": frame.camera_id,
                        "timestamp": frame.timestamp,
                        "observed_at": "",
                        "event": frame.event,
                        "path": _relative_path(frame.path, archive_dir),
                        "valid": False,
                        "size_bytes": 0,
                        "sha256": "",
                        "method": "",
                        "verdicts": [],
                        "reason": "timestamp_out_of_range",
                    }
                )
                continue

            entry: Dict[str, Any] = {
                "camera_id": frame.camera_id,
                "timestamp": frame.timestamp,
                "observed_at": observed_at,
                "event": frame.event,
                "path": _relative_path(frame.path, archive_dir),
                "valid": False,
                "size_bytes": 0,
                "sha256": "",
                "method": "",
                "verdicts": [],
            }

            try:
                image_bytes = frame.path.read_bytes()
            except OSError as exc:
                invalid_frames += 1
                invalid_reasons["read_error"] += 1
                entry["reason"] = f"read_error: {exc}"
                frame_index.append(entry)
                continue

            entry["size_bytes"] = len(image_bytes)
            entry["sha256"] = hashlib.sha256(image_bytes).hexdigest()
            valid, reason = validate_jpeg_bytes(image_bytes)
            if not valid:
                invalid_frames += 1
                invalid_reasons[reason] += 1
                entry["reason"] = reason
                frame_index.append(entry)
                continue

            valid_frames += 1
            valid_cameras.add(frame.camera_id)
            timestamp_values.append(frame.timestamp)
            entry["valid"] = True

            label_path = find_label_path(labels_dir, archive_dir, frame.camera_id, frame.timestamp)
            label_payload = load_label_payload(label_path)

            try:
                record, method = analyze_frame(
                    image_bytes=image_bytes,
                    camera_id=frame.camera_id,
                    observed_at=observed_at,
                    cv_client=cv_client,
                    label_payload=label_payload,
                    source="proof_archive",
                )
            except Exception as exc:  # Defensive boundary around per-frame analysis.
                LOG.exception("Analysis failed for %s", frame.path)
                analysis_errors += 1
                entry["reason"] = f"analysis_error: {exc}"
                frame_index.append(entry)
                continue

            method_counts[method] += 1
            entry["method"] = method
            if record is None:
                entry["reason"] = "unmeasured"
                frame_index.append(entry)
                continue

            analyzed_frames += 1
            all_records.append(record)
            buffered_records.append(record)
            entry["verdicts"] = [record.as_manifest()]
            frame_index.append(entry)

            if connection is not None and not args.verify and not args.dry_run:
                if len(buffered_records) >= max(1, int(args.batch_size)):
                    attempted, inserted = insert_verdict_batch(connection, buffered_records, args.batch_size)
                    attempted_records += attempted
                    inserted_records += inserted
                    buffered_records.clear()

            if position % 500 == 0:
                LOG.info(
                    "Processed %d/%d frames (valid=%d invalid=%d records=%d)",
                    position,
                    len(frames),
                    valid_frames,
                    invalid_frames,
                    len(all_records),
                )

        if connection is not None and not args.verify and not args.dry_run and buffered_records:
            attempted, inserted = insert_verdict_batch(connection, buffered_records, args.batch_size)
            attempted_records += attempted
            inserted_records += inserted
            buffered_records.clear()

        verification: Optional[Dict[str, Any]] = None
        if args.verify and connection is not None:
            verification = verify_records(connection, all_records)
            LOG.info(
                "Verification: expected=%d present=%d missing=%d",
                verification["expected_records"],
                verification["present_records"],
                verification["missing_records"],
            )
    finally:
        if connection is not None:
            connection.close()

    timestamp_range: Dict[str, Any] = {}
    if timestamp_values:
        earliest = min(timestamp_values)
        latest = max(timestamp_values)
        timestamp_range = {
            "start_unix": earliest,
            "end_unix": latest,
            "start": to_rfc3339nano(earliest),
            "end": to_rfc3339nano(latest),
        }

    manifest: Dict[str, Any] = {
        "schema_version": 1,
        "provenance": "replayed",
        "source": "proof_archive",
        "generated_at": format_timestamp(datetime.now(timezone.utc)),
        "archive_dir": str(archive_dir),
        "labels_dir": str(labels_dir) if labels_dir else "",
        "db_path": str(db_path),
        "mode": "verify" if args.verify else ("dry_run" if args.dry_run else "ingest"),
        "total_frames": len(frames),
        "valid_frames": valid_frames,
        "invalid_frames": invalid_frames,
        "analysis_errors": analysis_errors,
        "analyzed_frames": analyzed_frames,
        "unique_cameras": len(valid_cameras),
        "camera_ids": sorted(valid_cameras),
        "timestamp_range": timestamp_range,
        "records_generated": len(all_records),
        "records_attempted": attempted_records,
        "records_inserted": inserted_records,
        "records_skipped_existing": max(0, attempted_records - inserted_records),
        "unmeasured_frames": method_counts.get("unmeasured", 0),
        "method_counts": dict(sorted(method_counts.items())),
        "invalid_reasons": dict(sorted(invalid_reasons.items())),
        "unrecognized_files": unrecognized[:100],
        "unrecognized_file_count": len(unrecognized),
        "schema_migration": schema_report,
        "verification": verification,
        "frame_index": frame_index if len(frame_index) <= 200 else frame_index[:100],
        "frame_index_sampled": len(frame_index) > 200,
        "frame_index_total": len(frame_index),
    }
    write_json_atomic(manifest_path, manifest)

    LOG.info(
        "Manifest written to %s (frames=%d valid=%d invalid=%d records=%d inserted=%d)",
        manifest_path,
        len(frames),
        valid_frames,
        invalid_frames,
        len(all_records),
        inserted_records,
    )

    if args.verify:
        if verification is None or not verification.get("table_present", False):
            LOG.error("Verification failed: %s table is not present", TABLE_NAME)
            return 1
        if verification.get("missing_records", 0) > 0:
            LOG.error("Verification failed: %d records are missing", verification["missing_records"])
            return 1
        LOG.info("Verification passed: all generated records are present")
        return 0

    if valid_frames == 0:
        LOG.error("No valid frames were discovered in %s", archive_dir)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI parser for the proof archive ingester."""
    parser = argparse.ArgumentParser(
        description="Replay proof-archive frames into hotset_verdict_history_v2.",
    )
    parser.add_argument(
        "--archive-dir",
        default=str(DEFAULT_ARCHIVE_DIR),
        help="Proof archive root containing <camera_id>/<timestamp>_<event>.jpg files.",
    )
    parser.add_argument(
        "--db-path",
        default=str(DEFAULT_DB_PATH),
        help="SQLite database path (default: services/go-server/data/camera-view.db).",
    )
    parser.add_argument(
        "--manifest-out",
        default=str(DEFAULT_MANIFEST_PATH),
        help="Replay manifest output path (default: data/proof_archive_manifest.json).",
    )
    parser.add_argument("--limit", type=int, default=None, help="Maximum number of frames to process.")
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help="SQLite insert batch size (default: 500).",
    )
    parser.add_argument("--verify", action="store_true", help="Verify existing rows without modifying the database.")
    parser.add_argument("--dry-run", action="store_true", help="Parse and validate frames without writing to SQLite.")
    parser.add_argument(
        "--cv-engine-url",
        default=os.environ.get("CV_ENGINE_URL", DEFAULT_CV_ENGINE_URL),
        help="CV engine base URL. Set an empty string to ingest label manifests only.",
    )
    parser.add_argument("--cv-timeout", type=float, default=10.0, help="CV engine request timeout in seconds.")
    parser.add_argument(
        "--labels-dir",
        default=None,
        help="Optional Draft-07 label directory. Auto-detected under the proof archive when omitted.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point."""
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.batch_size <= 0:
        parser.error("--batch-size must be greater than zero")
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be zero or greater")

    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        return run_ingest(args)
    except (FileNotFoundError, sqlite3.Error, OSError) as exc:
        LOG.error("Ingestion failed: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
