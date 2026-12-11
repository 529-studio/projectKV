#!/usr/bin/env python3
"""import_detection_labels_test.py — Reviewed-label import contract tests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import import_detection_labels as importer  # noqa: E402


class TestImportReviewedLabels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.dataset = self.root / "dataset"
        image_dir = self.dataset / "images" / "val"
        image_dir.mkdir(parents=True)
        (image_dir / "frame-1.jpg").write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 32)
        (self.dataset / "labels_provenance.json").write_text(
            json.dumps(
                {
                    "frame-1": {
                        "label_source": "teacher:coco_yolov8n_640",
                        "boxes": 3,
                    }
                }
            ),
            encoding="utf-8",
        )
        self.review = self.root / "review"
        self.review.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_import_replaces_teacher_provenance_with_human(self):
        (self.review / "frame-1.txt").write_text(
            "0 0.5 0.5 0.2 0.2\n1 0.3 0.3 0.1 0.1\n", encoding="utf-8"
        )
        summary = importer.import_labels(
            dataset=self.dataset,
            labels_dir=self.review,
            reviewed_by="annotator-a",
        )
        self.assertEqual(summary["files"], 1)
        self.assertEqual(summary["boxes"], 2)
        provenance = json.loads(
            (self.dataset / "labels_provenance.json").read_text(encoding="utf-8")
        )
        self.assertEqual(provenance["frame-1"]["label_source"], "human:annotator-a")
        self.assertTrue((self.dataset / "labels" / "val" / "frame-1.txt").exists())

    def test_background_label_clears_prelabels(self):
        (self.dataset / "labels" / "val").mkdir(parents=True)
        (self.dataset / "labels" / "val" / "frame-1.txt").write_text(
            "0 0.5 0.5 0.2 0.2\n", encoding="utf-8"
        )
        (self.review / "frame-1.txt").write_text("", encoding="utf-8")
        summary = importer.import_labels(self.dataset, self.review, "annotator-a")
        self.assertEqual(summary["background_frames"], 1)
        self.assertEqual(
            (self.dataset / "labels" / "val" / "frame-1.txt").read_text(encoding="utf-8"),
            "",
        )

    def test_invalid_row_is_rejected_without_partial_write(self):
        (self.review / "frame-1.txt").write_text(
            "0 0.5 0.5 0.2 0.2\n9 0.5 0.5 0.2 0.2\n", encoding="utf-8"
        )
        summary = importer.import_labels(self.dataset, self.review, "annotator-a")
        self.assertEqual(summary["files"], 0)
        self.assertTrue(summary["rejected"])
        self.assertFalse((self.dataset / "labels" / "val" / "frame-1.txt").exists())

    def test_unknown_frame_is_reported(self):
        (self.review / "not-in-dataset.txt").write_text("", encoding="utf-8")
        summary = importer.import_labels(self.dataset, self.review, "annotator-a")
        self.assertTrue(summary["unknown_frames"])

    def test_empty_reviewer_is_refused(self):
        with self.assertRaises(SystemExit):
            importer.import_labels(self.dataset, self.review, "  ")


if __name__ == "__main__":
    unittest.main()
