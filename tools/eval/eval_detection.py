#!/usr/bin/env python3
"""
eval_detection.py — Reproducible evaluation for the #608 P4 Vietnamese detector.

Measures, on a grouped held-out split:

  - per-class AP50 / AP50-95 (VOC-style 101-point interpolation)
  - per-camera AP50 slices, so a single boulevard cannot carry the mean
  - scene severity from detected counts under the serving camera policy,
    compared against the auto-harvester scene label (never described as human)
  - expected calibration error over the severity confidence

The acceptance gate is only signable when every validation/test label is
`human:*`. Teacher pre-labels produce `BLOCKED`: a model trained to imitate a
teacher cannot be validated against that teacher.

Usage:
  .venv-seg/bin/python tools/eval/eval_detection.py \
      --dataset data/cv_detect_v1 --weights runs/detect/train/weights/best.pt \
      --split val --policy configs/cv_camera_policy.yaml \
      --report-out docs/reports/cv_p4_gate.md --json-out docs/reports/cv_p4_gate.json
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import (  # noqa: E402
    CLASS_NAMES,
    SEVERITY_ORDER,
    calibrate_confidence,
    classify_severity,
    default_thresholds,
    evaluate_gate,
    expected_calibration_error,
    load_policy_file,
    mean_average_precision,
    parse_yolo_line,
    policy_lookup,
    severity_report,
    yolo_to_xyxy,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("eval-detection")

DEFAULT_DATASET = REPO_ROOT / "data" / "cv_detect_v1"
SPLITS = ("train", "val", "test")


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def load_ground_truth(
    dataset: Path, split: str, image_sizes: Dict[str, Tuple[int, int]]
) -> Dict[str, List[Tuple[int, Sequence[float]]]]:
    """Load YOLO ground truth per frame as absolute xyxy boxes."""
    label_dir = dataset / "labels" / split
    ground_truth: Dict[str, List[Tuple[int, Sequence[float]]]] = {}
    if not label_dir.exists():
        return ground_truth
    for label_path in sorted(label_dir.glob("*.txt")):
        frame_id = label_path.stem
        height, width = image_sizes.get(frame_id, (0, 0))
        if height <= 0 or width <= 0:
            continue
        boxes: List[Tuple[int, Sequence[float]]] = []
        for line in label_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            class_id, cx, cy, box_w, box_h = parse_yolo_line(line)
            boxes.append((class_id, yolo_to_xyxy(cx, cy, box_w, box_h, width, height)))
        ground_truth[frame_id] = boxes
    return ground_truth


def image_dimensions(image_path: Path) -> Tuple[int, int]:
    from PIL import Image  # type: ignore

    with Image.open(image_path) as image:
        width, height = image.size
    return height, width


def run_model_predictions(
    weights: Path,
    dataset: Path,
    split: str,
    imgsz: int,
    conf: float,
    iou: float,
    device: str,
    model_classes: str,
) -> Tuple[Dict[str, List[Tuple[int, float, Sequence[float]]]], Dict[str, Tuple[int, int]]]:
    """Run the detector once per image and return absolute xyxy predictions."""
    try:
        from ultralytics import YOLO  # type: ignore
    except ImportError as exc:  # pragma: no cover - dev dependency
        raise SystemExit("ultralytics is required: use the .venv-seg interpreter") from exc

    from detection_dataset import COCO_TO_VN

    model = YOLO(str(weights))
    image_dir = dataset / "images" / split
    predictions: Dict[str, List[Tuple[int, float, Sequence[float]]]] = {}
    sizes: Dict[str, Tuple[int, int]] = {}
    image_paths = sorted(image_dir.glob("*.jpg"))
    logger.info("evaluating %d frames from %s", len(image_paths), image_dir)
    for index, image_path in enumerate(image_paths, start=1):
        if index % 100 == 0:
            logger.info("predicted %d/%d", index, len(image_paths))
        results = model.predict(
            source=str(image_path),
            imgsz=imgsz,
            conf=conf,
            iou=iou,
            device=device,
            verbose=False,
        )
        if not results:
            continue
        result = results[0]
        height, width = int(result.orig_shape[0]), int(result.orig_shape[1])
        sizes[image_path.stem] = (height, width)
        rows: List[Tuple[int, float, Sequence[float]]] = []
        if result.boxes is not None and len(result.boxes) > 0:
            xyxy = result.boxes.xyxy.cpu().numpy()
            scores = result.boxes.conf.cpu().numpy()
            classes = result.boxes.cls.cpu().numpy().astype(int)
            for box, score, class_id in zip(xyxy, scores, classes):
                mapped = int(class_id)
                if model_classes == "coco":
                    mapped = COCO_TO_VN.get(int(class_id), -1)
                if mapped < 0 or mapped >= len(CLASS_NAMES):
                    continue
                rows.append((mapped, float(score), [float(value) for value in box]))
        predictions[image_path.stem] = rows
    return predictions, sizes


def per_camera_breakdown(
    predictions: Dict[str, List[Tuple[int, float, Sequence[float]]]],
    ground_truth: Dict[str, List[Tuple[int, Sequence[float]]]],
    frames_index: Dict[str, Any],
) -> Dict[str, Any]:
    grouped_predictions: Dict[str, List[Tuple[int, float, Sequence[float]]]] = defaultdict(list)
    grouped_truth: Dict[str, List[Tuple[int, Sequence[float]]]] = defaultdict(list)
    frame_counts: Counter = Counter()
    for frame_id, truth in ground_truth.items():
        camera_id = str((frames_index.get(frame_id) or {}).get("camera_id") or "unknown")
        frame_counts[camera_id] += 1
        grouped_truth[camera_id].extend(truth)
        grouped_predictions[camera_id].extend(predictions.get(frame_id, []))
    breakdown: Dict[str, Any] = {}
    for camera_id in sorted(grouped_truth):
        metrics = mean_average_precision(
            grouped_predictions[camera_id], grouped_truth[camera_id]
        )
        breakdown[camera_id] = {
            "frames": frame_counts[camera_id],
            "ground_truth_boxes": len(grouped_truth[camera_id]),
            "map50": metrics["map50"],
            "map50_95": metrics["map50_95"],
            "per_class_ap50": {
                name: entry["ap50"] for name, entry in metrics["per_class"].items()
            },
        }
    return breakdown


def severity_slice(
    predictions: Dict[str, List[Tuple[int, float, Sequence[float]]]],
    frames_index: Dict[str, Any],
    policy: Optional[Dict[str, Any]],
    split: str,
    strict: bool = False,
) -> Dict[str, Any]:
    """Compare count-derived severity with the auto-harvester scene label.

    `strict=True` mirrors serving: with a loaded policy, a camera outside the
    allowlist yields UNKNOWN rather than borrowing the default thresholds. The
    two slices answer different questions, so both are reported — a permissive
    slice flatters the numbers with cameras the deployment would refuse to serve.
    """
    truths: List[str] = []
    predicted: List[str] = []
    confidences: List[float] = []
    confidences_raw: List[float] = []
    correct: List[bool] = []
    skipped_unknown_truth = 0
    per_camera: Dict[str, Dict[str, int]] = defaultdict(lambda: {"frames": 0, "used": 0})
    calibration = ((policy or {}).get("severity_confidence_calibration") or {}).get("points")

    for frame_id, entry in frames_index.items():
        if entry.get("split") != split:
            continue
        truth = str(entry.get("harvester_traffic") or "unknown").upper()
        camera_id = str(entry.get("camera_id") or "")
        per_camera[camera_id]["frames"] += 1
        if truth not in SEVERITY_ORDER:
            skipped_unknown_truth += 1
            continue
        rows = predictions.get(frame_id, [])
        vehicles = len(rows)
        thresholds = default_thresholds()
        camera_entry = policy_lookup(policy, camera_id) if policy else None
        if strict and policy and policy.get("cameras") and camera_entry is None:
            severity = "UNKNOWN"
            vehicles = 0
        else:
            if camera_entry:
                thresholds = camera_entry["thresholds"]
            severity = classify_severity(vehicles, thresholds)
        confidence = statistics.fmean([row[1] for row in rows]) if rows else 0.0
        per_camera[camera_id]["used"] += 1
        truths.append(truth)
        predicted.append(severity)
        if severity != "UNKNOWN":
            confidences_raw.append(confidence)
            confidences.append(calibrate_confidence(confidence, calibration))
            correct.append(severity == truth)

    report = severity_report(truths, predicted)
    report["ece"] = expected_calibration_error(confidences, correct)
    report["ece_raw"] = expected_calibration_error(confidences_raw, correct)
    report["calibration_applied"] = bool(calibration)
    report["frames_with_unknown_truth"] = skipped_unknown_truth
    report["per_camera_support"] = {key: dict(value) for key, value in per_camera.items()}
    report["truth_source"] = "auto_harvester_count_derived"
    return report


def write_markdown_report(path: Path, payload: Dict[str, Any]) -> None:
    gate = payload["gate"]
    detection = payload["detection"]
    severity = payload["severity"]
    severity_all = payload.get("severity_all_cameras") or severity
    lines = [
        "# CV Detector Gate Report (#608 P4)",
        "",
        f"- **Generated At**: `{payload['generated_at']}`",
        f"- **Weights**: `{payload['weights']}` (SHA-256 `{payload['weights_sha256']}`)",
        f"- **Split**: `{payload['split']}` ({payload['frames']} frames, "
        f"{payload['cameras']} cameras)",
        f"- **Label provenance**: {payload['label_source_summary']}",
        f"- **Gate status**: **{gate['status']}** — {gate['reason']}",
        "",
        "## 1. Detection Quality",
        "",
        "| Class | AP50 | AP50-95 | GT boxes | Target AP50 | Met |",
        "|---|---|---|---|---|---|",
    ]
    for class_name in CLASS_NAMES:
        entry = detection["per_class"][class_name]
        check = gate["checks"][f"{class_name}_map50"]
        lines.append(
            f"| {class_name} | {_fmt(entry['ap50'])} | {_fmt(entry['ap50_95'])} | "
            f"{entry['ground_truth_boxes']} | {check['target']:.2f} | "
            f"{'yes' if check['met'] else 'no'} |"
        )
    lines.extend(
        [
            "",
            f"Mean AP50: **{_fmt(detection['map50'])}**; mean AP50-95: **{_fmt(detection['map50_95'])}**.",
            "",
            "## 2. Scene Severity (count-derived vs harvester label)",
            "",
            "| Metric | Value | Target | Met |",
            "|---|---|---|---|",
            f"| Macro F1 | {_fmt(severity['macro_f1'])} | "
            f"{gate['checks']['severity_macro_f1']['target']:.2f} | "
            f"{'yes' if gate['checks']['severity_macro_f1']['met'] else 'no'} |",
            f"| CONGESTED recall | {_fmt(severity['congested_recall'])} | "
            f"{gate['checks']['congested_recall']['target']:.2f} | "
            f"{'yes' if gate['checks']['congested_recall']['met'] else 'no'} |",
            f"| ECE (calibrated) | {_fmt(severity['ece'])} | 0.10 | "
            f"{'yes' if gate['checks']['ece']['met'] else 'no'} |",
            f"| ECE (raw detection score) | {_fmt(severity.get('ece_raw'))} | 0.10 | - |",
            f"| Frames with a harvester label | {severity.get('frames_with_label', 0)} | - | - |",
            f"| Frames refused (UNKNOWN prediction) | {severity.get('unknown_predictions', 0)} | - | - |",
            f"| Frames with unknown harvester label | {severity['frames_with_unknown_truth']} | - | - |",
            "",
            "The gate reads the served slice: with a loaded policy, a camera outside the "
            "allowlist answers UNKNOWN, and this table scores it as a miss. The same "
            "frames scored with default thresholds for every camera are listed below as "
            "the permissive counterfactual.",
            "",
            "> The scene-severity truth comes from the auto-harvester, which derives it "
            "from the same stock detector. This table measures agreement with that "
            "heuristic, not agreement with a human observer.",
            "",
            "### Permissive slice (all cameras on default or listed thresholds)",
            "",
            f"Macro F1 {_fmt(severity_all['macro_f1'])}, CONGESTED recall "
            f"{_fmt(severity_all['congested_recall'])}, ECE {_fmt(severity_all['ece'])}.",
            "",
            "### Per-class severity",
            "",
            "| Class | Precision | Recall | F1 | Support |",
            "|---|---|---|---|---|",
        ]
    )
    for label in SEVERITY_ORDER:
        entry = severity["per_class"][label]
        lines.append(
            f"| {label} | {_fmt(entry['precision'])} | {_fmt(entry['recall'])} | "
            f"{_fmt(entry['f1'])} | {entry['support']} |"
        )
    if (severity["per_class"]["CONGESTED"]["support"] or 0) == 0:
        lines.extend(
            [
                "",
                "CONGESTED recall is undefined on this split: no frame carries a "
                "CONGESTED harvester label, so the target cannot be demonstrated either "
                "way. It is reported as unmet, never as satisfied.",
            ]
        )
    lines.extend(["", "## 3. Per-camera AP50", "", "| Camera | Frames | AP50 | AP50-95 |", "|---|---|---|---|"])
    for camera_id, entry in sorted(payload["per_camera"].items()):
        lines.append(
            f"| `{camera_id}` | {entry['frames']} | {_fmt(entry['map50'])} | "
            f"{_fmt(entry['map50_95'])} |"
        )
    lines.extend(
        [
            "",
            "## 4. Gate Decision",
            "",
            f"**{gate['status']}** — {gate['reason']}",
            "",
        ]
    )
    if gate["status"] == "BLOCKED":
        lines.extend(
            [
                "The metric table above is pipeline evidence only. Accepting it as gate "
                "evidence would require replacing teacher pre-labels with human-reviewed "
                "boxes via `import_detection_labels.py --confirm-reviewed`, then re-running "
                "this evaluation.",
                "",
            ]
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _fmt(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value:.3f}"


def sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def evaluate(args: argparse.Namespace) -> Dict[str, Any]:
    dataset = args.dataset
    frames_index = load_json(dataset / "frames_index.json", {})
    provenance = load_json(dataset / "labels_provenance.json", {})
    if not frames_index:
        raise SystemExit(f"frames_index.json missing in {dataset}; rebuild the dataset")

    predictions, sizes = run_model_predictions(
        weights=args.weights,
        dataset=dataset,
        split=args.split,
        imgsz=args.imgsz,
        conf=args.conf,
        iou=args.iou,
        device=args.device,
        model_classes=args.model_classes,
    )
    ground_truth = load_ground_truth(dataset, args.split, sizes)
    all_predictions: List[Tuple[int, float, Sequence[float]]] = []
    all_truth: List[Tuple[int, Sequence[float]]] = []
    for frame_id, boxes in ground_truth.items():
        all_truth.extend(boxes)
        all_predictions.extend(predictions.get(frame_id, []))
    detection = mean_average_precision(all_predictions, all_truth)

    policy = load_policy_file(args.policy) if args.policy and args.policy.exists() else None
    severity = severity_slice(predictions, frames_index, policy, args.split, strict=True)
    severity_all_cameras = severity_slice(
        predictions, frames_index, policy, args.split, strict=False
    )

    label_sources: List[str] = []
    label_source_summary: Counter = Counter()
    for frame_id in ground_truth:
        entry = provenance.get(frame_id) or {}
        source = str(entry.get("label_source") or "missing")
        label_sources.append(source)
        label_source_summary[source] += 1

    gate = evaluate_gate(detection, severity, severity.get("ece"), label_sources, label_source_summary)

    per_frame_counts = {
        frame_id: {
            "camera_id": (frames_index.get(frame_id) or {}).get("camera_id"),
            "harvester_traffic": (frames_index.get(frame_id) or {}).get("harvester_traffic"),
            "boxes": len(rows),
            "mean_score": statistics.fmean([row[1] for row in rows]) if rows else 0.0,
            "counts": {
                name: len([row for row in rows if row[0] == class_id])
                for class_id, name in enumerate(CLASS_NAMES)
            },
        }
        for frame_id, rows in predictions.items()
    }

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # The repository evidence gate requires a release artifact derived from real
        # recorded data to declare it. Every box here is a live inference over R2
        # archive frames; nothing is a synthetic fixture. `label_source_summary`
        # states separately who drew the truth boxes, which is what the acceptance
        # gate reads — provenance of the data and provenance of the labels are two
        # different claims and the report keeps them apart.
        "fit_source": "live_history",
        "data_provenance": {
            "source": "r2_archive",
            "dataset": str(args.dataset),
            "split": args.split,
            "frames": len(ground_truth),
            "labels": "teacher-or-human, see label_source_summary",
        },
        "split": args.split,
        "weights": str(args.weights),
        "weights_sha256": sha256_file(args.weights),
        "model_classes": args.model_classes,
        "imgsz": args.imgsz,
        "conf": args.conf,
        "iou": args.iou,
        "frames": len(ground_truth),
        "cameras": len({entry["camera_id"] for entry in per_frame_counts.values()}),
        "detection": detection,
        "severity": severity,
        "severity_all_cameras": severity_all_cameras,
        "per_camera": per_camera_breakdown(predictions, ground_truth, frames_index),
        "label_source_summary": dict(label_source_summary),
        "gate": gate,
        "per_frame": per_frame_counts,
    }
    return payload


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate the #608 P4 Vietnamese detector.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--split", choices=SPLITS, default="val")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--iou", type=float, default=0.45)
    parser.add_argument("--device", default="mps")
    parser.add_argument("--model-classes", choices=("vn", "coco"), default="vn")
    parser.add_argument("--policy", type=Path, default=REPO_ROOT / "configs" / "cv_camera_policy.yaml")
    parser.add_argument("--report-out", type=Path, default=None)
    parser.add_argument("--json-out", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    payload = evaluate(args)
    gate = payload["gate"]
    logger.info(
        "gate=%s map50=%s macro_f1=%s congested_recall=%s ece=%s",
        gate["status"],
        _fmt(payload["detection"]["map50"]),
        _fmt(payload["severity"]["macro_f1"]),
        _fmt(payload["severity"]["congested_recall"]),
        _fmt(payload["severity"]["ece"]),
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
        )
    if args.report_out:
        write_markdown_report(args.report_out, payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
