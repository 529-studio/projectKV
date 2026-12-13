#!/usr/bin/env python3
"""
train_yolov8_detect.py — Train the #608 P4 four-class Vietnamese detector.

One model, one taxonomy, 640 px: YOLOv8n detect fine-tuned on real Vietnamese
traffic-camera frames labelled as motorcycle / car / bus / truck.

The dataset must come from `build_detection_dataset.py`, so the train/val/test
split is grouped by `(camera_id, local_date)` and cannot leak a viewpoint.

Usage:
  .venv-seg/bin/python tools/train/train_yolov8_detect.py \
      --data data/cv_detect_v1/dataset.yaml --epochs 60 --imgsz 640 \
      --device mps --output-model models/cv_detect_vn_640.pt

Zero-emoji, 100% English (AGENTS.md Rule 1).
"""

from __future__ import annotations

import argparse
import ast
import json
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

TRAIN_DIR = Path(__file__).resolve().parent
REPO_ROOT = TRAIN_DIR.parent.parent
sys.path.insert(0, str(REPO_ROOT / "tools" / "eval"))

from detection_dataset import ordered_class_names  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("train-yolov8-detect")

DEFAULT_DATA = REPO_ROOT / "data" / "cv_detect_v1" / "dataset.yaml"
DEFAULT_MODEL = REPO_ROOT / "yolov8n.pt"
DEFAULT_OUTPUT = REPO_ROOT / "models" / "cv_detect_vn_640.pt"
EXPECTED_NAMES = ["motorcycle", "car", "bus", "truck"]


def resolve_device(requested: str) -> str:
    """Pick a real training device; the dataset default is `auto`."""
    if requested and requested != "auto":
        return requested
    try:
        import torch  # type: ignore

        if torch.cuda.is_available():
            return "0"
        if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
            return "mps"
    except ImportError:  # pragma: no cover - dev dependency
        pass
    return "cpu"


def validate_dataset_yaml(data_path: Path) -> Dict[str, Any]:
    """Parse the generated dataset.yaml without requiring PyYAML."""
    if not data_path.exists():
        raise SystemExit(f"dataset yaml not found: {data_path}")
    values: Dict[str, Any] = {}
    for line in data_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, raw = stripped.split(":", 1)
        values[key.strip()] = raw.strip()
    names = values.get("names", "")
    try:
        declared = ordered_class_names(ast.literal_eval(names))
    except (ValueError, SyntaxError) as exc:
        raise SystemExit(
            f"{data_path} does not declare a readable ordered class list: {names!r} ({exc})"
        ) from exc
    if declared != EXPECTED_NAMES:
        raise SystemExit(
            f"{data_path} declares class order {declared}, but serving maps rows 4..7 to "
            f"{EXPECTED_NAMES}; a permuted taxonomy would train swapped classes"
        )
    if str(values.get("nc", "")).strip() != "4":
        raise SystemExit(f"{data_path} must declare nc: 4, got {values.get('nc')!r}")
    return values


def train(args: argparse.Namespace) -> Dict[str, Any]:
    try:
        from ultralytics import YOLO  # type: ignore
    except ImportError as exc:  # pragma: no cover - dev dependency
        raise SystemExit("ultralytics is required: use the .venv-seg interpreter") from exc

    dataset_values = validate_dataset_yaml(args.data)
    device = resolve_device(args.device)
    model = YOLO(str(args.model))
    logger.info(
        "training %s on %s device=%s epochs=%d imgsz=%d batch=%d",
        args.model.name,
        args.data,
        device,
        args.epochs,
        args.imgsz,
        args.batch,
    )
    results = model.train(
        data=str(args.data),
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        seed=args.seed,
        deterministic=True,
        device=device,
        project=str(args.project),
        name=args.name,
        patience=args.patience,
        workers=args.workers,
        exist_ok=True,
        plots=False,
        verbose=True,
    )
    save_dir = Path(getattr(model.trainer, "save_dir", args.project / args.name))
    best_weights = save_dir / "weights" / "best.pt"
    if not best_weights.exists():
        raise SystemExit(f"training finished without {best_weights}")
    args.output_model.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(best_weights, args.output_model)
    metrics_payload = {}
    if getattr(model.trainer, "metrics", None):
        metrics_payload = {
            str(key): float(value)
            for key, value in model.trainer.metrics.items()
            if isinstance(value, (int, float))
        }
    manifest = {
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "dataset": str(args.data),
        "dataset_values": dataset_values,
        "base_model": str(args.model),
        "output_model": str(args.output_model),
        "epochs": args.epochs,
        "imgsz": args.imgsz,
        "batch": args.batch,
        "seed": args.seed,
        "device": device,
        "save_dir": str(save_dir),
        "best_weights": str(best_weights),
        "metrics": metrics_payload,
    }
    (save_dir / "train_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train the #608 P4 four-class detector.")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--epochs", type=int, default=60)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--seed", type=int, default=608)
    parser.add_argument("--patience", type=int, default=15)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--project", type=Path, default=REPO_ROOT / "runs" / "detect")
    parser.add_argument("--name", default="cv_detect_vn_640")
    parser.add_argument("--output-model", type=Path, default=DEFAULT_OUTPUT)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    manifest = train(args)
    logger.info("model written to %s", manifest["output_model"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
