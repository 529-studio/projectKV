#!/usr/bin/env python3
"""batch_auto_label_test.py — bulk labeler severity contract tests."""

import sys
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import batch_auto_label as labeler  # noqa: E402


class TestTrafficLevel(unittest.TestCase):
    def test_zero_vehicles_is_unknown_not_clear(self):
        self.assertEqual(labeler.calculate_traffic_level({}, 0), "unknown")
        self.assertEqual(
            labeler.calculate_traffic_level(
                {"motorcycle": 0, "car": 0, "bus": 0, "truck": 0}, 0
            ),
            "unknown",
        )

    def test_severity_comes_from_the_engine_contract(self):
        self.assertEqual(labeler.calculate_traffic_level({"car": 1}, 1), "clear")
        self.assertEqual(labeler.calculate_traffic_level({"car": 15}, 15), "moderate")
        self.assertEqual(labeler.calculate_traffic_level({"car": 30}, 30), "heavy")
        self.assertEqual(labeler.calculate_traffic_level({"car": 40}, 40), "jam")

    def test_counts_win_over_the_reported_total(self):
        self.assertEqual(
            labeler.calculate_traffic_level({"motorcycle": 40}, 1), "jam"
        )


if __name__ == "__main__":
    unittest.main()
