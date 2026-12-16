#!/usr/bin/env python3
"""prepare_review_round_test.py — Review-round scaffolding tests (Issue #658)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import prepare_review_round as prep  # noqa: E402

FAKE_JPG = b"\xff\xd8\xff\xe0" + b"\x00" * 32


def make_dataset(root: Path) -> Path:
    """Build a minimal dataset tree with a manifest, two splits, teacher labels."""
    dataset = root / "cv_detect_v1"
    splits = {
        "val": {"frame_val_1": "0 0.5 0.5 0.2 0.3\n", "frame_val_2": ""},
        "test": {"frame_test_1": "3 0.3 0.3 0.4 0.4\n1 0.7 0.7 0.2 0.2\n"},
    }
    manifest_splits = {}
    for split, frames in splits.items():
        (dataset / "images" / split).mkdir(parents=True)
        (dataset / "labels" / split).mkdir(parents=True)
        for frame_id, content in frames.items():
            (dataset / "images" / split / f"{frame_id}.jpg").write_bytes(FAKE_JPG)
            (dataset / "labels" / split / f"{frame_id}.txt").write_text(content)
        manifest_splits[split] = {"frames": len(frames)}
    (dataset / "dataset_manifest.json").write_text(
        json.dumps({"schema_version": 1, "class_names": ["a"], "splits": manifest_splits})
    )
    return dataset


class PrepareReviewRoundTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dataset = make_dataset(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_scaffold_copies_images_and_labels(self):
        round_dir = self.root / "review" / "round-1"
        manifest = prep.prepare_round(self.dataset, round_dir, ["val", "test"], link=False)

        self.assertEqual(manifest["totals"]["frames"], 3)
        self.assertEqual(manifest["totals"]["boxes"], 3)
        self.assertEqual(manifest["totals"]["background_frames"], 1)
        self.assertEqual(
            manifest["per_split"]["val"],
            {"frames": 2, "boxes": 1, "labelled_frames": 1, "background_frames": 1},
        )

        img = round_dir / "images" / "val" / "frame_val_1.jpg"
        lbl = round_dir / "labels" / "test" / "frame_test_1.txt"
        self.assertTrue(img.is_file())
        self.assertEqual(img.read_bytes(), FAKE_JPG)
        self.assertEqual(lbl.read_text(), "3 0.3 0.3 0.4 0.4\n1 0.7 0.7 0.2 0.2\n")
        # Empty teacher label is materialised as an explicit empty file.
        self.assertEqual((round_dir / "labels" / "val" / "frame_val_2.txt").read_text(), "")

    def test_instructions_and_manifest_written(self):
        round_dir = self.root / "review" / "round-1"
        prep.prepare_round(self.dataset, round_dir, ["val"], link=False)

        instructions = (round_dir / "REVIEW_INSTRUCTIONS.md").read_text(encoding="utf-8")
        self.assertIn("make import-detect-labels", instructions)
        self.assertIn("DETECT_REVIEWER=<your-name>", instructions)
        self.assertIn("background", instructions)

        written = json.loads((round_dir / "review_manifest.json").read_text())
        self.assertEqual(written["totals"]["frames"], 2)
        self.assertEqual(written["image_mode"], "copy")

    def test_missing_label_file_becomes_empty_background(self):
        (self.dataset / "labels" / "val" / "frame_val_1.txt").unlink()
        round_dir = self.root / "review" / "round-1"
        manifest = prep.prepare_round(self.dataset, round_dir, ["val"], link=False)
        self.assertEqual(manifest["totals"]["background_frames"], 2)
        self.assertTrue((round_dir / "labels" / "val" / "frame_val_1.txt").is_file())

    def test_unknown_split_rejected(self):
        with self.assertRaises(SystemExit):
            prep.prepare_round(self.dataset, self.root / "r", ["holdout"], link=False)

    def test_dry_run_writes_nothing(self):
        round_dir = self.root / "review" / "round-1"
        prep.prepare_round(self.dataset, round_dir, ["val"], link=False, dry_run=True)
        self.assertFalse(round_dir.exists())

    def test_import_tool_accepts_round_tree(self):
        """The round tree must be consumable by import_detection_labels as-is."""
        import importlib

        importer = importlib.import_module("import_detection_labels")
        round_dir = self.root / "review" / "round-1"
        prep.prepare_round(self.dataset, round_dir, ["val", "test"], link=False)

        # Simulate the human correcting one box before import.
        (round_dir / "labels" / "val" / "frame_val_1.txt").write_text(
            "0 0.4 0.6 0.3 0.3\n", encoding="utf-8"
        )

        summary = importer.import_labels(self.dataset, round_dir, "reviewer-x")
        self.assertEqual(summary["files"], 3)
        self.assertEqual(summary["unknown_frames"], [])
        self.assertEqual(summary["label_source"], "human:reviewer-x")
        provenance = json.loads(
            (self.dataset / "labels_provenance.json").read_text(encoding="utf-8")
        )
        self.assertEqual(provenance["frame_val_1"]["label_source"], "human:reviewer-x")
        self.assertEqual(
            (self.dataset / "labels" / "val" / "frame_val_1.txt").read_text(),
            "0 0.4 0.6 0.3 0.3\n",
        )

    def test_import_does_not_touch_unscaffolded_split(self):
        """Train labels stay teacher-provenance when only val/test are reviewed."""
        import importlib

        importer = importlib.import_module("import_detection_labels")
        round_dir = self.root / "review" / "round-1"
        prep.prepare_round(self.dataset, round_dir, ["val"], link=False)
        importer.import_labels(self.dataset, round_dir, "reviewer-x")

        provenance = json.loads(
            (self.dataset / "labels_provenance.json").read_text(encoding="utf-8")
        )
        self.assertNotIn("frame_test_1", provenance)


if __name__ == "__main__":
    unittest.main()
