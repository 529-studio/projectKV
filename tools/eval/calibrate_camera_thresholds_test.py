#!/usr/bin/env python3
"""calibrate_camera_thresholds_test.py — Per-camera threshold search tests."""

import sys
import json
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import calibrate_camera_thresholds as calibration  # noqa: E402


def rows_from_spec(spec):
    rows = []
    for count, truth, repeats in spec:
        rows.extend([(count, truth)] * repeats)
    return rows


class TestThresholdCalibration(unittest.TestCase):
    def test_insufficient_support_is_not_calibrated(self):
        rows = rows_from_spec([(2, "CLEAR", 5), (20, "CONGESTED", 2)])
        outcome = calibration.calibrate_camera(
            rows, {"clear_max": 8, "moderate_max": 20, "heavy_max": 35}, 30, 5
        )
        self.assertEqual(outcome["status"], "insufficient_support")
        self.assertIsNone(outcome["calibrated"])

    def test_camera_with_separable_counts_improves_over_default(self):
        rows = rows_from_spec([(1, "CLEAR", 12), (2, "MODERATE", 12), (3, "CONGESTED", 12)])
        outcome = calibration.calibrate_camera(
            rows, {"clear_max": 8, "moderate_max": 20, "heavy_max": 35}, 30, 5
        )
        self.assertEqual(outcome["status"], "improved")
        calibrated = outcome["calibrated"]
        self.assertGreater(calibrated["gain_over_default"], 0)
        self.assertLess(calibrated["thresholds"]["clear_max"], 8)

    def test_grid_never_emits_invalid_threshold_order(self):
        for thresholds in calibration.grid_thresholds([1, 2, 3, 5, 8]):
            self.assertLess(thresholds["clear_max"], thresholds["moderate_max"])
            self.assertLess(thresholds["moderate_max"], thresholds["heavy_max"])

    def test_quantile_values_are_bounded_by_observed_counts(self):
        values = calibration.quantile_values([0, 1, 2, 2, 5, 9, 15])
        self.assertGreaterEqual(min(values), 1)
        self.assertLessEqual(max(values), 15)

    def test_frame_rows_skip_unknown_harvester_labels(self):
        per_frame = {
            "a": {"camera_id": "cam-a", "harvester_traffic": "CLEAR", "boxes": 3},
            "b": {"camera_id": "cam-a", "harvester_traffic": "unknown", "boxes": 0},
            "c": {"camera_id": "cam-b", "harvester_traffic": "HEAVY", "boxes": 22},
        }
        rows = calibration.frame_severity_rows(per_frame, "cam-a")
        self.assertEqual(rows, [(3, "CLEAR")])

    def test_build_policy_only_allowlists_improved_cameras(self):
        per_frame = {}
        for index in range(40):
            per_frame[f"a{index}"] = {
                "camera_id": "cam-good",
                "harvester_traffic": ["CLEAR", "MODERATE", "CONGESTED"][index % 3],
                "boxes": [1, 2, 3][index % 3],
            }
        for index in range(40):
            per_frame[f"b{index}"] = {
                "camera_id": "cam-flat",
                "harvester_traffic": "CLEAR",
                "boxes": 1,
            }
        policy, summary = calibration.build_policy(
            per_frame,
            min_frames=30,
            min_support_per_class=5,
            min_gain=0.02,
            policy_version="test",
            max_cameras=8,
        )
        allowlisted = [entry["camera_id"] for entry in policy["cameras"]]
        self.assertIn("cam-good", allowlisted)
        self.assertNotIn("cam-flat", allowlisted)
        self.assertGreater(summary["cameras_unlisted"], 0)
        for entry in policy["cameras"]:
            self.assertIn("calibration", entry)
            self.assertIn("gain_over_default", entry["calibration"])


class TestConfidenceCalibration(unittest.TestCase):
    def test_isotonic_fit_is_monotone(self):
        pairs = [(0.1, False), (0.2, True), (0.3, False), (0.8, True), (0.9, True)]
        points = calibration.isotonic_points(pairs)
        self.assertIsNotNone(points)
        values = [value for _score, value in points]
        self.assertEqual(values, sorted(values))
        self.assertEqual(points[0][0], 0.0)
        self.assertEqual(points[-1][0], 1.0)

    def test_isotonic_fit_separates_clear_scores(self):
        pairs = [(0.2, False)] * 30 + [(0.9, True)] * 30
        points = calibration.isotonic_points(pairs)
        low = dict(points)[0.2]
        high = dict(points)[0.9]
        self.assertLess(low, 0.2)
        self.assertGreater(high, 0.8)

    def test_isotonic_fit_needs_samples(self):
        self.assertIsNone(calibration.isotonic_points([(0.5, True)], min_points=20))

    def test_confidence_pairs_skip_unknown_and_empty_frames(self):
        per_frame = {
            "a": {"camera_id": "c", "harvester_traffic": "CLEAR", "boxes": 2, "mean_score": 0.5},
            "b": {"camera_id": "c", "harvester_traffic": "unknown", "boxes": 9, "mean_score": 0.5},
            "c": {"camera_id": "c", "harvester_traffic": "CLEAR", "boxes": 0, "mean_score": 0.0},
        }
        pairs = calibration.confidence_pairs(
            per_frame,
            {"c": {"clear_max": 8, "moderate_max": 20, "heavy_max": 35}},
            {"clear_max": 8, "moderate_max": 20, "heavy_max": 35},
        )
        self.assertEqual(len(pairs), 1)
        self.assertTrue(pairs[0][1])

    def test_confidence_pairs_ignore_cameras_the_policy_refuses(self):
        per_frame = {
            "a": {"camera_id": "listed", "harvester_traffic": "CLEAR", "boxes": 2, "mean_score": 0.5},
            "b": {"camera_id": "unlisted", "harvester_traffic": "CLEAR", "boxes": 2, "mean_score": 0.5},
        }
        pairs = calibration.confidence_pairs(
            per_frame,
            {"listed": {"clear_max": 8, "moderate_max": 20, "heavy_max": 35}},
            {"clear_max": 8, "moderate_max": 20, "heavy_max": 35},
        )
        self.assertEqual(len(pairs), 1)

    def test_human_severity_truth_overrides_harvester_for_calibration(self):
        rows = calibration.frame_severity_rows(
            {
                "a": {
                    "camera_id": "c",
                    "harvester_traffic": "CLEAR",
                    "severity_truth": "HEAVY",
                    "severity_source": "human:alice",
                    "boxes": 22,
                }
            },
            "c",
        )
        self.assertEqual(rows, [(22, "HEAVY")])


class TestCalibrationGuards(unittest.TestCase):
    def payload(self, split="train", dataset=None, per_frame=None):
        return {
            "split": split,
            "data_provenance": {"dataset": dataset or "data/cv_detect_v1"},
            "per_frame": per_frame or {},
        }

    def write_payload(self, tmp, payload):
        path = Path(tmp) / "predictions.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_non_train_split_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self.write_payload(
                tmp,
                self.payload(split="val", per_frame={"a": {"camera_id": "c", "boxes": 1}}),
            )
            with self.assertRaises(SystemExit) as ctx:
                calibration.main(["--predictions", str(path)])
        self.assertIn("train split", str(ctx.exception))

    def test_candidate_defaults_beside_the_dataset(self):
        with tempfile.TemporaryDirectory() as tmp:
            dataset = Path(tmp) / "cv_detect_v1"
            payload = self.payload(
                dataset=str(dataset),
                per_frame={"a": {"camera_id": "c", "boxes": 1,
                                 "harvester_traffic": "CLEAR"}},
            )
            path = self.write_payload(tmp, payload)
            calibration.main(["--predictions", str(path)])
            self.assertTrue((dataset / "candidate_policy.yaml").exists())

    def test_serving_policy_requires_explicit_promotion(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            original = calibration.REPO_ROOT
            calibration.REPO_ROOT = fake_root
            try:
                payload = self.payload(
                    per_frame={"a": {"camera_id": "c", "boxes": 1,
                                     "harvester_traffic": "CLEAR"}},
                )
                path = self.write_payload(tmp, payload)
                target = fake_root / "configs" / "cv_camera_policy.yaml"
                with self.assertRaises(SystemExit) as ctx:
                    calibration.main(["--predictions", str(path),
                                      "--policy-out", str(target)])
                self.assertFalse(target.exists())
            finally:
                calibration.REPO_ROOT = original
        self.assertIn("--promote", str(ctx.exception))

    def test_promotion_refuses_auto_harvester_truth(self):
        with self.assertRaises(SystemExit) as ctx:
            calibration.refuse_unreviewed_promotion(
                {"a": {"camera_id": "c", "harvester_traffic": "CLEAR", "boxes": 1}}
            )
        self.assertIn("not human-reviewed", str(ctx.exception))

    def test_promotion_accepts_human_reviewed_truth(self):
        calibration.refuse_unreviewed_promotion(
            {
                "a": {
                    "camera_id": "c",
                    "severity_truth": "CLEAR",
                    "severity_source": "human:alice",
                    "boxes": 1,
                }
            }
        )


if __name__ == "__main__":
    unittest.main()
