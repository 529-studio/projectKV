#!/usr/bin/env python3
"""Tests for eval_detection.py: AP50, severity metrics, ECE and gate verdicts."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import eval_detection as gate  # noqa: E402


def _frame(stem: str, camera: str, traffic: str, boxes) -> gate.Frame:
    return gate.Frame(
        stem=stem,
        image_path=Path(f"{stem}.jpg"),
        camera_id=camera,
        traffic=traffic,
        boxes=boxes,
    )


def _box(cls: str, x=0.5, y=0.5, w=0.2, h=0.2, score=0.9) -> gate.Box:
    return gate.Box(cls=cls, x=x, y=y, w=w, h=h, score=score)


class TestDetectionMatching(unittest.TestCase):
    def test_perfect_box_scores_full_ap(self):
        frames = [_frame("a", "cam", "CLEAR", [_box("car")])]
        predictions = {"a": gate.Prediction(traffic="CLEAR", boxes=[_box("car")], measured_boxes=True)}
        self.assertAlmostEqual(gate.average_precision_at_iou(frames, predictions, "car"), 1.0)

    def test_missed_box_scores_zero_ap(self):
        frames = [_frame("a", "cam", "CLEAR", [_box("car", x=0.2)])]
        predictions = {
            "a": gate.Prediction(traffic="CLEAR", boxes=[_box("car", x=0.8)], measured_boxes=True)
        }
        self.assertEqual(gate.average_precision_at_iou(frames, predictions, "car"), 0.0)

    def test_partial_credit_is_between_zero_and_one(self):
        frames = [
            _frame("a", "cam", "CLEAR", [_box("bus", x=0.3)]),
            _frame("b", "cam", "CLEAR", [_box("bus", x=0.7)]),
        ]
        predictions = {
            "a": gate.Prediction(boxes=[_box("bus", x=0.3)], measured_boxes=True),
            "b": gate.Prediction(boxes=[], measured_boxes=True),
        }
        ap = gate.average_precision_at_iou(frames, predictions, "bus")
        self.assertGreater(ap, 0.0)
        self.assertLess(ap, 1.0)

    def test_class_without_ground_truth_is_not_measured(self):
        frames = [_frame("a", "cam", "CLEAR", [_box("car")])]
        self.assertIsNone(gate.average_precision_at_iou(frames, {}, "truck"))

    def test_false_positive_before_the_hit_halves_ap(self):
        frames = [_frame("a", "cam", "CLEAR", [_box("car", x=0.2)])]
        predictions = {
            "a": gate.Prediction(
                boxes=[_box("car", x=0.8, score=0.9), _box("car", x=0.2, score=0.8)],
                measured_boxes=True,
            )
        }
        # Precision 0 at recall 0, then 0.5 at full recall: AP = 0.5.
        self.assertAlmostEqual(gate.average_precision_at_iou(frames, predictions, "car"), 0.5)


class TestSeverityAndCalibration(unittest.TestCase):
    def test_macro_f1_ignores_absent_classes(self):
        frames = [
            _frame("a", "cam", "CLEAR", []),
            _frame("b", "cam", "MODERATE", []),
        ]
        predictions = {
            "a": gate.Prediction(traffic="CLEAR"),
            "b": gate.Prediction(traffic="MODERATE"),
        }
        result = gate.severity_metrics(frames, predictions)
        self.assertAlmostEqual(result["macro_f1"], 1.0)
        self.assertEqual(result["per_class"]["HEAVY"]["support"], 0)

    def test_unknown_predictions_are_counted_and_never_clear(self):
        frames = [_frame("a", "cam", "CLEAR", [])]
        predictions = {"a": gate.Prediction(traffic="UNKNOWN")}
        result = gate.severity_metrics(frames, predictions)
        self.assertEqual(result["unknown_predictions"], 1)
        self.assertEqual(result["per_class"]["CLEAR"]["recall"], 0.0)

    def test_ece_measures_confidence_gap(self):
        frames = [
            _frame("a", "cam", "CLEAR", []),
            _frame("b", "cam", "MODERATE", []),
        ]
        predictions = {
            "a": gate.Prediction(traffic="CLEAR", confidence=1.0),
            "b": gate.Prediction(traffic="CLEAR", confidence=0.5),
        }
        # One confident hit and one half-confident miss: 0.5 * 0.0 + 0.5 * 0.5.
        self.assertAlmostEqual(gate.expected_calibration_error(frames, predictions), 0.25, places=6)


class TestGateVerdict(unittest.TestCase):
    def _passing_dataset(self):
        frames = []
        predictions = {}
        for index, severity in enumerate(gate.SEVERITIES):
            stem = f"f{index}"
            boxes = [_box(cls) for cls in gate.CLASSES]
            frames.append(_frame(stem, "cam", severity, boxes))
            predictions[stem] = gate.Prediction(
                traffic=severity, confidence=1.0, boxes=list(boxes), measured_boxes=True
            )
        return frames, predictions

    def test_full_agreement_passes_the_gate(self):
        frames, predictions = self._passing_dataset()
        result = gate.evaluate(frames, predictions, True, gate.DEFAULT_GATES)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(result["gate_failures"], [])

    def test_missing_classes_make_the_gate_incomplete(self):
        frames = [_frame("a", "cam", "CLEAR", [_box("car")])]
        predictions = {
            "a": gate.Prediction(traffic="CLEAR", confidence=1.0, boxes=[_box("car")], measured_boxes=True)
        }
        result = gate.evaluate(frames, predictions, True, gate.DEFAULT_GATES)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertTrue(result["gate_failures"])
        self.assertTrue(result["gate_support_gaps"])

    def test_live_engine_mode_does_not_claim_ap(self):
        frames, predictions = self._passing_dataset()
        for prediction in predictions.values():
            prediction.measured_boxes = False
            prediction.boxes = []
        result = gate.evaluate(frames, predictions, False, gate.DEFAULT_GATES)
        self.assertIsNone(result["map50"]["car"])
        self.assertIn("Detection boxes were not measured", gate.render_report(result, "engine"))


class TestSplitLoading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.images = self.root / "images"
        self.labels = self.root / "labels"
        self.meta = self.root / "meta"
        for directory in (self.images, self.labels, self.meta):
            directory.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, stem: str, traffic: str, camera: str = "cam-1", label: str = "") -> None:
        (self.images / f"{stem}.jpg").write_bytes(b"\xff\xd8")
        (self.labels / f"{stem}.txt").write_text(label, encoding="utf-8")
        (self.meta / f"{stem}.json").write_text(
            json.dumps({"camera_id": camera, "traffic": traffic}), encoding="utf-8"
        )

    def test_yolo_labels_are_parsed_in_class_order(self):
        self._write("a", "MODERATE", label="1 0.5 0.5 0.2 0.2\n3 0.1 0.1 0.05 0.05\n")
        frames = gate.load_frames(self.images, self.labels, self.meta)
        self.assertEqual([box.cls for box in frames[0].boxes], ["car", "truck"])

    def test_unknown_class_index_is_rejected(self):
        self._write("a", "MODERATE", label="9 0.5 0.5 0.2 0.2\n")
        with self.assertRaises(gate.DatasetError):
            gate.load_frames(self.images, self.labels, self.meta)

    def test_missing_metadata_fails_instead_of_guessing_a_camera(self):
        self._write("a", "MODERATE")
        self._write("b", "CLEAR")
        (self.meta / "b.json").unlink()
        with self.assertRaises(gate.DatasetError):
            gate.load_frames(self.images, self.labels, self.meta)

    def test_main_writes_report_and_json(self):
        self._write("a", "CLEAR", label="1 0.5 0.5 0.2 0.2\n")
        predictions = self.root / "preds.json"
        predictions.write_text(
            json.dumps(
                {
                    "a": {
                        "traffic": "CLEAR",
                        "confidence": 1.0,
                        "boxes": [{"cls": "car", "x": 0.5, "y": 0.5, "w": 0.2, "h": 0.2, "score": 0.9}],
                    }
                }
            ),
            encoding="utf-8",
        )
        report = self.root / "report.md"
        payload = self.root / "report.json"
        exit_code = gate.main(
            [
                "--images-dir", str(self.images),
                "--labels-dir", str(self.labels),
                "--meta-dir", str(self.meta),
                "--predictions", str(predictions),
                "--out", str(report),
                "--json-out", str(payload),
            ]
        )
        self.assertEqual(exit_code, 0)
        self.assertIn("# CV Detection Gate", report.read_text(encoding="utf-8"))
        result = json.loads(payload.read_text(encoding="utf-8"))
        self.assertEqual(result["frames"], 1)


if __name__ == "__main__":
    unittest.main()
