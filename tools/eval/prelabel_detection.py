#!/usr/bin/env python3
"""
prelabel_detection.py — Teacher pre-labels for the #608 P4 detection dataset.

The P4 acceptance gate needs human-verified boxes and none exist yet. This tool
produces *pre-labels* with the stock COCO YOLOv8n detector so the training and
evaluation pipeline can be exercised end to end, and so a human annotator starts
from boxes instead of a blank frame.

Pre-labels are NOT ground truth. Every generated label carries
`label_source: teacher:coco_yolov8n_640` in `labels_provenance.json`, and
`eval_detection.py` refuses to sign the acceptance gate while any validation or
test label is teacher-derived. Replacing them is a deliberate act:
`import_detection_labels.py --confirm-reviewed`.

Usage:
  .venv-seg/bin/python tools/eval/prelabel_detection.py \
      --dataset data/cv_detect_v1 --weights yolov8n.pt --imgsz 640 --conf 0.25
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import (  # noqa: E402
    COCO_TO_VN,
    format_yolo_line,
    validate_label_dir,
    xyxy_to_yolo,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("prelabel-detection")

DEFAULT_DATASET = REPO_ROOT / "data" / "cv_detect_v1"
DEFAULT_WEIGHTS = REPO_ROOT / "yolov8n.pt"
SPLITS = ("train", "val", "test")


def weights_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_provenance(path: Path) -> Dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def write_provenance(path: Path, provenance: Dict[str, Any]) -> None:
    path.write_text(
        json.dumps(provenance, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )


def image_dimensions(path: Path) -> Optional[tuple]:
    try:
        from PIL import Image  # type: ignore
    except ImportError:  # pragma: no cover - ultralytics pulls Pillow
        return None
    with Image.open(path) as image:
        return image.size


def run_prelabel(
    dataset: Path,
    weights: Path,
    imgsz: int,
    conf: float,
    iou: float,
    device: str,
    limit: int,
    overwrite_teacher: bool,
) -> Dict[str, Any]:
    try:
        from ultralytics import YOLO  # type: ignore
    except ImportError as exc:  # pragma: no cover - dev dependency
        raise SystemExit("ultralytics is required: use the .venv-seg interpreter") from exc

    model = YOLO(str(weights))
    model_digest = weights_sha256(weights)
    provenance_path = dataset / "labels_provenance.json"
    provenance = load_provenance(provenance_path)
    label_source = f"teacher:coco_yolov8n_{imgsz}"
    summary: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": str(weights),
        "model_sha256": model_digest,
        "imgsz": imgsz,
        "conf": conf,
        "iou": iou,
        "label_source": label_source,
        "splits": {},
        "skipped_human": 0,
    }

    processed = 0
    for split in SPLITS:
        image_dir = dataset / "images" / split
        label_dir = dataset / "labels" / split
        label_dir.mkdir(parents=True, exist_ok=True)
        if not image_dir.exists():
            continue
        frames = 0
        boxes_per_class: Dict[str, int] = {name: 0 for name in ("motorcycle", "car", "bus", "truck")}
        empty_frames = 0
        for image_path in sorted(image_dir.glob("*.jpg")):
            frame_id = image_path.stem
            existing = provenance.get(frame_id) or {}
            if str(existing.get("label_source", "")).startswith("human"):
                summary["skipped_human"] += 1
                continue
            label_path = label_dir / f"{frame_id}.txt"
            if (
                not overwrite_teacher
                and label_path.exists()
                and str(existing.get("label_source", "")).startswith("teacher")
            ):
                continue
            if limit and processed >= limit:
                break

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
            width, height = result.orig_shape[1], result.orig_shape[0]
            rows: List[str] = []
            if result.boxes is not None and len(result.boxes) > 0:
                xyxy = result.boxes.xyxy.cpu().numpy()
                classes = result.boxes.cls.cpu().numpy().astype(int)
                for box, coco_class in zip(xyxy, classes):
                    target = COCO_TO_VN.get(int(coco_class))
                    if target is None:
                        continue
                    cx, cy, box_w, box_h = xyxy_to_yolo(
                        float(box[0]), float(box[1]), float(box[2]), float(box[3]), width, height
                    )
                    if box_w <= 0 or box_h <= 0:
                        continue
                    rows.append(format_yolo_line(target, cx, cy, box_w, box_h))
                    boxes_per_class[("motorcycle", "car", "bus", "truck")[target]] += 1
            label_path.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
            if not rows:
                empty_frames += 1
            provenance[frame_id] = {
                "label_source": label_source,
                "model_sha256": model_digest,
                "imgsz": imgsz,
                "conf_threshold": conf,
                "boxes": len(rows),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            frames += 1
            processed += 1
            if frames % 50 == 0:
                logger.info("%s: %d frames pre-labelled", split, frames)
                write_provenance(provenance_path, provenance)
        summary["splits"][split] = {
            "frames": frames,
            "empty_frames": empty_frames,
            "boxes_per_class": boxes_per_class,
        }
        write_provenance(provenance_path, provenance)

    errors = {
        split: validate_label_dir(dataset / "labels" / split) for split in SPLITS
    }
    summary["label_errors"] = {split: errs for split, errs in errors.items() if errs}
    write_provenance(provenance_path, provenance)
    return summary


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate teacher pre-labels for the #608 P4 dataset.")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--weights", type=Path, default=DEFAULT_WEIGHTS)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--iou", type=float, default=0.45)
    parser.add_argument("--device", default="mps")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--overwrite-teacher", action="store_true")
    parser.add_argument(
        "--summary-out",
        type=Path,
        default=None,
        help="write the JSON summary to this path as well as stdout",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    summary = run_prelabel(
        dataset=args.dataset,
        weights=args.weights,
        imgsz=args.imgsz,
        conf=args.conf,
        iou=args.iou,
        device=args.device,
        limit=args.limit,
        overwrite_teacher=args.overwrite_teacher,
    )
    logger.info(
        "pre-label complete: %s",
        {split: stats["frames"] for split, stats in summary["splits"].items()},
    )
    if summary.get("label_errors"):
        logger.error("label errors: %s", summary["label_errors"])
        return 1
    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
