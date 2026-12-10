#!/usr/bin/env python3
"""collect_detection_frames_test.py — Unit tests for the real-frame collector."""

import sys
import unittest
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL_DIR))

import collect_detection_frames as collector  # noqa: E402


def jpeg_stub(size: int = 21_000) -> bytes:
    return b"\xff\xd8\xff\xe0" + b"\x00" * (size - 4)


class TestArchiveIndex(unittest.TestCase):
    def test_every_indexed_frame_carries_its_camera_id(self):
        """Regression: the downloader keys on `frame['camera_id']`.

        Listing grouped frames by camera but forgot to copy the id into each
        record, so the first real download crashed with a KeyError.
        """

        class FakePaginator:
            def paginate(self, Bucket, Prefix):
                yield {
                    "Contents": [
                        {"Key": "proofs/2026-12-01/cam-a/1764547200_sample.jpg", "Size": 21_000},
                        {"Key": "proofs/2026-12-02/cam-b/1764633600_sample.jpg", "Size": 21_000},
                        {"Key": "proofs/2026-12-02/cam-b/not_a_timestamp_sample.jpg", "Size": 10},
                    ]
                }

        class FakeClient:
            def get_paginator(self, name):
                self.name = name
                return FakePaginator()

        index = collector.list_archive_frames(FakeClient(), "bucket")
        self.assertEqual(sorted(index), ["cam-a", "cam-b"])
        for camera_id, frames in index.items():
            self.assertTrue(frames)
            for frame in frames:
                self.assertEqual(frame["camera_id"], camera_id)
                self.assertTrue(frame["key"].startswith(f"proofs/"))


class TestValidation(unittest.TestCase):
    def test_accepts_real_jpeg_magic_and_size(self):
        self.assertTrue(collector.is_valid_jpeg(jpeg_stub()))

    def test_rejects_non_jpeg_payload(self):
        self.assertFalse(collector.is_valid_jpeg(b"<html>" + b" " * 30_000))

    def test_rejects_truncated_jpeg(self):
        self.assertFalse(collector.is_valid_jpeg(b"\xff\xd8\xff\xe0" + b"\x00" * 100))

    def test_hash_is_content_addressed(self):
        first = collector.image_sha256(jpeg_stub())
        second = collector.image_sha256(jpeg_stub())
        changed = collector.image_sha256(jpeg_stub(22_000))
        self.assertEqual(first, second)
        self.assertNotEqual(first, changed)


class TestStratification(unittest.TestCase):
    def test_hour_buckets_cover_the_day(self):
        self.assertEqual(collector.bucket_for_hour(2), "night")
        self.assertEqual(collector.bucket_for_hour(6), "dawn")
        self.assertEqual(collector.bucket_for_hour(12), "day")
        self.assertEqual(collector.bucket_for_hour(18), "dusk")
        self.assertEqual(collector.bucket_for_hour(21), "evening")

    def test_sampling_covers_every_represented_bucket(self):
        frames = []
        for bucket, hour in (("night", 2), ("day", 12), ("evening", 21)):
            for index in range(10):
                frames.append(
                    {
                        "key": f"{bucket}/{index}.jpg",
                        "timestamp": hour * 3600 + index,
                        "bucket": bucket,
                    }
                )
        selected = collector.sample_frames_stratified(frames, 9, seed=608)
        self.assertEqual(len(selected), 9)
        self.assertEqual({frame["bucket"] for frame in selected}, {"night", "day", "evening"})

    def test_sampling_is_deterministic(self):
        frames = [
            {"key": f"k{index}", "timestamp": index, "bucket": "day"} for index in range(50)
        ]
        first = [frame["key"] for frame in collector.sample_frames_stratified(frames, 10, 608)]
        second = [frame["key"] for frame in collector.sample_frames_stratified(frames, 10, 608)]
        self.assertEqual(first, second)


class TestCameraSelection(unittest.TestCase):
    def test_corridor_cap_prevents_single_boulevard_dominance(self):
        stats = {
            "cam-a": {"frames": 900, "dates": 30, "buckets": {"day", "night"}},
            "cam-b": {"frames": 800, "dates": 30, "buckets": {"day", "night"}},
            "cam-c": {"frames": 700, "dates": 20, "buckets": {"day"}},
            "cam-d": {"frames": 100, "dates": 3, "buckets": {"night"}},
        }
        catalog = {
            "cam-a": {"road_keys": ["vo_van_kiet"]},
            "cam-b": {"road_keys": ["vo_van_kiet"]},
            "cam-c": {"road_keys": ["vo_van_kiet"]},
            "cam-d": {"road_keys": ["mai_chi_tho"]},
        }
        selected = collector.select_diverse_cameras(stats, catalog, limit=3, max_per_corridor=2)
        self.assertEqual(len(selected), 3)
        same_corridor = [cid for cid in selected if catalog[cid]["road_keys"] == ["vo_van_kiet"]]
        self.assertLessEqual(len(same_corridor), 2)

    def test_selection_falls_back_when_corridors_run_out(self):
        stats = {f"cam-{index}": {"frames": 10, "dates": 1, "buckets": {"day"}} for index in range(4)}
        catalog = {cid: {"road_keys": ["only_road"]} for cid in stats}
        selected = collector.select_diverse_cameras(stats, catalog, limit=4, max_per_corridor=1)
        self.assertEqual(len(selected), 4)


if __name__ == "__main__":
    unittest.main()
