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
    mean_average_precision_by_frame,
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
    dataset: Path,
    split: str,
    image_sizes: Dict[str, Tuple[int, int]],
    frame_ids: Sequence[str],
) -> Dict[str, List[Tuple[int, Sequence[float]]]]:
    """Load YOLO ground truth for every evaluated frame, as absolute xyxy boxes.

    Only frames in `frame_ids` are read. A frame with no label file is reported by
    `label_coverage`, not silently skipped: an unlabelled frame used to vanish
    from both the metric and the denominator, which made a partially labelled
    split look complete. An empty label file is valid and means "no vehicles".
    """
    label_dir = dataset / "labels" / split
    ground_truth: Dict[str, List[Tuple[int, Sequence[float]]]] = {}
    for frame_id in frame_ids:
        label_path = label_dir / f"{frame_id}.txt"
        if not label_path.exists():
            continue
        height, width = image_sizes.get(frame_id, (0, 0))
        if height <= 0 or width <= 0:
            raise SystemExit(f"no decoded image size for {frame_id}; cannot score its boxes")
        boxes: List[Tuple[int, Sequence[float]]] = []
        for line in label_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            class_id, cx, cy, box_w, box_h = parse_yolo_line(line)
            boxes.append((class_id, yolo_to_xyxy(cx, cy, box_w, box_h, width, height)))
        ground_truth[frame_id] = boxes
    return ground_truth


def label_coverage(
    dataset: Path,
    split: str,
    frame_ids: Sequence[str],
    frames_index: Dict[str, Any],
    provenance: Dict[str, Any],
) -> Dict[str, Any]:
    """Audit that every evaluated image has a label file and a provenance row."""
    label_dir = dataset / "labels" / split
    labelled = {path.stem for path in label_dir.glob("*.txt")}
    missing_labels = [frame_id for frame_id in frame_ids if frame_id not in labelled]
    missing_provenance = [frame_id for frame_id in frame_ids if frame_id not in provenance]
    missing_index = [frame_id for frame_id in frame_ids if frame_id not in frames_index]
    uncovered = set(missing_labels) | set(missing_provenance) | set(missing_index)
    coverage = (len(frame_ids) - len(uncovered)) / len(frame_ids) if frame_ids else 0.0
    return {
        "images": len(frame_ids),
        "labels": len(frame_ids) - len(missing_labels),
        "provenance": len(frame_ids) - len(missing_provenance),
        "coverage": round(coverage, 6),
        "missing_labels": missing_labels,
        "missing_provenance": missing_provenance,
        "missing_frames_index": missing_index,
    }


LIVE_FRAME_SOURCES = frozenset({"live", "r2_archive"})


def derive_data_provenance(
    frames_index: Dict[str, Any],
    frame_ids: Sequence[str],
    dataset: Path,
    split: str,
    require_live: bool,
) -> Tuple[Optional[str], Dict[str, Any]]:
    """Derive the artifact's fit provenance from the frames it actually scored.

    `fit_source` is not a constant. It is `live_history` only when every scored
    frame carries a live collection source (`live` or `r2_archive`). A fixture
    directory, or an index without source records, leaves the claim unset, so the
    evidence gate rejects the artifact instead of accepting a hand-stamped string.
    """
    sources: Counter = Counter()
    for frame_id in frame_ids:
        entry = frames_index.get(frame_id) or {}
        sources[str(entry.get("source") or "missing")] += 1
    observed = set(sources)
    if observed and observed <= LIVE_FRAME_SOURCES:
        fit_source: Optional[str] = "live_history"
        data_source: Optional[str] = next(iter(observed)) if len(observed) == 1 else "mixed_live"
    else:
        fit_source = None
        data_source = None
    if require_live and fit_source is None:
        raise SystemExit(
            "not every evaluated frame has live provenance "
            f"(sources={dict(sources)}); refusing to emit a release artifact"
        )
    provenance: Dict[str, Any] = {
        "dataset": str(dataset),
        "split": split,
        "frames": len(frame_ids),
        "frame_sources": dict(sources),
    }
    if data_source is not None:
        provenance["source"] = data_source
    return fit_source, provenance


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
    predictions_by_camera: Dict[str, Dict[str, List[Tuple[int, float, Sequence[float]]]]] = defaultdict(dict)
    truth_by_camera: Dict[str, Dict[str, List[Tuple[int, Sequence[float]]]]] = defaultdict(dict)
    frame_counts: Counter = Counter()
    for frame_id, truth in ground_truth.items():
        camera_id = str((frames_index.get(frame_id) or {}).get("camera_id") or "unknown")
        frame_counts[camera_id] += 1
        truth_by_camera[camera_id][frame_id] = truth
        predictions_by_camera[camera_id][frame_id] = predictions.get(frame_id, [])
    breakdown: Dict[str, Any] = {}
    for camera_id in sorted(truth_by_camera):
        metrics = mean_average_precision_by_frame(
            predictions_by_camera[camera_id], truth_by_camera[camera_id]
        )
        breakdown[camera_id] = {
            "frames": frame_counts[camera_id],
            "ground_truth_boxes": sum(
                len(truth) for truth in truth_by_camera[camera_id].values()
            ),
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
    provenance: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compare count-derived severity with the scene label.

    Truth precedence is explicit. A provenance row that carries
    `severity_truth` plus a `severity_source` beginning with `human` is human
    truth. Everything else falls back to the auto-harvester label, which the
    stock detector derives from its own counts — agreement with it is not model
    quality. The gate refuses to PASS on that fallback.

    `strict=True` mirrors serving: with a loaded policy, a camera outside the
    allowlist yields UNKNOWN rather than borrowing the default thresholds. An
    empty allowlist refuses every camera, exactly as the engine does. The two
    slices answer different questions, so both are reported — a permissive slice
    flatters the numbers with cameras the deployment would refuse to serve.
    """
    truths: List[str] = []
    predicted: List[str] = []
    confidences: List[float] = []
    confidences_raw: List[float] = []
    correct: List[bool] = []
    skipped_unknown_truth = 0
    truth_sources: Counter = Counter()
    per_camera: Dict[str, Dict[str, int]] = defaultdict(lambda: {"frames": 0, "used": 0})
    calibration = ((policy or {}).get("severity_confidence_calibration") or {}).get("points")

    for frame_id, entry in frames_index.items():
        if entry.get("split") != split:
            continue
        provenance_entry = (provenance or {}).get(frame_id) or {}
        human_truth = str(provenance_entry.get("severity_truth") or "").upper()
        human_truth_source = str(provenance_entry.get("severity_source") or "")
        if human_truth in SEVERITY_ORDER and human_truth_source.startswith("human"):
            truth = human_truth
            truth_source = human_truth_source
        else:
            truth = str(entry.get("harvester_traffic") or "unknown").upper()
            truth_source = "auto_harvester"
        camera_id = str(entry.get("camera_id") or "")
        per_camera[camera_id]["frames"] += 1
        if truth not in SEVERITY_ORDER:
            skipped_unknown_truth += 1
            continue
        rows = predictions.get(frame_id, [])
        vehicles = len(rows)
        thresholds = default_thresholds()
        camera_entry = policy_lookup(policy, camera_id) if policy else None
        if strict and policy is not None and camera_entry is None:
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
        truth_sources[truth_source] += 1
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
    report["truth_source_summary"] = dict(truth_sources)
    if not truth_sources:
        report["truth_source"] = "none"
    elif all(source.startswith("human") for source in truth_sources):
        report["truth_source"] = "human_reviewed"
    elif any(source.startswith("human") for source in truth_sources):
        report["truth_source"] = "mixed"
    else:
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
        f"- **Fit source**: `{payload.get('fit_source') or 'unset'}` "
        f"(frame sources {payload['data_provenance'].get('frame_sources')})",
        f"- **Label coverage**: {payload['label_coverage']['labels']}/"
        f"{payload['label_coverage']['images']} frames labelled, "
        f"{payload['label_coverage']['provenance']}/{payload['label_coverage']['images']} with provenance",
        f"- **Label provenance**: {payload['label_source_summary']}",
        f"- **Severity truth**: `{severity.get('truth_source')}` "
        f"{severity.get('truth_source_summary')}",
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
            "## 2. Scene Severity (count-derived vs scene truth)",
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
            f"| Frames with a severity truth label | {severity.get('frames_with_label', 0)} | - | - |",
            f"| Frames refused (UNKNOWN prediction) | {severity.get('unknown_predictions', 0)} | - | - |",
            f"| Frames with no usable truth | {severity['frames_with_unknown_truth']} | - | - |",
            f"| Label coverage | {gate['checks']['label_coverage']['value']:.3f} | 1.000 | "
            f"{'yes' if gate['checks']['label_coverage']['met'] else 'no'} |",
            "",
            "The gate reads the served slice: with a loaded policy, a camera outside the "
            "allowlist answers UNKNOWN, and this table scores it as a miss. The same "
            "frames scored with default thresholds for every camera are listed below as "
            "the permissive counterfactual.",
            "",
            ("> The scene-severity truth is human-reviewed. This table measures agreement "
             "with a human observer."
             if str(severity.get("truth_source", "")).startswith("human")
             else "> The scene-severity truth comes from the auto-harvester, which derives "
             "it from the same stock detector. This table measures agreement with that "
             "heuristic, not with a human observer, so the gate cannot PASS on it."),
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
                "CONGESTED truth label, so the target cannot be demonstrated either "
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
                "evidence would require human-reviewed boxes via "
                "`import_detection_labels.py --confirm-reviewed`, a human-reviewed severity "
                "truth for every frame, and full label/provenance coverage, then re-running "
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
    frame_ids = sorted(sizes)
    if not frame_ids:
        raise SystemExit(f"no images under {dataset / 'images' / args.split}; nothing to evaluate")
    ground_truth = load_ground_truth(dataset, args.split, sizes, frame_ids)
    coverage = label_coverage(dataset, args.split, frame_ids, frames_index, provenance)
    detection = mean_average_precision_by_frame(
        {frame_id: predictions.get(frame_id, []) for frame_id in ground_truth},
        ground_truth,
    )

    policy = load_policy_file(args.policy) if args.policy and args.policy.exists() else None
    if args.require_policy and policy is None:
        raise SystemExit(
            f"--require-policy was set but {args.policy} is missing; refusing an unconfigured slice"
        )
    severity = severity_slice(
        predictions, frames_index, policy, args.split, strict=True, provenance=provenance
    )
    severity_all_cameras = severity_slice(
        predictions, frames_index, policy, args.split, strict=False, provenance=provenance
    )

    label_sources: List[str] = []
    label_source_summary: Counter = Counter()
    for frame_id in ground_truth:
        entry = provenance.get(frame_id) or {}
        source = str(entry.get("label_source") or "missing")
        label_sources.append(source)
        label_source_summary[source] += 1

    fit_source, data_provenance = derive_data_provenance(
        frames_index, frame_ids, dataset, args.split, args.require_live_provenance
    )
    gate = evaluate_gate(
        detection,
        severity,
        severity.get("ece"),
        label_sources,
        label_source_summary,
        severity_truth_sources=list(severity.get("truth_source_summary") or {}),
        label_coverage=coverage,
        provenance_verified=fit_source is not None,
    )

    per_frame_counts = {
        frame_id: {
            "camera_id": (frames_index.get(frame_id) or {}).get("camera_id"),
            "harvester_traffic": (frames_index.get(frame_id) or {}).get("harvester_traffic"),
            "severity_truth": (provenance.get(frame_id) or {}).get("severity_truth"),
            "severity_source": (provenance.get(frame_id) or {}).get("severity_source"),
            "boxes": len(rows),
            "mean_score": statistics.fmean([row[1] for row in rows]) if rows else 0.0,
            "counts": {
                name: len([row for row in rows if row[0] == class_id])
                for class_id, name in enumerate(CLASS_NAMES)
            },
        }
        for frame_id, rows in predictions.items()
    }

    payload: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "data_provenance": {
            **data_provenance,
            "labels": "teacher-or-human, see label_source_summary",
        },
        "split": args.split,
        "weights": str(args.weights),
        "weights_sha256": sha256_file(args.weights),
        "model_classes": args.model_classes,
        "imgsz": args.imgsz,
        "conf": args.conf,
        "iou": args.iou,
        "frames": len(frame_ids),
        "cameras": len(
            {
                str((frames_index.get(frame_id) or {}).get("camera_id") or "unknown")
                for frame_id in frame_ids
            }
        ),
        "detection": detection,
        "severity": severity,
        "severity_all_cameras": severity_all_cameras,
        "per_camera": per_camera_breakdown(predictions, ground_truth, frames_index),
        "label_source_summary": dict(label_source_summary),
        "label_coverage": coverage,
        "provenance_verified": fit_source is not None,
        "gate": gate,
        "per_frame": per_frame_counts,
    }
    # The evidence gate reads this field from the artifact. Omitting it when the
    # frames are not live makes the artifact fail that gate instead of inheriting
    # a hand-written claim.
    if fit_source is not None:
        payload["fit_source"] = fit_source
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
    parser.add_argument(
        "--require-policy",
        action="store_true",
        help="fail when --policy is missing instead of evaluating every camera on defaults",
    )
    parser.add_argument(
        "--require-live-provenance",
        action="store_true",
        help="fail unless every evaluated frame carries live collection provenance",
    )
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
