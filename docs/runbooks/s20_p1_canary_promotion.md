# S20-P1 Runbook B — Evidence PR & Canary Promotion (maintainer)

Audience: maintainer. Issue: [#581](https://github.com/529-studio/projectKV/issues/581)
(S20-P1, Track 2). Companion operator runbook:
[s20_p1_staging_soak.md](s20_p1_staging_soak.md). Time budget: about 30 minutes
of active work, plus CI time and the image build/redeploy wait after promotion.

Promotion is a maintainer decision. `giangdq` holds the maintainer role as well, so the
"operator hands over and stops" split does not apply: judge your own artifacts against
§1-§2 anyway, and leave only the merge of your evidence PR to the other write-access
account, `@thdat-vu` (Rule 5).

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
python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_staging_verification_final.json --strict
python3 tools/ci/check_evidence_integrity.py --file docs/reports/s20_p1_staging_failover_drill.json --strict
python3 tools/docs/docs_lint.py

# Informational, expected non-zero: compare against the count you recorded on dev
# before the window instead of demanding exit 0.
python3 tools/ci/check_evidence_integrity.py --verify-all --strict > /tmp/verify_all.txt 2>&1
echo "exit=$?"; grep -c '^\s*\[' /tmp/verify_all.txt
```

- **The two per-file `--strict` runs must exit 0.** This is the gate on the new
  evidence; there is no waiving it.
- **`docs_lint.py` must report 0 new and 0 stale** (its baseline count is allowed
  to grow only if the human approves).
- **`--verify-all --strict` is known to exit 1.** It re-judges every historical
  artifact, including Sprint 10 files that predate the current rules; on `dev` at
  the time of writing it prints 16 violations and exits 1. Record that count
  before the window (`--verify-all --strict` on `dev`), then require the same
  count after: any new violation belongs to this PR and blocks it. Do not edit
  Sprint 10 artifacts from an evidence branch, and do not put a failing command
  in the PR body as if it passed.

## 3. Final evidence PR

- One PR containing the Runbook A artifacts (if not already merged), targeting
  `dev`, description starting with `Refs #581` (preparatory PR; the final
  promotion PR carries `Close #581` after AC4/AC5 are complete). Do not use
  `Close #581` here: the default branch is `dev`, so merging it would
  auto-close #581 before promotion and rollback evidence exist.
- Request review from `@thdat-vu` and do not self-merge; never push directly to
  `dev`/`main`. An agent must not merge it either.
- The PR body lists the artifacts, the deployment SHA under test and the real
  gate outputs.

## 4. Promote `dev` -> `main`

- Merge the reviewed PR to `dev` first; promotion to `main` is a separate,
  explicit maintainer action (PR `dev -> main` or the fast-forward the repo's
  workflow defines).
- Pushing `main` triggers the build and republish of backend/frontend/model
  images (`:<sha>` and `:latest`), but the `deploy` job condition only runs on
  `dev` pushes or `workflow_dispatch`. A `main` push does **not** redeploy stack
  14, and no workflow deploys the CV engine to `<cv-engine-host>`.
- After the merge, run `workflow_dispatch` on `main` (or perform an explicit
  Portainer redeploy of stack 14) so `BE_IMAGE_TAG`/`FE_IMAGE_TAG` move to the
  promoted SHA, then transfer `projectkv-model:<main-sha>` to `<cv-engine-host>`
  and recreate `warded-model` with the canonical flags from the private
  infrastructure `cv-engine-host` runbook.
- Confirm the new deployment SHA and image digests on both hosts before
  proceeding; do not verify against the old deployment.

## 5. Post-promotion verification

Re-run the probe from Runbook A §3 against the promoted deployment and store a
fresh artifact:

Run this from the same repo checkout and container-on-network setup as Runbook A §3;
the host shell cannot resolve `warded-backend`:

```bash
NET=$(docker inspect -f \
  '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}' warded-backend)
export METRICS_BEARER_TOKEN=...  # only when APP_ENV=production; from the secret store
probe() {
  docker run --rm --network "$NET" \
    --add-host "cv-engine:<cv-tailnet-ip>" \
    -v "$PWD":/work -w /work --user "$(id -u):$(id -g)" \
    -e METRICS_BEARER_TOKEN \
    python:3.11-slim python3 tools/ops/verify_release_readiness.py "$@"
}
CONCURRENCY=2   # use the same concurrency recorded for the pre-promotion window
probe --environment staging \
  --backend-url http://warded-backend:3000 \
  --cv-url http://cv-engine:8000 \
  --concurrency "$CONCURRENCY" --requests 30 \
  --output-json docs/reports/s20_p1_staging_verification_post_promotion.json
```

Compare against the pre-promotion final artifact: same environment, `ready`
verdict, success ratio >= threshold, p95 < 250 ms, `model_loaded=true`. If the
post-promotion run is `not_ready`, treat it as a rollback signal, not a soak
fluke — see Section 6.

## 6. Rollback

- Mechanism: redeploy the previous known-good image tag on the affected host;
  the promoted tag stays published, nothing is deleted.
- Record the previous known-good deployment before promotion (baseline on
  2026-12-15; update at execution time): `BE_IMAGE_TAG=fb0d95de0f43bacb09f012313ba02064f92d2880`,
  `FE_IMAGE_TAG=68365f4c03b3d332cec87d74ffa6fc010b76e058`, CV image
  `ghcr.io/529-studio/projectkv-model:9daf0e57055031f387c74252688e48ddfc6f7e0c`.
- Steps: set `BE_IMAGE_TAG`/`FE_IMAGE_TAG` in Portainer stack 14 back to the
  recorded tags (or dispatch with the previous SHA) and redeploy; on
  `<cv-engine-host>` recreate `warded-model` from the previous image tag/digest with
  the same canonical flags. Confirm `/health` and re-run the probe after rollback.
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
