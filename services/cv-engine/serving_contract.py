#!/usr/bin/env python3
"""
serving_contract.py — Taxonomy and per-camera policy shared by engine and tooling.

This module is the single source of truth for what the CV engine serves:

  - the four-class Vietnamese taxonomy (motorcycle, car, bus, truck)
  - the COCO-to-taxonomy mapping used by pre-labelling
  - the per-camera count thresholds that map detections to scene severity
  - the `configs/cv_camera_policy.yaml` document contract

It is copied into the engine image next to `server.py`, and the offline dataset,
evaluation and calibration tools import it from `services/cv-engine`. A second
copy of these definitions is what lets a model trained on class order A be served
by an engine that believes class order B; there is deliberately only one.

Stdlib only. PyYAML is imported lazily for YAML policies; JSON is accepted too.

Zero-emoji, 100% English (AGENTS.md Rule 1).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CLASS_NAMES: Tuple[str, ...] = ("motorcycle", "car", "bus", "truck")
CLASS_IDS: Dict[str, int] = {name: idx for idx, name in enumerate(CLASS_NAMES)}

# COCO class index -> Vietnamese taxonomy index. Only the four vehicle classes are
# part of the serving contract; every other COCO class is discarded at pre-label
# time, never remapped into a vehicle bucket.
COCO_TO_VN: Dict[int, int] = {
    3: CLASS_IDS["motorcycle"],
    2: CLASS_IDS["car"],
    5: CLASS_IDS["bus"],
    7: CLASS_IDS["truck"],
}

SEVERITY_ORDER: Tuple[str, ...] = ("CLEAR", "MODERATE", "HEAVY", "CONGESTED")

POLICY_SCHEMA_VERSION = 1


def default_thresholds() -> Dict[str, int]:
    """Count boundaries matching the pre-P4 engine behaviour."""
    return {"clear_max": 8, "moderate_max": 20, "heavy_max": 35}


def classify_severity(vehicles: int, thresholds: Optional[Dict[str, Any]] = None) -> str:
    """Map a detection count to severity; zero detections is always UNKNOWN.

    Per-camera thresholds exist because a 12-lane arterial and a two-lane
    intersection cannot share one count boundary. The threshold document is the
    same one the CV engine loads, so training-time evaluation and serving agree.
    """
    if vehicles <= 0:
        return "UNKNOWN"
    limits = default_thresholds()
    if thresholds:
        for key in limits:
            if thresholds.get(key) is not None:
                limits[key] = int(thresholds[key])
    ordered = sorted(
        (limits["clear_max"], limits["moderate_max"], limits["heavy_max"])
    )
    if vehicles <= ordered[0]:
        return "CLEAR"
    if vehicles <= ordered[1]:
        return "MODERATE"
    if vehicles <= ordered[2]:
        return "HEAVY"
    return "CONGESTED"


class PolicyError(ValueError):
    """Raised when the camera policy document violates its contract."""


def parse_policy_document(document: Any) -> Dict[str, Any]:
    """Validate and normalise a parsed policy document.

    Contract:
      schema_version: 1
      policy_version: string
      default_thresholds: {clear_max, moderate_max, heavy_max}
      cameras: [ {camera_id, corridor?, thresholds?, calibration?, notes?} ]
    """
    if not isinstance(document, dict):
        raise PolicyError("policy document must be a mapping")
    if document.get("schema_version") != POLICY_SCHEMA_VERSION:
        raise PolicyError(
            f"schema_version must be {POLICY_SCHEMA_VERSION}, got {document.get('schema_version')!r}"
        )
    policy_version = document.get("policy_version")
    if not isinstance(policy_version, str) or not policy_version.strip():
        raise PolicyError("policy_version must be a non-empty string")

    default = _parse_thresholds(
        document.get("default_thresholds"), field_name="default_thresholds"
    )
    calibration = _parse_confidence_calibration(document.get("severity_confidence_calibration"))

    cameras_payload = document.get("cameras") or []
    if not isinstance(cameras_payload, list):
        raise PolicyError("cameras must be a list")
    cameras: Dict[str, Dict[str, Any]] = {}
    for entry in cameras_payload:
        if not isinstance(entry, dict):
            raise PolicyError("each camera entry must be a mapping")
        camera_id = str(entry.get("camera_id") or "").strip().lower()
        if not camera_id:
            raise PolicyError("camera entry is missing camera_id")
        if camera_id in cameras:
            raise PolicyError(f"duplicate camera_id {camera_id}")
        thresholds = _parse_thresholds(
            entry.get("thresholds") or default,
            field_name=f"cameras[{camera_id}].thresholds",
        )
        camera_entry: Dict[str, Any] = {
            "camera_id": camera_id,
            "thresholds": thresholds,
        }
        for optional_key in ("corridor", "notes", "calibration"):
            if entry.get(optional_key) is not None:
                camera_entry[optional_key] = entry[optional_key]
        cameras[camera_id] = camera_entry

    return {
        "schema_version": POLICY_SCHEMA_VERSION,
        "policy_version": policy_version.strip(),
        "default_thresholds": default,
        "cameras": cameras,
        "severity_confidence_calibration": calibration,
    }


def _parse_confidence_calibration(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate the monotone score -> P(severity correct) map.

    The map is fitted on the training split (`calibrate_camera_thresholds.py`) and
    applied both by the evaluation and by the serving engine, so a reported
    confidence means the same thing in evidence and in the API.
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise PolicyError("severity_confidence_calibration must be a mapping")
    method = raw.get("method")
    if method != "isotonic":
        raise PolicyError("severity_confidence_calibration.method must be 'isotonic'")
    points = raw.get("points")
    if not isinstance(points, list) or len(points) < 2:
        raise PolicyError("severity_confidence_calibration.points must hold >= 2 pairs")
    parsed: List[Tuple[float, float]] = []
    for index, point in enumerate(points):
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise PolicyError(f"severity_confidence_calibration.points[{index}] must be a pair")
        x, y = point
        for value in (x, y):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise PolicyError(
                    f"severity_confidence_calibration.points[{index}] must be numeric"
                )
            if not 0.0 <= float(value) <= 1.0:
                raise PolicyError(
                    f"severity_confidence_calibration.points[{index}] must lie in [0, 1]"
                )
        if parsed and float(x) < parsed[-1][0]:
            raise PolicyError("severity_confidence_calibration.points must be sorted by score")
        parsed.append((float(x), float(y)))
    for previous, current in zip(parsed, parsed[1:]):
        if current[1] < previous[1]:
            raise PolicyError(
                "severity_confidence_calibration must be monotonically non-decreasing"
            )
    # Normalised form keeps the same shape it validates, so a parsed document can be
    # rendered and parsed again without a special case.
    return {"method": "isotonic", "points": parsed}


def calibrate_confidence(
    score: float, points: Optional[Sequence[Tuple[float, float]]]
) -> float:
    """Map a raw detection score to a calibrated severity confidence.

    Piecewise linear between the fitted points, clamped outside them. Without a
    map the score passes through unchanged, which is the pre-P4 behaviour.
    """
    if not points:
        return max(0.0, min(1.0, float(score)))
    clamped = max(0.0, min(1.0, float(score)))
    if clamped <= points[0][0]:
        return float(points[0][1])
    if clamped >= points[-1][0]:
        return float(points[-1][1])
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= clamped <= x1:
            if x1 == x0:
                return float(y1)
            weight = (clamped - x0) / (x1 - x0)
            return float(y0 + weight * (y1 - y0))
    return float(points[-1][1])


def _parse_thresholds(raw: Any, field_name: str) -> Dict[str, int]:
    if not isinstance(raw, dict):
        raise PolicyError(f"{field_name} must be a mapping")
    parsed: Dict[str, int] = {}
    for key in ("clear_max", "moderate_max", "heavy_max"):
        if key not in raw:
            raise PolicyError(f"{field_name} is missing {key}")
        value = raw[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise PolicyError(f"{field_name}.{key} must be an integer")
        if value < 0:
            raise PolicyError(f"{field_name}.{key} must be >= 0")
        parsed[key] = value
    if not (parsed["clear_max"] < parsed["moderate_max"] < parsed["heavy_max"]):
        raise PolicyError(
            f"{field_name} must satisfy clear_max < moderate_max < heavy_max"
        )
    return parsed


def load_policy_file(path: str | Path) -> Dict[str, Any]:
    """Load a YAML (or JSON) camera policy and validate it."""
    policy_path = Path(path)
    raw = policy_path.read_text(encoding="utf-8")
    if policy_path.suffix.lower() == ".json":
        document = json.loads(raw)
    else:
        try:
            import yaml  # type: ignore
        except ImportError as exc:  # pragma: no cover - engine image installs PyYAML
            raise PolicyError(
                "PyYAML is required to read YAML policies; install it or use a .json policy"
            ) from exc
        document = yaml.safe_load(raw)
    return parse_policy_document(document)


def render_policy_yaml(policy: Dict[str, Any]) -> str:
    """Render a validated policy back to the reviewable YAML contract."""
    parsed = parse_policy_document(policy)
    lines = [
        "# Per-camera serving policy for the #608 P4 Vietnamese detector.",
        "# Unlisted cameras return UNKNOWN: an uncalibrated camera must never",
        "# inherit another camera's severity thresholds.",
        f"schema_version: {POLICY_SCHEMA_VERSION}",
        f"policy_version: {_yaml_scalar(parsed['policy_version'])}",
        "default_thresholds:",
    ]
    for key in ("clear_max", "moderate_max", "heavy_max"):
        lines.append(f"  {key}: {parsed['default_thresholds'][key]}")
    calibration = parsed.get("severity_confidence_calibration")
    if calibration:
        lines.append("severity_confidence_calibration:")
        lines.append("  method: isotonic")
        lines.append("  points:")
        for x, y in calibration["points"]:
            lines.append(f"    - [{x:.4f}, {y:.4f}]")
    cameras = sorted(parsed["cameras"].values(), key=lambda entry: entry["camera_id"])
    if not cameras:
        lines.append("cameras: []")
    else:
        lines.append("cameras:")
        for entry in cameras:
            lines.append(f"  - camera_id: {_yaml_scalar(entry['camera_id'])}")
            if entry.get("corridor"):
                lines.append(f"    corridor: {_yaml_scalar(entry['corridor'])}")
            if entry.get("notes"):
                lines.append(f"    notes: {_yaml_scalar(entry['notes'])}")
            lines.append("    thresholds:")
            for key in ("clear_max", "moderate_max", "heavy_max"):
                lines.append(f"      {key}: {entry['thresholds'][key]}")
            if entry.get("calibration"):
                lines.append(f"    calibration: {_yaml_scalar(entry['calibration'])}")
    return "\n".join(lines) + "\n"


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, (int, float)):
        return str(value)
    # JSON double-quoted strings are valid YAML 1.2 scalars. Quoting every string
    # avoids implicit YAML typing (`yes`, `null`, `001`) as well as plain-scalar
    # injection, and keeps rendering independent of an optional PyYAML install.
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    return json.dumps(text, ensure_ascii=False)


def write_policy_file(path: Path, policy: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_policy_yaml(policy), encoding="utf-8")


def policy_lookup(policy: Dict[str, Any], camera_id: str) -> Optional[Dict[str, Any]]:
    cameras = policy.get("cameras") or {}
    return cameras.get(str(camera_id or "").strip().lower())
