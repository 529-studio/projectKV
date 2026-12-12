#!/usr/bin/env python3
"""
calibrate_camera_thresholds.py — Per-camera severity thresholds for #608 P4.

The pre-P4 engine applied one count boundary set to all 837 cameras. A 12-lane
arterial and a two-lane crossroad do not congest at the same vehicle count, so the
serving policy is per camera.

Input is the evaluation payload from `eval_detection.py` (it carries per-frame
counts and the scene truth). Output defaults to
`<dataset>/candidate_policy.yaml`; `configs/cv_camera_policy.yaml` is written only
with `--promote`, and only when the severity truth is human-reviewed.

A camera is added to the allowlist only when the calibration has enough support
and beats the default thresholds by `--min-gain` on the training-split frames.
Everything else stays unlisted, and the CV engine answers UNKNOWN for it: an
uncalibrated camera must not borrow another camera's thresholds.

Usage:
  python3 tools/eval/calibrate_camera_thresholds.py \
      --predictions docs/reports/cv_p4_train.json \
      --policy-version cv_vn_640_candidate_1
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import (  # noqa: E402
    SEVERITY_ORDER,
    classify_severity,
    default_thresholds,
    severity_report,
    write_policy_file,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("calibrate-camera-thresholds")


def quantile_values(counts: Sequence[int], steps: int = 12) -> List[int]:
    """Candidate boundaries drawn from the observed count distribution."""
    if not counts:
        return [1, 3, 5, 8, 12, 16, 20, 25, 30, 35, 45, 60]
    ordered = sorted(counts)
    values = {1, max(ordered)}
    for step in range(1, steps):
        index = int(round(step / steps * (len(ordered) - 1)))
        values.add(max(1, ordered[index]))
    return sorted(values)


def grid_thresholds(candidates: Sequence[int]) -> Iterable[Dict[str, int]]:
    """Every valid (clear < moderate < heavy) triple from the candidates."""
    values = sorted(set(int(value) for value in candidates if int(value) >= 0))
    for i, clear_max in enumerate(values):
        for j in range(i + 1, len(values)):
            for k in range(j + 1, len(values)):
                yield {
                    "clear_max": clear_max,
                    "moderate_max": values[j],
                    "heavy_max": values[k],
                }


def truth_for(entry: Dict[str, Any]) -> Tuple[str, str]:
    """Return (label, provenance) for a per-frame entry.

    A human severity label in the provenance row wins. Otherwise the harvester
    label is used and tagged as an automatic heuristic, so a policy fitted on it
    cannot be promoted as human-reviewed evidence.
    """
    human_truth = str(entry.get("severity_truth") or "").upper()
    human_source = str(entry.get("severity_source") or "")
    if human_truth in SEVERITY_ORDER and human_source.startswith("human"):
        return human_truth, human_source
    truth = str(entry.get("harvester_traffic") or "unknown").upper()
    if truth not in SEVERITY_ORDER:
        return truth, ""
    return truth, "auto_harvester"


def truth_source_summary(
    per_frame: Dict[str, Any], camera_id: Optional[str] = None
) -> Dict[str, int]:
    summary: Dict[str, int] = {}
    for entry in per_frame.values():
        if camera_id is not None and entry.get("camera_id") != camera_id:
            continue
        _truth, source = truth_for(entry)
        if source:
            summary[source] = summary.get(source, 0) + 1
    return summary


def frame_severity_rows(
    per_frame: Dict[str, Any], camera_id: Optional[str] = None
) -> List[Tuple[int, str]]:
    rows: List[Tuple[int, str]] = []
    for entry in per_frame.values():
        if camera_id is not None and entry.get("camera_id") != camera_id:
            continue
        truth, _source = truth_for(entry)
        if truth not in SEVERITY_ORDER:
            continue
        rows.append((int(entry.get("boxes") or 0), truth))
    return rows


def calibrate_camera(
    rows: Sequence[Tuple[int, str]],
    default: Dict[str, int],
    min_frames: int,
    min_support_per_class: int,
) -> Dict[str, Any]:
    support = {label: 0 for label in SEVERITY_ORDER}
    for _count, truth in rows:
        support[truth] += 1
    representable = [label for label in SEVERITY_ORDER if support[label] >= min_support_per_class]
    baseline_truths = [truth for _count, truth in rows]
    baseline_predictions = [classify_severity(count, default) for count, _truth in rows]
    baseline = severity_report(baseline_truths, baseline_predictions)

    result: Dict[str, Any] = {
        "frames": len(rows),
        "support": support,
        "representable_classes": representable,
        "baseline": {
            "thresholds": dict(default),
            "macro_f1": baseline["macro_f1"],
            "congested_recall": baseline["congested_recall"],
        },
        "calibrated": None,
        "status": "insufficient_support",
    }
    if len(rows) < min_frames or len(representable) < 2:
        return result

    counts = [count for count, _truth in rows]
    candidates = quantile_values(counts)
    best: Optional[Dict[str, Any]] = None
    for thresholds in grid_thresholds(candidates):
        predictions = [classify_severity(count, thresholds) for count, _truth in rows]
        report = severity_report(baseline_truths, predictions)
        macro_f1 = report["macro_f1"]
        if macro_f1 is None:
            continue
        # Tie-break on CONGESTED recall: a missed jam is the failure mode that
        # matters for a rider deciding whether to enter the corridor.
        key = (macro_f1, report["congested_recall"] or 0.0, -sum(thresholds.values()))
        if best is None or key > best["key"]:
            best = {
                "key": key,
                "thresholds": dict(thresholds),
                "macro_f1": macro_f1,
                "congested_recall": report["congested_recall"],
            }
    if best is None:
        return result

    gain = best["macro_f1"] - (baseline["macro_f1"] or 0.0)
    result["calibrated"] = {
        "thresholds": best["thresholds"],
        "macro_f1": best["macro_f1"],
        "congested_recall": best["congested_recall"],
        "gain_over_default": gain,
    }
    if gain <= 0:
        result["status"] = "no_improvement"
    else:
        result["status"] = "improved"
    return result


def isotonic_points(
    pairs: Sequence[Tuple[float, bool]], min_points: int = 2, max_bins: int = 12
) -> Optional[List[List[float]]]:
    """Fit a monotone score -> P(correct) map with pool-adjacent-violators.

    The engine reports a detection score as its confidence. That number is not a
    probability that the severity label is right, so the gate's ECE target can
    only be met by mapping it to an observed frequency. PAV is the isotonic fit:
    it pools adjacent blocks until the fitted values are non-decreasing.
    """
    if len(pairs) < min_points:
        return None
    ordered = sorted((float(score), 1.0 if correct else 0.0) for score, correct in pairs)
    # Equal-count bins first: a map with one point per frame would memorise the
    # calibration split and turn a confidence into a lookup table.
    bin_count = max(1, min(max_bins, len(ordered)))
    binned: List[Tuple[float, float]] = []
    for index in range(bin_count):
        start = index * len(ordered) // bin_count
        end = (index + 1) * len(ordered) // bin_count
        chunk = ordered[start:end]
        if not chunk:
            continue
        binned.append(
            (sum(score for score, _ in chunk) / len(chunk), sum(target for _, target in chunk) / len(chunk))
        )
    blocks: List[List[float]] = []  # [x_sum, weight, y_sum]
    for score, target in binned:
        blocks.append([score, 1.0, target])
        while len(blocks) > 1 and blocks[-2][2] / blocks[-2][1] > blocks[-1][2] / blocks[-1][1]:
            x_sum, weight, y_sum = blocks.pop()
            blocks[-1][0] += x_sum
            blocks[-1][1] += weight
            blocks[-1][2] += y_sum
    points: List[List[float]] = []
    for x_sum, weight, y_sum in blocks:
        x = round(min(1.0, max(0.0, x_sum / weight)), 4)
        y = round(min(1.0, max(0.0, y_sum / weight)), 4)
        if points and x == points[-1][0]:
            # A tie at the same score collapses to one point; the fit is a step
            # function, so two entries at one x would be ambiguous on lookup.
            points[-1][1] = max(points[-1][1], y)
            continue
        points.append([x, y])
    # The engine clamps outside the fitted range; pin the ends so a score of 0 or
    # 1 cannot map to an interior value.
    if points[0][0] > 0.0:
        points.insert(0, [0.0, points[0][1]])
    if points[-1][0] < 1.0:
        points.append([1.0, points[-1][1]])
    for previous, current in zip(points, points[1:]):
        if current[1] < previous[1]:
            current[1] = previous[1]
    return points


def confidence_pairs(
    per_frame: Dict[str, Any],
    thresholds_by_camera: Dict[str, Dict[str, int]],
    default: Dict[str, int],
) -> List[Tuple[float, bool]]:
    """(mean_score, severity correct) on the calibrated serving population.

    Only cameras the resulting policy would actually serve contribute. A camera
    that stays outside the allowlist answers UNKNOWN in production, so counting
    its default-threshold prediction here would fit the confidence map on a
    population that is never served.
    """
    pairs: List[Tuple[float, bool]] = []
    for entry in per_frame.values():
        camera_id = str(entry.get("camera_id") or "")
        if camera_id not in thresholds_by_camera:
            continue
        truth, _source = truth_for(entry)
        if truth not in SEVERITY_ORDER:
            continue
        counts = int(entry.get("boxes") or 0)
        if counts <= 0:
            continue
        thresholds = thresholds_by_camera.get(camera_id, default)
        severity = classify_severity(counts, thresholds)
        if severity == "UNKNOWN":
            continue
        pairs.append((float(entry.get("mean_score") or 0.0), severity == truth))
    return pairs


def build_policy(
    per_frame: Dict[str, Any],
    min_frames: int,
    min_support_per_class: int,
    min_gain: float,
    policy_version: str,
    max_cameras: int,
    fit_confidence: bool = True,
    allowed_cameras: Optional[Sequence[str]] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    default = default_thresholds()
    cameras: List[Dict[str, Any]] = []
    report: Dict[str, Any] = {}
    allowed = {str(camera_id) for camera_id in allowed_cameras or []} or None
    cameras_found = {
        str(entry.get("camera_id"))
        for entry in per_frame.values()
        if entry.get("camera_id")
    }
    if allowed is not None:
        cameras_found &= allowed
    all_cameras = sorted(cameras_found)
    for camera_id in all_cameras:
        rows = frame_severity_rows(per_frame, camera_id)
        outcome = calibrate_camera(rows, default, min_frames, min_support_per_class)
        report[camera_id] = outcome
        calibrated = outcome.get("calibrated") or {}
        if outcome["status"] != "improved":
            continue
        if calibrated.get("gain_over_default", 0.0) < min_gain:
            report[camera_id]["status"] = "gain_below_threshold"
            continue
        camera_truth_sources = truth_source_summary(per_frame, camera_id)
        cameras.append(
            {
                "camera_id": camera_id,
                "thresholds": calibrated["thresholds"],
                "calibration": {
                    "source": "human_reviewed_severity"
                    if camera_truth_sources
                    and all(
                        source.startswith("human")
                        for source in camera_truth_sources
                    )
                    else "harvester_scene_labels",
                    "frames": outcome["frames"],
                    "macro_f1": round(calibrated["macro_f1"], 4),
                    "congested_recall": (
                        round(calibrated["congested_recall"], 4)
                        if calibrated["congested_recall"] is not None
                        else None
                    ),
                    "gain_over_default": round(calibrated["gain_over_default"], 4),
                    "support": outcome["support"],
                },
            }
        )
    cameras.sort(
        key=lambda entry: entry["calibration"]["gain_over_default"], reverse=True
    )
    cameras = cameras[:max_cameras]
    thresholds_by_camera = {
        entry["camera_id"]: entry["thresholds"] for entry in cameras
    }
    calibration = None
    pairs: List[Tuple[float, bool]] = []
    if fit_confidence:
        pairs = confidence_pairs(per_frame, thresholds_by_camera, default)
        points = isotonic_points(pairs, min_points=20)
        if points:
            calibration = {"method": "isotonic", "points": points}
    policy = {
        "schema_version": 1,
        "policy_version": policy_version,
        "default_thresholds": default,
        "cameras": cameras,
        "severity_confidence_calibration": calibration,
    }
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "severity_confidence_calibration_points": len(
            (calibration or {}).get("points") or []
        ),
        "confidence_samples": len(pairs),
        "policy_version": policy_version,
        "default_thresholds": default,
        "cameras_evaluated": len(all_cameras),
        "cameras_allowlisted": len(cameras),
        "cameras_unlisted": len(all_cameras) - len(cameras),
        "truth_source_summary": truth_source_summary(per_frame),
        "report": report,
    }
    return policy, summary


def default_candidate_path(payload: Dict[str, Any]) -> Path:
    """Write beside the dataset when the payload names it, else under data/."""
    dataset = (payload.get("data_provenance") or {}).get("dataset")
    if dataset:
        return Path(dataset) / "candidate_policy.yaml"
    return REPO_ROOT / "data" / "cv_detect_v1" / "candidate_policy.yaml"


def refuse_unreviewed_promotion(per_frame: Dict[str, Any]) -> None:
    summary = truth_source_summary(per_frame)
    if not summary or any(not source.startswith("human") for source in summary):
        raise SystemExit(
            "refusing to write a serving policy: severity truth is not human-reviewed "
            f"({summary or 'no labels'})"
        )


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Calibrate per-camera severity thresholds.")
    parser.add_argument("--predictions", type=Path, required=True, help="eval_detection.py JSON payload")
    parser.add_argument(
        "--policy-out",
        type=Path,
        default=None,
        help="candidate policy path (default: <dataset>/candidate_policy.yaml)",
    )
    parser.add_argument("--summary-out", type=Path, default=None)
    parser.add_argument("--policy-version", default="cv_vn_640_candidate_1")
    parser.add_argument("--min-frames", type=int, default=30)
    parser.add_argument("--min-support-per-class", type=int, default=5)
    parser.add_argument("--min-gain", type=float, default=0.02)
    parser.add_argument("--max-cameras", type=int, default=32)
    parser.add_argument(
        "--policy-in",
        type=Path,
        default=None,
        help="restrict calibration to cameras already allowlisted by this policy",
    )
    parser.add_argument(
        "--promote",
        action="store_true",
        help="write to the serving policy path; requires human-reviewed severity truth",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    payload = json.loads(args.predictions.read_text(encoding="utf-8"))
    if payload.get("split") != "train":
        raise SystemExit(
            f"calibration must use the train split, got {payload.get('split')!r}; "
            "fitting thresholds on val/test leaks the gate"
        )
    per_frame = payload.get("per_frame") or {}
    if not per_frame:
        raise SystemExit("predictions payload carries no per_frame entries")

    serving_path = (REPO_ROOT / "configs" / "cv_camera_policy.yaml").resolve()
    policy_out = args.policy_out or default_candidate_path(payload)
    if policy_out.resolve() == serving_path:
        if not args.promote:
            raise SystemExit(
                f"{policy_out} is the serving policy; write a candidate and pass --promote "
                "only after the gate passes"
            )
        refuse_unreviewed_promotion(per_frame)

    allowed_cameras = None
    if args.policy_in:
        from detection_dataset import load_policy_file

        allowed_cameras = sorted(load_policy_file(args.policy_in)["cameras"])

    policy, summary = build_policy(
        per_frame=per_frame,
        min_frames=args.min_frames,
        min_support_per_class=args.min_support_per_class,
        min_gain=args.min_gain,
        policy_version=args.policy_version,
        max_cameras=args.max_cameras,
        allowed_cameras=allowed_cameras,
    )
    write_policy_file(policy_out, policy)
    logger.info(
        "policy %s: %d/%d cameras allowlisted (%d unlisted -> UNKNOWN); written to %s",
        args.policy_version,
        summary["cameras_allowlisted"],
        summary["cameras_evaluated"],
        summary["cameras_unlisted"],
        policy_out,
    )
    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
