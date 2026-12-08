# Unbounded camera-view.db growth — root cause and fix plan

Date: 2026-12-08
Scope: read-only investigation of `/app/data/camera-view.db` on `desk-srv-01`
(container `warded-backup`, mounted by writer `warded-backend`). No writes, drops,
restarts, or deployments were performed.

## 1. Summary

The database file is 1,561,817,088 B (1.5618 GB). `PRAGMA page_count` reports 381,397
pages of 4096 B (the count includes frames still resident in the WAL, which is why it
exceeds the main file); `freelist_count = 0`, `auto_vacuum = 0`, `journal_mode = wal`.

Three tables hold effectively all of it:

| Family | Tables + indexes | Bytes | Share |
|---|---|---:|---:|
| `hotset_verdict_history` (v1, frozen 2026-12-03T16:17:08Z) | 1 table + 4 indexes | 1,016,827,904 | 65.1% |
| `flood_verdict_history` (frozen 2026-12-03T16:17:08Z) | 1 table + 3 indexes | 401,813,504 | 25.7% |
| `hotset_verdict_history_v2` (live, written since 2026-12-03T16:17:22Z) | 1 table + 2 indexes | 142,024,704 | 9.1% |
| Everything else (`camera_verdicts`, weather, subscriptions, schema) | — | ~1.15 MB | 0.1% |

Root cause, in four parts:

1. **The 1.42 GB of v1 + flood data is dead weight that nothing prunes.** Both tables
   stopped receiving writes at the `#608 P2` deploy (PR #613, merge commit `05b0625`;
   code commit `5c64151`, 2026-12-03T16:08:58+07:00 = 16:08:58Z). v1's last row is
   16:17:08Z, v2's first row 16:17:22Z, i.e. the writer switched tables across that
   restart. `startRetentionPurge` (`cmd/server/jobs.go`) only purges v2, so v1 and
   flood are frozen at their peak size forever.
2. **Continuing growth is v2 only:** 140,390 rows/day at 233.96 B/row (table + two
   indexes) ≈ 32.8 MB/day, of which ~7–11 MB/day survives gzip. That is exactly the
   observed backup growth (R2 archives: 265,199,729 B on 2026-12-02 → 335,302,801 B on
   2026-12-08; +70.1 MB in 6 days, recent slope +7.05 MB/day).
3. **30-day retention on v2 is too loose to be a real bound.** At the current rate v2
   converges to ~4.21 M rows / ~985 MB at day 30, taking the whole DB back to ~1.13 GB
   and each backup to ~242 MB (7-day chain ~1.70 GB) — i.e. dropping the legacy tables
   buys about one month before the chain climbs back near today's size.
4. **`flood_verdict_history` never contained flood observations.** Its label
   distribution is `CLEAR` 1,326,059 (97.3%) and `UNKNOWN` 36,121 (2.7%); there is not
   one `DRY`, `WET`, `FLOODED_SHALLOW`, or `FLOODED_DEEP` row. It is a copy of the
   pre-P2 ONNX traffic cycle (`cvengine.go` at `5c64151^` defaulted
   `FloodSeverity: hotset.SeverityUnknown` and passed through the engine's
   `flood_severity`), written by the hotset fan-out, not by the flood pipeline.

Recommendation: **Option A** — export daily aggregates, drop both retired tables
(migration `0017`), remove the dead flood writer, and tighten v2 retention to 14 days.
Projected result: DB 143.2 MB (or 603 MB at the 14-day v2 steady state), next backup
~30.7 MB (or ~129 MB), 7-day R2 chain ~215 MB (or ~906 MB).

Separately discovered, and independent of the size work: **the flood pipeline is
currently dead in production.** `loadFloodChokepoints` reads
`tools/eval/fixtures/flood_chokepoints.json` (`cmd/server/adapters.go:1079`), which the
image does not contain (Dockerfile copies only `cameras_all.json`,
`cameras_enriched.json`, `h3_hex_polygons.json`). Boot logs confirm:

```
[WARN] Failed to load authentic flood chokepoints from tools/eval/fixtures/flood_chokepoints.json:
       open tools/eval/fixtures/flood_chokepoints.json: no such file or directory
```

With an empty chokepoint list, `StartEnvironmentalTrigger` logs
`flood: active rain event detected, inspecting chokepoints` every minute and then
analyses zero cameras. No flood verification, no flood history, and no chokepoint alerts
can fire. This should be raised as its own P1 issue; it is not caused by, and is not
fixed by, the table drop.

## 2. Measured state (2026-12-08)

`dbstat`, `SUM(pgsize)` per object (source: 2026-12-08 measurement; row counts and
boundaries re-verified read-only in this investigation):

| Object | Bytes |
|---|---:|
| `hotset_verdict_history` | 385,306,624 |
| `uq_hotset_verdict_history_cam_dir_observed` | 197,816,320 |
| `idx_hotset_verdict_history_camera_recorded` | 194,633,728 |
| `idx_hotset_verdict_history_dir_observed` | 120,643,584 |
| `idx_hotset_verdict_history_observed` | 118,427,648 |
| `flood_verdict_history` | 164,052,992 |
| `uq_flood_verdict_history_camera_observed` | 91,099,136 |
| `idx_flood_verdict_history_camera_observed` | 91,099,136 |
| `idx_flood_verdict_history_observed` | 55,562,240 |
| `hotset_verdict_history_v2` | 71,196,672 |
| `uq_hotset_verdict_history_v2_camera_observed` | 43,585,536 |
| `idx_hotset_verdict_history_v2_observed` | 27,242,496 |

Row-level facts:

| Table | Rows | First day | Last row | Bytes/row incl. indexes |
|---|---:|---|---|---:|
| v1 | 2,957,776 | 2026-11-12 | 2026-12-03T16:17:08Z | 343.8 |
| flood | 1,362,180 | 2026-11-24 | 2026-12-03T16:17:08Z | 295.0 |
| v2 | 607,056 | 2026-12-03 | 2026-12-08T01:31Z | 234.0 |

v1 severity mix: `CLEAR` 2,795,996 / `MODERATE` 158,118 / `HEAVY` 3,424 /
`CONGESTED` 238. Daily v1 rows were ~140–165 k until the switch.

v2 recent daily rows: 12-04 141,081; 12-05 142,483; 12-06 138,065; 12-07 139,932
(mean 140,390). The 72 h coverage endpoint reports 420,397 observations across 83
cameras, consistent with the same rate.

Backup chain (R2 `homelab-backup/warded/`, measured via `rclone lsl`):

| Archive | Bytes |
|---|---:|
| warded-20261202.sqlite3.gz | 265,199,729 |
| warded-20261203.sqlite3.gz | 287,696,956 |
| warded-20261204.sqlite3.gz | 307,142,451 |
| warded-20261205.sqlite3.gz | 314,214,518 |
| warded-20261206.sqlite3.gz | 321,380,483 |
| warded-20261207.sqlite3.gz | 328,247,255 |
| warded-20261208.sqlite3.gz | 335,302,801 |
| **7-day total** | **2,159,184,193** |

Compression ratio 335,302,801 / 1,561,817,088 = **0.2147 (4.66:1)**. The backup uses
`VACUUM INTO` + `gzip` (`docker-compose.stg.yml`, `warded-backup`), so the *snapshot*
already excludes free pages: dropping tables shrinks the next backup even before the
live file is vacuumed.

## 3. Readers audit

Every reference to the two retired tables, classified by direction and liveness.

| Path | Direction | Live? | Notes |
|---|---|---|---|
| `services/go-server/internal/store/history_repo.go` | write | yes | v2 only |
| `services/go-server/internal/store/flood_history_repo.go` | write | wired, but no rows since 2026-12-03 | `INSERT` into flood; no reader |
| `services/go-server/cmd/server/adapters.go` (`initFloodPipeline`) | write | yes, dead in practice | requires non-empty chokepoints, which the image lacks |
| `services/go-server/cmd/server/jobs.go` (`buildHotsetOnVerdict`, fan-out 2c) | write | no | ONNX verdict has no `FloodSeverity` after P2, so the condition never holds |
| `services/go-server/internal/store/sqlite.go` (`CriticalTables`) | assertion | yes | requires `flood_verdict_history` to exist; no v1 assertion |
| `services/go-server/internal/store/constants.go` | constant | yes | `TableFloodVerdictHistory` |
| `tools/eval/ingest_proof_archive.py` | write + **schema create** | offline | recreates v1 and re-inserts its indexes if run |
| `tools/harvester/service.py` | read + write | offline (compose profile `harvester`, not running) | `SELECT … FROM hotset_verdict_history` for coverage, plus ingest |
| `tools/ci/check_evidence_integrity.py` | keyword only | n/a | matches the string in report metadata, not the DB |
| `docs/runbooks/sqlite_backup_restore.md:218` | operator query | manual | `SELECT MAX(observed_at) FROM hotset_verdict_history` |
| `docs/runbooks/staging_harvester_flywheel.md:35,147` | operator query | manual | claims a v1 30-day purge that does not exist in the server |
| `docs/GO_BACKEND_ARCHITECTURE.md` §5.1 | prose | n/a | already states v1 is not read or written |
| `docs/lessons/*`, `docs/reports/*`, ADR-012/013, `HANDOFF-s11.md` | historical prose | n/a | no executable reader |
| `tools/forecast/train_live_model.py` | — | **deleted** | removed by #617 (`d5aa0bd`); this was v1's last real reader |

**Conclusion: no live program reads either table.** The only remaining reads are two
offline tools (`tools/harvester` and the operator runbook), and
`tools/eval/ingest_proof_archive.py` is a writer that will happily resurrect v1.

## 4. Why the two legacy tables froze at the same instant

`#608 P2` (`5c64151`) changed three things at once:

* v1's writer was replaced by `VerdictHistoryRepo.Record` into `hotset_verdict_history_v2`
  (`internal/store/history_repo.go`), created by migration `0016`. v1 and its indexes
  were left in place deliberately as "read-only for investigation".
* `CVEngineAnalyzer` stopped emitting `FloodSeverity` at all (the current struct in
  `internal/cvclient/cvengine.go` has only `SchemaVersion/Status/TrafficSeverity/
  Confidence/Source`). Before P2 the same file set
  `FloodSeverity: hotset.SeverityUnknown` on the error path and passed
  `resp.FloodSeverity` (defaulting to `UNKNOWN`) on success. The hotset fan-out
  condition was `v.FloodSeverity != "" || v.FloodDepthCm != nil`, so **every ONNX
  cycle wrote one `flood_verdict_history` row containing a traffic label**. That is why
  its daily counts track v1 day for day (totals differ only because the table was
  created on 2026-11-24; on any shared day flood is marginally higher because fan-out 2c
  lacked the `RecordableObservation` gate) and why 97.3% of its labels are `CLEAR`.
* After P2, that fan-out condition is false (`v.FloodSeverity == ""`), so the hotset
  path no longer writes flood rows. The only remaining flood writer is the Gemini path
  in `initFloodPipeline`, whose camera list is empty because the fixture is not in the
  image. Two independent reasons, both in the same deploy, produced the hard stop at
  16:17:08Z.

Is the flood path "gated off"? Not by configuration: `ANALYZER=onnx`,
`CLOUD_VISION_API_KEY` is set, and boot logs show
`[INIT] Flood service initialized with Gemini Cloud Vision analyzer`. It is gated off by
a missing file in the image. The `rain_mm = 0 / wmo_code = 51` trigger fires every
minute, so the loop runs; it simply has nothing to iterate over.

## 5. Projections

Assumes the measured 4.66:1 gzip ratio and 233.96 B/row for v2.

| Scenario | DB bytes | Next backup (gzip) | 7-day R2 chain |
|---|---:|---:|---:|
| Today | 1,561,817,088 | 335.3 MB | 2.159 GB |
| Option B: drop 4 non-unique indexes only | 1,072,549,888 | 230.3 MB | 1.612 GB |
| Option B+: also drop the duplicate flood index | 981,450,752 | 210.7 MB | 1.475 GB |
| Option A: drop both tables (immediate) | 143,175,680 | 30.7 MB | 215.2 MB |
| Option A + v2 30-day steady state (~2027-01-02) | ~1,128.6 MB | ~242 MB | ~1.70 GB |
| Option A + v2 14-day steady state | ~603.0 MB | ~129 MB | ~906 MB |
| Option A + v2 7-day steady state | ~373.3 MB | ~80 MB | ~561 MB |

Option A removes 1,418,641,408 B (90.8%). The live file does **not** shrink from a
`DROP` alone (`auto_vacuum = 0`): the pages move to the freelist and are reused by v2,
which is why the DB stays at 1.56 GB until `VACUUM`. The backup shrinks regardless,
because `warded-backup` copies with `VACUUM INTO`.

## 6. Option A — recommended

Steps in order, each verifiable on its own.

### 6.1 Pre-flight evidence export (before any drop)

Daily aggregates preserve the investigation value of ~4.3 M rows in a few thousand
rows. Run against the live DB with the read-only URI, write CSV on the host, gzip, and
upload to `r2:homelab-backup/warded-forensics/2026-12-08/`:

```sh
docker exec -i warded-backup sqlite3 -header -csv \
  "file:/app/data/camera-view.db?mode=ro" <<'SQL' | gzip > /tmp/v1_daily.csv.gz
SELECT camera_id, substr(observed_at,1,10) AS day, direction, severity,
       COUNT(*) AS n, ROUND(AVG(confidence),4) AS avg_conf,
       ROUND(AVG(pcu_total),3) AS avg_pcu,
       ROUND(AVG(saturation_index),4) AS avg_sat
FROM hotset_verdict_history
GROUP BY 1,2,3,4;
SQL

docker exec -i warded-backup sqlite3 -header -csv \
  "file:/app/data/camera-view.db?mode=ro" <<'SQL' | gzip > /tmp/flood_daily.csv.gz
SELECT camera_id, substr(observed_at,1,10) AS day, flood_severity,
       COUNT(*) AS n, COUNT(flood_depth_cm) AS depth_rows,
       ROUND(AVG(flood_depth_cm),2) AS avg_depth_cm
FROM flood_verdict_history
GROUP BY 1,2,3;
SQL
```

If a full logical copy is wanted (recommended, it is cheap relative to the R2 chain):

```sh
docker exec -i warded-backup sqlite3 -header -csv \
  "file:/app/data/camera-view.db?mode=ro" \
  "SELECT * FROM hotset_verdict_history ORDER BY observed_at" | gzip > /tmp/v1_full.csv.gz
docker exec -i warded-backup sqlite3 -header -csv \
  "file:/app/data/camera-view.db?mode=ro" \
  "SELECT * FROM flood_verdict_history ORDER BY observed_at" | gzip > /tmp/flood_full.csv.gz
```

Also take a forensic snapshot before the deploy (read-only against the source):

```sh
docker exec warded-backup sqlite3 -cmd ".timeout 60000" \
  "file:/app/data/camera-view.db?mode=ro" \
  "VACUUM INTO '/backup/pre-0017-20261208.db'"
docker exec warded-backup gzip -c /backup/pre-0017-20261208.db \
  > /backup/pre-0017-20261208.db.gz
```

### 6.2 Migration `0017_drop_retired_verdict_history.sql`

New file `services/go-server/internal/store/migrations/0017_drop_retired_verdict_history.sql`:

```sql
-- Migration: 0017_drop_retired_verdict_history.sql
-- Retire the two frozen pre-#608-P2 time series.
--
-- hotset_verdict_history (0007/0008) was replaced by hotset_verdict_history_v2
-- (0016) on 2026-12-03; nothing has read or written it since. Its aggregates are
-- exported to R2 before this migration is adopted.
--
-- flood_verdict_history (0015) never held a flood observation: 97.3% of its rows
-- are traffic labels (CLEAR), 2.7% UNKNOWN, and zero rows are DRY/WET/
-- FLOODED_SHALLOW/FLOODED_DEEP. Its only writers were removed from the server.
--
-- Dropping a table also drops every index attached to it.
DROP TABLE IF EXISTS hotset_verdict_history;
DROP TABLE IF EXISTS flood_verdict_history;
```

`applyMigration` runs each file inside one transaction, so both drops commit or roll
back together. The migration executes on boot before `AssertSchemaReady`, which is why
the Go schema assertion must change in the same image (below). Dropping ~346 k pages is
a metadata/freelist operation; it does not rewrite the table and should complete in
seconds, but it does hold the write lock, so expect a brief scheduler stall at boot.

### 6.3 Go diff sketch

`internal/store/sqlite.go` — remove the assertion that keeps the dropped table alive,
and make a resurrection loud:

```diff
 	{
 		TableName: "weather_observations",
 		Columns:   []string{"precipitation_mm", "weather_code", "temperature_c", "humidity_pct", "radar_active", "radar_frame_age_s", "source", "observed_at", "recorded_at"},
 	},
-	{
-		TableName: "flood_verdict_history",
-		Columns:   []string{"camera_id", "flood_severity", "observed_at"},
-	},
 }
+
+// LegacyTables were retired by migration 0017. A boot that finds one of them
+// again means an offline tool recreated the old schema.
+var LegacyTables = []string{"hotset_verdict_history", "flood_verdict_history"}
```

and inside `AssertSchemaReady`, after the `CriticalTables` loop:

```diff
+	for _, table := range LegacyTables {
+		var exists int
+		if err := db.QueryRow(
+			"SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?", table,
+		).Scan(&exists); err != nil {
+			return fmt.Errorf("schema assertion failed for legacy table %s: %w", table, err)
+		}
+		if exists != 0 {
+			return fmt.Errorf("schema assertion failed: retired table %q was recreated by an old tool", table)
+		}
+	}
 	return nil
```

`internal/store/constants.go` — delete `TableFloodVerdictHistory`.

Delete `internal/store/flood_history_repo.go` and `flood_history_repo_test.go`.

`cmd/server/main.go`:

```diff
-	floodHistoryRepo := store.NewFloodHistoryRepo(db)
…
-	floodHandler := initFloodPipeline(appCtx, cfg, camCatalog, weatherService, floodChokepoints, verdictRepo, floodHistoryRepo, floodHexAggregator, liveHub, dispatchFloodAlert)
+	floodHandler := initFloodPipeline(appCtx, cfg, camCatalog, weatherService, floodChokepoints, verdictRepo, floodHexAggregator, liveHub, dispatchFloodAlert)
…
-			verdictRepo: verdictRepo, verdictHistoryRepo: verdictHistoryRepo, floodHistoryRepo: floodHistoryRepo, arch: arch, analyzerMode: cfg.Analyzer,
+			verdictRepo: verdictRepo, verdictHistoryRepo: verdictHistoryRepo, arch: arch, analyzerMode: cfg.Analyzer,
```

`cmd/server/adapters.go` — drop the `floodHistoryRepo` parameter and the write block in
`initFloodPipeline` (lines ~1221–1236). `cmd/server/jobs.go` — drop the
`floodHistoryRepo` field and fan-out 2c (lines ~236–254).

Offline tools must not resurrect the schema:

* `tools/eval/ingest_proof_archive.py`: either retarget `TABLE_NAME` to
  `hotset_verdict_history_v2` with the honest five-column shape, or make
  `ensure_history_schema` fail fast with a clear message. Leaving it as is re-creates v1.
* `tools/harvester/service.py`: `compute_coverage` filters on `saturation_index IS NOT
  NULL`; retarget to v2 and drop that filter, otherwise the tool breaks the first time
  the `harvester` profile is enabled.

Docs to update in the same PR: `docs/GO_BACKEND_ARCHITECTURE.md` §5.1 (state tables are
gone and why), `docs/runbooks/sqlite_backup_restore.md:218` (`MAX(observed_at)` from
`hotset_verdict_history_v2`), `docs/runbooks/staging_harvester_flywheel.md:35,147`
(remove the nonexistent v1 purge claim).

### 6.4 v2 retention

Today `startRetentionPurge` hardcodes 30 days
(`time.Now().UTC().Add(-30 * 24 * time.Hour)`), purges in 5000-row batches, and only
touches `hotset_verdict_history_v2`. Add it to config rather than editing the constant:

```go
// config.go
HistoryRetentionDays int // HISTORY_RETENTION_DAYS, default 14
```

```diff
-			cutoff := time.Now().UTC().Add(-30 * 24 * time.Hour)
+			cutoff := time.Now().UTC().Add(-time.Duration(retentionDays) * 24 * time.Hour)
```

Recommendation: **14 days** (DB 603 MB, backup 129 MB, chain 906 MB). The only live
consumer of history is `/api/v1/hotset/history/coverage`, whose documented windows are
72 h and 14 d; the forecast feature store that motivated 30 days was deleted in #617.
Keep 30 days only if a product requirement exists for it, and if so add severity-change
dedupe (write a row only when `severity`/`confidence` change materially or every 5
minutes) — that cuts ~140 k rows/day by roughly an order of magnitude without breaking
10-minute coverage bins. Do not combine dedupe with the table drop; it is a contract
change that needs explicit product sign-off.

Also add a size alarm: the R2 quota watchdog already runs from the `scheduler`
container; alert when `camera-view.db` exceeds 700 MB or when the archive exceeds
150 MB.

### 6.5 Ordering: migration vs VACUUM vs deploy

1. Export aggregates/full dumps and the forensic snapshot (§6.1); verify
   `PRAGMA integrity_check` on the snapshot.
2. Merge one PR containing the migration, the `CriticalTables`/`LegacyTables` change,
   writer removal, tool retargeting, retention config, and docs.
3. Deploy `warded-backend`. Migration 0017 runs at boot, then `AssertSchemaReady`.
   The live file stays 1.56 GB; `freelist_count` jumps to ~346 k pages.
4. Verify (§7). The next 03:15 backup should be ~30–31 MB; this is the user-visible win
   and needs no VACUUM.
5. Reclaim host space in a maintenance window (optional for correctness, but do it
   before the 5400 RPM disk is asked for anything else):
   `docker compose stop warded-backend`; in `warded-backup`:
   `sqlite3 /app/data/camera-view.db "PRAGMA busy_timeout=60000; VACUUM;"`.
   Free space is 419.6 GB on `/`, and the rewrite needs only ~143 MB extra plus the
   rollback journal. Restart the backend; SQLite recreates `-wal`/`-shm`.
   Do not run this near 03:15. Expected result: `page_count` ≈ 34,955 (143,175,680 B).
6. Ignore the freed pages if the window slips: v2 reuses the freelist, so the file will
   not grow again for roughly 43 days of writes (~1.42 GB / 32.8 MB per day).

### 6.6 Rollback

* Before step 3, the pre-0017 `VACUUM INTO` snapshot is the rollback artifact. Keep it
  outside the 7-day R2 chain (the forensics prefix) or the ability to roll back expires
  with the chain.
* Code rollback alone is not sufficient: a pre-0017 image asserts
  `flood_verdict_history` and will `log.Fatalf` at boot against a 0017 database. Rolling
  back means restoring the DB snapshot (stop backend, swap file, remove stale `-wal`/
  `-shm`) and then redeploying the old image.
* There is no down-migration. If the tables must return, recreate them from the full
  dumps and delete `version = 17` from `schema_migrations` before booting an old image.

## 7. Option B — keep the rows, drop the non-unique indexes

```sql
DROP INDEX IF EXISTS idx_hotset_verdict_history_camera_recorded;  -- 194,633,728 B
DROP INDEX IF EXISTS idx_hotset_verdict_history_dir_observed;     -- 120,643,584 B
DROP INDEX IF EXISTS idx_hotset_verdict_history_observed;         -- 118,427,648 B
DROP INDEX IF EXISTS idx_flood_verdict_history_observed;          --  55,562,240 B
-- bonus: byte-for-byte duplicate of uq_flood_verdict_history_camera_observed
DROP INDEX IF EXISTS idx_flood_verdict_history_camera_observed;   --  91,099,136 B
```

Reclaim: 489,267,200 B with the first four, 580,366,336 B including the duplicate.
Resulting DB 1,072,549,888 B (or 981,450,752 B), next backup ~230.3 MB (210.7 MB),
chain ~1.61 GB (1.47 GB). Live file stays 1.56 GB without a VACUUM.

Read paths that lose an index: none live. The v1 `observed_at` range scan was used by
the deleted forecast feature extractor; `camera_recorded` had no live caller;
`dir_observed` had no live caller. Only offline investigation queries would fall back to
scans. The flood `observed_at` scan has no caller at all.

Verdict: safe but insufficient. It leaves 1.5× today's backup size and keeps 4.3 M dead
rows; it is the right stopgap only if the historical rows are still needed and the drop
cannot be scheduled. The duplicate-index removal, by contrast, belongs in the plan
regardless of which option is chosen, and could ship immediately as a zero-risk ~91 MB
win.

## 8. Verification plan

Run in this order; each is observable and cheap.

1. Migration applied: `SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 2;`
   returns 17, 16. `SELECT name FROM sqlite_master WHERE name IN
   ('hotset_verdict_history','flood_verdict_history');` returns no rows.
2. `PRAGMA integrity_check;` → `ok`; `PRAGMA quick_check;` → `ok`;
   `PRAGMA foreign_key_check;` → no rows.
3. `GET /health` via the container (the host port was not reachable during this
   investigation): `docker exec warded-backend wget -qO- http://127.0.0.1:3000/health`
   must return `status: healthy`, `schema.history_ready: true`, and the same
   `cv_engine.status`.
4. Coverage parity:
   `GET /api/v1/hotset/history/coverage?window=72h` must return the same bounds and
   observation count as the pre-change baseline captured on 2026-12-08T08:31+07:
   `total_observations 420397`, bounds `2026-12-05T01:31:34Z` … `2026-12-08T01:31:33Z`,
   `cameras_count 83`. Exact equality is not required (the window slides); the order of
   magnitude is.
5. `GET /api/traffic-status` and `GET /api/flood-status` return 200 with non-empty
   `verdicts`. `/api/flood-status` was already empty of real flood data; confirm it is
   still 200 rather than 500.
6. `cd services/go-server && go test ./internal/store/... ./cmd/server/...` plus
   `go vet ./...`.
7. After 24 h: no `no such table` warnings in `docker logs warded-backend`; next archive
   is ~30–31 MB and `rclone lsl r2:homelab-backup/warded/` shows the chain shrinking as
   old 300 MB objects age out.
8. After VACUUM: `PRAGMA page_count;` ≈ 34,955, file ≈ 143 MB, `PRAGMA freelist_count;` 0.

## 9. Decisions taken on approval

1. Flood monitoring is a live feature: the missing chokepoint fixture ships in the
   image, the loader fails boot when the list is empty, and flood history is recreated
   in the honest `flood_verdict_history_v2` shape with depth nullable.
2. 14-day retention is adopted for both time series (`HISTORY_RETENTION_DAYS`, default
   14); ADR-012 D2 and the architecture config table carry the revision.
3. Open: any external analysis still using v1's PCU/saturation/direction; the §6.1
   exports cover that unknown.
4. Open: VACUUM duration on the 5400 RPM disk is unmeasured; run it on a copy first if
   the maintenance window is tight.

## 10. Status (2026-12-08, post-approval)

Implemented on `feat/0017-retire-legacy-verdict-history`:

- Migration `0017_retire_legacy_verdict_history.sql` drops `hotset_verdict_history` and
  the mislabeled `flood_verdict_history`, and creates `flood_verdict_history_v2`
  `(camera_id, flood_severity, flood_depth_cm NULL, source, confidence, observed_at,
  recorded_at)` with `UNIQUE(camera_id, observed_at)`.
- `AssertRetiredSchemasAbsent` fails boot only when a retired table reappears with an
  old column; `CriticalTables` now asserts the flood v2 table.
- `HISTORY_RETENTION_DAYS` (default 14) drives chunked purges for both series.
- The flood chokepoint fixture is copied into the image and a missing/empty list is a
  fatal boot error.
- Offline tools read/write the v2 tables only.

Deployment (migration, backup, VACUUM) is still pending owner review; the production
DB was not modified.
