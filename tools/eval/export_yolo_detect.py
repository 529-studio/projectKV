#!/usr/bin/env python3
"""
export_yolo_detect.py - Export and verify the ONNX detect graph the engine serves.

Issue #608 P4. The runtime is ONNX Runtime CPU with one static YOLOv8 detect
graph. This tool exports a ``best.pt`` checkpoint to ONNX, then proves the file it
wrote is the contract the engine expects:

  * input  ``[1, 3, 640, 640]`` float32
  * output with 4 + 80 = 84 rows over N anchors
  * opset 12 or newer, file larger than a stub

A segmentation checkpoint, an OpenVINO IR or a truncated/stub export is refused
before it can be copied onto the inference worker.

Usage:
    python3 tools/eval/export_yolo_detect.py \
        --model runs/detect/train/weights/best.pt --output models/yolov8n.onnx --verify
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_IMAGE_SIZE = 640
DEFAULT_OPSET = 12
# A real YOLOv8n graph is ~12 MB; anything under 1 MB is a stub or a failed export.
MIN_GRAPH_BYTES = 1_000_000


class ExportError(RuntimeError):
    """Raised when a checkpoint or exported graph violates the serving contract."""


def _is_segmentation_checkpoint(path: Path) -> bool:
    parts = {part.lower() for part in path.stem.replace("-", "_").split("_")}
    return "seg" in parts or "segmentation" in parts


def export_onnx(model_path: Path, output: Path, imgsz: int, opset: int) -> Path:
    try:
        from ultralytics import YOLO
    except ImportError as exc:  # pragma: no cover - export host dependency
        raise ExportError("ultralytics is required to export a checkpoint") from exc

    model = YOLO(str(model_path))
    task = getattr(model, "task", "")
    if task and task != "detect":
        raise ExportError(f"{model_path}: task={task}; only detect may be exported")

    exported = model.export(
        format="onnx",
        imgsz=imgsz,
        opset=opset,
        dynamic=False,
        simplify=True,
        half=False,
    )
    produced = Path(str(exported))
    if not produced.is_file():
        raise ExportError(f"export reported {produced}, but no file exists")
    if produced.resolve() != output.resolve():
        output.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(produced, output)
    return output


def verify_onnx(path: Path, imgsz: int) -> List[str]:
    """Open the graph with ONNX Runtime and assert the serving shape."""
    if not path.is_file():
        raise ExportError(f"graph not found: {path}")
    size = path.stat().st_size
    if size < MIN_GRAPH_BYTES:
        raise ExportError(f"{path}: {size} bytes is a stub, not a model graph")

    try:
        import onnx
    except ImportError as exc:  # pragma: no cover - export host dependency
        raise ExportError("onnx is required to inspect the exported graph") from exc
    try:
        import onnxruntime
    except ImportError as exc:  # pragma: no cover - export host dependency
        raise ExportError("onnxruntime is required to verify the exported graph") from exc

    model = onnx.load(str(path))
    opset = max((entry.version for entry in model.opset_import), default=0)
    if opset < DEFAULT_OPSET:
        raise ExportError(f"{path}: opset {opset} < {DEFAULT_OPSET}")

    session = onnxruntime.InferenceSession(
        str(path), providers=["CPUExecutionProvider"]
    )
    inputs = session.get_inputs()
    if len(inputs) != 1:
        raise ExportError(f"{path}: expected one input, got {len(inputs)}")
    shape = list(inputs[0].shape)
    expected = [1, 3, imgsz, imgsz]
    if shape != expected:
        raise ExportError(f"{path}: input shape {shape} != {expected}")

    outputs = session.get_outputs()
    if len(outputs) != 1:
        raise ExportError(f"{path}: expected one output, got {len(outputs)}")
    output_shape = list(outputs[0].shape)
    if len(output_shape) != 3 or output_shape[1] != 84:
        raise ExportError(f"{path}: output shape {output_shape} is not [1, 84, N]")

    return [
        f"bytes={size}",
        f"opset={opset}",
        f"input={shape}",
        f"output={output_shape}",
        f"provider={onnxruntime.get_available_providers()}",
    ]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Export and verify the ONNX detect graph.")
    parser.add_argument("--model", required=True, type=Path, help="Detect checkpoint (best.pt).")
    parser.add_argument("--output", required=True, type=Path, help="Destination .onnx graph.")
    parser.add_argument("--imgsz", type=int, default=DEFAULT_IMAGE_SIZE, help="Static input size (640 only).")
    parser.add_argument("--opset", type=int, default=DEFAULT_OPSET, help="ONNX opset.")
    parser.add_argument("--verify", action="store_true", help="Load the exported graph and assert its shape.")
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Skip export and verify an existing --output graph (CI/reproducibility check).",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.imgsz != DEFAULT_IMAGE_SIZE:
        parser.error(f"--imgsz must be {DEFAULT_IMAGE_SIZE}; the engine and gate are defined at that size")
    if args.output.suffix.lower() != ".onnx":
        parser.error("--output must end in .onnx")
    if _is_segmentation_checkpoint(args.model):
        parser.error("segmentation checkpoints are not part of the serving contract")

    try:
        graph = args.output
        if not args.verify_only:
            if not args.model.is_file():
                raise ExportError(f"checkpoint not found: {args.model}")
            graph = export_onnx(args.model, args.output, args.imgsz, args.opset)
            print(f"[INFO] exported {graph}")
        if args.verify or args.verify_only:
            for note in verify_onnx(graph, args.imgsz):
                print(f"[INFO] {note}")
            print("[INFO] graph verified against the /predict v2 contract")
    except ExportError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
