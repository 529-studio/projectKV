#!/usr/bin/env python3
"""Tests for calibrate_camera_thresholds.py: fitting, admission and policy format."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import calibrate_camera_thresholds as calibrate  # noqa: E402


def _rows(camera: str, counts_by_severity, frames: int = 10):
    rows = []
    for severity, counts in counts_by_severity.items():
        for count in counts:
            for _ in range(frames):
                rows.append((camera, count, severity))
    return rows


SEPARABLE = {
    "CLEAR": [1, 2],
    "MODERATE": [6, 7],
    "HEAVY": [11, 12],
    "CONGESTED": [21, 22],
}


class TestThresholdFitting(unittest.TestCase):
    def test_separable_counts_are_fitted_perfectly(self):
        thresholds, macro = calibrate.fit_thresholds([(count, sev) for _, count, sev in _rows("cam", SEPARABLE)])
        self.assertAlmostEqual(macro, 1.0)
        self.assertEqual(
            [calibrate.classify(count, thresholds) for count in (2, 6, 11, 22)],
            ["CLEAR", "MODERATE", "HEAVY", "CONGESTED"],
        )

    def test_fewer_than_four_distinct_counts_is_refused(self):
        with self.assertRaises(calibrate.DatasetError):
            calibrate.fit_thresholds([(1, "CLEAR"), (1, "MODERATE"), (1, "HEAVY"), (1, "CONGESTED")])

    def test_conflicting_counts_lower_macro_f1(self):
        mixed = [(2, "CLEAR"), (2, "CONGESTED"), (5, "MODERATE"), (9, "HEAVY"), (20, "CONGESTED")]
        _, macro = calibrate.fit_thresholds(mixed)
        self.assertLess(macro, 1.0)


class TestPolicyBuilding(unittest.TestCase):
    def test_well_supported_camera_is_admitted(self):
        policy = calibrate.build_policy(
            _rows("cam-good", SEPARABLE),
            eval_payload={"verdict": "PASS"},
            min_frames=40,
            camera_f1_gate=0.6,
            fitted_at="2026-12-11T00:00:00Z",
        )
        self.assertEqual(policy["allowlist"], ["cam-good"])
        self.assertTrue(policy["cameras"]["cam-good"]["enabled"])
        self.assertEqual(policy["cameras"]["cam-good"]["reasons"], [])

    def test_camera_below_the_frame_floor_is_refused(self):
        policy = calibrate.build_policy(
            _rows("cam-thin", SEPARABLE, frames=1),
            eval_payload=None,
            min_frames=40,
            camera_f1_gate=0.6,
            fitted_at="2026-12-11T00:00:00Z",
        )
        self.assertEqual(policy["allowlist"], [])
        self.assertIn("frames 8 < 40", policy["cameras"]["cam-thin"]["reasons"])

    def test_missing_severity_class_is_refused(self):
        rows = _rows("cam-partial", {"CLEAR": [1], "MODERATE": [6], "HEAVY": [11]})
        policy = calibrate.build_policy(
            rows, eval_payload=None, min_frames=1, camera_f1_gate=0.6, fitted_at="t"
        )
        reasons = policy["cameras"]["cam-partial"]["reasons"]
        self.assertTrue(any("missing classes" in reason for reason in reasons))
        self.assertIn("CONGESTED", " ".join(reasons))

    def test_failed_split_gate_blocks_every_camera(self):
        policy = calibrate.build_policy(
            _rows("cam-good", SEPARABLE),
            eval_payload={"verdict": "FAIL"},
            min_frames=1,
            camera_f1_gate=0.6,
            fitted_at="t",
        )
        self.assertEqual(policy["allowlist"], [])
        self.assertIn("split gate FAIL", policy["cameras"]["cam-good"]["reasons"])

    def test_policy_body_is_json_so_the_engine_needs_no_yaml(self):
        policy = calibrate.build_policy(
            _rows("cam-good", SEPARABLE), eval_payload=None, min_frames=1, camera_f1_gate=0.6, fitted_at="t"
        )
        encoded = json.dumps(policy)
        self.assertEqual(json.loads(encoded)["format"], "json")
        self.assertIn("global_thresholds", policy)
        self.assertIn("thresholds", policy["cameras"]["cam-good"])


class TestCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.labels = self.root / "labels"
        self.meta = self.root / "meta"
        self.labels.mkdir()
        self.meta.mkdir()
        index = 0
        for severity, counts in SEPARABLE.items():
            for count in counts:
                for _ in range(10):
                    stem = f"f{index}"
                    index += 1
                    (self.labels / f"{stem}.txt").write_text(
                        "".join("1 0.5 0.5 0.2 0.2\n" for _ in range(count)), encoding="utf-8"
                    )
                    (self.meta / f"{stem}.json").write_text(
                        json.dumps({"camera_id": "cam-1", "traffic": severity}), encoding="utf-8"
                    )

    def tearDown(self):
        self.tmp.cleanup()

    def test_cli_writes_a_parseable_policy(self):
        out = self.root / "policy.yaml"
        exit_code = calibrate.main(
            [
                "--labels-dir", str(self.labels),
                "--meta-dir", str(self.meta),
                "--min-frames", "1",
                "--out", str(out),
            ]
        )
        self.assertEqual(exit_code, 0)
        policy = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(policy["allowlist"], ["cam-1"])
        self.assertEqual(policy["global_thresholds"]["moderate"], 2)

    def test_slow_split_with_no_admitted_camera_still_succeeds(self):
        out = self.root / "policy.yaml"
        exit_code = calibrate.main(
            [
                "--labels-dir", str(self.labels),
                "--meta-dir", str(self.meta),
                "--min-frames", "100000",
                "--out", str(out),
            ]
        )
        self.assertEqual(exit_code, 0)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["allowlist"], [])


if __name__ == "__main__":
    unittest.main()
