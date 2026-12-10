# CV Detector Gate Report (#608 P4)

- **Generated At**: `2026-12-10T09:37:35.987024+00:00`
- **Weights**: `models/cv_detect_vn_640.pt` (SHA-256 `5f36a43c9397f8f2ec22ef02da627a2c82621a3aa8cee6942dc6c5f9fe1d617c`)
- **Split**: `val` (323 frames, 14 cameras)
- **Label provenance**: {'teacher:coco_yolov8n_640': 323}
- **Gate status**: **BLOCKED** — validation/test labels are not human-verified: teacher:coco_yolov8n_640

## 1. Detection Quality

| Class | AP50 | AP50-95 | GT boxes | Target AP50 | Met |
|---|---|---|---|---|---|
| motorcycle | 0.773 | 0.517 | 566 | 0.65 | yes |
| car | 0.883 | 0.728 | 1707 | 0.65 | yes |
| bus | 0.613 | 0.486 | 131 | 0.50 | yes |
| truck | 0.595 | 0.450 | 144 | 0.50 | yes |

Mean AP50: **0.716**; mean AP50-95: **0.545**.

## 2. Scene Severity (count-derived vs harvester label)

| Metric | Value | Target | Met |
|---|---|---|---|
| Macro F1 | 0.138 | 0.60 | no |
| CONGESTED recall | n/a | 0.60 | no |
| ECE (calibrated) | 0.128 | 0.10 | no |
| ECE (raw detection score) | 0.161 | 0.10 | - |
| Frames with a harvester label | 179 | - | - |
| Frames refused (UNKNOWN prediction) | 137 | - | - |
| Frames with unknown harvester label | 144 | - | - |

The gate reads the served slice: with a loaded policy, a camera outside the allowlist answers UNKNOWN, and this table scores it as a miss. The same frames scored with default thresholds for every camera are listed below as the permissive counterfactual.

> The scene-severity truth comes from the auto-harvester, which derives it from the same stock detector. This table measures agreement with that heuristic, not agreement with a human observer.

### Permissive slice (all cameras on default or listed thresholds)

Macro F1 0.381, CONGESTED recall n/a, ECE 0.060.

### Per-class severity

| Class | Precision | Recall | F1 | Support |
|---|---|---|---|---|
| CLEAR | 0.850 | 0.117 | 0.206 | 145 |
| MODERATE | 0.533 | 0.258 | 0.348 | 31 |
| HEAVY | 0.000 | 0.000 | 0.000 | 3 |
| CONGESTED | 0.000 | n/a | 0.000 | 0 |

CONGESTED recall is undefined on this split: no frame carries a CONGESTED harvester label, so the target cannot be demonstrated either way. It is reported as unmet, never as satisfied.

## 3. Per-camera AP50

| Camera | Frames | AP50 | AP50-95 |
|---|---|---|---|
| `56de42f611f398ec0c48127d` | 41 | 0.539 | 0.411 |
| `56de42f611f398ec0c481298` | 25 | 0.675 | 0.567 |
| `56de42f611f398ec0c481299` | 10 | 0.844 | 0.676 |
| `5822b5ededeb6c0012a2d66a` | 18 | 0.605 | 0.521 |
| `586e1d4ef9fab7001111b0a2` | 17 | 0.572 | 0.462 |
| `5874769eb807da0011e33cec` | 17 | 0.677 | 0.521 |
| `58af8b69bd82540010390c28` | 36 | 0.673 | 0.541 |
| `58af8d68bd82540010390c2e` | 33 | 0.691 | 0.523 |
| `58df4e22dc195800111e04bb` | 21 | 0.660 | 0.551 |
| `595f89323dcfc400106f28ee` | 9 | 0.692 | 0.571 |
| `5a606cd08576340017d06628` | 37 | 0.763 | 0.600 |
| `5d8cdbdc766c88001718896a` | 20 | 0.701 | 0.576 |
| `5deb576d1dc17d7c5515acf2` | 16 | 0.756 | 0.615 |
| `66b1c426779f74001867415e` | 23 | 0.530 | 0.379 |

## 4. Gate Decision

**BLOCKED** — validation/test labels are not human-verified: teacher:coco_yolov8n_640

The metric table above is pipeline evidence only. Accepting it as gate evidence would require replacing teacher pre-labels with human-reviewed boxes via `import_detection_labels.py --confirm-reviewed`, then re-running this evaluation.
