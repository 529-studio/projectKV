#!/usr/bin/env python3
"""
train_yolov8_detect.py - Off-box YOLOv8n detect training for the serving contract.

Issue #608 P4. One model, one runtime, one taxonomy:

  * YOLOv8n **detect** at 640 px (never a segmentation checkpoint)
  * classes: motorcycle, car, bus, truck
  * splits grouped by (camera_id, date) so one camera cannot leak across train/val

The dataset layout and gate are specified in
``docs/cv-detection-dataset-v1.md``. Training runs off-box; the inference worker
only ever loads the exported ONNX graph (``make export-detect``).

Usage:
    python3 tools/train/train_yolov8_detect.py --data data/detect/dataset.yaml \
        --epochs 150 --seed 42
    python3 tools/train/train_yolov8_detect.py --data data/detect/dataset.yaml --dry-run
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
CANONICAL_CLASSES = ("motorcycle", "car", "bus", "truck")
FORBIDDEN_CLASSES = {"roadway", "water_puddle", "water_severe"}
DEFAULT_IMAGE_SIZE = 640


class DatasetError(ValueError):
    """Raised when the dataset config is not the detection contract."""


def load_dataset_config(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        raise DatasetError(f"dataset config not found: {path}")
    try:
        import yaml  # provided by the ultralytics install
    except ImportError as exc:  # pragma: no cover - training host dependency
        raise DatasetError("PyYAML is required to read the dataset config") from exc
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise DatasetError(f"{path}: expected a mapping")
    return payload


def class_names(config: Dict[str, Any]) -> List[str]:
    names = config.get("names")
    if isinstance(names, dict):
        names = [names[key] for key in sorted(names, key=lambda value: int(value))]
    if not isinstance(names, list) or not names:
        raise DatasetError("dataset config must declare `names` as a list")
    return [str(name).strip() for name in names]


def validate_config(path: Path, config: Dict[str, Any]) -> List[str]:
    """Validate the detection contract; returns human-readable notes."""
    notes: List[str] = []
    names = class_names(config)
    lowered = [name.lower() for name in names]
    forbidden = sorted(set(lowered) & FORBIDDEN_CLASSES)
    if forbidden:
        raise DatasetError(f"segmentation classes are not part of the contract: {forbidden}")
    if len(names) != len(CANONICAL_CLASSES) or set(lowered) != set(CANONICAL_CLASSES):
        raise DatasetError(
            f"class list must be exactly {list(CANONICAL_CLASSES)}, got {names}"
        )

    root = Path(str(config.get("path") or "."))
    if not root.is_absolute():
        root = (path.parent / root).resolve()
    for split in ("train", "val"):
        value = config.get(split)
        if not value:
            raise DatasetError(f"dataset config must declare `{split}`")
        entries = value if isinstance(value, list) else [value]
        for entry in entries:
            target = Path(str(entry))
            if not target.is_absolute():
                target = root / target
            if not target.exists():
                raise DatasetError(f"{split} path does not exist: {target}")
            notes.append(f"{split}: {target}")
    return notes


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Fine-tune YOLOv8n detect for the CV serving contract.")
    parser.add_argument("--data", required=True, type=Path, help="Ultralytics dataset config (dataset.yaml).")
    parser.add_argument("--model", default="yolov8n.pt", help="Base checkpoint (default: yolov8n.pt).")
    parser.add_argument("--epochs", type=int, default=150, help="Training epochs (default: 150).")
    parser.add_argument("--imgsz", type=int, default=DEFAULT_IMAGE_SIZE, help="Training image size (640 only).")
    parser.add_argument("--batch", type=int, default=16, help="Batch size.")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic seed.")
    parser.add_argument("--patience", type=int, default=30, help="Early-stop patience.")
    parser.add_argument("--device", default=None, help="Ultralytics device (e.g. 0 for the first GPU).")
    parser.add_argument("--project", default=str(REPO_ROOT / "runs" / "detect"), help="Output project directory.")
    parser.add_argument("--name", default="train", help="Run name under --project.")
    parser.add_argument("--dry-run", action="store_true", help="Validate inputs and print the plan only.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.imgsz != DEFAULT_IMAGE_SIZE:
        parser.error(f"--imgsz must be {DEFAULT_IMAGE_SIZE}; the serving contract and gate are defined at that size")
    if "-seg" in Path(args.model).name or "seg" in Path(args.model).stem.lower().split("_")[0]:
        parser.error("segmentation checkpoints are not part of the serving contract")
    if args.epochs <= 0:
        parser.error("--epochs must be positive")

    try:
        config = load_dataset_config(args.data)
        notes = validate_config(args.data, config)
    except DatasetError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    plan = [
        f"data={args.data}",
        f"model={args.model}",
        f"epochs={args.epochs}",
        f"imgsz={args.imgsz}",
        f"batch={args.batch}",
        f"seed={args.seed}",
        f"project={args.project}",
        f"name={args.name}",
    ]
    print("[INFO] detection training plan: " + " ".join(plan))
    for note in notes:
        print(f"[INFO] {note}")
    if args.dry_run:
        print("[DRY RUN] dataset contract validated; no training was started.")
        return 0

    try:
        from ultralytics import YOLO
    except ImportError:
        print(
            "[ERROR] ultralytics is not installed on this host. Training is off-box by design; "
            "install `ultralytics` in the training environment or run with --dry-run.",
            file=sys.stderr,
        )
        return 1

    model = YOLO(args.model)
    results = model.train(
        data=str(args.data),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        seed=args.seed,
        patience=args.patience,
        device=args.device,
        project=args.project,
        name=args.name,
        task="detect",
        exist_ok=True,
    )
    save_dir = Path(getattr(results, "save_dir", Path(args.project) / args.name))
    weights = save_dir / "weights" / "best.pt"
    print(f"[INFO] training finished; best checkpoint: {weights}")
    if not weights.is_file():
        print("[ERROR] training finished without a best checkpoint", file=sys.stderr)
        return 1
    print("[INFO] next: make export-detect DET_WEIGHTS=" + str(weights))
    return 0


if __name__ == "__main__":
    sys.exit(main())
