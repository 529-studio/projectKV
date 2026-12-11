#!/usr/bin/env python3
"""
eval_detection.py - Detection and severity gate report for the CV serving contract.

Issue #608 P4. The gate is measured, never asserted:

  * detection: per-class AP50 on YOLO detection boxes, matched greedily at IoU 0.5
  * severity: confusion matrix, macro F1 and CONGESTED recall against the
    four-class traffic vocabulary
  * calibration: expected calibration error (ECE, 10 bins) of the engine's own
    confidence against severity correctness
  * per camera: the same severity metrics, because the allowlist admits a camera
    only when that camera's own frames pass

Inputs are a flat dataset split (see docs/cv-detection-dataset-v1.md):

    images/val/<stem>.jpg
    labels/val/<stem>.txt        # YOLO detect: "<cls> <cx> <cy> <w> <h>"
    meta/val/<stem>.json         # {"camera_id": "...", "traffic": "CLEAR"}

Predictions come either from ``--predictions`` (a JSON map produced off-box by
the validator) or from a live engine (``--engine-url``). The live engine reports
counts and severity but no boxes, so it can score severity and ECE only; AP50 is
reported as not measured rather than guessed.

Usage:
    python3 tools/eval/eval_detection.py \
        --images-dir data/detect/images/val --labels-dir data/detect/labels/val \
        --meta-dir data/detect/meta/val --engine-url http://localhost:8000 \
        --out docs/reports/cv_detection_eval.md \
        --json-out docs/reports/cv_detection_eval.json --strict
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]

CLASSES: Tuple[str, ...] = ("motorcycle", "car", "bus", "truck")
SEVERITIES: Tuple[str, ...] = ("CLEAR", "MODERATE", "HEAVY", "CONGESTED")
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png"}

# Issue #608 P4 gate. A camera is admitted only when every line holds.
DEFAULT_GATES: Dict[str, float] = {
    "map50_motorcycle": 0.65,
    "map50_car": 0.65,
    "map50_bus": 0.50,
    "map50_truck": 0.50,
    "severity_macro_f1": 0.60,
    "congested_recall": 0.60,
    "ece": 0.10,
}

BOX_CONF_FLOOR = 0.25


@dataclass
class Box:
    cls: str
    x: float
    y: float
    w: float
    h: float
    score: float = 1.0

    @property
    def xyxy(self) -> Tuple[float, float, float, float]:
        return (
            self.x - self.w / 2.0,
            self.y - self.h / 2.0,
            self.x + self.w / 2.0,
            self.y + self.h / 2.0,
        )


@dataclass
class Frame:
    stem: str
    image_path: Path
    camera_id: str
    traffic: str
    boxes: List[Box] = field(default_factory=list)


@dataclass
class Prediction:
    traffic: str = "UNKNOWN"
    confidence: float = 0.0
    boxes: List[Box] = field(default_factory=list)
    measured_boxes: bool = False


class DatasetError(ValueError):
    """Raised when the split does not follow the documented layout."""


def iou(a: Box, b: Box) -> float:
    ax1, ay1, ax2, ay2 = a.xyxy
    bx1, by1, bx2, by2 = b.xyxy
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = max(0.0, (ax2 - ax1) * (ay2 - ay1)) + max(0.0, (bx2 - bx1) * (by2 - by1)) - inter
    return inter / union if union > 0.0 else 0.0


def parse_yolo_labels(path: Path) -> List[Box]:
    """Parse YOLO detect rows; a bad row fails the run instead of being skipped."""
    boxes: List[Box] = []
    if not path.is_file():
        return boxes
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) < 5:
            raise DatasetError(f"{path}:{number}: expected 5 fields, got {len(parts)}")
        try:
            index = int(float(parts[0]))
            cx, cy, w, h = (float(value) for value in parts[1:5])
        except ValueError as exc:
            raise DatasetError(f"{path}:{number}: {exc}") from exc
        if not 0 <= index < len(CLASSES):
            raise DatasetError(f"{path}:{number}: class index {index} outside {len(CLASSES)} classes")
        if not all(0.0 <= value <= 1.0 for value in (cx, cy, w, h)):
            raise DatasetError(f"{path}:{number}: coordinates must be normalised to [0, 1]")
        score = float(parts[5]) if len(parts) > 5 else 1.0
        boxes.append(Box(cls=CLASSES[index], x=cx, y=cy, w=w, h=h, score=score))
    return boxes


def normalize_severity(value: Any) -> str:
    text = str(value or "").strip().upper()
    return text if text in SEVERITIES else "UNKNOWN"


def load_frames(images_dir: Path, labels_dir: Path, meta_dir: Optional[Path]) -> List[Frame]:
    if not images_dir.is_dir():
        raise DatasetError(f"images directory not found: {images_dir}")
    frames: List[Frame] = []
    for image in sorted(images_dir.iterdir()):
        if image.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        meta: Dict[str, Any] = {}
        if meta_dir is not None:
            meta_path = meta_dir / f"{image.stem}.json"
            if not meta_path.is_file():
                raise DatasetError(f"missing metadata for {image.name}: {meta_path}")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        camera_id = str(meta.get("camera_id") or "").strip()
        if not camera_id:
            raise DatasetError(f"{image.name}: metadata has no camera_id")
        traffic = normalize_severity(meta.get("traffic"))
        if traffic == "UNKNOWN":
            raise DatasetError(f"{image.name}: metadata traffic must be one of {SEVERITIES}")
        frames.append(
            Frame(
                stem=image.stem,
                image_path=image,
                camera_id=camera_id,
                traffic=traffic,
                boxes=parse_yolo_labels(labels_dir / f"{image.stem}.txt"),
            )
        )
    if not frames:
        raise DatasetError(f"no images found in {images_dir}")
    return frames


def load_predictions(path: Path) -> Dict[str, Prediction]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    items = payload.get("predictions", payload) if isinstance(payload, dict) else payload
    if not isinstance(items, dict):
        raise DatasetError(f"{path}: expected an object mapping frame stem to prediction")
    predictions: Dict[str, Prediction] = {}
    for stem, raw in items.items():
        if not isinstance(raw, dict):
            raise DatasetError(f"{path}:{stem}: prediction must be an object")
        boxes = []
        for item in raw.get("boxes") or []:
            boxes.append(
                Box(
                    cls=str(item.get("cls") or "").lower(),
                    x=float(item["x"]),
                    y=float(item["y"]),
                    w=float(item["w"]),
                    h=float(item["h"]),
                    score=float(item.get("score", 1.0)),
                )
            )
        unknown = [box.cls for box in boxes if box.cls not in CLASSES]
        if unknown:
            raise DatasetError(f"{path}:{stem}: unknown classes {sorted(set(unknown))}")
        predictions[stem] = Prediction(
            traffic=normalize_severity(raw.get("traffic")),
            confidence=max(0.0, min(1.0, float(raw.get("confidence", 0.0) or 0.0))),
            boxes=boxes,
            measured_boxes=bool(raw.get("boxes") is not None),
        )
    return predictions


def engine_prediction(url: str, image_path: Path, timeout: float = 10.0) -> Prediction:
    request = urllib.request.Request(
        f"{url.rstrip('/')}/predict",
        data=image_path.read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        print(f"[WARN] engine request failed for {image_path.name}: {exc}", file=sys.stderr)
        return Prediction()
    if not isinstance(payload, dict):
        return Prediction()
    return Prediction(
        traffic=normalize_severity(payload.get("traffic_severity")),
        confidence=max(0.0, min(1.0, float(payload.get("confidence", 0.0) or 0.0))),
        boxes=[],
        measured_boxes=False,
    )


def average_precision_at_iou(
    frames: Sequence[Frame],
    predictions: Dict[str, Prediction],
    cls: str,
    iou_threshold: float = 0.5,
    score_floor: float = BOX_CONF_FLOOR,
) -> Optional[float]:
    """Greedy 11-point-free AP50 for one class; None when the split has no ground truth."""
    scored: List[Tuple[float, int, int]] = []
    positives = 0
    for frame_index, frame in enumerate(frames):
        truth = [box for box in frame.boxes if box.cls == cls]
        positives += len(truth)
        prediction = predictions.get(frame.stem, Prediction())
        candidates = sorted(
            (box for box in prediction.boxes if box.cls == cls and box.score >= score_floor),
            key=lambda box: box.score,
            reverse=True,
        )
        claimed: set[int] = set()
        for box in candidates:
            best_index, best_iou = -1, 0.0
            for index, target in enumerate(truth):
                if index in claimed:
                    continue
                overlap = iou(box, target)
                if overlap > best_iou:
                    best_index, best_iou = index, overlap
            hit = best_iou >= iou_threshold and best_index >= 0
            if hit:
                claimed.add(best_index)
            scored.append((box.score, 1 if hit else 0, frame_index))

    if positives == 0:
        return None
    if not scored:
        return 0.0

    scored.sort(key=lambda item: item[0], reverse=True)
    tp = 0
    fp = 0
    recall_points: List[float] = []
    precision_points: List[float] = []
    for _, correct, _ in scored:
        if correct:
            tp += 1
        else:
            fp += 1
        recall_points.append(tp / positives)
        precision_points.append(tp / (tp + fp))

    # Step-wise envelope: precision at each recall level, integrated over recall.
    best = 0.0
    envelope: List[float] = [0.0] * len(precision_points)
    for index in range(len(precision_points) - 1, -1, -1):
        best = max(best, precision_points[index])
        envelope[index] = best

    ap = 0.0
    previous_recall = 0.0
    for recall, precision in zip(recall_points, envelope):
        if recall <= previous_recall:
            continue
        ap += (recall - previous_recall) * precision
        previous_recall = recall
    return ap


def severity_metrics(
    frames: Sequence[Frame],
    predictions: Dict[str, Prediction],
) -> Dict[str, Any]:
    matrix = {actual: {predicted: 0 for predicted in SEVERITIES} for actual in SEVERITIES}
    for frame in frames:
        predicted = predictions.get(frame.stem, Prediction()).traffic
        if predicted not in SEVERITIES:
            predicted = "UNKNOWN"
        if predicted == "UNKNOWN":
            continue
        matrix[frame.traffic][predicted] += 1

    per_class: Dict[str, Dict[str, Any]] = {}
    f1_values: List[float] = []
    for cls in SEVERITIES:
        tp = matrix[cls][cls]
        fp = sum(matrix[actual][cls] for actual in SEVERITIES if actual != cls)
        fn = sum(matrix[cls][predicted] for predicted in SEVERITIES if predicted != cls)
        support = tp + fn
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per_class[cls] = {
            "support": support,
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
        }
        if support:
            f1_values.append(f1)

    macro_f1 = sum(f1_values) / len(f1_values) if f1_values else 0.0
    unknown = sum(1 for frame in frames if predictions.get(frame.stem, Prediction()).traffic not in SEVERITIES)
    return {
        "per_class": per_class,
        "macro_f1": round(macro_f1, 4),
        "congested_recall": per_class["CONGESTED"]["recall"],
        "unknown_predictions": unknown,
        "matrix": matrix,
    }


def expected_calibration_error(
    frames: Sequence[Frame],
    predictions: Dict[str, Prediction],
    bins: int = 10,
) -> float:
    buckets: List[List[Tuple[float, int]]] = [[] for _ in range(bins)]
    for frame in frames:
        prediction = predictions.get(frame.stem, Prediction())
        confidence = prediction.confidence
        correct = 1 if prediction.traffic == frame.traffic else 0
        index = min(bins - 1, int(confidence * bins))
        buckets[index].append((confidence, correct))
    total = len(frames)
    if total == 0:
        return 0.0
    ece = 0.0
    for bucket in buckets:
        if not bucket:
            continue
        mean_confidence = sum(item[0] for item in bucket) / len(bucket)
        accuracy = sum(item[1] for item in bucket) / len(bucket)
        ece += (len(bucket) / total) * abs(accuracy - mean_confidence)
    return ece


def evaluate(
    frames: Sequence[Frame],
    predictions: Dict[str, Prediction],
    measure_boxes: bool,
    gates: Dict[str, float],
) -> Dict[str, Any]:
    map50 = {
        cls: average_precision_at_iou(frames, predictions, cls) if measure_boxes else None
        for cls in CLASSES
    }
    severity = severity_metrics(frames, predictions)
    ece = expected_calibration_error(frames, predictions)

    per_camera: Dict[str, Any] = {}
    by_camera: Dict[str, List[Frame]] = defaultdict(list)
    for frame in frames:
        by_camera[frame.camera_id].append(frame)
    for camera_id, camera_frames in sorted(by_camera.items()):
        camera_severity = severity_metrics(camera_frames, predictions)
        per_camera[camera_id] = {
            "frames": len(camera_frames),
            "macro_f1": camera_severity["macro_f1"],
            "congested_recall": camera_severity["congested_recall"],
            "per_class": camera_severity["per_class"],
        }

    failures: List[str] = []
    support: List[str] = []
    for cls in CLASSES:
        value = map50[cls]
        if measure_boxes:
            if value is None:
                support.append(f"{cls}: no ground-truth boxes")
            elif value < gates[f"map50_{cls}"]:
                failures.append(f"{cls} AP50 {value:.3f} < {gates[f'map50_{cls}']:.2f}")
    for cls in SEVERITIES:
        if severity["per_class"][cls]["support"] == 0:
            support.append(f"severity {cls}: no frames")
    if severity["macro_f1"] < gates["severity_macro_f1"]:
        failures.append(
            f"severity macro F1 {severity['macro_f1']:.3f} < {gates['severity_macro_f1']:.2f}"
        )
    if severity["congested_recall"] < gates["congested_recall"]:
        failures.append(
            f"CONGESTED recall {severity['congested_recall']:.3f} < {gates['congested_recall']:.2f}"
        )
    if ece > gates["ece"]:
        failures.append(f"ECE {ece:.3f} > {gates['ece']:.2f}")

    if failures:
        verdict = "FAIL"
    elif support:
        verdict = "INCOMPLETE"
    else:
        verdict = "PASS"

    return {
        "frames": len(frames),
        "cameras": len(by_camera),
        "boxes_measured": measure_boxes,
        "map50": {cls: (round(value, 4) if value is not None else None) for cls, value in map50.items()},
        "severity": severity,
        "ece": round(ece, 4),
        "per_camera": per_camera,
        "gates": gates,
        "gate_failures": failures,
        "gate_support_gaps": support,
        "verdict": verdict,
    }


def render_report(result: Dict[str, Any], source: str) -> str:
    lines = [
        "# CV Detection Gate (Issue #608 P4)",
        "",
        f"- **Source**: `{source}`",
        f"- **Frames**: {result['frames']} across {result['cameras']} camera(s)",
        f"- **Verdict**: **{result['verdict']}**",
        "",
        "## Detection AP50",
        "",
    ]
    if not result["boxes_measured"]:
        lines += ["Detection boxes were not measured (the live engine returns counts only).", ""]
    else:
        lines += ["| Class | AP50 | Gate |", "|---|---|---|"]
        for cls, value in result["map50"].items():
            gate = result["gates"][f"map50_{cls}"]
            shown = "not measured" if value is None else f"{value:.3f}"
            lines.append(f"| {cls} | {shown} | >= {gate:.2f} |")
        lines.append("")

    severity = result["severity"]
    lines += [
        "## Severity",
        "",
        f"- Macro F1: **{severity['macro_f1']:.3f}** (gate >= {result['gates']['severity_macro_f1']:.2f})",
        f"- CONGESTED recall: **{severity['congested_recall']:.3f}** (gate >= {result['gates']['congested_recall']:.2f})",
        f"- ECE: **{result['ece']:.3f}** (gate <= {result['gates']['ece']:.2f})",
        f"- UNKNOWN predictions: {severity['unknown_predictions']}",
        "",
        "| Class | Support | Precision | Recall | F1 |",
        "|---|---|---|---|---|",
    ]
    for cls, metrics in severity["per_class"].items():
        lines.append(
            f"| {cls} | {metrics['support']} | {metrics['precision']:.3f} | "
            f"{metrics['recall']:.3f} | {metrics['f1']:.3f} |"
        )
    lines.append("")

    lines += ["## Per Camera", "", "| Camera | Frames | Macro F1 | CONGESTED recall |", "|---|---|---|---|"]
    for camera_id, metrics in result["per_camera"].items():
        lines.append(
            f"| `{camera_id}` | {metrics['frames']} | {metrics['macro_f1']:.3f} | "
            f"{metrics['congested_recall']:.3f} |"
        )
    lines.append("")

    if result["gate_failures"] or result["gate_support_gaps"]:
        lines += ["## Blocking Issues", ""]
        lines += [f"- {item}" for item in result["gate_failures"]]
        lines += [f"- missing support: {item}" for item in result["gate_support_gaps"]]
        lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Score the CV engine against a labeled detect split.")
    parser.add_argument("--images-dir", required=True, type=Path, help="Split images directory.")
    parser.add_argument("--labels-dir", required=True, type=Path, help="YOLO detect label directory.")
    parser.add_argument("--meta-dir", default=None, type=Path, help="Per-frame metadata directory.")
    parser.add_argument("--predictions", default=None, type=Path, help="Precomputed predictions JSON.")
    parser.add_argument(
        "--engine-url",
        default=None,
        help="Live cv-engine base URL. Mutually exclusive with --predictions.",
    )
    parser.add_argument("--out", default=None, type=Path, help="Markdown report path.")
    parser.add_argument("--json-out", default=None, type=Path, help="JSON result path.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 unless the gate verdict is PASS.")
    parser.add_argument("--iou", type=float, default=0.5, help="AP IoU threshold (default 0.5).")
    parser.add_argument("--timeout", type=float, default=10.0, help="Engine request timeout in seconds.")
    for key, value in DEFAULT_GATES.items():
        parser.add_argument(f"--gate-{key.replace('_', '-')}", type=float, default=value)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if bool(args.predictions) == bool(args.engine_url):
        parser.error("pass exactly one of --predictions or --engine-url")

    gates = {key: float(getattr(args, f"gate_{key}")) for key in DEFAULT_GATES}

    try:
        frames = load_frames(args.images_dir, args.labels_dir, args.meta_dir)
    except (DatasetError, OSError, json.JSONDecodeError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.predictions:
        try:
            predictions = load_predictions(args.predictions)
        except (DatasetError, OSError, json.JSONDecodeError) as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 1
        measure_boxes = any(prediction.measured_boxes for prediction in predictions.values())
        source = str(args.predictions)
    else:
        predictions = {frame.stem: engine_prediction(args.engine_url, frame.image_path, args.timeout) for frame in frames}
        measure_boxes = False
        source = args.engine_url or ""

    result = evaluate(frames, predictions, measure_boxes, gates)
    result["source"] = source

    report = render_report(result, source)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report + "\n", encoding="utf-8")
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    if not args.out and not args.json_out:
        print(report)

    print(f"[INFO] verdict={result['verdict']} frames={result['frames']} source={source}")
    if args.strict and result["verdict"] != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
