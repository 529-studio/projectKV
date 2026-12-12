#!/usr/bin/env python3
"""
detection_dataset_test.py — Contract tests for the #608 P4 dataset primitives.

These tests pin the measurement rules that the P4 gate depends on: grouped
splitting, ISO/IEC-style AP math, per-camera severity thresholds, calibration
error, and the rule that teacher pre-labels can never sign the gate.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import detection_dataset as dd  # noqa: E402


def make_record(camera_id: str, date: str, frame_id: str) -> dd.FrameRecord:
    return dd.FrameRecord(
        frame_id=frame_id,
        camera_id=camera_id,
        image_path=f"images/{camera_id}/{frame_id}.jpg",
        captured_at=f"{date}T10:00:00Z",
        local_date=date,
        local_hour=10,
        source="unit",
        group=f"{camera_id}:{date}",
    )


class TestTaxonomyAndLabels(unittest.TestCase):
    def test_coco_mapping_targets_four_vehicle_classes(self):
        self.assertEqual(dd.COCO_TO_VN[3], dd.CLASS_IDS["motorcycle"])
        self.assertEqual(dd.COCO_TO_VN[2], dd.CLASS_IDS["car"])
        self.assertEqual(dd.COCO_TO_VN[5], dd.CLASS_IDS["bus"])
        self.assertEqual(dd.COCO_TO_VN[7], dd.CLASS_IDS["truck"])
        self.assertNotIn(0, dd.COCO_TO_VN)

    def test_yolo_roundtrip_preserves_absolute_box(self):
        cx, cy, w, h = dd.xyxy_to_yolo(100, 50, 300, 250, 640, 480)
        x1, y1, x2, y2 = dd.yolo_to_xyxy(cx, cy, w, h, 640, 480)
        self.assertAlmostEqual(x1, 100, places=4)
        self.assertAlmostEqual(y1, 50, places=4)
        self.assertAlmostEqual(x2, 300, places=4)
        self.assertAlmostEqual(y2, 250, places=4)

    def test_parse_rejects_class_outside_taxonomy(self):
        with self.assertRaises(ValueError):
            dd.parse_yolo_line("4 0.5 0.5 0.1 0.1")

    def test_parse_rejects_box_outside_frame(self):
        with self.assertRaises(ValueError):
            dd.parse_yolo_line("0 0.95 0.5 0.2 0.1")

    def test_parse_accepts_valid_line(self):
        class_id, cx, cy, w, h = dd.parse_yolo_line("2 0.5 0.4 0.25 0.2")
        self.assertEqual(class_id, 2)
        self.assertAlmostEqual(cx, 0.5)
        self.assertAlmostEqual(cy, 0.4)
        self.assertAlmostEqual(w, 0.25)
        self.assertAlmostEqual(h, 0.2)


class TestDetectionMetrics(unittest.TestCase):
    def test_box_iou_identical_is_one(self):
        self.assertAlmostEqual(dd.box_iou([0, 0, 10, 10], [0, 0, 10, 10]), 1.0)

    def test_perfect_prediction_scores_ap_one(self):
        predictions = [(0, 0.9, [0, 0, 10, 10])]
        truths = [(0, [0, 0, 10, 10])]
        metrics = dd.mean_average_precision(predictions, truths)
        self.assertAlmostEqual(metrics["per_class"]["motorcycle"]["ap50"], 1.0)
        self.assertAlmostEqual(metrics["map50"], 1.0)
        self.assertAlmostEqual(metrics["map50_95"], 1.0)

    def test_missed_detection_scores_ap_zero(self):
        predictions = [(0, 0.9, [50, 50, 60, 60])]
        truths = [(0, [0, 0, 10, 10])]
        metrics = dd.mean_average_precision(predictions, truths)
        self.assertAlmostEqual(metrics["per_class"]["motorcycle"]["ap50"], 0.0)

    def test_absent_class_reports_none_and_is_excluded_from_mean(self):
        predictions = [(0, 0.9, [0, 0, 10, 10])]
        truths = [(0, [0, 0, 10, 10])]
        metrics = dd.mean_average_precision(predictions, truths)
        self.assertIsNone(metrics["per_class"]["bus"]["ap50"])
        self.assertIn("bus", metrics["undefined_classes"])
        self.assertAlmostEqual(metrics["map50"], 1.0)

    def test_wrong_class_does_not_match(self):
        predictions = [(1, 0.9, [0, 0, 10, 10])]
        truths = [(0, [0, 0, 10, 10])]
        metrics = dd.mean_average_precision(predictions, truths)
        self.assertAlmostEqual(metrics["per_class"]["motorcycle"]["ap50"], 0.0)

    def test_frame_aware_map_never_matches_across_frames(self):
        predictions_by_frame = {"frame-a": [(0, 0.9, [0, 0, 10, 10])]}
        truth_by_frame = {"frame-b": [(0, [0, 0, 10, 10])]}
        metrics = dd.mean_average_precision_by_frame(predictions_by_frame, truth_by_frame)
        self.assertAlmostEqual(metrics["per_class"]["motorcycle"]["ap50"], 0.0)

    def test_frame_aware_map_scores_a_correct_frame(self):
        predictions_by_frame = {"frame-a": [(0, 0.9, [0, 0, 10, 10])]}
        truth_by_frame = {"frame-a": [(0, [0, 0, 10, 10])]}
        metrics = dd.mean_average_precision_by_frame(predictions_by_frame, truth_by_frame)
        self.assertAlmostEqual(metrics["per_class"]["motorcycle"]["ap50"], 1.0)

    def test_frame_aware_map_counts_truth_from_unpredicted_frames(self):
        predictions_by_frame = {"frame-a": [(0, 0.9, [0, 0, 10, 10])]}
        truth_by_frame = {
            "frame-a": [(0, [0, 0, 10, 10])],
            "frame-b": [(0, [0, 0, 10, 10])],
        }
        metrics = dd.mean_average_precision_by_frame(predictions_by_frame, truth_by_frame)
        self.assertLess(metrics["per_class"]["motorcycle"]["ap50"], 1.0)

    def test_duplicate_boxes_grant_only_one_true_positive(self):
        predictions = [
            (0, 0.99, [0, 0, 10, 10]),
            (0, 0.95, [0, 0, 10, 10]),
        ]
        truths = [(0, [0, 0, 10, 10])]
        outcomes = dd.match_detections(predictions, truths, 0.5)
        self.assertEqual(outcomes, [True, False])
        report = dd.severity_report(["CLEAR"], ["CLEAR"])
        self.assertAlmostEqual(report["per_class"]["CLEAR"]["f1"], 1.0)


class TestSeverity(unittest.TestCase):
    def test_zero_vehicles_is_unknown_not_clear(self):
        self.assertEqual(dd.classify_severity(0), "UNKNOWN")

    def test_default_boundaries(self):
        self.assertEqual(dd.classify_severity(8), "CLEAR")
        self.assertEqual(dd.classify_severity(9), "MODERATE")
        self.assertEqual(dd.classify_severity(20), "MODERATE")
        self.assertEqual(dd.classify_severity(21), "HEAVY")
        self.assertEqual(dd.classify_severity(36), "CONGESTED")

    def test_per_camera_boundaries_override_defaults(self):
        thresholds = {"clear_max": 2, "moderate_max": 4, "heavy_max": 6}
        self.assertEqual(dd.classify_severity(3, thresholds), "MODERATE")
        self.assertEqual(dd.classify_severity(7, thresholds), "CONGESTED")

    def test_unknown_prediction_counts_as_a_miss_not_as_absence(self):
        report = dd.severity_report(["CLEAR", "CLEAR", "CLEAR"], ["CLEAR", "UNKNOWN", "UNKNOWN"])
        self.assertEqual(report["support"]["CLEAR"], 3)
        self.assertAlmostEqual(report["per_class"]["CLEAR"]["recall"], 1 / 3)
        self.assertEqual(report["unknown_predictions"], 2)

    def test_severity_report_treats_false_positive_class_as_f1_zero(self):
        report = dd.severity_report(["CLEAR", "CLEAR"], ["CLEAR", "HEAVY"])
        self.assertAlmostEqual(report["per_class"]["HEAVY"]["f1"], 0.0)
        self.assertIsNone(report["per_class"]["HEAVY"]["recall"])
        self.assertIsNotNone(report["macro_f1"])

    def test_severity_report_macro_and_congested_recall(self):
        truths = ["CLEAR", "CLEAR", "CONGESTED", "CONGESTED"]
        predictions = ["CLEAR", "CLEAR", "CONGESTED", "HEAVY"]
        report = dd.severity_report(truths, predictions)
        self.assertAlmostEqual(report["congested_recall"], 0.5)
        self.assertAlmostEqual(report["per_class"]["CLEAR"]["f1"], 1.0)
        self.assertAlmostEqual(report["per_class"]["HEAVY"]["f1"], 0.0)
        self.assertIsNotNone(report["macro_f1"])

    def test_ece_zero_when_confidence_matches_accuracy(self):
        self.assertAlmostEqual(
            dd.expected_calibration_error([1.0, 1.0], [True, True]), 0.0
        )
        self.assertAlmostEqual(
            dd.expected_calibration_error([0.0, 0.0], [False, False]), 0.0
        )

    def test_ece_penalises_overconfidence(self):
        error = dd.expected_calibration_error([0.9] * 10, [False] * 5 + [True] * 5)
        self.assertGreater(error, 0.2)


class TestGroupedSplit(unittest.TestCase):
    def setUp(self):
        self.records = []
        for camera in ("cam-a", "cam-b", "cam-c", "cam-d"):
            for date in ("2026-12-01", "2026-12-02"):
                for index in range(3):
                    self.records.append(
                        make_record(camera, date, f"{camera}_{date}_{index}")
                    )

    def test_no_group_crosses_splits(self):
        buckets = dd.split_groups(self.records, val_ratio=0.2, test_ratio=0.2, seed=608)
        dd.assert_no_group_leakage(buckets)
        self.assertTrue(buckets["train"])
        self.assertTrue(buckets["val"])
        self.assertTrue(buckets["test"])

    def test_split_is_deterministic(self):
        first = dd.split_groups(self.records, seed=608)
        second = dd.split_groups(self.records, seed=608)
        self.assertEqual(
            [record.frame_id for record in first["val"]],
            [record.frame_id for record in second["val"]],
        )

    def test_frames_from_one_camera_and_date_stay_together(self):
        buckets = dd.split_groups(self.records, val_ratio=0.25, test_ratio=0.25, seed=608)
        seen = {}
        for split, records in buckets.items():
            for record in records:
                self.assertEqual(seen.setdefault(record.group, split), split)


class TestPolicyDocument(unittest.TestCase):
    def setUp(self):
        self.document = {
            "schema_version": 1,
            "policy_version": "test-policy",
            "default_thresholds": {"clear_max": 8, "moderate_max": 20, "heavy_max": 35},
            "cameras": [
                {
                    "camera_id": "cam-a",
                    "corridor": "vo_van_kiet",
                    "thresholds": {"clear_max": 4, "moderate_max": 10, "heavy_max": 18},
                }
            ],
        }

    def test_valid_document_normalises_camera_ids(self):
        parsed = dd.parse_policy_document(self.document)
        self.assertIn("cam-a", parsed["cameras"])
        self.assertEqual(parsed["cameras"]["cam-a"]["thresholds"]["clear_max"], 4)

    def test_threshold_order_is_enforced(self):
        document = json.loads(json.dumps(self.document))
        document["default_thresholds"] = {"clear_max": 20, "moderate_max": 10, "heavy_max": 5}
        with self.assertRaises(dd.PolicyError):
            dd.parse_policy_document(document)

    def test_duplicate_camera_is_rejected(self):
        document = json.loads(json.dumps(self.document))
        document["cameras"].append(dict(document["cameras"][0]))
        with self.assertRaises(dd.PolicyError):
            dd.parse_policy_document(document)

    def test_render_then_parse_roundtrip(self):
        rendered = dd.render_policy_yaml(self.document)
        self.assertIn('policy_version: "test-policy"', rendered)
        self.assertIn('camera_id: "cam-a"', rendered)

    def test_yaml_strings_are_always_quoted(self):
        document = json.loads(json.dumps(self.document))
        document["policy_version"] = "yes"
        document["cameras"][0].update(
            camera_id="001",
            corridor="null",
            notes="first\npolicy_version: injected",
            calibration="false",
        )
        rendered = dd.render_policy_yaml(document)
        self.assertIn('policy_version: "yes"', rendered)
        self.assertIn('camera_id: "001"', rendered)
        self.assertIn('corridor: "null"', rendered)
        self.assertIn('calibration: "false"', rendered)
        self.assertIn('notes: "first policy_version: injected"', rendered)
        self.assertNotIn("\npolicy_version: injected", rendered)

    def test_json_policy_file_loads_without_pyyaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "policy.json"
            path.write_text(json.dumps(self.document), encoding="utf-8")
            parsed = dd.load_policy_file(path)
            self.assertEqual(parsed["policy_version"], "test-policy")

    def test_confidence_calibration_is_validated_and_monotone(self):
        document = json.loads(json.dumps(self.document))
        document["severity_confidence_calibration"] = {
            "method": "isotonic",
            "points": [[0.0, 0.2], [0.5, 0.4], [1.0, 0.9]],
        }
        parsed = dd.parse_policy_document(document)
        self.assertEqual(parsed["severity_confidence_calibration"]["method"], "isotonic")
        self.assertAlmostEqual(dd.calibrate_confidence(0.75, [(0.0, 0.2), (0.5, 0.4), (1.0, 0.9)]), 0.65)

    def test_decreasing_calibration_points_are_rejected(self):
        document = json.loads(json.dumps(self.document))
        document["severity_confidence_calibration"] = {
            "method": "isotonic",
            "points": [[0.0, 0.9], [1.0, 0.1]],
        }
        with self.assertRaises(dd.PolicyError):
            dd.parse_policy_document(document)

    def test_calibration_without_points_is_refused(self):
        document = json.loads(json.dumps(self.document))
        document["severity_confidence_calibration"] = {"method": "isotonic", "points": []}
        with self.assertRaises(dd.PolicyError):
            dd.parse_policy_document(document)

    def test_calibrated_confidence_clamps_outside_the_fitted_range(self):
        points = [(0.2, 0.3), (0.8, 0.7)]
        self.assertAlmostEqual(dd.calibrate_confidence(0.0, points), 0.3)
        self.assertAlmostEqual(dd.calibrate_confidence(1.0, points), 0.7)
        self.assertAlmostEqual(dd.calibrate_confidence(0.5, points), 0.5)

    def test_missing_schema_version_is_rejected(self):
        document = json.loads(json.dumps(self.document))
        document.pop("schema_version")
        with self.assertRaises(dd.PolicyError):
            dd.parse_policy_document(document)


class TestGateDecision(unittest.TestCase):
    def passing_detection(self):
        return {
            "per_class": {
                "motorcycle": {"ap50": 0.70},
                "car": {"ap50": 0.70},
                "bus": {"ap50": 0.55},
                "truck": {"ap50": 0.55},
            }
        }

    def passing_severity(self):
        return {
            "macro_f1": 0.65,
            "congested_recall": 0.65,
            "truth_source_summary": {"human:alice": 10},
        }

    def full_coverage(self):
        return {
            "images": 10,
            "labels": 10,
            "provenance": 10,
            "coverage": 1.0,
            "missing_labels": [],
            "missing_provenance": [],
            "missing_frames_index": [],
        }

    def gate(self, detection=None, severity=None, ece=0.05, labels=None, coverage=None):
        return dd.evaluate_gate(
            detection or self.passing_detection(),
            severity or self.passing_severity(),
            ece,
            labels if labels is not None else ["human:annotator-a"] * 10,
            {"human:annotator-a": 10},
            label_coverage=coverage if coverage is not None else self.full_coverage(),
        )

    def test_teacher_labels_block_the_gate_even_when_metrics_pass(self):
        gate = dd.evaluate_gate(
            self.passing_detection(),
            self.passing_severity(),
            0.05,
            ["teacher:coco_yolov8n_640"] * 10,
            {"teacher:coco_yolov8n_640": 10},
            label_coverage=self.full_coverage(),
        )
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("box labels", gate["reason"])
        self.assertTrue(gate["metrics_met"])

    def test_auto_harvester_severity_truth_blocks_even_with_human_boxes(self):
        gate = self.gate(
            severity={"macro_f1": 0.65, "congested_recall": 0.65,
                      "truth_source_summary": {"auto_harvester": 10}},
        )
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("severity truth", gate["reason"])

    def test_incomplete_coverage_blocks_the_gate(self):
        coverage = self.full_coverage()
        coverage.update({"labels": 9, "coverage": 0.9, "missing_labels": ["frame-9"]})
        gate = self.gate(coverage=coverage)
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("coverage", gate["reason"])

    def test_human_labels_and_metrics_pass(self):
        gate = self.gate()
        self.assertEqual(gate["status"], "PASS")

    def test_human_labels_and_missed_metric_fail(self):
        detection = self.passing_detection()
        detection["per_class"]["motorcycle"]["ap50"] = 0.40
        gate = self.gate(detection=detection)
        self.assertEqual(gate["status"], "FAIL")
        self.assertFalse(gate["checks"]["motorcycle_map50"]["met"])

    def test_absent_class_never_satisfies_the_gate(self):
        detection = self.passing_detection()
        detection["per_class"]["bus"]["ap50"] = None
        gate = self.gate(detection=detection)
        self.assertEqual(gate["status"], "FAIL")
        self.assertFalse(gate["checks"]["bus_map50"]["met"])

    def test_missing_labels_block_the_gate(self):
        gate = dd.evaluate_gate(
            self.passing_detection(),
            {"macro_f1": 0.65, "congested_recall": 0.65},
            0.05,
            [],
            {},
            label_coverage=self.full_coverage(),
        )
        self.assertEqual(gate["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
