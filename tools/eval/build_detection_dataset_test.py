#!/usr/bin/env python3
"""build_detection_dataset_test.py — Dataset materialisation and leakage tests."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import build_detection_dataset as builder  # noqa: E402


def write_frame(frames_dir: Path, camera_id: str, timestamp: int, date: str) -> None:
    image_dir = frames_dir / "images" / camera_id
    image_dir.mkdir(parents=True, exist_ok=True)
    image_path = image_dir / f"{camera_id}_{timestamp}.jpg"
    image_path.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 64)
    metadata_dir = frames_dir / "metadata" / camera_id
    metadata_dir.mkdir(parents=True, exist_ok=True)
    (metadata_dir / f"{camera_id}_{timestamp}.json").write_text(
        json.dumps({"camera_id": camera_id, "harvester_traffic": "MODERATE"}),
        encoding="utf-8",
    )
    record = {
        "frame_id": f"{camera_id}_{timestamp}",
        "camera_id": camera_id,
        "image_path": str(image_path.relative_to(frames_dir.parent)),
        "captured_at": f"{date}T03:00:00Z",
        "local_date": date,
        "local_hour": 10,
        "source": "unit",
        "weather": "dry",
        "time_of_day": "day",
        "group": f"{camera_id}:{date}",
    }
    with open(frames_dir / "manifest.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")


class TestBuildDataset(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.frames = self.root / "frames"
        self.frames.mkdir()
        for camera in ("cam-a", "cam-b", "cam-c"):
            for date in ("2026-12-01", "2026-12-02"):
                base = 1_800_000_000 + int(date[-2:]) * 1000
                for index in range(2):
                    write_frame(self.frames, camera, base + index, date)
        self.out = self.root / "dataset"

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_creates_split_tree_and_manifest(self):
        payload = builder.build(
            frames_dir=self.frames,
            out_dir=self.out,
            val_ratio=0.2,
            test_ratio=0.2,
            seed=608,
            link_mode="copy",
        )
        self.assertTrue((self.out / "dataset.yaml").exists())
        self.assertTrue((self.out / "dataset_manifest.json").exists())
        self.assertTrue((self.out / "frames_index.json").exists())
        total = sum(stats["frames"] for stats in payload["splits"].values())
        self.assertEqual(total, 12)
        self.assertTrue(payload["splits"]["train"]["frames"] > 0)

    def test_dataset_yaml_declares_four_class_contract(self):
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        content = (self.out / "dataset.yaml").read_text(encoding="utf-8")
        self.assertIn("nc: 4", content)
        for name in ("motorcycle", "car", "bus", "truck"):
            self.assertIn(name, content)

    def test_no_camera_date_group_leaks_across_splits(self):
        payload = builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        groups = {}
        for split, stats in payload["splits"].items():
            for camera_id in stats["camera_ids"]:
                groups.setdefault((split, camera_id), set())
        index = json.loads((self.out / "frames_index.json").read_text(encoding="utf-8"))
        seen = {}
        for entry in index.values():
            group = entry["group"]
            split = entry["split"]
            self.assertEqual(seen.setdefault(group, split), split)

    def test_frames_index_carries_harvester_truth(self):
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        index = json.loads((self.out / "frames_index.json").read_text(encoding="utf-8"))
        self.assertTrue(index)
        self.assertTrue(all(entry["harvester_traffic"] == "MODERATE" for entry in index.values()))

    def test_camera_with_missing_image_is_recorded_not_silently_dropped(self):
        (self.frames / "images" / "cam-a" / "cam-a_1800001001.jpg").unlink()
        payload = builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        missing = [ids for ids in payload["missing_images"].values() if ids]
        self.assertTrue(missing)

    def test_rebuild_removes_stale_split_files(self):
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        stale_image = self.out / "images" / "train" / "stale.jpg"
        stale_label = self.out / "labels" / "train" / "stale.txt"
        stale_image.write_bytes(b"x")
        stale_label.write_text("", encoding="utf-8")
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        self.assertFalse(stale_image.exists())
        self.assertFalse(stale_label.exists())

    def test_rebuild_keeps_labels_for_surviving_frames(self):
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        index = json.loads((self.out / "frames_index.json").read_text(encoding="utf-8"))
        train_frame = next(
            frame_id for frame_id, entry in index.items() if entry["split"] == "train"
        )
        label_path = self.out / "labels" / "train" / f"{train_frame}.txt"
        label_path.write_text("0 0.5 0.5 0.2 0.2\n", encoding="utf-8")
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        self.assertTrue(label_path.exists())
        self.assertEqual(label_path.read_text(encoding="utf-8").strip(),
                         "0 0.5 0.5 0.2 0.2")

    def test_rebuild_keeps_labels_when_a_group_changes_split(self):
        """A label keyed by frame id survives, even if its group re-partitions."""
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        index = json.loads((self.out / "frames_index.json").read_text(encoding="utf-8"))
        labelled = {}
        for frame_id, entry in index.items():
            label_path = self.out / "labels" / entry["split"] / f"{frame_id}.txt"
            label_path.write_text("0 0.5 0.5 0.2 0.2\n", encoding="utf-8")
            labelled[frame_id] = label_path.read_text(encoding="utf-8")
        # A different seed re-partitions the groups across splits.
        builder.build(self.frames, self.out, 0.2, 0.2, 1234, "copy")
        new_index = json.loads((self.out / "frames_index.json").read_text(encoding="utf-8"))
        for frame_id, content in labelled.items():
            split = new_index[frame_id]["split"]
            moved = self.out / "labels" / split / f"{frame_id}.txt"
            self.assertTrue(moved.exists(), f"label for {frame_id} lost on rebuild")
            self.assertEqual(moved.read_text(encoding="utf-8"), content)

    def test_rebuild_carries_provenance_for_surviving_frames(self):
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        index = json.loads((self.out / "frames_index.json").read_text(encoding="utf-8"))
        provenance = {
            frame_id: {"label_source": "human:alice", "severity_source": "human:alice"}
            for frame_id in index
        }
        (self.out / "labels_provenance.json").write_text(
            json.dumps(provenance), encoding="utf-8"
        )
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        carried = json.loads(
            (self.out / "labels_provenance.json").read_text(encoding="utf-8")
        )
        self.assertEqual(set(carried), set(index))

    def test_rebuild_preserves_unmanaged_entries(self):
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        candidate = self.out / "candidate_policy.yaml"
        candidate.write_text("# operator artifact\n", encoding="utf-8")
        builder.build(self.frames, self.out, 0.2, 0.2, 608, "copy")
        self.assertTrue(candidate.exists())

    def test_empty_frames_dir_fails_fast(self):
        empty = self.root / "empty"
        empty.mkdir()
        (empty / "manifest.jsonl").write_text("", encoding="utf-8")
        with self.assertRaises(SystemExit):
            builder.build(empty, self.out, 0.2, 0.2, 608, "copy")


if __name__ == "__main__":
    unittest.main()
