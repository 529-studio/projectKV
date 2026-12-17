# CV Detection Dataset v1 (Issue #608 P4)

The dataset behind the four-class Vietnamese traffic detector `cv_detect_vn_640`.
It replaces the stock COCO YOLOv8n, which cannot separate a Vietnamese motorcycle
stream from a car lane, with a model trained on frames captured from the cameras
the product actually serves.

## 1. Composition

| Property | Value |
|---|---|
| Frames | 1,680 real JPEG snapshots |
| Source | R2 `warded-proofs` archive, `proofs/<date>/<camera>/<epoch>_sample.jpg` |
| Cameras | 14, each capped at 120 frames |
| Local dates (ICT) | 31, `2026-11-09` to `2026-12-09` |
| Splits | train 1,005 / val 323 / test 352 frames |
| Duplicate content | SHA-256 de-duplicated across the whole set |
| Boxes (train) | motorcycle 2,323 / car 5,636 / bus 510 / truck 624 |
| Boxes (val) | motorcycle 566 / car 1,707 / bus 131 / truck 144 |
| Boxes (test) | motorcycle 680 / car 1,806 / bus 137 / truck 172 |

Hour-of-day coverage is stratified, not sampled uniformly by clock time:

| ICT bucket | Hours | Frames |
|---|---|---|
| night | 22-04 | 145 |
| dawn | 05-06 | 81 |
| day | 07-16 | 929 |
| dusk | 17-18 | 368 |
| evening | 19-21 | 81 |

Weather as recorded by the harvester sidecar: `dry` 239, `rain` 577, `heavy_rain`
180, `unknown` 684. The 684 unknown rows are proof objects written without a
matching `labels/<date>/cam_<camera>_<epoch>.json` sidecar; the image is kept and
the condition fields stay `unknown` rather than being inferred.

## 2. Split rule

A split unit is the `(camera_id, local_date)` group, never an individual frame. All
frames from one camera on one local date land in the same split, so a held-out frame
can never be explained by its neighbour from the same ten-minute window. Validation
and test therefore hold out unseen dates of cameras whose geometry the training split
also contains, which is the honest question for a fixed-camera deployment: the
weather and traffic state are new, the viewpoint is not.

`build_detection_dataset.py` writes `frames_index.json` with the group and split of
every frame, and refuses to write a dataset if a group appears in two splits.

## 3. Label provenance

`labels_provenance.json` records one row per frame:

| `label_source` | Meaning | Gate-eligible |
|---|---|---|
| `teacher:coco_yolov8n_640` | COCO YOLOv8n at 640 px, mapped to the four classes | no |
| `human:<reviewer>` | Reviewed through `import_detection_labels.py --confirm-reviewed` | yes |

This release ships teacher pre-labels only. They exist to exercise collection,
training and evaluation end to end; they are not ground truth, and
`eval_detection.py` reports `BLOCKED` while they are what validation measures.

## 4. Known limits

- **No `CONGESTED` support.** The harvester's scene label (`labels.traffic` in the
  sidecar) reaches `HEAVY` on 21 of the 996 labelled frames and never reaches
  `CONGESTED`. Severity calibration therefore cannot demonstrate CONGESTED recall on
  this set, and the gate's CONGESTED target is reported as unmet, not as zero.
- **Scene labels are not human either.** `labels.traffic` is derived by the stock
  detector's count thresholds, so comparing against it measures agreement with that
  heuristic.
- **Buses and trucks are rare.** 510 + 624 training boxes against 5,636 cars means
  the two large-vehicle classes will sit close to their 0.50 mAP50 target.
- **One viewpoint per camera.** Frames are fixed-mount; the model was never asked to
  recognise a road it has not trained on, and the serving policy keeps that true by
  answering `UNKNOWN` for cameras outside the calibrated allowlist.

## 5. Reproduce

```bash
make collect-detect-frames             # 14 cameras x 120 frames from the R2 archive
make build-detect-dataset              # grouped splits + dataset.yaml + frames_index.json
make prelabel-detect                   # COCO-640 teacher boxes with provenance
make train-detect                      # fine-tune yolov8n at 640 on the four classes
make export-detect                     # static [1,3,640,640] ONNX, verified
make eval-detect                       # gate report on the held-out split
make calibrate-detect-thresholds       # per-camera thresholds + isotonic confidence map
```

`calibrate-detect-thresholds` writes `data/cv_detect_v1/candidate_policy.yaml`, not
`configs/cv_camera_policy.yaml`: a calibration measured on teacher-labelled training
frames is evidence about the pipeline, not permission to serve it. `make eval-detect`
reads the candidate file; override `DETECT_POLICY` to score a different policy.

Promoting reviewed boxes replaces the teacher provenance in place:

```bash
make import-detect-labels DETECT_REVIEW_DIR=review/round-1 DETECT_REVIEWER=nv-a
make eval-detect
```

Scaffolding a review round (Issue #658): `make prepare-review-round
REVIEW_ROUND=review/round-1` materialises `review/<round>/` with the val and
test images (symlinked), the teacher pre-labels as the starting point, and
per-round review instructions. The reviewer corrects or confirms every label
file with any YOLO-format tool; an empty file is an explicit background-frame
declaration. The tool records no provenance — only the import step above, run
for a named human reviewer, moves a frame to `human:<reviewer>`. Round
directories are gitignored; the reviewed labels travel out-of-band and enter
the repository through the import step.

## 6. Gate status

**BLOCKED.** See [`docs/reports/cv_p4_gate.md`](reports/cv_p4_gate.md). The allowlist in
`configs/cv_camera_policy.yaml` is empty until that report reads `PASS`, which keeps
every camera on `UNKNOWN` rather than lending it thresholds calibrated on a road it
was never measured on.

What the pipeline can show today, against teacher labels only:

| Metric | val (323 frames) | test (352 frames) | Target |
|---|---|---|---|
| motorcycle AP50 | 0.773 | 0.789 | >= 0.65 |
| car AP50 | 0.883 | 0.863 | >= 0.65 |
| bus AP50 | 0.613 | 0.609 | >= 0.50 |
| truck AP50 | 0.595 | 0.623 | >= 0.50 |
| severity macro F1, served slice | 0.138 | 0.182 | >= 0.60 |
| severity macro F1, permissive slice | 0.381 | 0.554 | >= 0.60 |
| calibrated ECE | 0.128 | 0.101 | <= 0.10 |
| CONGESTED recall | n/a | n/a | >= 0.60 |

Two separate things keep this from being an acceptance result:

1. **The labels are not human.** Every validation and test box came from the COCO
   teacher, so the detection table measures how well the student imitates the
   teacher. Only `import_detection_labels.py --confirm-reviewed` changes that.
2. **Most cameras are refused by the policy.** `candidate_policy.yaml` (built from
   the training split, not committed as a serving policy) allowlists 5 of 14
   cameras; the other 9 answer `UNKNOWN`, which the served slice scores as a miss.
   The permissive slice shows the same detector at 0.381 on val, still short of the
   0.60 target, so per-camera thresholds alone will not close the gap.

The confidence calibration is real and portable: `calibrate_camera_thresholds.py`
fits an isotonic map from mean detection score to P(severity correct) on the training
split, and the engine applies the same map (served ECE falls from 0.161 raw to 0.128
calibrated on val). It is only admissible once the severity truth itself is human.

CONGESTED has zero support in both splits: the harvester never emitted a CONGESTED
scene label on these 996 labelled frames, so the recall target is undefined, and the
gate reports it unmet rather than passing it silently.
