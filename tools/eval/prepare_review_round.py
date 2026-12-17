#!/usr/bin/env python3
"""
prepare_review_round.py — Scaffold a human-review round for the #608 P4 gate (Issue #658).

The P4 gate signs only when validation/test box labels carry `human:<reviewer>`
provenance (ADR-014 section 4). This tool materialises a self-contained review round
directory from the built dataset so a human reviewer can correct the teacher
pre-labels with any YOLO-compatible tool (CVAT, Label Studio YOLO export, or a
plain editor):

  review/<round>/
    images/<split>/<frame_id>.jpg      copied from the dataset (or symlinked with --link)
    labels/<split>/<frame_id>.txt      teacher pre-labels, the review starting point
    REVIEW_INSTRUCTIONS.md             per-round instructions and class reference
    review_manifest.json               machine-readable round inventory

Every empty label file is a *background frame* declaration (no objects), which
is a legitimate review outcome; the reviewer deletes nothing to mean "unchecked".
After the human review, import with:

  make import-detect-labels DETECT_REVIEW_DIR=review/<round> DETECT_REVIEWER=<name>

The tool never marks anything reviewed: provenance is written exclusively by
`import_detection_labels.py --confirm-reviewed` for a named human reviewer.

Usage:
  python3 tools/eval/prepare_review_round.py --dataset data/cv_detect_v1 \
      --round review/round-1 --splits val,test [--link]

Zero-emoji, 100% English (AGENTS.md Rule 1).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import CLASS_NAMES  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("prepare-review-round")

INSTRUCTIONS_TEMPLATE = """# Review Round: {round_name}

Issue #658 - human-reviewed box labels for the P4 detector gate (ADR-014 section 4).

## What you are reviewing

- **Splits**: {splits}
- **Frames**: {frames} ({per_split})
- **Boxes**: {boxes} teacher pre-label boxes across {labeled} labelled frames;
  {background} frames ship an empty label file (teacher found nothing).
- **Starting point**: the `labels/` tree contains teacher pre-labels
  (`teacher:coco_yolov8n_640`). Treat them as hints, not truth: confirm, move,
  resize, delete, or add boxes.

## Classes (YOLO class id order is the serving contract)

| id | name |
|---|---|
{class_table}

## How to review

1. Work through every frame in `images/` - unchecked is not an outcome; a frame
   is either corrected (label file updated) or confirmed as-is (leave untouched;
   the import stamps all files in this round as reviewed by you).
2. An empty label file means "no vehicles in this frame" (background frame).
   Keep it empty only if that is actually true.
3. Use any YOLO-format tool (CVAT YOLO export, Label Studio YOLO export) or
   edit the `labels/<split>/<frame_id>.txt` files directly. Keep the YOLO row
   format: `<class_id> <x_center> <y_center> <width> <height>` with normalized
   coordinates in [0, 1].
4. Do not rename files: the frame id ties the box label to the dataset split.
5. Do not edit `review_manifest.json`; it is a machine-generated inventory.

## When the round is complete

From the repository root, import and re-run the gate:

```bash
make import-detect-labels DETECT_REVIEW_DIR={round_path} DETECT_REVIEWER=<your-name>
make eval-detect
```

Provenance `human:<your-name>` is recorded only by the import step, which
requires `--confirm-reviewed`. Never hand-edit `labels_provenance.json`.
"""

CLASS_TABLE_ROWS = "\n".join(f"| {i} | {name} |" for i, name in enumerate(CLASS_NAMES))


def copy_image(source: Path, destination: Path, link: bool) -> str:
    if link:
        if destination.exists() or destination.is_symlink():
            destination.unlink()
        os.symlink(source.resolve(), destination)
        return "link"
    shutil.copy2(source, destination)
    return "copy"


def prepare_round(
    dataset: Path,
    round_dir: Path,
    splits: List[str],
    link: bool,
    dry_run: bool = False,
) -> Dict:
    manifest_path = dataset / "dataset_manifest.json"
    if not manifest_path.is_file():
        raise SystemExit(f"dataset manifest missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    declared = manifest.get("splits", {})
    for split in splits:
        if split not in declared:
            raise SystemExit(
                f"split '{split}' is not in the dataset manifest "
                f"(have: {', '.join(sorted(declared))})"
            )

    images_dir = round_dir / "images"
    labels_dir = round_dir / "labels"
    per_split: Dict[str, Dict[str, int]] = {}
    total_frames = 0
    total_boxes = 0
    total_labeled = 0
    total_background = 0

    if not dry_run:
        images_dir.mkdir(parents=True, exist_ok=True)
        labels_dir.mkdir(parents=True, exist_ok=True)

    for split in splits:
        split_images = dataset / "images" / split
        split_labels = dataset / "labels" / split
        if not split_images.is_dir():
            raise SystemExit(f"split images directory missing: {split_images}")

        out_images = images_dir / split
        out_labels = labels_dir / split
        if not dry_run:
            out_images.mkdir(parents=True, exist_ok=True)
            out_labels.mkdir(parents=True, exist_ok=True)

        frames = 0
        boxes = 0
        labeled = 0
        background = 0
        mode = "dry-run"
        for image_path in sorted(split_images.glob("*.jpg")):
            label_path = split_labels / f"{image_path.stem}.txt"
            rows = 0
            if label_path.is_file():
                rows = sum(
                    1
                    for line in label_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                )
            if not dry_run:
                mode = copy_image(image_path, out_images / image_path.name, link)
                if label_path.is_file():
                    shutil.copy2(label_path, out_labels / label_path.name)
                else:
                    # An absent teacher label is materialised as an empty file so
                    # "background" is an explicit review decision, not an accident.
                    (out_labels / label_path.name).write_text("", encoding="utf-8")
            frames += 1
            boxes += rows
            labeled += 1 if rows else 0
            background += 1 if rows == 0 else 0

        per_split[split] = {
            "frames": frames,
            "boxes": boxes,
            "labelled_frames": labeled,
            "background_frames": background,
        }
        total_frames += frames
        total_boxes += boxes
        total_labeled += labeled
        total_background += background

    round_manifest = {
        "schema_version": 1,
        "tool": "prepare_review_round.py",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset": str(dataset),
        "dataset_manifest": json.loads(manifest_path.read_text(encoding="utf-8")),
        "round": str(round_dir),
        "splits": splits,
        "image_mode": "symlink" if link else "copy",
        "totals": {
            "frames": total_frames,
            "boxes": total_boxes,
            "labelled_frames": total_labeled,
            "background_frames": total_background,
        },
        "per_split": per_split,
    }

    if not dry_run:
        instructions = INSTRUCTIONS_TEMPLATE.format(
            round_name=round_dir.name,
            round_path=round_dir,
            splits=", ".join(splits),
            frames=total_frames,
            per_split=", ".join(f"{s}: {v['frames']}" for s, v in per_split.items()),
            boxes=total_boxes,
            labeled=total_labeled,
            background=total_background,
            class_table=CLASS_TABLE_ROWS,
        )
        (round_dir / "REVIEW_INSTRUCTIONS.md").write_text(instructions, encoding="utf-8")
        (round_dir / "review_manifest.json").write_text(
            json.dumps(round_manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        logger.info("Round directory written: %s", round_dir)
        logger.info(
            "frames=%d boxes=%d labelled=%d background=%d",
            total_frames,
            total_boxes,
            total_labeled,
            total_background,
        )
    else:
        logger.info("Dry run: no files written.")
        logger.info("would prepare frames=%d boxes=%d", total_frames, total_boxes)

    return round_manifest


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scaffold a human-review round for the P4 detector gate."
    )
    parser.add_argument("--dataset", type=Path, default=Path("data/cv_detect_v1"))
    parser.add_argument("--round", type=Path, required=True, help="e.g. review/round-1")
    parser.add_argument(
        "--splits",
        type=lambda s: [x.strip() for x in s.split(",") if x.strip()],
        default=["val", "test"],
        help="comma-separated splits to review (default: val,test)",
    )
    parser.add_argument(
        "--link",
        action="store_true",
        help="symlink images instead of copying (saves disk; do not move the dataset)",
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if not args.splits:
        raise SystemExit("--splits must name at least one split")
    manifest = prepare_round(args.dataset, args.round, args.splits, args.link, args.dry_run)
    if not args.dry_run:
        print(
            f"review round ready: {args.round} "
            f"({manifest['totals']['frames']} frames, "
            f"{manifest['totals']['boxes']} teacher boxes)"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
