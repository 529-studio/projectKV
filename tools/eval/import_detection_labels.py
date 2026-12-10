#!/usr/bin/env python3
"""
import_detection_labels.py — Import reviewed YOLO boxes over teacher pre-labels.

The pre-label step exists to bootstrap annotation, not to replace it. This tool
imports a reviewed label tree (YOLO / CVAT / Label Studio YOLO export), validates
every row against the four-class taxonomy and frame bounds, copies it into the
dataset split directories, and records `label_source: human:<reviewer>` in
`labels_provenance.json`.

`--confirm-reviewed` is mandatory: importing unreviewed boxes as human labels is
the exact failure mode the P4 honesty guard exists to prevent.

Usage:
  python3 tools/eval/import_detection_labels.py --dataset data/cv_detect_v1 \
      --labels-dir review/round-1 --reviewed-by "nv-a" --confirm-reviewed
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import (  # noqa: E402
    CLASS_NAMES,
    parse_yolo_line,
    validate_label_dir,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("import-detection-labels")

SPLITS = ("train", "val", "test")


def frame_split_index(dataset: Path) -> Dict[str, str]:
    index: Dict[str, str] = {}
    for split in SPLITS:
        image_dir = dataset / "images" / split
        if not image_dir.exists():
            continue
        for image_path in image_dir.glob("*.jpg"):
            index[image_path.stem] = split
    return index


def discover_label_files(labels_dir: Path) -> List[Path]:
    return sorted(labels_dir.rglob("*.txt"))


def import_labels(
    dataset: Path,
    labels_dir: Path,
    reviewed_by: str,
    split_override: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    if not reviewed_by.strip():
        raise SystemExit("--reviewed-by must not be empty")
    split_index = frame_split_index(dataset)
    if not split_index:
        raise SystemExit(f"dataset has no images under {dataset}")

    provenance_path = dataset / "labels_provenance.json"
    provenance: Dict[str, Any] = {}
    if provenance_path.exists():
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))

    summary: Dict[str, Any] = {
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "reviewed_by": reviewed_by.strip(),
        "label_source": f"human:{reviewed_by.strip()}",
        "files": 0,
        "boxes": 0,
        "background_frames": 0,
        "boxes_per_class": {name: 0 for name in CLASS_NAMES},
        "rejected": [],
        "unknown_frames": [],
    }

    for label_path in discover_label_files(labels_dir):
        frame_id = label_path.stem
        split = split_override or split_index.get(frame_id)
        if split is None:
            summary["unknown_frames"].append(str(label_path))
            continue
        errors: List[str] = []
        rows: List[str] = []
        boxes_per_class = {name: 0 for name in CLASS_NAMES}
        for line_number, line in enumerate(
            label_path.read_text(encoding="utf-8").splitlines(), start=1
        ):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                class_id, *_ = parse_yolo_line(stripped)
            except ValueError as exc:
                errors.append(f"line {line_number}: {exc}")
                continue
            boxes_per_class[CLASS_NAMES[class_id]] += 1
            rows.append(stripped)
        if errors:
            summary["rejected"].append({"file": str(label_path), "errors": errors})
            continue
        if not dry_run:
            destination = dataset / "labels" / split / f"{frame_id}.txt"
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text("\n".join(rows) + ("\n" if rows else ""), encoding="utf-8")
        summary["files"] += 1
        summary["boxes"] += len(rows)
        if not rows:
            summary["background_frames"] += 1
        for name, count in boxes_per_class.items():
            summary["boxes_per_class"][name] += count
        provenance[frame_id] = {
            "label_source": summary["label_source"],
            "reviewed_by": reviewed_by.strip(),
            "boxes": len(rows),
            "imported_at": summary["imported_at"],
            "original_path": str(label_path),
        }

    if not dry_run and summary["files"]:
        provenance_path.write_text(
            json.dumps(provenance, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
    summary["label_errors"] = {
        split: errors
        for split, errors in (
            (split, validate_label_dir(dataset / "labels" / split)) for split in SPLITS
        )
        if errors
    }
    return summary


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Import reviewed YOLO labels for the #608 P4 dataset.")
    parser.add_argument("--dataset", type=Path, default=REPO_ROOT / "data" / "cv_detect_v1")
    parser.add_argument("--labels-dir", type=Path, required=True)
    parser.add_argument("--reviewed-by", required=True)
    parser.add_argument("--split", choices=SPLITS, default=None)
    parser.add_argument("--confirm-reviewed", action="store_true", required=True)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    summary = import_labels(
        dataset=args.dataset,
        labels_dir=args.labels_dir,
        reviewed_by=args.reviewed_by,
        split_override=args.split,
        dry_run=args.dry_run,
    )
    logger.info(
        "imported %d label files, %d boxes (%d background frames)",
        summary["files"],
        summary["boxes"],
        summary["background_frames"],
    )
    if summary["rejected"]:
        logger.error("rejected %d files: %s", len(summary["rejected"]), summary["rejected"][:3])
        return 1
    if summary["unknown_frames"]:
        logger.error(
            "%d files did not match any dataset frame: %s",
            len(summary["unknown_frames"]),
            summary["unknown_frames"][:3],
        )
        return 1
    if summary["label_errors"]:
        logger.error("label validation errors: %s", summary["label_errors"])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
