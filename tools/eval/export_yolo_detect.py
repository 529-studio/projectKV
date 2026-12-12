#!/usr/bin/env python3
"""
export_yolo_detect.py — Export the #608 P4 detector to a static 640 px ONNX graph.

The serving contract is one ONNX Runtime CPU graph with a fixed `[1, 3, 640, 640]`
input. Dynamic shapes would let the engine accept a resolution the operator never
measured, so the export is static and the result is verified before it is copied
into `models/`.

Usage:
  .venv-seg/bin/python tools/eval/export_yolo_detect.py \
      --weights models/cv_detect_vn_640.pt --out models/cv_detect_vn_640.onnx --verify

Zero-emoji, 100% English (AGENTS.md Rule 1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from detection_dataset import CLASS_NAMES, ordered_class_names  # noqa: E402

EXPECTED_NAMES = list(CLASS_NAMES)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("export-yolo-detect")

MIN_MODEL_BYTES = 1_000_000


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_onnx(path: Path, imgsz: int) -> Dict[str, Any]:
    """Verify the graph is loadable, static at `imgsz`, and carries four classes."""
    try:
        import onnxruntime as ort  # type: ignore
    except ImportError as exc:  # pragma: no cover - dev dependency
        raise SystemExit("onnxruntime is required to verify the export") from exc
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    inputs = session.get_inputs()
    outputs = session.get_outputs()
    if len(inputs) != 1:
        raise SystemExit(f"expected one input, got {len(inputs)}")
    shape = inputs[0].shape
    if list(shape[1:]) != [3, imgsz, imgsz]:
        raise SystemExit(f"expected static input [1, 3, {imgsz}, {imgsz}], got {shape}")
    if not outputs:
        raise SystemExit("graph has no output")
    output_shape = outputs[0].shape
    # YOLOv8 detect exports (1, 4 + nc, anchors).
    if len(output_shape) == 3 and output_shape[1] is not None and int(output_shape[1]) != 4 + 4:
        raise SystemExit(
            f"expected a 4-class detect head (8 channels), got output shape {output_shape}"
        )
    size = path.stat().st_size
    if size < MIN_MODEL_BYTES:
        raise SystemExit(f"exported graph is only {size} bytes; refusing a stub artifact")
    return {
        "input_shape": [int(dim) if isinstance(dim, int) else str(dim) for dim in shape],
        "output_shape": [int(dim) if isinstance(dim, int) else str(dim) for dim in output_shape],
        "bytes": size,
        "sha256": sha256_file(path),
        "providers": session.get_providers(),
    }


def export(args: argparse.Namespace) -> Dict[str, Any]:
    try:
        from ultralytics import YOLO  # type: ignore
    except ImportError as exc:  # pragma: no cover - dev dependency
        raise SystemExit("ultralytics is required: use the .venv-seg interpreter") from exc

    if not args.weights.exists():
        raise SystemExit(f"weights not found: {args.weights}")
    model = YOLO(str(args.weights))
    try:
        declared = ordered_class_names(getattr(model, "names", None))
    except ValueError as exc:
        raise SystemExit(f"cannot read the trained model's class names: {exc}") from exc
    if declared != EXPECTED_NAMES:
        raise SystemExit(
            f"weights declare class order {declared}, but serving maps rows 4..7 to "
            f"{EXPECTED_NAMES}; refusing to export a graph the engine would mislabel"
        )
    exported = model.export(
        format="onnx",
        imgsz=args.imgsz,
        opset=args.opset,
        simplify=args.simplify,
        dynamic=False,
    )
    exported_path = Path(str(exported))
    if not exported_path.exists():
        raise SystemExit(f"export reported {exported_path} but it does not exist")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    if exported_path.resolve() != args.out.resolve():
        shutil.copy2(exported_path, args.out)
    result: Dict[str, Any] = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "weights": str(args.weights),
        "output": str(args.out),
        "imgsz": args.imgsz,
        "opset": args.opset,
        "dynamic": False,
    }
    if args.verify:
        result["verification"] = verify_onnx(args.out, args.imgsz)
    return result


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export the #608 P4 detector to ONNX.")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--opset", type=int, default=12)
    parser.add_argument("--simplify", action="store_true", default=True)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--manifest-out", type=Path, default=None)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    result = export(args)
    logger.info("onnx graph written to %s", result["output"])
    if args.manifest_out:
        args.manifest_out.parent.mkdir(parents=True, exist_ok=True)
        args.manifest_out.write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
