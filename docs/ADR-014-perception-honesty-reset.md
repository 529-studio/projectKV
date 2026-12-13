# ADR-014: Perception Honesty Reset — One Detector, One Contract, Evidence-Gated Rollout

**Status:** Accepted
**Date:** 2026-12-12
**Governing Issue:** [#608](https://github.com/529-studio/projectKV/issues/608) (P0–P5)
**Authors:** ProjectKV Engineering & Architecture Team
**Supersedes:** ADR-009 (both records: self-hosted flood segmentation and directional PCU), and the perception-scope decisions of ADR-012 and ADR-013.
**Related:** [`docs/cv-detection-dataset-v1.md`](cv-detection-dataset-v1.md), [`docs/reports/cv_p4_gate.md`](reports/cv_p4_gate.md), [`docs/GO_BACKEND_ARCHITECTURE.md`](GO_BACKEND_ARCHITECTURE.md)

---

## Navigation Aid

1. [Context](#1-context)
2. [Decision](#2-decision)
3. [Serving contract](#3-serving-contract)
4. [Evidence gate and rollout](#4-evidence-gate-and-rollout)
5. [Consequences](#5-consequences)
6. [What this ADR does not decide](#6-what-this-adr-does-not-decide)

---

## 1. Context

The perception stack had accumulated layers that neither the deployed model nor
the input data could support: a six-class segmentation head, monocular depth
estimation, physical hazard bands, directional PCU capacity, an INT8/OpenVINO/CUDA
runtime matrix, and a congestion forecast built on the resulting Saturation Index.

The evidence against keeping those layers was empirical, not theoretical:

| Evidence | Measurement |
|---|---|
| `docs/reports/eval_report_d6_real.md` | Traffic Macro F1 0.206; CONGESTED F1 0.024; flood false-negative rate 100% (120/120) |
| `docs/reports/seg_eval_v3.md` | Segmentation head reinitialised and untrained; dataset held 0 real frames |
| `docs/reports/cv_detection_error_audit.md` | No-NMS duplicate counting 2.7x–4.7x; dense queues lost at 320 px |
| `services/cv-engine/server.py` (pre-#608) | Zero detections defaulted to `traffic_severity = "CLEAR"` with confidence 0.88 |

The result was unsafe in both directions: a blind frame could render as CLEAR,
and a depth or forecast number could be published without a perception source
that measured it. Issue #608 resets the layer to the smallest scope the data can
defend.

## 2. Decision

1. **One runtime: ONNX Runtime CPU.** OpenVINO, CUDA, INT8 and the edge compose
   path are removed from the serving contract. Training remains off-box.
2. **One model: YOLOv8n detect at 640 px, fine-tuned on Vietnamese camera
   frames.** The stock COCO graph remains the deployed default until the
   evidence gate in §4 passes; the P4 weights are built and exported but are not
   promoted by this ADR.
3. **One taxonomy in a fixed order: `motorcycle`, `car`, `bus`, `truck`.** The
   ordered list is the contract shared by dataset generation, training, export
   and serving. A permuted taxonomy is a rejection, not a silent remap.
4. **One output: traffic severity, vehicle counts, confidence and quality
   flags**, with `UNKNOWN` when evidence is insufficient. Zero detections,
   blackout, blur beyond the quality gate, a shed request or an unlisted camera
   are `UNKNOWN`, never `CLEAR`.
5. **Retire monocular depth, hazard bands, directional capacity, PCU/Saturation
   Index and congestion forecast.** No code path may emit `flood_depth_cm`,
   `flood_hazard_level`, `saturation_index`, `pcu_total`, `directions` or a
   forecast from the CV pipeline.
6. **Keep independent signals:** weather, tide, user flood reports, on-demand
   VLM flood verification for chokepoints, camera catalog/culling, feed breakers
   and stale fallback. Flood severity is measured by the VLM or reported by a
   human; it is never inferred from the object detector.
7. **Rollout is allowlist-based.** A configured camera policy serves only the
   cameras it lists, each with its own calibrated thresholds. A camera outside
   the allowlist answers `UNKNOWN`. An unconfigured policy is a development
   state, is reported in health and logs, and does not silently stand in for the
   P4 allowlist.

## 3. Serving contract

`POST /predict` v2 returns `schema_version`, `model`, `policy_version`,
`input_resolution`, `latency_ms`, `status`, `traffic_severity`, `confidence`,
`vehicles_detected`, `vehicle_counts` and `quality`. A rejection or shed response
carries `X-CV-Reject-Reason` so the Go client can distinguish standby, policy
refusal and load shedding from an honest measurement.

The Go backend keeps `CameraID`, `Severity`, `FloodSeverity` (VLM only),
`Confidence`, `Source`, `ObservedAt`, `Stale`, `Timestamp` and `RawFrame`. History
is written to `hotset_verdict_history_v2` as `(camera_id, severity, confidence,
source, observed_at)`. `UNKNOWN` observations are not persisted as traffic
history, so an outage cannot become a fabricated "clear road" series.

## 4. Evidence gate and rollout

The P4 gate is a function of metrics **and** provenance:

- Detection: motorcycle/car AP50 >= 0.65; bus/truck AP50 >= 0.50.
- Severity: macro F1 >= 0.60; CONGESTED recall >= 0.60; ECE <= 0.10.
- Provenance: validation and test labels must be `human:*`. Teacher pre-labels
  (`teacher:coco_yolov8n_640`) produce `BLOCKED`, not `PASS` and not `FAIL`.
- Coverage: every image in a split must have a label file and a provenance entry;
  a partially labelled split cannot pass.

At the time of this ADR the gate is **BLOCKED**: labels are teacher pre-labels,
severity macro F1 is 0.138, ECE is 0.128, CONGESTED has zero support, and
`configs/cv_camera_policy.yaml` intentionally lists no cameras. Merging the code
keeps the pipeline maintainable; it is not a promotion.

Promotion order:

1. Human review of the validation and test boxes, imported with
   `import_detection_labels.py --confirm-reviewed`.
2. Additional CONGESTED support, because a class with zero support cannot
   demonstrate recall.
3. Per-camera calibration on the **train** split only, written to a candidate
   policy; promotion to `configs/cv_camera_policy.yaml` requires a passing gate.
4. Shadow/canary on calibrated cameras, then a wider allowlist. Rollback is
   removing the camera from the allowlist, which returns it to `UNKNOWN`.

## 5. Consequences

- Many `UNKNOWN` states are expected and preferable to a false CLEAR. The UI
  must render "not measured" rather than a green road.
- The removal of forecast, depth and hazard eliminates product surfaces. They
  may be revisited only after at least 30 days of clean, human-reviewed severity
  history; they are not "reference" features in the meantime.
- The stock COCO graph remains the default serving model. Documentation and
  compose files must say so explicitly until a gate PASS changes it.
- The P4 evaluation and calibration tools are release evidence: they must
  derive provenance from the dataset instead of stamping it, refuse to fit on
  validation data, and refuse an unordered taxonomy.

## 6. What this ADR does not decide

- It does not choose the next detector architecture or training recipe.
- It does not promise a date for the P4 gate to pass.
- It does not remove the historical reports and spikes that measured the retired
  layers; they remain as evidence of why the reset happened.
