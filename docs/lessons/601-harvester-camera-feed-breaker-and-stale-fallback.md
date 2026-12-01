# Lesson 601: Per-Camera Feed Breakers and Bounded Stale Fallbacks

## Context

Issue #601 (project item `PVTI_lADOEjiUt84BppzQzhKCp0I`), branch
`fix-harvester-timeouts`. Bursts of
`feed unavailable, degrading camera to unknown` appeared whenever
`giaothong.hochiminhcity.gov.vn/render/ImageHandler.ashx` slowed, even with
`SNAPSHOT_FETCH_TIMEOUT_SECONDS=10`.

## Root causes

1. **One slow camera could occupy a bounded worker slot for the whole fetch
   budget, and the fetch budget was spent more than once.** The harvester had no
   retry policy at all, while the Hot Set scheduler re-issued a full snapshot
   request every cycle for a feed that had already failed.
2. **Failure state was global and immediate.** The Hot Set scheduler had a
   shared engine breaker, but no per-camera feed breaker, so a dead camera was
   retried forever and each failure overwrote its last good verdict with
   `UNKNOWN`. The harvester likewise had no per-camera suppression.
3. **A failed fetch destroyed usable recent state.** Nothing reused the last
   good frame or verdict for a bounded window, so a single slow poll became an
   immediate `UNKNOWN`.
4. **Feed loss was invisible in aggregate.** Per-camera warnings existed, but
   there was no per-slot degraded counter, metric, or structured run summary an
   audit could use to measure feed loss.

## Fixes

### Harvester (`internal/harvester`)

- `fetchSnapshot` performs at most two attempts inside one shared per-camera
  budget. A transient error gets one retry after capped random jitter; a request
  that consumes the budget (`context.DeadlineExceeded`) is never retried, so a
  slow camera fails instead of slowing the slot.
- A persistent per-camera breaker (3 consecutive failures, 2-minute cooldown,
  one half-open probe) is checked before acquiring a semaphore slot.
- `staleFrameCache` retains the last validated frame per camera for 15 minutes.
  A failed fetch inside that bound is classified as a stale fallback (no fresh
  frame, no re-upload); outside it, as unknown. The cached frame is never
  uploaded again under a new timestamp, which would pollute ground truth.
- `HarvestCamerasReport` returns the breakdown and feeds it into `RunRecord`,
  `RunTotals`, cumulative `PipelineStats`, Prometheus gauges, and one structured
  log line per run.

### Hot Set scheduler (`internal/hotset`)

- A per-camera feed breaker (3 failures, 2-minute cooldown, single half-open
  probe) parks a dead feed instead of spending a 10-second analyzer timeout each
  cycle. Engine errors still advance only the shared engine breaker.
- `verdictStaleCache` retains the last positive verdict per camera. A feed
  failure or an open per-camera breaker serves it with `Stale=true` and source
  `stale_fallback` / `camera_breaker` while inside the 5-minute bound; outside
  the bound the camera degrades to `UNKNOWN` as before.
- Degraded verdicts are never stored in the cache, so an `UNKNOWN` cannot
  resurrect itself indefinitely.
- The watchdog still observes a feed failure on every breaker skip, so the
  five-minute dropout alert keeps firing for a parked camera.
- `SchedulerStats`, `LastCycle`, one per-cycle log summary, and Prometheus
  gauges expose breaker skips, stale fallbacks, and unknown fallbacks.

## Invariants worth keeping

- **Retry only inside the budget that already exists.** Retrying a request that
  consumed its deadline doubles slot occupancy for no benefit.
- **A failed feed must not overwrite usable recent state.** Serve the last good
  verdict as stale until a bound expires, then degrade to `UNKNOWN`.
- **Never reuse stale data as fresh ground truth.** Stale reuse is status-only;
  uploading it as a new sample corrupts the dataset.
- **Failure masking must not silence liveness.** A breaker skip is still
  evidence the feed is down; the watchdog must keep counting.
- **Per-camera state must stay per-camera.** The engine breaker remains shared;
  camera feed breakers are keyed by camera.
- **Every suppression needs a counter.** An unseen parked camera is
  indistinguishable from a healthy one in aggregate metrics.
- **Every granted half-open probe must be resolved.** If the probe's outcome is
  not feed evidence (storage, schema, or engine failure), release the in-flight
  marker. Leaving it set keeps the breaker `HALF_OPEN` forever and parks a
  camera whose feed is alive.

## Verification

- `go test ./internal/harvester/... ./internal/hotset/...` covers slow bursts,
  retry budgeting, breaker open/half-open/reset, stale bound expiry, and counter
  accuracy.
- `go test ./cmd/server -run TestHotSet24hCoverageAndOperationalAlerting`
  replays the 24-hour 59-camera simulation with the simulated per-camera breaker
  clock, preserving the 95% coverage floor and the five dropout alerts.
- `go test ./...`, `go vet ./...`, and `gofmt` are run before committing.
