#!/usr/bin/env python3
"""
build_detection_dataset.py — Materialise the #608 P4 detection dataset.

Consumes the collection manifest written by `collect_detection_frames.py` and
produces an Ultralytics-compatible YOLO detection tree:

  data/cv_detect_v1/
    images/{train,val,test}/<frame_id>.jpg
    labels/{train,val,test}/<frame_id>.txt        (filled by prelabel/import)
    dataset.yaml
    dataset_manifest.json

Splits are grouped by `(camera_id, local_date)`: every frame shot by one camera on
one day lands in exactly one split. A per-frame random split is a measurement bug,
not a convenience, because the same viewpoint and lighting would appear on both
sides of the gate.

Usage:
  python3 tools/eval/build_detection_dataset.py \
      --frames data/detection_frames --out data/cv_detect_v1 --val-ratio 0.15 --test-ratio 0.15
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import (  # noqa: E402
    CLASS_NAMES,
    DATASET_SCHEMA_VERSION,
    FrameRecord,
    assert_no_group_leakage,
    read_manifest,
    read_yolo_label,
    split_groups,
    validate_label_dir,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("build-detection-dataset")

DEFAULT_FRAMES = REPO_ROOT / "data" / "detection_frames"
DEFAULT_OUT = REPO_ROOT / "data" / "cv_detect_v1"


def resolve_image_path(record: FrameRecord, frames_dir: Path) -> Path:
    """Resolve a manifest `image_path` relative to the frames root's parent."""
    path = Path(record.image_path)
    if path.is_absolute():
        return path
    candidate = frames_dir.parent / path
    if candidate.exists():
        return candidate
    fallback = frames_dir / "images" / record.camera_id / f"{record.frame_id}.jpg"
    return fallback


def materialise_split(
    records: Sequence[FrameRecord],
    split: str,
    frames_dir: Path,
    out_dir: Path,
    link_mode: str,
) -> List[str]:
    image_dir = out_dir / "images" / split
    image_dir.mkdir(parents=True, exist_ok=True)
    missing: List[str] = []
    for record in records:
        source = resolve_image_path(record, frames_dir)
        if not source.exists():
            missing.append(record.frame_id)
            continue
        destination = image_dir / f"{record.frame_id}.jpg"
        if destination.exists():
            continue
        if link_mode == "hardlink":
            try:
                destination.hardlink_to(source)
                continue
            except OSError:
                pass
        shutil.copy2(source, destination)
    return missing


def dataset_stats(
    buckets: Dict[str, List[FrameRecord]], out_dir: Path
) -> Dict[str, Any]:
    stats: Dict[str, Any] = {}
    for split, records in buckets.items():
        cameras = Counter(record.camera_id for record in records)
        dates = Counter(record.local_date for record in records)
        buckets_seen = Counter(record.time_of_day for record in records)
        weather = Counter(record.weather for record in records)
        sources = Counter(record.source for record in records)
        label_dir = out_dir / "labels" / split
        boxes_per_class: Counter = Counter()
        labelled_frames = 0
        background_frames = 0
        label_sources = Counter()
        provenance_path = out_dir / "labels_provenance.json"
        provenance: Dict[str, Any] = {}
        if provenance_path.exists():
            provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        for record in records:
            label_path = label_dir / f"{record.frame_id}.txt"
            if not label_path.exists():
                continue
            labelled_frames += 1
            rows = read_yolo_label(label_path)
            if not rows:
                background_frames += 1
            for row in rows:
                boxes_per_class[CLASS_NAMES[row[0]]] += 1
            entry = provenance.get(record.frame_id) or {}
            label_sources[str(entry.get("label_source") or "unknown")] += 1
        stats[split] = {
            "frames": len(records),
            "cameras": len(cameras),
            "camera_ids": sorted(cameras),
            "dates": len(dates),
            "groups": len({record.group for record in records}),
            "time_of_day": dict(buckets_seen),
            "weather": dict(weather),
            "sources": dict(sources),
            "labelled_frames": labelled_frames,
            "unlabelled_frames": len(records) - labelled_frames,
            "background_frames": background_frames,
            "boxes_per_class": {name: boxes_per_class.get(name, 0) for name in CLASS_NAMES},
            "label_sources": dict(label_sources),
        }
    return stats


def write_dataset_yaml(out_dir: Path, root: Path) -> None:
    lines = [
        "# #608 P4 Vietnamese detector dataset. Class order is the serving contract.",
        f"path: {root}",
        "train: images/train",
        "val: images/val",
        "test: images/test",
        f"nc: {len(CLASS_NAMES)}",
        f"names: {list(CLASS_NAMES)}",
    ]
    (out_dir / "dataset.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_frames_index(
    buckets: Dict[str, List[FrameRecord]], frames_dir: Path
) -> Dict[str, Any]:
    """Per-frame camera/condition lookup used by evaluation and calibration.

    `harvester_traffic` is the auto-harvester's scene-level severity. It is a
    convenience signal written by the stock detector, never human ground truth;
    the gate report labels it as such.
    """
    index: Dict[str, Any] = {}
    for split, records in buckets.items():
        for record in records:
            entry: Dict[str, Any] = record.to_dict()
            entry["split"] = split
            sidecar = frames_dir / "metadata" / record.camera_id / f"{record.frame_id}.json"
            if sidecar.exists():
                try:
                    metadata = json.loads(sidecar.read_text(encoding="utf-8"))
                    entry["harvester_traffic"] = metadata.get("harvester_traffic", "unknown")
                    entry["camera_name"] = metadata.get("camera_name", "")
                except (OSError, json.JSONDecodeError):
                    pass
            index[record.frame_id] = entry
    return index


MANAGED_DATASET_ENTRIES = frozenset(
    {
        "images",
        "labels",
        "dataset.yaml",
        "dataset_manifest.json",
        "frames_index.json",
        "labels_provenance.json",
    }
)


def preserve_existing_labels(old_out: Path, staging: Path, frame_ids_by_split: Dict[str, set]) -> None:
    """Carry label files and provenance forward only for surviving frames.

    A label is expensive (human review) and is keyed by frame id, not by split:
    a rebuild that keeps a frame keeps its label even when the group split moves
    that frame to another partition. A label for a frame the new manifest dropped
    is *not* copied: leaving it in the tree would keep a stale image/label pair
    from an older manifest and leak it into evaluation.
    """
    old_labels_by_frame: Dict[str, Path] = {}
    old_labels_root = old_out / "labels"
    if old_labels_root.is_dir():
        for label_path in sorted(old_labels_root.glob("*/*.txt")):
            old_labels_by_frame[label_path.stem] = label_path

    surviving_frames = set()
    for split, frame_ids in frame_ids_by_split.items():
        surviving_frames |= frame_ids
        new_labels = staging / "labels" / split
        new_labels.mkdir(parents=True, exist_ok=True)
        for frame_id in sorted(frame_ids):
            label_path = old_labels_by_frame.get(frame_id)
            if label_path is not None:
                shutil.copy2(label_path, new_labels / f"{frame_id}.txt")

    # Provenance is the gate's evidence of who reviewed each label. Rebuilding
    # must not silently drop it (that would block the gate on every frame), and
    # must not keep rows for frames that no longer exist.
    provenance_path = old_out / "labels_provenance.json"
    if provenance_path.is_file():
        provenance = json.loads(provenance_path.read_text(encoding="utf-8"))
        kept = {
            frame_id: entry
            for frame_id, entry in provenance.items()
            if frame_id in surviving_frames
        }
        (staging / "labels_provenance.json").write_text(
            json.dumps(kept, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def restore_unmanaged_entries(backup: Path, out_dir: Path) -> None:
    """Keep operator artifacts the builder does not own (candidate policy, notes).

    Only `MANAGED_DATASET_ENTRIES` are rebuilt. Anything else that lived at the
    dataset root — a candidate policy, an ONNX manifest, a README — survives a
    rebuild instead of being deleted with the old tree.
    """
    if not backup.is_dir():
        return
    for entry in sorted(backup.iterdir()):
        if entry.name in MANAGED_DATASET_ENTRIES:
            continue
        destination = out_dir / entry.name
        if destination.exists():
            continue
        shutil.move(str(entry), str(destination))


def build(
    frames_dir: Path,
    out_dir: Path,
    val_ratio: float,
    test_ratio: float,
    seed: int,
    link_mode: str,
) -> Dict[str, Any]:
    manifest_path = frames_dir / "manifest.jsonl"
    records = read_manifest(manifest_path)
    if not records:
        raise SystemExit(f"no frames in {manifest_path}; run collect_detection_frames.py first")
    buckets = split_groups(records, val_ratio=val_ratio, test_ratio=test_ratio, seed=seed)
    assert_no_group_leakage(buckets)

    # Build in a sibling staging directory, then swap. Writing into the live tree
    # leaves images from a previous manifest in a split they no longer belong to
    # whenever a rebuild changes the grouping.
    staging = out_dir.parent / f".{out_dir.name}.build-{os.getpid()}"
    backup = out_dir.parent / f".{out_dir.name}.old-{os.getpid()}"
    if staging.exists():
        shutil.rmtree(staging)
    if backup.exists():
        shutil.rmtree(backup)
    staging.mkdir(parents=True)
    missing: Dict[str, List[str]] = {}
    for split, split_records in buckets.items():
        missing[split] = materialise_split(split_records, split, frames_dir, staging, link_mode)
        (staging / "labels" / split).mkdir(parents=True, exist_ok=True)
    preserve_existing_labels(
        out_dir,
        staging,
        {split: {record.frame_id for record in split_records}
         for split, split_records in buckets.items()},
    )
    write_dataset_yaml(staging, out_dir.resolve())
    stats = dataset_stats(buckets, staging)
    frames_index = build_frames_index(buckets, frames_dir)
    (staging / "frames_index.json").write_text(
        json.dumps(frames_index, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    label_errors = {
        split: validate_label_dir(staging / "labels" / split) for split in buckets
    }
    payload = {
        "schema_version": DATASET_SCHEMA_VERSION,
        "class_names": list(CLASS_NAMES),
        "split_policy": "grouped_by_camera_and_local_date",
        "seed": seed,
        "val_ratio": val_ratio,
        "test_ratio": test_ratio,
        "frames_dir": str(frames_dir),
        "splits": stats,
        "missing_images": missing,
        "label_errors": {split: errors for split, errors in label_errors.items() if errors},
    }
    (staging / "dataset_manifest.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    if out_dir.exists():
        out_dir.rename(backup)
    staging.rename(out_dir)
    restore_unmanaged_entries(backup, out_dir)
    if backup.exists():
        shutil.rmtree(backup)
    return payload


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the grouped #608 P4 detection dataset.")
    parser.add_argument("--frames", type=Path, default=DEFAULT_FRAMES)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--val-ratio", type=float, default=0.15)
    parser.add_argument("--test-ratio", type=float, default=0.15)
    parser.add_argument("--seed", type=int, default=608)
    parser.add_argument("--link-mode", choices=("copy", "hardlink"), default="copy")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    payload = build(
        frames_dir=args.frames,
        out_dir=args.out,
        val_ratio=args.val_ratio,
        test_ratio=args.test_ratio,
        seed=args.seed,
        link_mode=args.link_mode,
    )
    for split, stats in payload["splits"].items():
        logger.info(
            "%s: frames=%d cameras=%d dates=%d groups=%d labelled=%d boxes=%s",
            split,
            stats["frames"],
            stats["cameras"],
            stats["dates"],
            stats["groups"],
            stats["labelled_frames"],
            stats["boxes_per_class"],
        )
    missing = {split: ids for split, ids in payload["missing_images"].items() if ids}
    if missing:
        logger.warning("missing images: %s", {split: len(ids) for split, ids in missing.items()})
    if payload["label_errors"]:
        logger.warning("label errors: %s", payload["label_errors"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
