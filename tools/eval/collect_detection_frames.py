#!/usr/bin/env python3
"""
collect_detection_frames.py — Real-frame collection for the #608 P4 detector.

Two sources, one provenance format:

  live          Fetch one snapshot per camera from the DOT image handler now.
                Meant to be run repeatedly (the harvester already does this) so a
                day/night/rain stratified corpus accumulates.

  r2-archive    Sample real archived frames already stored under `proofs/` in the
                R2 bucket, together with the matching `labels/` metadata that the
                harvester wrote. This is the only way to obtain a multi-day,
                multi-hour corpus without waiting weeks of wall-clock time.

Every accepted frame is a genuine upstream JPEG validated by SOI magic bytes and a
minimum payload size; nothing is synthesised. Deduplication is by frame id and by
SHA-256 of the image bytes, so re-running the tool is idempotent.

Usage:
  python3 tools/eval/collect_detection_frames.py --source r2-archive \
      --out data/detection_frames --auto-select 14 --per-camera 120
  python3 tools/eval/collect_detection_frames.py --source live \
      --out data/detection_frames --camera 56de42f611f398ec0c48127d

Zero-emoji, 100% English (AGENTS.md Rule 1).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import random
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent.parent
sys.path.insert(0, str(EVAL_DIR))

from detection_dataset import (  # noqa: E402
    FrameRecord,
    epoch_to_local,
    frame_record_from_timestamp,
    read_manifest,
    write_manifest,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("collect-detection-frames")

CATALOG_PATH = REPO_ROOT / "cameras_enriched.json"
DEFAULT_OUT = REPO_ROOT / "data" / "detection_frames"
DEFAULT_MANIFEST_NAME = "manifest.jsonl"
DEFAULT_HASH_INDEX_NAME = "hashes.json"
UPSTREAM_URL = "https://giaothong.hochiminhcity.gov.vn/render/ImageHandler.ashx"
MIN_JPEG_BYTES = 20_480
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) ProjectKV-EvalCrawler/1.1"

# Stratification buckets in Indochina Time. Each bucket must be represented in
# the corpus, otherwise the detector is only trained on one lighting condition.
BUCKETS: Tuple[Tuple[str, int, int], ...] = (
    ("night", 0, 5),
    ("dawn", 5, 7),
    ("day", 7, 17),
    ("dusk", 17, 19),
    ("evening", 19, 24),
)


def bucket_for_hour(hour: int) -> str:
    for name, start, end in BUCKETS:
        if start <= hour < end:
            return name
    return "unknown"


def is_valid_jpeg(data: bytes) -> bool:
    return len(data) >= MIN_JPEG_BYTES and data.startswith(b"\xff\xd8\xff")


def image_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Catalog and camera selection
# ---------------------------------------------------------------------------


def load_catalog(path: Path = CATALOG_PATH) -> List[Dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(f"camera catalog not found: {path}")
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def camera_corridor(camera: Dict[str, Any]) -> str:
    road_keys = camera.get("road_keys") or []
    if road_keys:
        return str(road_keys[0])
    return str(camera.get("road_key") or "unknown")


def select_diverse_cameras(
    stats: Dict[str, Dict[str, Any]],
    catalog: Dict[str, Dict[str, Any]],
    limit: int,
    max_per_corridor: int = 2,
) -> List[str]:
    """Pick cameras that maximise hour/day coverage, then corridor diversity.

    A corpus drawn from one boulevard teaches one geometry. The corridor cap keeps
    the selection from collapsing onto the few cameras with the most archive
    frames.
    """
    ranked = sorted(
        stats.items(),
        key=lambda item: (
            len(item[1]["buckets"]),
            item[1]["dates"],
            item[1]["frames"],
        ),
        reverse=True,
    )
    chosen: List[str] = []
    corridor_counts: Dict[str, int] = {}
    for camera_id, _ in ranked:
        camera = catalog.get(camera_id, {})
        corridor = camera_corridor(camera)
        if corridor_counts.get(corridor, 0) >= max_per_corridor:
            continue
        chosen.append(camera_id)
        corridor_counts[corridor] = corridor_counts.get(corridor, 0) + 1
        if len(chosen) >= limit:
            break
    if len(chosen) < limit:
        for camera_id, _ in ranked:
            if camera_id not in chosen:
                chosen.append(camera_id)
            if len(chosen) >= limit:
                break
    return chosen


# ---------------------------------------------------------------------------
# R2 access
# ---------------------------------------------------------------------------


def load_dotenv() -> None:
    for candidate in (REPO_ROOT / ".env", Path(".env")):
        if not candidate.exists():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))
        return


def r2_client():
    load_dotenv()
    try:
        import boto3
        from botocore.config import Config
    except ImportError as exc:  # pragma: no cover - dev-only dependency
        raise SystemExit("boto3 is required for --source r2-archive: pip install boto3") from exc
    endpoint = os.environ.get("R2_ENDPOINT", "")
    bucket = os.environ.get("R2_BUCKET_NAME", "")
    access_key = os.environ.get("R2_ACCESS_KEY_ID", "")
    secret_key = os.environ.get("R2_SECRET_ACCESS_KEY", "")
    if not endpoint or not bucket or not access_key or not secret_key:
        raise SystemExit("R2_ENDPOINT, R2_BUCKET_NAME, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY must be set")
    client = boto3.client(
        service_name="s3",
        endpoint_url=endpoint,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=os.environ.get("R2_REGION", "auto") or "auto",
        config=Config(s3={"addressing_style": "path"}),
    )
    return client, bucket


def list_archive_frames(client: Any, bucket: str) -> Dict[str, List[Dict[str, Any]]]:
    """List `proofs/<date>/<camera>/<epoch>_sample.jpg` into a per-camera index."""
    index: Dict[str, List[Dict[str, Any]]] = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix="proofs/"):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            parts = key.split("/")
            if len(parts) != 4 or not parts[3].endswith(".jpg"):
                continue
            date, camera_id, filename = parts[1], parts[2], parts[3]
            timestamp_text = filename.split("_", 1)[0]
            if not timestamp_text.isdigit():
                continue
            timestamp = int(timestamp_text)
            local = epoch_to_local(timestamp)
            index.setdefault(camera_id, []).append(
                {
                    "key": key,
                    "camera_id": camera_id,
                    "size": int(obj.get("Size", 0)),
                    "date": date,
                    "timestamp": timestamp,
                    "local_hour": local.hour,
                    "bucket": bucket_for_hour(local.hour),
                }
            )
    return index


def archive_camera_stats(index: Dict[str, List[Dict[str, Any]]]) -> Dict[str, Dict[str, Any]]:
    stats: Dict[str, Dict[str, Any]] = {}
    for camera_id, frames in index.items():
        stats[camera_id] = {
            "frames": len(frames),
            "dates": len({frame["date"] for frame in frames}),
            "buckets": {frame["bucket"] for frame in frames},
        }
    return stats


def sample_frames_stratified(
    frames: Sequence[Dict[str, Any]], count: int, seed: int
) -> List[Dict[str, Any]]:
    """Take an even share from each represented hour bucket, then fill up."""
    rng = random.Random(seed)
    by_bucket: Dict[str, List[Dict[str, Any]]] = {}
    for frame in frames:
        by_bucket.setdefault(frame["bucket"], []).append(frame)
    buckets = sorted(by_bucket)
    if not buckets:
        return []
    share = max(1, count // len(buckets))
    selected: List[Dict[str, Any]] = []
    for bucket in buckets:
        pool = sorted(by_bucket[bucket], key=lambda item: item["timestamp"])
        rng.shuffle(pool)
        selected.extend(pool[:share])
    if len(selected) < count:
        chosen_keys = {frame["key"] for frame in selected}
        remainder = [frame for frame in frames if frame["key"] not in chosen_keys]
        rng.shuffle(remainder)
        selected.extend(remainder[: count - len(selected)])
    selected.sort(key=lambda item: item["timestamp"])
    return selected[:count]


def archive_label_key(date: str, camera_id: str, timestamp: int) -> str:
    return f"labels/{date}/cam_{camera_id}_{int(timestamp)}.json"


def download_archive_frame(
    client: Any,
    bucket: str,
    frame: Dict[str, Any],
    out_dir: Path,
    known_hashes: Dict[str, str],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    frame_id = f"{frame['camera_id']}_{int(frame['timestamp'])}"
    camera_id = frame["camera_id"]
    dest = out_dir / "images" / camera_id / f"{frame_id}.jpg"
    if dest.exists():
        return None, f"exists:{frame_id}"
    try:
        payload = client.get_object(Bucket=bucket, Key=frame["key"])["Body"].read()
    except Exception as exc:  # pragma: no cover - network path
        return None, f"download_failed:{frame_id}:{exc}"
    if not is_valid_jpeg(payload):
        return None, f"invalid_jpeg:{frame_id}"
    digest = image_sha256(payload)
    if digest in known_hashes:
        return None, f"duplicate_hash:{frame_id}"
    known_hashes[digest] = frame_id

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)

    metadata: Dict[str, Any] = {
        "camera_name": "",
        "weather": "unknown",
        "time_of_day": "unknown",
        "harvester_traffic": "unknown",
    }
    try:
        label_payload = client.get_object(
            Bucket=bucket,
            Key=archive_label_key(frame["date"], camera_id, int(frame["timestamp"])),
        )["Body"].read()
        parsed = json.loads(label_payload)
        labels = parsed.get("labels") or {}
        metadata["camera_name"] = parsed.get("camera_name", "")
        metadata["weather"] = str(labels.get("weather") or "unknown")
        metadata["time_of_day"] = str(labels.get("time_of_day") or "unknown")
        metadata["harvester_traffic"] = str(labels.get("traffic") or "unknown")
    except Exception:
        # A missing metadata sidecar is not a reason to drop a real frame; the
        # record simply carries `unknown` for the condition fields.
        pass

    record = frame_record_from_timestamp(
        camera_id=camera_id,
        timestamp=int(frame["timestamp"]),
        image_path=str(dest.relative_to(out_dir.parent)),
        source="r2_archive",
        weather=metadata["weather"],
        time_of_day=metadata["time_of_day"],
    )
    record_dict = record.to_dict()
    record_dict.update(
        {
            "camera_name": metadata["camera_name"],
            "harvester_traffic": metadata["harvester_traffic"],
            "sha256": digest,
            "bytes": len(payload),
            "archive_key": frame["key"],
        }
    )
    sidecar = out_dir / "metadata" / camera_id / f"{frame_id}.json"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    sidecar.write_text(json.dumps(record_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    return record_dict, None


# ---------------------------------------------------------------------------
# Live source
# ---------------------------------------------------------------------------


def fetch_live_snapshot(camera_id: str, timeout: int = 15) -> Tuple[Optional[bytes], str]:
    timestamp_ms = int(time.time() * 1000)
    url = f"{UPSTREAM_URL}?id={camera_id}&t={timestamp_ms}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "image/jpeg,image/*",
            "Referer": "https://giaothong.hochiminhcity.gov.vn/",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read(), ""
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, str(exc)


def collect_live(
    camera_ids: Sequence[str],
    out_dir: Path,
    catalog: Dict[str, Dict[str, Any]],
    known_hashes: Dict[str, str],
    workers: int,
    timeout: int,
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []

    def run(camera_id: str) -> Optional[Dict[str, Any]]:
        payload, error = fetch_live_snapshot(camera_id, timeout=timeout)
        if payload is None or not is_valid_jpeg(payload):
            logger.warning("live fetch failed for %s: %s", camera_id, error or "invalid jpeg")
            return None
        digest = image_sha256(payload)
        if digest in known_hashes:
            logger.info("live frame for %s duplicates %s; skipped", camera_id, known_hashes[digest])
            return None
        known_hashes[digest] = camera_id
        timestamp = int(time.time())
        record = frame_record_from_timestamp(
            camera_id=camera_id,
            timestamp=timestamp,
            image_path="",
            source="live",
        )
        dest = out_dir / "images" / camera_id / f"{record.frame_id}.jpg"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        record.image_path = str(dest.relative_to(out_dir.parent))
        payload_record = record.to_dict()
        payload_record.update(
            {
                "camera_name": catalog.get(camera_id, {}).get("displayName", ""),
                "sha256": digest,
                "bytes": len(payload),
            }
        )
        sidecar = out_dir / "metadata" / camera_id / f"{record.frame_id}.json"
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        sidecar.write_text(json.dumps(payload_record, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload_record

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for result in pool.map(run, camera_ids):
            if result:
                records.append(result)
    return records


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect real frames for the #608 P4 detector dataset.")
    parser.add_argument("--source", choices=("live", "r2-archive"), required=True)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--catalog", type=Path, default=CATALOG_PATH)
    parser.add_argument("--camera", action="append", default=[], help="camera id; repeatable")
    parser.add_argument("--auto-select", type=int, default=0, help="auto-pick N diverse cameras from the archive")
    parser.add_argument("--per-camera", type=int, default=120, help="r2-archive frames per camera")
    parser.add_argument("--seed", type=int, default=608)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--timeout", type=int, default=15)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    out_dir: Path = args.out
    manifest_path = out_dir / DEFAULT_MANIFEST_NAME
    hash_index_path = out_dir / DEFAULT_HASH_INDEX_NAME
    out_dir.mkdir(parents=True, exist_ok=True)

    catalog_list = load_catalog(args.catalog)
    catalog = {str(camera.get("id")): camera for camera in catalog_list}

    existing = read_manifest(manifest_path)
    known_frame_ids = {record.frame_id for record in existing}
    known_hashes: Dict[str, str] = {}
    if hash_index_path.exists():
        known_hashes = json.loads(hash_index_path.read_text(encoding="utf-8"))

    new_records: List[Dict[str, Any]] = []

    if args.source == "live":
        camera_ids = args.camera or [
            str(camera["id"])
            for camera in catalog_list
            if camera.get("isOnline") and not camera.get("isGhost") and not camera.get("duplicateOf")
        ]
        if args.dry_run:
            logger.info("dry run: would fetch %d live cameras", len(camera_ids))
            return 0
        new_records = collect_live(
            camera_ids,
            out_dir,
            catalog,
            known_hashes,
            workers=args.workers,
            timeout=args.timeout,
        )
    else:
        client, bucket = r2_client()
        index = list_archive_frames(client, bucket)
        stats = archive_camera_stats(index)
        camera_ids = list(args.camera)
        if not camera_ids:
            limit = args.auto_select or 12
            camera_ids = select_diverse_cameras(stats, catalog, limit)
        logger.info(
            "archive selection: %d cameras (%s)",
            len(camera_ids),
            ", ".join(camera_ids[:8]) + ("..." if len(camera_ids) > 8 else ""),
        )
        for camera_id in camera_ids:
            frames = sorted(index.get(camera_id, []), key=lambda item: item["timestamp"])
            if not frames:
                logger.warning("no archived frames for %s", camera_id)
                continue
            sampled = sample_frames_stratified(frames, args.per_camera, seed=args.seed)
            if args.dry_run:
                buckets = sorted({frame["bucket"] for frame in sampled})
                logger.info("dry run: %s would take %d frames from %s", camera_id, len(sampled), buckets)
                continue
            for frame in sampled:
                if f"{camera_id}_{frame['timestamp']}" in known_frame_ids:
                    continue
                record, reason = download_archive_frame(client, bucket, frame, out_dir, known_hashes)
                if record is None:
                    if reason and (
                        reason.startswith("invalid_jpeg") or reason.startswith("download_failed")
                    ):
                        logger.warning("%s", reason)
                    continue
                new_records.append(record)
                known_frame_ids.add(record["frame_id"])
            logger.info("%s: %d new frames", camera_id, len([r for r in new_records if r["camera_id"] == camera_id]))

    if new_records:
        merged = existing + [FrameRecord.from_dict(record) for record in new_records]
        write_manifest(manifest_path, merged)
        hash_index_path.write_text(
            json.dumps(known_hashes, indent=2, sort_keys=True), encoding="utf-8"
        )

    composition: Dict[str, int] = {}
    for record in read_manifest(manifest_path):
        composition[record.time_of_day] = composition.get(record.time_of_day, 0) + 1
    logger.info(
        "manifest: %d frames, %d new; time_of_day=%s",
        len(read_manifest(manifest_path)),
        len(new_records),
        composition,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
