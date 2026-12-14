# S20-P1 Runbook B — Evidence PR & Canary Promotion (maintainer)

Audience: maintainer. Issue: [#581](https://github.com/529-studio/projectKV/issues/581)
(S20-P1, Track 2). Companion operator runbook:
[s20_p1_staging_soak.md](s20_p1_staging_soak.md). Time budget: about 30 minutes
of active work, plus CI time and the image build/redeploy wait after promotion.

Promotion is a maintainer decision. The operator hands over the artifacts from
Runbook A and stops; the maintainer judges them, owns the evidence PR and owns
the `dev -> main` promotion.

## 1. Entry conditions

All of the following must hold before starting:

- The operator's evidence PR (Runbook A artifacts: staging readiness JSON,
  failover drill JSON, backup/restore outputs, resource samples) is ready to
  merge or already merged into `dev`.
- CI is green on `dev` (unit suites, docs-lint, evidence integrity).
- The soak artifact is `ready` with the full window intact.
- Backup restore integrity passed and the failover drill passed.

If any entry condition is missing, stop here; nothing below can compensate.

## 2. Strict gates

```bash
python3 tools/ci/check_evidence_integrity.py --verify-all --strict
python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_staging_verification_final.json --strict
python3 tools/docs/docs_lint.py
```

All three must exit 0. Known wrinkle: `--verify-all --strict` flags older
baseline-grandfathered Sprint 10 artifacts. That is pre-existing Sprint 10
cleanup, not a #581 defect; it may be waived by the maintainer with the
baseline file referenced in the PR description. Everything else must be clean.

## 3. Final evidence PR

- One PR containing the Runbook A artifacts (if not already merged), targeting
  `dev`, description starting with `Close #581` (Rule 9).
- Request review; do not self-merge and never push directly to `dev`/`main`.
- The PR body lists the artifacts, the deployment SHA under test and the real
  gate outputs.

## 4. Promote `dev` -> `main`

- Merge the reviewed PR to `dev` first; promotion to `main` is a separate,
  explicit maintainer action (PR `dev -> main` or the fast-forward the repo's
  workflow defines).
- Tagging and image publishing follow the existing workflow
  (`.github/workflows/docker-publish.yml`): `main` triggers a rebuild and
  republish of the images. Wait for the build to finish and the staging
  deployment to pick up the new images before verifying — do not verify against
  the old deployment.
- Confirm the new deployment SHA before proceeding.

## 5. Post-promotion verification

Re-run the probe from Runbook A §3 against the promoted deployment and store a
fresh artifact:

```bash
export METRICS_BEARER_TOKEN=...  # from the secret store
python3 tools/ops/verify_release_readiness.py --environment staging \
  --backend-url http://warded-backend:3000 \
  --cv-url http://<cv-engine-host>:8000 \
  --concurrency 10 --requests 30 \
  --output-json docs/reports/s20_p1_staging_verification_post_promotion.json
```

Compare against the pre-promotion final artifact: same environment, `ready`
verdict, success ratio >= threshold, p95 < 250 ms, `model_loaded=true`. If the
post-promotion run is `not_ready`, treat it as a rollback signal, not a soak
fluke — see Section 6.

## 6. Rollback

- Mechanism: redeploy the previous known-good image tag on the affected host;
  the promoted tag stays published, nothing is deleted.
- Criteria for rolling back: post-promotion probe `not_ready`, error ratio above
  the SLO, restore/drill regression, or any data-loss signal from the backup
  path.
- Decision owner: the maintainer who promoted. The operator reports the failure
  and the artifacts; the maintainer calls the rollback, then the failure is
  filed on #581 with the post-promotion artifact attached.

## 7. Notes

- The canary step (and any promotion) is the maintainer's decision. An operator
  with host access still does not promote on their own.
- The observability stack (Prometheus/Grafana) was descoped from #581 for host
  resource reasons; no dashboard or screenshot gate applies to this promotion.
- This promotion is a canary of the release evidence, not the P4 camera-policy
  gate: `CV_CAMERA_POLICY` stays unset and ADR-014 §4 remains BLOCKED.
