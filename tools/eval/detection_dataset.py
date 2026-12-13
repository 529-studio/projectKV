#!/usr/bin/env python3
"""
detection_dataset.py — Shared primitives for the #608 P4 Vietnamese detector dataset.

Issue #608 P4 replaces the stock COCO YOLOv8n with one fine-tuned 640 px detector
over a single four-class taxonomy (motorcycle, car, bus, truck). This module holds
everything that must behave identically in collection, pre-labelling, training,
evaluation, camera-policy calibration and the CV engine policy loader:

  - taxonomy and COCO class mapping
  - frame provenance records and the `(camera_id, date)` split grouping
  - YOLO label parsing / validation and box conversions
  - greedy IoU matching plus VOC-style 101-point average precision
  - severity mapping from vehicle counts under a per-camera threshold set
  - severity precision/recall/F1, CONGESTED recall and expected calibration error
  - the camera policy document contract (`configs/cv_camera_policy.yaml`)

It is stdlib-only so CI can exercise it with the base interpreter. PyYAML is only
required when reading the YAML policy document; JSON policies are accepted too.

Zero-emoji, 100% English (AGENTS.md Rule 1).
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

# The taxonomy, threshold and policy contract lives next to the engine so the
# served model and the offline tools cannot drift. This module re-exports it.
ENGINE_DIR = Path(__file__).resolve().parents[2] / "services" / "cv-engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

from serving_contract import (  # noqa: E402,F401 - re-exported for callers
    CLASS_IDS,
    CLASS_NAMES,
    COCO_TO_VN,
    POLICY_SCHEMA_VERSION,
    SEVERITY_ORDER,
    PolicyError,
    calibrate_confidence,
    classify_severity,
    default_thresholds,
    load_policy_file,
    parse_policy_document,
    policy_lookup,
    render_policy_yaml,
    write_policy_file,
)

DATASET_SCHEMA_VERSION = 1

# Indochina Time. Camera filenames carry epoch seconds, but every stratification
# decision (day / night / rain) is made in local time, not UTC.
ICT = timezone(timedelta(hours=7))

# A group is the leakage boundary of a split: all frames from the same camera on
# the same local date must land in the same split. Frames from one camera across
# different dates still share a viewpoint and lighting model, so the group is
# deliberately camera-scoped rather than frame-scoped.
GROUP_SEPARATOR = ":"


# ---------------------------------------------------------------------------
# Frame provenance
# ---------------------------------------------------------------------------


@dataclass
class FrameRecord:
    """One real camera frame, its provenance and its grouping key."""

    frame_id: str
    camera_id: str
    image_path: str
    captured_at: str
    local_date: str
    local_hour: int
    source: str
    weather: str = "unknown"
    time_of_day: str = "unknown"
    label_source: str = "unlabeled"
    group: str = ""

    def __post_init__(self) -> None:
        if not self.group:
            self.group = f"{self.camera_id}{GROUP_SEPARATOR}{self.local_date}"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "FrameRecord":
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in payload.items() if k in known})


def epoch_to_local(ts: int) -> datetime:
    """Convert epoch seconds to an ICT-aware datetime."""
    return datetime.fromtimestamp(int(ts), tz=ICT)


def classify_time_of_day(hour: int) -> str:
    """Coarse lighting bucket used for dataset stratification."""
    if 5 <= hour < 7:
        return "dawn_dusk"
    if 7 <= hour < 17:
        return "day"
    if 17 <= hour < 19:
        return "dawn_dusk"
    return "night"


def frame_record_from_timestamp(
    camera_id: str,
    timestamp: int,
    image_path: str,
    source: str,
    weather: str = "unknown",
    time_of_day: Optional[str] = None,
) -> FrameRecord:
    """Build a record from an upstream snapshot epoch timestamp."""
    local = epoch_to_local(timestamp)
    return FrameRecord(
        frame_id=f"{camera_id}_{int(timestamp)}",
        camera_id=str(camera_id),
        image_path=str(image_path),
        captured_at=local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        local_date=local.strftime("%Y-%m-%d"),
        local_hour=local.hour,
        source=source,
        weather=weather,
        time_of_day=time_of_day or classify_time_of_day(local.hour),
    )


def read_manifest(path: Path) -> List[FrameRecord]:
    records: List[FrameRecord] = []
    if not path.exists():
        return records
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                records.append(FrameRecord.from_dict(json.loads(line)))
    return records


def write_manifest(path: Path, records: Iterable[FrameRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record.to_dict(), ensure_ascii=False, sort_keys=True) + "\n")


# ---------------------------------------------------------------------------
# YOLO label handling
# ---------------------------------------------------------------------------


def xyxy_to_yolo(
    x1: float, y1: float, x2: float, y2: float, width: int, height: int
) -> Tuple[float, float, float, float]:
    """Normalise an absolute pixel box to YOLO centre form, clamped to [0, 1]."""
    if width <= 0 or height <= 0:
        raise ValueError("image dimensions must be positive")
    x1 = min(max(x1, 0.0), float(width))
    x2 = min(max(x2, 0.0), float(width))
    y1 = min(max(y1, 0.0), float(height))
    y2 = min(max(y2, 0.0), float(height))
    box_w = max(0.0, x2 - x1)
    box_h = max(0.0, y2 - y1)
    cx = (x1 + x2) / 2.0 / width
    cy = (y1 + y2) / 2.0 / height
    return cx, cy, box_w / width, box_h / height


def yolo_to_xyxy(
    cx: float, cy: float, box_w: float, box_h: float, width: int, height: int
) -> Tuple[float, float, float, float]:
    """Convert a normalised YOLO box back to absolute xyxy pixels."""
    x1 = (cx - box_w / 2.0) * width
    y1 = (cy - box_h / 2.0) * height
    x2 = (cx + box_w / 2.0) * width
    y2 = (cy + box_h / 2.0) * height
    return x1, y1, x2, y2


def parse_yolo_line(line: str) -> Tuple[int, float, float, float, float]:
    """Parse one YOLO label line, raising ValueError on a malformed row."""
    parts = line.split()
    if len(parts) != 5:
        raise ValueError(f"expected 5 columns, got {len(parts)}: {line!r}")
    class_id = int(parts[0])
    if class_id < 0 or class_id >= len(CLASS_NAMES):
        raise ValueError(f"class id {class_id} outside taxonomy of {len(CLASS_NAMES)}")
    cx, cy, box_w, box_h = (float(value) for value in parts[1:])
    for value in (cx, cy, box_w, box_h):
        if not math.isfinite(value):
            raise ValueError(f"non-finite coordinate in {line!r}")
    if not (0.0 <= cx <= 1.0 and 0.0 <= cy <= 1.0):
        raise ValueError(f"centre outside frame in {line!r}")
    if not (0.0 < box_w <= 1.0 and 0.0 < box_h <= 1.0):
        raise ValueError(f"box size outside (0, 1] in {line!r}")
    if cx - box_w / 2.0 < -1e-6 or cx + box_w / 2.0 > 1.0 + 1e-6:
        raise ValueError(f"box exceeds frame width in {line!r}")
    if cy - box_h / 2.0 < -1e-6 or cy + box_h / 2.0 > 1.0 + 1e-6:
        raise ValueError(f"box exceeds frame height in {line!r}")
    return class_id, cx, cy, box_w, box_h


def ordered_class_names(raw: Any) -> List[str]:
    """Normalise a model/dataset class declaration to an ordered name list.

    Ultralytics accepts either a list or an index-keyed mapping. Serving maps
    output rows 4..7 to fixed class ids, so the list *order* is the contract: a
    permuted declaration trains swapped classes that the engine would label
    silently. Callers compare the returned list to `CLASS_NAMES` exactly.
    """
    if isinstance(raw, dict):
        try:
            ordered = [raw[key] for key in sorted(raw, key=int)]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"class names must be keyed by integer id: {raw!r}") from exc
    elif isinstance(raw, (list, tuple)):
        ordered = list(raw)
    else:
        raise ValueError(f"class names must be a list or mapping, got {type(raw).__name__}")
    names = [str(name).strip() for name in ordered]
    if not names or any(not name for name in names):
        raise ValueError(f"class names must be non-empty strings: {raw!r}")
    return names


def read_yolo_label(path: Path) -> List[Tuple[int, float, float, float, float]]:
    """Read a YOLO label file; a missing file is an empty (background) label."""
    if not path.exists():
        return []
    rows: List[Tuple[int, float, float, float, float]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(parse_yolo_line(line))
    return rows


def format_yolo_line(
    class_id: int, cx: float, cy: float, box_w: float, box_h: float
) -> str:
    return f"{class_id} {cx:.6f} {cy:.6f} {box_w:.6f} {box_h:.6f}"


def validate_label_dir(label_dir: Path, class_count: int = len(CLASS_NAMES)) -> List[str]:
    """Validate every *.txt under label_dir; returns human-readable errors."""
    errors: List[str] = []
    if not label_dir.exists():
        return errors
    for label_path in sorted(label_dir.rglob("*.txt")):
        try:
            rows = read_yolo_label(label_path)
        except (ValueError, OSError) as exc:
            errors.append(f"{label_path}: {exc}")
            continue
        for row in rows:
            if row[0] >= class_count:
                errors.append(f"{label_path}: class id {row[0]} >= {class_count}")
    return errors


# ---------------------------------------------------------------------------
# Detection metrics
# ---------------------------------------------------------------------------


def box_iou(box_a: Sequence[float], box_b: Sequence[float]) -> float:
    """IoU of two xyxy boxes."""
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    inter_w = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    inter_h = max(0.0, min(ay2, by2) - max(ay1, by1))
    intersection = inter_w * inter_h
    if intersection <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - intersection
    return intersection / union if union > 0.0 else 0.0


def match_detections(
    predictions: Sequence[Tuple[int, float, Sequence[float]]],
    ground_truths: Sequence[Tuple[int, Sequence[float]]],
    iou_threshold: float,
) -> List[bool]:
    """Greedy, per-class matching by descending score.

    predictions: (class_id, score, xyxy)
    ground_truths: (class_id, xyxy)
    Returns one boolean per prediction **in input order**: True when it matched an
    unused ground-truth box of the same class at or above the IoU threshold.
    """
    matched_gt = [False] * len(ground_truths)
    outcomes = [False] * len(predictions)
    order = sorted(
        range(len(predictions)), key=lambda index: predictions[index][1], reverse=True
    )
    for index in order:
        pred_class, _score, pred_box = predictions[index]
        best_index = -1
        best_iou = 0.0
        for gt_index, (gt_class, gt_box) in enumerate(ground_truths):
            if gt_class != pred_class or matched_gt[gt_index]:
                continue
            overlap = box_iou(pred_box, gt_box)
            if overlap >= iou_threshold and overlap > best_iou:
                best_iou = overlap
                best_index = gt_index
        if best_index >= 0:
            matched_gt[best_index] = True
            outcomes[index] = True
    return outcomes


def average_precision(
    scores: Sequence[float],
    true_positives: Sequence[bool],
    total_ground_truths: int,
) -> Optional[float]:
    """VOC-style 101-point interpolated average precision.

    Returns None when the class has no ground truth in the evaluated split: an AP
    over zero positives is undefined, not 1.0, and the gate must see that.
    """
    if total_ground_truths <= 0:
        return None
    if not scores:
        return 0.0
    order = sorted(range(len(scores)), key=lambda index: scores[index], reverse=True)
    tp_running = 0
    fp_running = 0
    recalls: List[float] = []
    precisions: List[float] = []
    for index in order:
        if true_positives[index]:
            tp_running += 1
        else:
            fp_running += 1
        precisions.append(tp_running / float(tp_running + fp_running))
        recalls.append(tp_running / float(total_ground_truths))
    # Make precision monotonically decreasing from the right.
    for index in range(len(precisions) - 2, -1, -1):
        precisions[index] = max(precisions[index], precisions[index + 1])
    ap = 0.0
    for step in range(101):
        target = step / 100.0
        best = 0.0
        for recall, precision in zip(recalls, precisions):
            if recall >= target:
                best = max(best, precision)
        ap += best
    return ap / 101.0


def mean_average_precision_by_frame(
    predictions_by_frame: Dict[str, List[Tuple[int, float, Sequence[float]]]],
    ground_truth_by_frame: Dict[str, List[Tuple[int, Sequence[float]]]],
    iou_thresholds: Sequence[float] = tuple(0.5 + 0.05 * step for step in range(10)),
) -> Dict[str, Any]:
    """Frame-aware mAP: a prediction may only match truth drawn from its own frame.

    Flattening every frame into one prediction/truth pool lets a detection from
    one camera match a box from another frame, which manufactures true positives
    that no detector produced. Matching is therefore done per frame; the ranked
    precision/recall curve is still built over the whole split per class.
    """
    gt_counts = {class_id: 0 for class_id in range(len(CLASS_NAMES))}
    for frame_truth in ground_truth_by_frame.values():
        for gt_class, _box in frame_truth:
            if gt_class in gt_counts:
                gt_counts[gt_class] += 1

    ap_by_iou: Dict[float, Dict[int, Optional[float]]] = {}
    for threshold in iou_thresholds:
        class_detections: Dict[int, List[Tuple[float, bool]]] = {
            class_id: [] for class_id in range(len(CLASS_NAMES))
        }
        for frame_id, frame_truth in ground_truth_by_frame.items():
            frame_predictions = predictions_by_frame.get(frame_id, [])
            outcomes = match_detections(frame_predictions, frame_truth, threshold)
            for index, (class_id, score, _box) in enumerate(frame_predictions):
                if class_id in class_detections:
                    class_detections[class_id].append((score, outcomes[index]))
        class_ap: Dict[int, Optional[float]] = {}
        for class_id, detections in class_detections.items():
            if gt_counts[class_id] <= 0:
                class_ap[class_id] = None
                continue
            class_ap[class_id] = average_precision(
                [item[0] for item in detections],
                [item[1] for item in detections],
                gt_counts[class_id],
            )
        ap_by_iou[threshold] = class_ap

    per_class_ap: Dict[str, Dict[str, Optional[float]]] = {}
    for class_id, class_name in enumerate(CLASS_NAMES):
        ap50 = ap_by_iou.get(0.5, {}).get(class_id)
        defined = [
            ap_by_iou[threshold][class_id]
            for threshold in iou_thresholds
            if ap_by_iou[threshold][class_id] is not None
        ]
        per_class_ap[class_name] = {
            "ap50": ap50,
            "ap50_95": (sum(defined) / len(defined)) if defined else None,
            "ground_truth_boxes": gt_counts[class_id],
        }

    defined_ap50 = [entry["ap50"] for entry in per_class_ap.values() if entry["ap50"] is not None]
    defined_ap = [
        entry["ap50_95"] for entry in per_class_ap.values() if entry["ap50_95"] is not None
    ]
    return {
        "per_class": per_class_ap,
        "map50": (sum(defined_ap50) / len(defined_ap50)) if defined_ap50 else None,
        "map50_95": (sum(defined_ap) / len(defined_ap)) if defined_ap else None,
        "undefined_classes": [
            name for name, entry in per_class_ap.items() if entry["ap50"] is None
        ],
    }


def mean_average_precision(
    predictions: Sequence[Tuple[int, float, Sequence[float]]],
    ground_truths: Sequence[Tuple[int, Sequence[float]]],
    iou_thresholds: Sequence[float] = tuple(0.5 + 0.05 * step for step in range(10)),
) -> Dict[str, Any]:
    """Per-class AP at every IoU threshold plus mAP50 and mAP50-95.

    A class with no ground-truth boxes in the evaluated split reports
    `ap50 = None` and is excluded from the mean: an AP over zero positives is
    undefined, and reporting 1.0 there would let an empty class satisfy a gate.
    """
    gt_counts = {class_id: 0 for class_id in range(len(CLASS_NAMES))}
    for gt_class, _box in ground_truths:
        if gt_class in gt_counts:
            gt_counts[gt_class] += 1

    ap_by_iou: Dict[float, Dict[int, Optional[float]]] = {}
    for threshold in iou_thresholds:
        outcomes = match_detections(predictions, ground_truths, threshold)
        class_ap: Dict[int, Optional[float]] = {}
        for class_id in range(len(CLASS_NAMES)):
            class_predictions = [
                (predictions[index][1], outcomes[index])
                for index in range(len(predictions))
                if predictions[index][0] == class_id
            ]
            if gt_counts[class_id] <= 0:
                class_ap[class_id] = None
                continue
            class_ap[class_id] = average_precision(
                [item[0] for item in class_predictions],
                [item[1] for item in class_predictions],
                gt_counts[class_id],
            )
        ap_by_iou[threshold] = class_ap

    per_class_ap: Dict[str, Dict[str, Optional[float]]] = {}
    for class_id, class_name in enumerate(CLASS_NAMES):
        ap50 = ap_by_iou.get(0.5, {}).get(class_id)
        defined = [
            ap_by_iou[threshold][class_id]
            for threshold in iou_thresholds
            if ap_by_iou[threshold][class_id] is not None
        ]
        per_class_ap[class_name] = {
            "ap50": ap50,
            "ap50_95": (sum(defined) / len(defined)) if defined else None,
            "ground_truth_boxes": gt_counts[class_id],
        }

    defined_ap50 = [entry["ap50"] for entry in per_class_ap.values() if entry["ap50"] is not None]
    defined_ap = [
        entry["ap50_95"] for entry in per_class_ap.values() if entry["ap50_95"] is not None
    ]
    return {
        "per_class": per_class_ap,
        "map50": (sum(defined_ap50) / len(defined_ap50)) if defined_ap50 else None,
        "map50_95": (sum(defined_ap) / len(defined_ap)) if defined_ap else None,
        "undefined_classes": [
            name for name, entry in per_class_ap.items() if entry["ap50"] is None
        ],
    }


# ---------------------------------------------------------------------------
# Severity metrics and calibration
# ---------------------------------------------------------------------------


def confusion_matrix(
    truths: Sequence[str],
    predictions: Sequence[str],
    labels: Sequence[str] = SEVERITY_ORDER,
) -> Dict[str, Dict[str, int]]:
    matrix = {label: {inner: 0 for inner in labels} for label in labels}
    for truth, prediction in zip(truths, predictions):
        if truth in matrix and prediction in matrix[truth]:
            matrix[truth][prediction] += 1
    return matrix


def severity_report(
    truths: Sequence[str],
    predictions: Sequence[str],
    labels: Sequence[str] = SEVERITY_ORDER,
) -> Dict[str, Any]:
    """Per-class precision/recall/F1 plus macro F1 and CONGESTED recall."""
    matrix = confusion_matrix(truths, predictions, labels)
    # Support comes from the truth labels themselves, not from the confusion
    # matrix rows. A frame the system refused to classify (UNKNOWN) has no row in
    # the matrix, and counting only matrix rows would silently drop every frame it
    # could not answer — the failure mode this report exists to catch.
    actual_by_label: Dict[str, int] = {label: 0 for label in labels}
    for truth in truths:
        if truth in actual_by_label:
            actual_by_label[truth] += 1
    per_class: Dict[str, Dict[str, Optional[float]]] = {}
    support: Dict[str, int] = {}
    for label in labels:
        true_positive = matrix[label][label]
        predicted = sum(matrix[truth][label] for truth in labels)
        actual = actual_by_label[label]
        support[label] = actual
        precision = true_positive / predicted if predicted else None
        recall = true_positive / actual if actual else None
        if precision is None and recall is None:
            f1 = None
        elif precision is None or recall is None:
            # A class that is only ever predicted (actual 0) or only ever observed
            # (predicted 0) is a real failure; excluding it from the macro would
            # reward a model that never emits CONGESTED.
            f1 = 0.0
        elif precision + recall == 0:
            f1 = 0.0
        else:
            f1 = 2 * precision * recall / (precision + recall)
        per_class[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": actual,
        }
    defined_f1 = [entry["f1"] for entry in per_class.values() if entry["f1"] is not None]
    return {
        "per_class": per_class,
        "macro_f1": (sum(defined_f1) / len(defined_f1)) if defined_f1 else None,
        "congested_recall": per_class.get("CONGESTED", {}).get("recall"),
        "support": support,
        "frames_with_label": sum(actual_by_label.values()),
        "unknown_predictions": sum(1 for prediction in predictions if prediction not in labels),
        "confusion": matrix,
    }


def expected_calibration_error(
    confidences: Sequence[float], correct: Sequence[bool], bins: int = 10
) -> Optional[float]:
    """Expected calibration error over equal-width confidence bins."""
    if not confidences or len(confidences) != len(correct):
        return None
    buckets: List[List[Tuple[float, bool]]] = [[] for _ in range(bins)]
    for confidence, outcome in zip(confidences, correct):
        clamped = min(max(float(confidence), 0.0), 1.0)
        index = min(int(clamped * bins), bins - 1)
        buckets[index].append((clamped, bool(outcome)))
    total = len(confidences)
    error = 0.0
    for bucket in buckets:
        if not bucket:
            continue
        mean_confidence = sum(item[0] for item in bucket) / len(bucket)
        accuracy = sum(1 for item in bucket if item[1]) / len(bucket)
        error += (len(bucket) / total) * abs(accuracy - mean_confidence)
    return error


# ---------------------------------------------------------------------------
# Grouped splitting
# ---------------------------------------------------------------------------


def split_groups(
    records: Sequence[FrameRecord],
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    seed: int = 608,
    max_val_groups: Optional[int] = None,
) -> Dict[str, List[FrameRecord]]:
    """Split frames by `(camera_id, local_date)` groups, never by frame.

    A random frame split leaks the same camera/day into train and validation;
    the resulting mAP measures memorisation of that viewpoint, not generalisation.
    """
    if val_ratio < 0 or test_ratio < 0 or val_ratio + test_ratio >= 1.0:
        raise ValueError("val_ratio and test_ratio must be >= 0 and sum to < 1")
    groups = sorted({record.group for record in records})
    rng = random.Random(seed)
    rng.shuffle(groups)
    total_groups = len(groups)
    test_count = int(round(total_groups * test_ratio))
    val_count = int(round(total_groups * val_ratio))
    if max_val_groups is not None:
        val_count = min(val_count, max_val_groups)
    if total_groups >= 3:
        test_count = max(1, test_count)
        val_count = max(1, val_count) if total_groups > 2 else 0
    test_groups = set(groups[:test_count])
    val_groups = set(groups[test_count : test_count + val_count])
    train_groups = set(groups[test_count + val_count :])
    buckets: Dict[str, List[FrameRecord]] = {"train": [], "val": [], "test": []}
    for record in records:
        if record.group in test_groups:
            buckets["test"].append(record)
        elif record.group in val_groups:
            buckets["val"].append(record)
        else:
            buckets["train"].append(record)
    for bucket in buckets.values():
        bucket.sort(key=lambda item: (item.camera_id, item.local_date, item.frame_id))
    return buckets


def assert_no_group_leakage(buckets: Dict[str, List[FrameRecord]]) -> None:
    seen: Dict[str, str] = {}
    for split_name, records in buckets.items():
        for record in records:
            existing = seen.get(record.group)
            if existing and existing != split_name:
                raise ValueError(
                    f"group {record.group} appears in both {existing} and {split_name}"
                )
            seen[record.group] = split_name


# ---------------------------------------------------------------------------
# Camera policy document
# ---------------------------------------------------------------------------


def env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# Acceptance gate
# ---------------------------------------------------------------------------

GATE_TARGETS: Dict[str, float] = {
    "motorcycle_map50": 0.65,
    "car_map50": 0.65,
    "bus_map50": 0.50,
    "truck_map50": 0.50,
    "severity_macro_f1": 0.60,
    "congested_recall": 0.60,
    "ece": 0.10,
}


def evaluate_gate(
    detection: Dict[str, Any],
    severity: Dict[str, Any],
    ece: Optional[float],
    label_sources: Sequence[str],
    label_source_summary: Optional[Dict[str, int]] = None,
    severity_truth_sources: Optional[Sequence[str]] = None,
    label_coverage: Optional[Dict[str, Any]] = None,
    provenance_verified: Optional[bool] = None,
) -> Dict[str, Any]:
    """Evaluate the P4 gate and decide whether it can be signed at all.

    Three independent conditions:

    1. Metric condition: every per-class mAP50, severity macro F1, CONGESTED
       recall and ECE target is met.
    2. Box-evidence condition: every validation/test box label must come from a
       human annotator. Teacher pre-labels make the measurement circular — a
       model trained to imitate a teacher cannot be validated against that
       teacher.
    3. Truth-and-coverage condition: the severity truth must itself be
       human-reviewed (the auto-harvester is not), and every image in the split
       must have a label file, a provenance row and a frame index entry.

    A failure of (2) or (3) reports `BLOCKED`, never `PASS` nor `FAIL`, because
    the numbers themselves are not admissible as acceptance evidence.
    """
    checks: Dict[str, Dict[str, Any]] = {}

    per_class = detection.get("per_class") or {}
    for class_name in ("motorcycle", "car", "bus", "truck"):
        key = f"{class_name}_map50"
        value = (per_class.get(class_name) or {}).get("ap50")
        target = GATE_TARGETS[key]
        checks[key] = {
            "target": target,
            "value": value,
            "met": (value is not None and value >= target),
        }

    checks["severity_macro_f1"] = {
        "target": GATE_TARGETS["severity_macro_f1"],
        "value": severity.get("macro_f1"),
        "met": severity.get("macro_f1") is not None
        and severity.get("macro_f1") >= GATE_TARGETS["severity_macro_f1"],
    }
    checks["congested_recall"] = {
        "target": GATE_TARGETS["congested_recall"],
        "value": severity.get("congested_recall"),
        "met": severity.get("congested_recall") is not None
        and severity.get("congested_recall") >= GATE_TARGETS["congested_recall"],
    }
    checks["ece"] = {
        "target": GATE_TARGETS["ece"],
        "value": ece,
        "met": ece is not None and ece <= GATE_TARGETS["ece"],
    }
    coverage_value = None if label_coverage is None else label_coverage.get("coverage")
    checks["label_coverage"] = {
        "target": 1.0,
        "value": coverage_value,
        "met": coverage_value is not None and float(coverage_value) >= 1.0,
    }
    if provenance_verified is not None:
        # The artifact's fit_source is derived from the per-frame collection
        # source. When it is withheld the numbers are still reported, but they
        # are not live-history evidence and cannot sign the gate.
        checks["live_provenance"] = {
            "target": True,
            "value": provenance_verified,
            "met": bool(provenance_verified),
        }

    human = [source for source in label_sources if str(source).startswith("human")]
    non_human = [source for source in label_sources if not str(source).startswith("human")]
    truth_sources = list(severity_truth_sources or severity.get("truth_source_summary") or {})
    non_human_truth = [
        source for source in truth_sources if not str(source).startswith("human")
    ]
    metrics_met = all(check["met"] for check in checks.values())

    if not human and not non_human:
        status = "BLOCKED"
        reason = "no validation/test labels present"
    elif non_human:
        status = "BLOCKED"
        reason = (
            "validation/test box labels are not human-verified: "
            + ", ".join(sorted({str(source) for source in non_human}))
        )
    elif not truth_sources:
        status = "BLOCKED"
        reason = "no severity truth present; severity claims cannot be signed"
    elif non_human_truth:
        status = "BLOCKED"
        reason = (
            "severity truth is not human-reviewed: "
            + ", ".join(sorted({str(source) for source in non_human_truth}))
        )
    elif provenance_verified is False:
        status = "BLOCKED"
        reason = (
            "frame provenance is not verified as live capture: fit_source was "
            "withheld because not every evaluated frame has a recognized live source"
        )
    elif coverage_value is not None and float(coverage_value) < 1.0:
        missing = label_coverage or {}
        status = "BLOCKED"
        reason = (
            "label/provenance coverage is incomplete: "
            f"{missing.get('labels')}/{missing.get('images')} labelled, "
            f"{missing.get('provenance')}/{missing.get('images')} with provenance, "
            f"{len(missing.get('missing_frames_index') or [])} missing from frames_index"
        )
    elif metrics_met:
        status = "PASS"
        reason = "all metric targets met with human-verified labels and severity truth"
    else:
        status = "FAIL"
        reason = "human-verified labels, but one or more metric targets were missed"

    return {
        "status": status,
        "reason": reason,
        "metrics_met": metrics_met,
        "checks": checks,
        "label_source_summary": dict(label_source_summary or {}),
        "severity_truth_source_summary": dict(severity.get("truth_source_summary") or {}),
        "label_coverage": dict(label_coverage or {}) if label_coverage is not None else None,
        "provenance_verified": provenance_verified,
    }

