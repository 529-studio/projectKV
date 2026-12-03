#!/usr/bin/env python3
"""Unit tests for tools/eval/run_p0_baseline.py."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import run_p0_baseline as rpb


class TestRunP0Baseline(unittest.TestCase):
    def test_build_stratified_subset_balances_classes(self):
        with tempfile.TemporaryDirectory() as tmp:
            labels_path = Path(tmp) / "labels.json"
            out_path = Path(tmp) / "subset.json"
            entries = (
                [{"frame_id": f"c_{i}", "labels": {"traffic": "CLEAR"}} for i in range(15)]
                + [{"frame_id": f"h_{i}", "labels": {"traffic": "HEAVY"}} for i in range(15)]
            )
            labels_path.write_text(json.dumps(entries), encoding="utf-8")

            subset = rpb.build_stratified_subset(labels_path, limit=10, output_file=out_path)
            self.assertEqual(len(subset), 10)
            clear_n = sum(1 for x in subset if x["labels"]["traffic"] == "CLEAR")
            heavy_n = sum(1 for x in subset if x["labels"]["traffic"] == "HEAVY")
            self.assertEqual(clear_n, 5)
            self.assertEqual(heavy_n, 5)

    def test_compute_percentiles(self):
        stats = rpb.compute_percentiles([100.0 * i for i in range(1, 21)])
        self.assertEqual(stats["count"], 20.0)
        self.assertEqual(stats["min_ms"], 100.0)
        self.assertEqual(stats["p50_ms"], 1050.0)
        self.assertEqual(stats["p95_ms"], 1900.0)
        self.assertEqual(stats["max_ms"], 2000.0)

    def test_require_r2_config_fails_fast_when_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError) as ctx:
                rpb.require_r2_config()
            self.assertIn("R2_ENDPOINT", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
