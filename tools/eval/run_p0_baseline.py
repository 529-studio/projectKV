#!/usr/bin/env python3
"""Automate Issue #608 Phase P0 baseline evaluation and R2 artifact upload.

Supports the split evaluation workflow:
  1. Download labeled 2026-10-08 frames from Cloudflare R2 if missing (--download-dataset).
  2. Run 200-frame stratified accuracy evaluation against cv-engine (--mode accuracy).
  3. Measure p50/p95 latency across N sample frames on the target host (--mode latency).
  4. Upload report + JSON metrics to Cloudflare R2 (--upload-r2).

All R2 credentials are read exclusively from environment variables / .env (Rule 8).
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LABELS_FILE = REPO_ROOT / "tools/eval/dataset/labels_d6_real.json"
DEFAULT_REPORT_PATH = REPO_ROOT / "docs/reports/cv_baseline_v2.md"
DEFAULT_JSON_PATH = Path("/tmp/cv_baseline_v2.json")
DEFAULT_SUBSET_PATH = Path("/tmp/labels_200_p0.json")


def load_dotenv_file(dotenv_path: Path) -> None:
    """Populate os.environ from a .env file without overriding existing vars."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip("\"'")
        if key and key not in os.environ:
            os.environ[key] = val


def require_r2_config() -> Tuple[str, str, str, str]:
    """Return (endpoint, bucket, access_key, secret_key) or exit fail-fast (Rule 8)."""
    endpoint = os.getenv("R2_ENDPOINT", "").strip()
    bucket = os.getenv("R2_BUCKET_NAME", "").strip()
    access_key = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    missing = [
        name
        for name, val in (
            ("R2_ENDPOINT", endpoint),
            ("R2_BUCKET_NAME", bucket),
            ("R2_ACCESS_KEY_ID", access_key),
            ("R2_SECRET_ACCESS_KEY", secret_key),
        )
        if not val
    ]
    if missing:
        raise RuntimeError(
            f"Missing required R2 environment variables: {', '.join(missing)}"
        )
    return endpoint, bucket, access_key, secret_key


def build_stratified_subset(
    labels_source: Path, limit: int = 200, output_file: Path = DEFAULT_SUBSET_PATH
) -> List[Dict[str, Any]]:
    """Select up to *limit* frames balanced across traffic labels.

    *labels_source* may be a single JSON file (list/dict) or a directory of
    per-frame JSON files.
    """
    if labels_source.is_dir():
        entries = []
        for p in sorted(labels_source.glob("*.json")):
            item = json.loads(p.read_text(encoding="utf-8"))
            img_path = item.get("image_path", "")
            if img_path.startswith("proofs/") and not (REPO_ROOT / img_path).exists():
                item["image_path"] = f"data/{img_path}"
            entries.append(item)
    else:
        raw = json.loads(labels_source.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            entries = list(raw.values())
        else:
            entries = list(raw)

    if len(entries) <= limit:
        subset = entries
    else:
        buckets: Dict[str, List[Dict[str, Any]]] = {}
        for item in entries:
            lbl = (
                item.get("labels", {}).get("traffic")
                or item.get("traffic")
                or "UNKNOWN"
            )
            buckets.setdefault(str(lbl), []).append(item)

        subset = []
        keys = sorted(buckets.keys())
        idx = 0
        while len(subset) < limit and any(buckets.values()):
            k = keys[idx % len(keys)]
            if buckets[k]:
                subset.append(buckets[k].pop(0))
            idx += 1

    output_file.write_text(json.dumps(subset, indent=2), encoding="utf-8")
    return subset


def compute_percentiles(latencies_ms: Sequence[float]) -> Dict[str, float]:
    """Return count, min, p50, p95, max in milliseconds."""
    if not latencies_ms:
        raise ValueError("latencies_ms must be non-empty")
    ordered = sorted(latencies_ms)
    n = len(ordered)
    p95_idx = min(n - 1, max(0, math.ceil(0.95 * n) - 1))
    return {
        "count": float(n),
        "min_ms": round(ordered[0], 2),
        "p50_ms": round(float(statistics.median(ordered)), 2),
        "p95_ms": round(ordered[p95_idx], 2),
        "max_ms": round(ordered[-1], 2),
    }


def download_dataset_from_r2(
    dataset_date: str, dry_run: bool
) -> Tuple[Path, Path]:
    """Download labels/<date> and proofs/<date> from R2 via rclone.

    Returns (local_labels_dir, local_proofs_dir).
    """
    _, bucket, _, _ = require_r2_config()
    cmd_setup = [sys.executable, str(REPO_ROOT / "tools/storage/setup_rclone.py")]
    local_labels = Path(f"/tmp/p0_labels_{dataset_date}")
    local_proofs = REPO_ROOT / "data/proofs" / dataset_date
    cmd_labels = [
        "rclone",
        "copy",
        f"R2:{bucket}/labels/{dataset_date}",
        str(local_labels),
    ]
    cmd_proofs = [
        "rclone",
        "copy",
        f"R2:{bucket}/proofs/{dataset_date}",
        str(local_proofs),
    ]
    print(f"[R2] Setup:  {' '.join(cmd_setup)}")
    print(f"[R2] Labels: {' '.join(cmd_labels)}")
    print(f"[R2] Proofs: {' '.join(cmd_proofs)}")
    if dry_run:
        return local_labels, local_proofs
    subprocess.run(cmd_setup, cwd=str(REPO_ROOT), check=True)
    local_labels.mkdir(parents=True, exist_ok=True)
    local_proofs.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd_labels, cwd=str(REPO_ROOT), check=True)
    subprocess.run(cmd_proofs, cwd=str(REPO_ROOT), check=True)
    return local_labels, local_proofs


def run_accuracy_eval(
    labels_file: Path,
    subset_file: Path,
    limit: int,
    cv_engine_url: str,
    output_report: Path,
    output_json: Path,
    dry_run: bool,
) -> None:
    """Run tools/eval/benchmark.py on *limit* stratified frames."""
    subset = build_stratified_subset(labels_file, limit=limit, output_file=subset_file)
    print(f"[EVAL] Prepared {len(subset)} stratified frames in {subset_file}")
    cmd = [
        sys.executable,
        str(REPO_ROOT / "tools/eval/benchmark.py"),
        "--labels-file",
        str(subset_file),
        "--analyzer",
        "cv-engine",
        "--cv-engine-url",
        cv_engine_url,
        "--output-report",
        str(output_report),
        "--output-json",
        str(output_json),
    ]
    print(f"[EVAL] Running: {' '.join(cmd)}")
    if dry_run:
        return
    output_report.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd, cwd=str(REPO_ROOT), check=True)


def run_latency_probe(
    image_glob: str,
    sample_count: int,
    cv_engine_url: str,
    dry_run: bool,
) -> Optional[Dict[str, float]]:
    """Send *sample_count* sequential /predict requests and return latency percentiles."""
    imgs = sorted(glob.glob(image_glob, recursive=True))[:sample_count]
    if not imgs:
        raise FileNotFoundError(f"No images matched pattern: {image_glob}")
    print(f"[LATENCY] Probing {len(imgs)} frames against {cv_engine_url}/predict")
    if dry_run:
        return None

    latencies: List[float] = []
    endpoint = f"{cv_engine_url.rstrip('/')}/predict"
    for idx, img_path in enumerate(imgs):
        data = Path(img_path).read_bytes()
        req = urllib.request.Request(
            endpoint,
            data=data,
            headers={
                "Content-Type": "image/jpeg",
                "X-Camera-ID": f"p0_bench_{idx}",
            },
            method="POST",
        )
        t0 = time.perf_counter()
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
        latencies.append((time.perf_counter() - t0) * 1000.0)

    stats = compute_percentiles(latencies)
    print(
        f"[LATENCY] n={int(stats['count'])} p50={stats['p50_ms']}ms "
        f"p95={stats['p95_ms']}ms max={stats['max_ms']}ms"
    )
    return stats


def upload_artifacts_to_r2(
    files: Sequence[Path], r2_dest_prefix: str, dry_run: bool
) -> None:
    """Upload evaluation report and JSON metrics to R2 via rclone."""
    _, bucket, _, _ = require_r2_config()
    cmd_setup = [sys.executable, str(REPO_ROOT / "tools/storage/setup_rclone.py")]
    print(f"[R2] Setup: {' '.join(cmd_setup)}")
    if not dry_run:
        subprocess.run(cmd_setup, cwd=str(REPO_ROOT), check=True)

    dest = f"R2:{bucket}/{r2_dest_prefix.strip('/')}/"
    for f in files:
        if not dry_run and not f.is_file():
            raise FileNotFoundError(f"Artifact not found for upload: {f}")
        cmd_copy = ["rclone", "copy", str(f), dest]
        print(f"[R2] Upload: {' '.join(cmd_copy)}")
        if not dry_run:
            subprocess.run(cmd_copy, cwd=str(REPO_ROOT), check=True)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Issue #608 P0 baseline evaluation and upload artifacts to R2."
    )
    parser.add_argument(
        "--mode",
        choices=["accuracy", "latency", "all"],
        default="accuracy",
        help="Which evaluation stage to run",
    )
    parser.add_argument("--labels-file", type=Path, default=DEFAULT_LABELS_FILE)
    parser.add_argument("--subset-file", type=Path, default=DEFAULT_SUBSET_PATH)
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument("--cv-engine-url", default="http://localhost:8000")
    parser.add_argument("--output-report", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument("--output-json", type=Path, default=DEFAULT_JSON_PATH)
    parser.add_argument(
        "--latency-glob",
        default=str(REPO_ROOT / "data/proofs/**/*.jpg"),
        help="Glob pattern for latency probe JPEGs",
    )
    parser.add_argument("--latency-samples", type=int, default=40)
    parser.add_argument(
        "--download-dataset",
        action="store_true",
        help="Download labels/<date> and proofs/<date> from R2 before running eval",
    )
    parser.add_argument(
        "--dataset-date",
        default="2026-12-02",
        help="R2 date folder under labels/ and proofs/ (default: 2026-12-02)",
    )
    parser.add_argument(
        "--upload-r2",
        action="store_true",
        help="Upload output report and JSON metrics to R2",
    )
    parser.add_argument("--r2-report-prefix", default="reports/issue-608")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    load_dotenv_file(REPO_ROOT / ".env")
    args = parse_args(argv)

    labels_source = args.labels_file
    if args.download_dataset:
        local_labels, local_proofs = download_dataset_from_r2(
            args.dataset_date,
            dry_run=args.dry_run,
        )
        labels_source = local_labels
        if args.latency_glob == str(REPO_ROOT / "data/proofs/**/*.jpg"):
            args.latency_glob = str(local_proofs / "**/*.jpg")

    if args.mode in ("accuracy", "all"):
        run_accuracy_eval(
            labels_file=labels_source,
            subset_file=args.subset_file,
            limit=args.limit,
            cv_engine_url=args.cv_engine_url,
            output_report=args.output_report,
            output_json=args.output_json,
            dry_run=args.dry_run,
        )

    if args.mode in ("latency", "all"):
        stats = run_latency_probe(
            image_glob=args.latency_glob,
            sample_count=args.latency_samples,
            cv_engine_url=args.cv_engine_url,
            dry_run=args.dry_run,
        )
        if stats is not None:
            latency_out = args.output_json.with_name("cv_baseline_v2_latency.json")
            latency_out.write_text(json.dumps(stats, indent=2), encoding="utf-8")
            print(f"[LATENCY] Saved {latency_out}")

    if args.upload_r2:
        artifacts = [args.output_report, args.output_json]
        latency_out = args.output_json.with_name("cv_baseline_v2_latency.json")
        if latency_out.is_file():
            artifacts.append(latency_out)
        upload_artifacts_to_r2(artifacts, args.r2_report_prefix, dry_run=args.dry_run)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
