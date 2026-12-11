#!/usr/bin/env python3
"""Tests for train_yolov8_detect.py: the dataset contract is enforced before training."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TRAIN_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TRAIN_DIR))

import train_yolov8_detect as trainer  # noqa: E402

try:
    import yaml  # noqa: F401

    HAS_YAML = True
except ImportError:  # pragma: no cover - host without the training stack
    HAS_YAML = False


@unittest.skipUnless(HAS_YAML, "PyYAML ships with the off-box training stack")
class TestDatasetContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "images" / "train").mkdir(parents=True)
        (self.root / "images" / "val").mkdir(parents=True)
        self.config = self.root / "dataset.yaml"

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, names):
        lines = ["path: .", "train: images/train", "val: images/val", "names:"]
        lines += [f"  {index}: {name}" for index, name in enumerate(names)]
        self.config.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return trainer.load_dataset_config(self.config)

    def test_canonical_class_list_is_accepted_in_dry_run(self):
        self._write(["motorcycle", "car", "bus", "truck"])
        code = trainer.main(["--data", str(self.config), "--dry-run"])
        self.assertEqual(code, 0)

    def test_segmentation_classes_are_refused(self):
        self._write(["roadway", "water_puddle", "motorcycle", "car"])
        with self.assertRaises(trainer.DatasetError) as ctx:
            trainer.validate_config(self.config, trainer.load_dataset_config(self.config))
        self.assertIn("segmentation", str(ctx.exception))

    def test_wrong_taxonomy_is_refused(self):
        self._write(["motorcycle", "car", "bus"])
        with self.assertRaises(trainer.DatasetError):
            trainer.validate_config(self.config, trainer.load_dataset_config(self.config))

    def test_missing_split_path_is_refused(self):
        (self.root / "images" / "val").rmdir()
        self._write(["motorcycle", "car", "bus", "truck"])
        with self.assertRaises(trainer.DatasetError):
            trainer.validate_config(self.config, trainer.load_dataset_config(self.config))

    def test_segmentation_checkpoint_is_refused(self):
        self._write(["motorcycle", "car", "bus", "truck"])
        with self.assertRaises(SystemExit):
            trainer.main(["--data", str(self.config), "--model", "yolov8n-seg.pt", "--dry-run"])

    def test_non_640_size_is_refused(self):
        self._write(["motorcycle", "car", "bus", "truck"])
        with self.assertRaises(SystemExit):
            trainer.main(["--data", str(self.config), "--imgsz", "416", "--dry-run"])


if __name__ == "__main__":
    unittest.main()
