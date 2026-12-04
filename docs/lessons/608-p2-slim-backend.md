# 608 P2 — Slim backend: severity-only Hot Set contract

## Context

P1 reduced the CV engine to one ONNX Runtime CPU path emitting `/predict` v2:
`traffic_severity`, `confidence`, counts, and quality flags. The Go backend still
carried the superseded layers: a PCU calculator, directional regions, physical
depth/hazard pass-through, a forecast package, and a history table built around
saturation index.

## Decision

The backend now consumes exactly the engine contract and persists exactly what
the engine measured.

- `hotset.Verdict` carries `CameraID`, `Severity`, `FloodSeverity` (VLM only),
  `Confidence`, `Source`, `ObservedAt`, `Stale`, `Timestamp`, `RawFrame`.
- `cvclient` POSTs raw JPEG bytes, never multipart regions, and never re-maps
  severity through PCU. The engine's label is authoritative.
- `forecast` package, route registration, reloader job, adapters, and
  `ENABLE_FORECAST` were deleted.
- `store.Verdict` no longer has depth/hazard fields. `camera_verdicts` writes only
  severity/confidence/source/timestamps; historical columns are untouched.
- A new `hotset_verdict_history_v2` table stores
  `(camera_id, observed_at, severity, confidence, source)`. The old directional
  table remains read-only for history.
- `flood_verdict_history` writes severity only. Depth/hazard columns stay as
  historical NULLs.
- Corridor status, route summaries, commute evaluation, and notifications no
  longer emit `flood_depth_cm`, `flood_hazard_level`, `max_depth_cm`,
  `saturation_index`, or `pcu_total`. Passability is severity-based:
  `FLOODED_DEEP` => IMPASSABLE, `FLOODED_SHALLOW` or HEAVY/CONGESTED => CAUTION,
  otherwise PASSABLE when a fresh verdict exists.
- Vehicle clearance profiles were removed with the depth signal they depended on.
- `/health` reports the engine `backend` (`ort`) instead of the retired
  `openvino_available` flag.

## Consequences

- Removing forecast is intentional: it had no trustworthy input series. Revisit
  only after 30 days of clean severity history. The refit toolchain, CI job, and
  deploy units were removed separately in #617 when it became clear the producer
  had outlived its consumer.
- Removing depth/hazard is a safety decision: a null is preferable to a
  fabricated centimetre reading.
- The honest history table starts empty; the old table is preserved so prior
  investigative data is not destroyed.
- P3 must remove the web surfaces that still read depth, hazard, and forecast
  payloads.

## Verification

- Go: `go vet ./...`, `go test ./...` (all packages) green.
- Swagger regenerated with `make swagger`; forecast/PCU/depth definitions gone.
- Staging redeploy verified live `/predict`, `/health`, backend `/health`, and UI.
