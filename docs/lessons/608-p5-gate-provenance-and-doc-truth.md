# 608 P5 — A Gate That Stamps Provenance Can Pass Anything

## Context

Issue #608 P4 merged the four-class detector pipeline while the gate was
`BLOCKED` on teacher pre-labels. That was the honest outcome: the pipeline ran
end to end, but nobody had drawn human boxes, so the numbers could not sign a
release. P5 then audited the code that *decides* that status, and the living
documentation around it, before writing more docs.

Two defects surfaced that unit tests had not caught.

## Root cause 1 — provenance was a constant, not a measurement

`tools/eval/eval_detection.py` wrote `fit_source: live_history` and
`data_provenance.source: r2_archive` unconditionally. The dataset builder already
recorded a per-frame `source`, but the evaluator never read it. A fixture
directory passed as `--dataset` would therefore produce a report that claimed
live archive provenance, and `tools/ci/check_evidence_integrity.py` would accept
it because the string was exactly the one it requires.

The same shape appeared twice more:

- **Severity truth.** `severity_slice()` compared predictions with
  `entry["harvester_traffic"]`, which the harvester derives from the stock
  detector's own count thresholds. Human box review would not change that source,
  so macro F1, CONGESTED recall and ECE could be reported as model quality while
  measuring agreement with a heuristic.
- **Taxonomy.** Training accepted `names` if each expected class appeared
  anywhere in the string, while serving mapped rows 4..7 to fixed class names.
  A permuted `dataset.yaml` trained swapped classes and the engine labelled them
  silently.

A gate is only as strong as the fields it trusts. If the evaluator stamps a
provenance string, the gate is checking the stamp, not the data.

## Root cause 2 — living docs and historical records were the same pile

P0–P3 deleted the segmentation head, monocular depth, PCU, OpenVINO/CUDA/INT8 and
the forecast pipeline. P4 extended `server.py` to 1,592 lines. Yet the onboarding
and interview docs still described PCU hysteresis, a segmentation depth gauge, a
1,437-line engine and an INT8 upgrade path; a runbook documented a SAM toolchain
whose directory no longer existed.

The failure was not "someone forgot to edit a file". It was that a historical
decision record, an operational runbook and a current onboarding guide had no
visible status, so a reader could not tell which one described the system today.
Deleting the stale files would also have broken links from sprint records that
are legitimately historical.

## Guardrail

- **Derive provenance; never stamp it.** An evidence artifact must read the
  source from the data it evaluated and refuse to emit a stronger claim than the
  data supports. Missing provenance is a gate failure, not a default.
- **A gate is a function of metrics and provenance, not metrics alone.** Box
  provenance and severity-truth provenance are separate inputs. Human boxes do
  not make an auto-derived severity label human.
- **One ordered taxonomy.** The class list is a list, not a set. Compare it
  exactly, in order, at dataset build, training, export and serving.
- **Give every document a status.** A superseded decision says
  `Status: Superseded by ADR-0NN` and names its successor; a retired runbook says
  so at the top and keeps its commands as a record; a current guide describes
  only what the tree does today.
- **Enumerate, do not sample.** Evaluate every image in a split and require a
  label file and a provenance row for each, so a partially labelled split cannot
  pass by omission.
