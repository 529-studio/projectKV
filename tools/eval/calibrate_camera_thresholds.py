#!/usr/bin/env python3
"""
calibrate_camera_thresholds.py - Fit severity thresholds and the per-camera allowlist.

Issue #608 P4. The engine maps a measured vehicle count to a severity band. Those
cutoffs are a policy decision, not a perception claim, so they are fitted here
against labelled frames and written to ``configs/cv_camera_policy.yaml`` as JSON
(valid YAML, so the stdlib-only cv-engine image can parse it without a YAML
dependency).

A camera is admitted only when:

  * it has at least ``--min-frames`` labelled frames,
  * every severity class appears in its labels,
  * its fitted macro F1 clears ``--camera-f1-gate``,
  * and, when ``--eval-json`` from ``eval_detection.py`` is supplied, that report
    already marks the split PASS.

Cameras outside the policy are not scheduled, so their verdict stays `UNKNOWN`
instead of being guessed.

Usage:
    python3 tools/eval/calibrate_camera_thresholds.py \
        --labels-dir data/detect/labels/val --meta-dir data/detect/meta/val \
        --eval-json docs/reports/cv_detection_eval.json \
        --out configs/cv_camera_policy.yaml
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]

SEVERITIES: Tuple[str, ...] = ("CLEAR", "MODERATE", "HEAVY", "CONGESTED")
RANK = {severity: index for index, severity in enumerate(SEVERITIES)}
DEFAULT_MIN_FRAMES = 40
DEFAULT_CAMERA_F1_GATE = 0.60

POLICY_HEADER = {
    "schema_version": 1,
    "contract": "Issue #608 P4",
    # JSON body: valid YAML, parsed by the cv-engine with json.load. The image
    # installs no YAML library and must not gain one for a config file.
    "format": "json",
}


class DatasetError(ValueError):
    """Raised when the split does not follow the documented layout."""


def parse_counts(path: Path) -> int:
    """Count detection boxes in one YOLO label file."""
    if not path.is_file():
        return 0
    total = 0
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        if len(line.split()) < 5:
            raise DatasetError(f"{path}:{number}: expected 5 fields")
        total += 1
    return total


def load_split(labels_dir: Path, meta_dir: Path) -> List[Tuple[str, int, str]]:
    """Return (camera_id, vehicle_count, traffic) for every labelled frame."""
    if not labels_dir.is_dir():
        raise DatasetError(f"labels directory not found: {labels_dir}")
    if not meta_dir.is_dir():
        raise DatasetError(f"metadata directory not found: {meta_dir}")
    rows: List[Tuple[str, int, str]] = []
    for meta_path in sorted(meta_dir.glob("*.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        camera_id = str(meta.get("camera_id") or "").strip()
        if not camera_id:
            raise DatasetError(f"{meta_path}: missing camera_id")
        traffic = str(meta.get("traffic") or "").strip().upper()
        if traffic not in SEVERITIES:
            raise DatasetError(f"{meta_path}: traffic must be one of {SEVERITIES}")
        count = parse_counts(labels_dir / f"{meta_path.stem}.txt")
        rows.append((camera_id, count, traffic))
    if not rows:
        raise DatasetError(f"no metadata found in {meta_dir}")
    return rows


def classify(count: int, thresholds: Sequence[int]) -> str:
    if count <= thresholds[0]:
        return "CLEAR"
    if count <= thresholds[1]:
        return "MODERATE"
    if count <= thresholds[2]:
        return "HEAVY"
    return "CONGESTED"


def severity_f1(samples: Sequence[Tuple[int, str]], thresholds: Sequence[int]) -> Tuple[float, Dict[str, float]]:
    """Macro F1 over the severity classes that actually appear in the labels."""
    confusion = {actual: {predicted: 0 for predicted in SEVERITIES} for actual in SEVERITIES}
    for count, actual in samples:
        confusion[actual][classify(count, thresholds)] += 1
    f1_by_class: Dict[str, float] = {}
    for cls in SEVERITIES:
        tp = confusion[cls][cls]
        fp = sum(confusion[actual][cls] for actual in SEVERITIES if actual != cls)
        fn = sum(confusion[cls][predicted] for predicted in SEVERITIES if predicted != cls)
        support = tp + fn
        if support == 0:
            continue
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / support
        f1_by_class[cls] = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    macro = sum(f1_by_class.values()) / len(f1_by_class) if f1_by_class else 0.0
    return macro, f1_by_class


def fit_thresholds(samples: Sequence[Tuple[int, str]]) -> Tuple[List[int], float]:
    """Grid-search three ascending count cutoffs maximising macro F1.

    Candidate cutoffs are the observed counts, which is enough for a monotone
    count -> band policy and keeps the search bounded (n <= a few thousand).
    """
    counts = sorted({count for count, _ in samples})
    if len(counts) < 4:
        raise DatasetError("at least four distinct vehicle counts are required to fit three cutoffs")
    best: Tuple[List[int], float] = ([counts[0], counts[1], counts[2]], -1.0)
    for i in range(len(counts) - 2):
        for j in range(i + 1, len(counts) - 1):
            for k in range(j + 1, len(counts)):
                thresholds = [counts[i], counts[j], counts[k]]
                macro, _ = severity_f1(samples, thresholds)
                if macro > best[1]:
                    best = (thresholds, macro)
    return best[0], round(best[1], 4)


def split_eval_verdict(eval_payload: Optional[Dict[str, Any]]) -> Optional[str]:
    if not eval_payload:
        return None
    verdict = str(eval_payload.get("verdict") or "").strip().upper()
    return verdict or None


def build_policy(
    rows: Sequence[Tuple[str, int, str]],
    eval_payload: Optional[Dict[str, Any]],
    min_frames: int,
    camera_f1_gate: float,
    fitted_at: str,
) -> Dict[str, Any]:
    global_samples = [(count, traffic) for _, count, traffic in rows]
    global_error: Optional[str] = None
    try:
        global_thresholds, global_f1 = fit_thresholds(global_samples)
    except DatasetError as exc:
        # Too few distinct counts to place three cutoffs: publish no thresholds
        # and admit nothing rather than inventing bands.
        global_thresholds, global_f1 = [], 0.0
        global_error = str(exc)

    by_camera: Dict[str, List[Tuple[int, str]]] = defaultdict(list)
    for camera_id, count, traffic in rows:
        by_camera[camera_id].append((count, traffic))

    split_verdict = split_eval_verdict(eval_payload)
    split_failed = split_verdict is not None and split_verdict != "PASS"

    cameras: Dict[str, Any] = {}
    for camera_id in sorted(by_camera):
        samples = by_camera[camera_id]
        present = {traffic for _, traffic in samples}
        reasons: List[str] = []
        if len(samples) < min_frames:
            reasons.append(f"frames {len(samples)} < {min_frames}")
        missing = [severity for severity in SEVERITIES if severity not in present]
        if missing:
            reasons.append(f"missing classes: {', '.join(missing)}")
        if global_error is not None:
            reasons.append(f"split thresholds not fitted: {global_error}")
        try:
            thresholds, macro_f1 = fit_thresholds(samples)
        except DatasetError as exc:
            thresholds, macro_f1 = list(global_thresholds), 0.0
            reasons.append(f"thresholds not fitted: {exc}")
        else:
            if macro_f1 < camera_f1_gate:
                reasons.append(f"macro F1 {macro_f1:.3f} < {camera_f1_gate:.2f}")
        if split_failed:
            reasons.append(f"split gate {split_verdict}")
        cameras[camera_id] = {
            "enabled": not reasons,
            "frames": len(samples),
            "macro_f1": macro_f1,
            "thresholds": (
                {
                    "moderate": thresholds[0],
                    "heavy": thresholds[1],
                    "congested": thresholds[2],
                }
                if thresholds
                else None
            ),
            "reasons": reasons,
        }

    policy = dict(POLICY_HEADER)
    policy.update(
        {
            "generated_at": fitted_at,
            "split_verdict": split_verdict,
            "global_thresholds": (
                {
                    "moderate": global_thresholds[0],
                    "heavy": global_thresholds[1],
                    "congested": global_thresholds[2],
                }
                if global_thresholds
                else None
            ),
            "global_macro_f1": global_f1,
            "allowlist": [camera_id for camera_id, entry in cameras.items() if entry["enabled"]],
            "cameras": cameras,
        }
    )
    return policy


def load_eval_payload(path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if path is None:
        return None
    if not path.is_file():
        raise DatasetError(f"eval report not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise DatasetError(f"{path}: expected a JSON object")
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fit severity thresholds and the per-camera allowlist.")
    parser.add_argument("--labels-dir", required=True, type=Path, help="YOLO detect label directory.")
    parser.add_argument("--meta-dir", required=True, type=Path, help="Per-frame metadata directory.")
    parser.add_argument("--eval-json", default=None, type=Path, help="Output of eval_detection.py --json-out.")
    parser.add_argument("--out", required=True, type=Path, help="Policy path (JSON body, .yaml name).")
    parser.add_argument("--min-frames", type=int, default=DEFAULT_MIN_FRAMES, help="Minimum labelled frames per camera.")
    parser.add_argument(
        "--camera-f1-gate",
        type=float,
        default=DEFAULT_CAMERA_F1_GATE,
        help="Minimum per-camera macro F1 for admission.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the policy instead of writing it.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        rows = load_split(args.labels_dir, args.meta_dir)
        eval_payload = load_eval_payload(args.eval_json)
        policy = build_policy(
            rows,
            eval_payload,
            min_frames=args.min_frames,
            camera_f1_gate=args.camera_f1_gate,
            fitted_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    except (DatasetError, OSError, json.JSONDecodeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    payload = json.dumps(policy, indent=2, sort_keys=False) + "\n"
    if args.dry_run:
        print(payload)
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
        print(f"[INFO] policy written to {args.out}")

    admitted = len(policy["allowlist"])
    print(f"[INFO] cameras={len(policy['cameras'])} admitted={admitted} global_macro_f1={policy['global_macro_f1']:.3f}")
    if admitted == 0:
        print("[WARN] no camera cleared the gate; every camera stays UNKNOWN", file=sys.stderr)
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
