# Lesson 596: A Stopped Container Is Not a Gated Container

## Navigation Aid & Quick Reference

- **Domain**: Docker Compose profiles, Portainer stack redeploys, CI health gates.
- **Relevant Issue**: #596 (warded-model stopped on desk-srv-01 for HDD thermal remediation).
- **Key Files**:
  - `docker-compose.stg.yml` (`warded-model` profile)
  - `.github/workflows/docker-publish.yml` (staging redeploy and post-deploy health check)
  - `tools/ci/check_deploy_manifests.py` (`check_model_fallback_profile`)

---

## 1. Context

`warded-model` was stopped by hand on `desk-srv-01` because the host HDD was running at
60-63 C. The CV engine now runs on `desk-srv-04`, so the local container is only an
emergency fallback for a tailnet outage.

Stopping the container was not enough. It remained an unconditional service in
`docker-compose.stg.yml`, and the staging deploy job applied that file on every backend,
frontend, or model change. The next merge would have run `docker compose up` for the
stack and restarted the container on the same thermally constrained disk.

## 2. Root Cause

Two independent assumptions still treated the local container as part of staging:

1. The compose service had no `profiles:` key, so it was part of the default set.
2. The post-deploy check required `warded-backend`, `warded-frontend`, and
   `warded-model` to be running, which made the absence of the model a CI failure and
   encouraged re-enabling it just to turn the pipeline green.

A manual `docker stop` does not survive a stack update. Only a profile does.

## 3. Resolution

- `warded-model` is gated with `profiles: ["fallback"]`. Every ordinary stack update,
  including the Portainer PUT from CI, applies the file without a profile selection and
  therefore never creates or starts the service.
- `warded-backend` has no `depends_on` entry for `warded-model`; a dependency would
  start the fallback service implicitly.
- The deploy health check now requires exactly `warded-backend` and `warded-frontend`.
  It no longer waits for a container that must not exist on this host.
- `check_model_fallback_profile` enforces all three invariants, including a scan that
  fails the lint if the deploy workflow ever passes `--profile fallback`.

## 4. Guardrails

- Emergency failover no longer exists (removed 2026-12-09, see below). There is no
  operator command that starts a local engine; the only engine is on `desk-srv-04`.
- When a service moves off a host, remove it from that host's default compose set and
  from the host's health contract in the same change. A stopped container is not a
  deployment boundary.
- Any future CI step that intentionally starts the fallback profile must update this
  lesson and the manifest validator together, with an operational reason recorded in the
  pull request.

## 5. Superseded (2026-12-09)

The owner removed the fallback entirely. Rationale: on 2026-12-09 the `khaizr0`
host behind `desk-srv-04` lost mains power, `scheduler` paged once, and Warded
degraded every camera to `unknown` for ~31 minutes. That outcome was judged an
acceptable trade-off, and the local engine was deleted rather than kept gated:

- `warded-model` is gone from `docker-compose.stg.yml`; no `MODEL_*` variable
  remains in `.env.stg.example` or in the stack environment.
- `tools/ci/check_deploy_manifests.py` now enforces **absence**
  (`check_no_local_model`): the service, its variables, and any
  `--profile fallback` in CI fail the lint.
- The deploy workflow no longer writes `MODEL_IMAGE_TAG`; the model image is
  still built and published for `desk-srv-04`, which pulls its own tag.

Consequence, by decision: a power loss or tailnet failure on `desk-srv-04` is a
full CV outage. Recovery is "wait for the host", not "start a local engine".
