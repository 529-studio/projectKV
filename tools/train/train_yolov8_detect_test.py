#!/usr/bin/env python3
"""train_yolov8_detect_test.py — Dataset contract and device selection tests."""

import sys
import tempfile
import unittest
from pathlib import Path

TRAIN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TRAIN_DIR))

import train_yolov8_detect as trainer  # noqa: E402


class TestDatasetContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "dataset.yaml"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, content: str) -> None:
        self.path.write_text(content, encoding="utf-8")

    def test_four_class_dataset_is_accepted(self):
        self.write(
            "path: /tmp/ds\ntrain: images/train\nval: images/val\nnc: 4\n"
            "names: ['motorcycle', 'car', 'bus', 'truck']\n"
        )
        values = trainer.validate_dataset_yaml(self.path)
        self.assertEqual(values["nc"], "4")

    def test_missing_taxonomy_is_refused(self):
        self.write(
            "path: /tmp/ds\ntrain: images/train\nval: images/val\nnc: 80\n"
            "names: ['person', 'bicycle', 'car']\n"
        )
        with self.assertRaises(SystemExit):
            trainer.validate_dataset_yaml(self.path)

    def test_wrong_class_count_is_refused(self):
        self.write(
            "nc: 5\nnames: ['motorcycle', 'car', 'bus', 'truck']\n"
        )
        with self.assertRaises(SystemExit):
            trainer.validate_dataset_yaml(self.path)

    def test_permuted_taxonomy_is_refused(self):
        self.write(
            "nc: 4\nnames: ['car', 'motorcycle', 'bus', 'truck']\n"
        )
        with self.assertRaises(SystemExit) as ctx:
            trainer.validate_dataset_yaml(self.path)
        self.assertIn("class order", str(ctx.exception))

    def test_index_keyed_taxonomy_is_accepted_in_order(self):
        self.write(
            "nc: 4\nnames: {0: 'motorcycle', 1: 'car', 2: 'bus', 3: 'truck'}\n"
        )
        trainer.validate_dataset_yaml(self.path)

    def test_missing_file_fails_fast(self):
        with self.assertRaises(SystemExit):
            trainer.validate_dataset_yaml(self.path)

    def test_explicit_device_is_preserved(self):
        self.assertEqual(trainer.resolve_device("cpu"), "cpu")
        self.assertEqual(trainer.resolve_device("mps"), "mps")

    def test_auto_device_returns_a_known_target(self):
        self.assertIn(trainer.resolve_device("auto"), {"0", "mps", "cpu"})


if __name__ == "__main__":
    unittest.main()
