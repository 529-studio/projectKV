#!/usr/bin/env python3
"""eval_detection_test.py — Gate-input provenance and policy-slice tests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import detection_dataset  # noqa: E402
import eval_detection as evaluation  # noqa: E402

HUMAN_ONLY_COVERAGE = {
    "coverage": 1.0,
    "images": 10,
    "labels": 10,
    "provenance": 10,
    "missing_frames_index": [],
}

PASSING_METRICS = {
    "motorcycle_map50": 0.70,
    "car_map50": 0.70,
    "bus_map50": 0.55,
    "truck_map50": 0.55,
    "severity_macro_f1": 0.65,
    "congested_recall": 0.65,
    "ece": 0.08,
}


def passing_detection_and_severity():
    """Detection and severity dicts that meet every GATE_TARGETS threshold."""
    detection = {
        "per_class": {
            cls: {"ap50": value}
            for cls, value in (
                ("motorcycle", 0.70),
                ("car", 0.70),
                ("bus", 0.55),
                ("truck", 0.55),
            )
        }
    }
    severity = {
        "macro_f1": 0.65,
        "congested_recall": 0.65,
        "truth_source_summary": {"human:alice": 10},
    }
    return detection, severity, 0.08


def predictions_for(counts):
    """One fake detection row per vehicle, so len(rows) is the vehicle count."""
    return {frame_id: [(0, 0.8, [0.0, 0.0, 1.0, 1.0])] * count for frame_id, count in counts.items()}


def frames_index_for(truths, camera="cam-a"):
    return {
        frame_id: {
            "split": "val",
            "camera_id": camera,
            "harvester_traffic": truth,
            "source": "r2_archive",
        }
        for frame_id, truth in truths.items()
    }


class TestStrictPolicySlice(unittest.TestCase):
    def test_empty_allowlist_refuses_every_camera(self):
        """A loaded policy with cameras: [] must refuse, exactly as serving does."""
        index = frames_index_for({"f1": "CLEAR", "f2": "HEAVY"})
        predictions = predictions_for({"f1": 1, "f2": 40})
        policy = {"cameras": {}, "severity_confidence_calibration": None}

        strict = evaluation.severity_slice(predictions, index, policy, "val", strict=True)
        self.assertEqual(strict["unknown_predictions"], 2)
        self.assertEqual(strict["macro_f1"], 0.0)

        permissive = evaluation.severity_slice(
            predictions, index, policy, "val", strict=False
        )
        self.assertEqual(permissive["unknown_predictions"], 0)
        self.assertEqual(permissive["confusion"]["HEAVY"]["CONGESTED"], 1)

    def test_unlisted_camera_is_refused_under_a_selective_policy(self):
        index = frames_index_for({"f1": "CLEAR"}, camera="cam-unlisted")
        policy = {"cameras": {"cam-listed": {"thresholds": {"clear_max": 8,
                                                            "moderate_max": 20,
                                                            "heavy_max": 35}}}}
        strict = evaluation.severity_slice(
            predictions_for({"f1": 1}), index, policy, "val", strict=True
        )
        self.assertEqual(strict["unknown_predictions"], 1)

    def test_unconfigured_policy_keeps_development_behaviour(self):
        index = frames_index_for({"f1": "CLEAR"})
        strict = evaluation.severity_slice(
            predictions_for({"f1": 1}), index, None, "val", strict=True
        )
        self.assertEqual(strict["unknown_predictions"], 0)


class TestSeverityTruthProvenance(unittest.TestCase):
    def test_human_severity_truth_overrides_the_harvester(self):
        index = frames_index_for({"f1": "CLEAR"})
        provenance = {
            "f1": {"label_source": "human:alice", "severity_truth": "HEAVY",
                   "severity_source": "human:alice"}
        }
        report = evaluation.severity_slice(
            predictions_for({"f1": 40}), index, None, "val", strict=False,
            provenance=provenance,
        )
        self.assertEqual(report["truth_source"], "human_reviewed")
        self.assertEqual(report["support"], {"CLEAR": 0, "MODERATE": 0, "HEAVY": 1,
                                             "CONGESTED": 0})

    def test_harvester_fallback_is_labelled_as_auto(self):
        index = frames_index_for({"f1": "CLEAR"})
        provenance = {"f1": {"label_source": "human:alice"}}
        report = evaluation.severity_slice(
            predictions_for({"f1": 1}), index, None, "val", strict=False,
            provenance=provenance,
        )
        self.assertEqual(report["truth_source"], "auto_harvester_count_derived")
        self.assertEqual(report["truth_source_summary"], {"auto_harvester": 1})

    def test_teacher_severity_claim_is_not_human_truth(self):
        index = frames_index_for({"f1": "CLEAR"})
        provenance = {
            "f1": {"severity_truth": "HEAVY", "severity_source": "teacher:coco"}
        }
        report = evaluation.severity_slice(
            predictions_for({"f1": 1}), index, None, "val", strict=False,
            provenance=provenance,
        )
        self.assertEqual(report["truth_source"], "auto_harvester_count_derived")


class TestLabelCoverage(unittest.TestCase):
    def test_missing_label_and_provenance_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            dataset = Path(tmp)
            (dataset / "labels" / "val").mkdir(parents=True)
            (dataset / "labels" / "val" / "f1.txt").write_text("", encoding="utf-8")
            index = frames_index_for({"f1": "CLEAR", "f2": "CLEAR"})
            provenance = {"f1": {"label_source": "human:alice"}}
            coverage = evaluation.label_coverage(
                dataset, "val", ["f1", "f2", "f3"], index, provenance
            )
        self.assertEqual(coverage["images"], 3)
        self.assertEqual(coverage["labels"], 1)
        self.assertEqual(coverage["provenance"], 1)
        self.assertEqual(coverage["missing_labels"], ["f2", "f3"])
        self.assertEqual(coverage["missing_provenance"], ["f2", "f3"])
        self.assertEqual(coverage["missing_frames_index"], ["f3"])
        self.assertAlmostEqual(coverage["coverage"], 1 / 3, places=6)


class TestDerivedProvenance(unittest.TestCase):
    def test_all_archive_frames_declare_live_history(self):
        index = frames_index_for({"f1": "CLEAR", "f2": "CLEAR"})
        fit_source, provenance = evaluation.derive_data_provenance(
            index, ["f1", "f2"], Path("data/cv_detect_v1"), "val", False
        )
        self.assertEqual(fit_source, "live_history")
        self.assertEqual(provenance["source"], "r2_archive")
        self.assertEqual(provenance["frames"], 2)

    def test_fixture_frames_do_not_declare_live_history(self):
        index = frames_index_for({"f1": "CLEAR"})
        index["f1"]["source"] = "fixture"
        fit_source, provenance = evaluation.derive_data_provenance(
            index, ["f1"], Path("tmp"), "val", False
        )
        self.assertIsNone(fit_source)
        self.assertNotIn("source", provenance)
        self.assertEqual(provenance["frame_sources"], {"fixture": 1})

    def test_require_live_provenance_refuses_fixture_frames(self):
        index = frames_index_for({"f1": "CLEAR"})
        del index["f1"]["source"]
        with self.assertRaises(SystemExit):
            evaluation.derive_data_provenance(
                index, ["f1"], Path("tmp"), "val", True
            )


def base_gate_kwargs():
    """A fully-admissible gate invocation: human labels, human truth, full coverage."""
    detection, severity, ece = passing_detection_and_severity()
    return {
        "detection": detection,
        "severity": severity,
        "ece": ece,
        "label_sources": ["human:alice"],
        "label_source_summary": {"human:alice": 10},
        "severity_truth_sources": ["human:alice"],
        "label_coverage": dict(HUMAN_ONLY_COVERAGE),
        "provenance_verified": True,
    }


class TestEvaluateGateStatus(unittest.TestCase):
    """The three-condition contract: BLOCKED outranks PASS and FAIL."""

    def test_pass_when_labels_truth_and_metrics_are_all_admissible(self):
        gate = detection_dataset.evaluate_gate(**base_gate_kwargs())
        self.assertEqual(gate["status"], "PASS")
        self.assertTrue(gate["metrics_met"])

    def test_no_labels_is_blocked(self):
        kwargs = base_gate_kwargs()
        kwargs["label_sources"] = []
        kwargs["label_source_summary"] = {}
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "BLOCKED")

    def test_non_human_box_label_is_blocked(self):
        kwargs = base_gate_kwargs()
        kwargs["label_sources"] = ["human:alice", "teacher:coco"]
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("not human-verified", gate["reason"])

    def test_missing_severity_truth_is_blocked(self):
        kwargs = base_gate_kwargs()
        kwargs["severity_truth_sources"] = []
        kwargs["severity"]["truth_source_summary"] = {}
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("no severity truth", gate["reason"])

    def test_teacher_severity_truth_is_not_human_reviewed(self):
        """A teacher-supplied severity label is auto truth, never human truth."""
        kwargs = base_gate_kwargs()
        kwargs["severity_truth_sources"] = ["teacher:coco"]
        kwargs["severity"]["truth_source_summary"] = {"teacher:coco": 10}
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("not human-reviewed", gate["reason"])

    def test_unverified_frame_provenance_is_blocked(self):
        kwargs = base_gate_kwargs()
        kwargs["provenance_verified"] = False
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("live capture", gate["reason"])

    def test_incomplete_coverage_is_blocked(self):
        kwargs = base_gate_kwargs()
        kwargs["label_coverage"] = dict(HUMAN_ONLY_COVERAGE, coverage=0.5, labels=5)
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "BLOCKED")
        self.assertIn("coverage is incomplete", gate["reason"])

    def test_metric_failure_is_fail_not_blocked(self):
        """Admissible human evidence that misses a target is FAIL, not BLOCKED."""
        kwargs = base_gate_kwargs()
        kwargs["detection"]["per_class"]["car"]["ap50"] = 0.40
        gate = detection_dataset.evaluate_gate(**kwargs)
        self.assertEqual(gate["status"], "FAIL")
        self.assertFalse(gate["metrics_met"])
        self.assertFalse(gate["checks"]["car_map50"]["met"])

    def test_blocked_overrides_passing_metrics(self):
        """Perfect metrics cannot sign the gate when evidence is inadmissible."""
        for mutate in (
            lambda kw: kw.update(label_sources=["teacher:coco"]),
            lambda kw: kw.update(severity_truth_sources=["auto_harvester"]),
            lambda kw: kw.update(provenance_verified=False),
            lambda kw: kw.update(label_coverage=dict(HUMAN_ONLY_COVERAGE, coverage=0.9)),
        ):
            kwargs = base_gate_kwargs()
            mutate(kwargs)
            gate = detection_dataset.evaluate_gate(**kwargs)
            with self.subTest(reason=gate["reason"]):
                for key in detection_dataset.GATE_TARGETS:
                    self.assertTrue(gate["checks"][key]["met"], key)
                self.assertEqual(gate["status"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
