-- Migration: 0017_retire_legacy_verdict_history.sql
-- Retire the two frozen pre-#608-P2 time series and establish the honest
-- flood history table.
--
-- hotset_verdict_history (0007/0008) was replaced by hotset_verdict_history_v2
-- (0016) on 2026-12-03. Nothing has read or written it since, and its aggregates
-- are exported to R2 before this migration is adopted. Dropping the table also
-- drops every index attached to it.
--
-- flood_verdict_history (0015) never held a flood observation: 97.3% of its
-- rows were traffic labels (CLEAR) echoed by the pre-P2 ONNX path, 2.7% were
-- UNKNOWN, and zero rows were DRY/WET/FLOODED_SHALLOW/FLOODED_DEEP. It is
-- replaced by flood_verdict_history_v2, written only by the Gemini flood
-- pipeline with the honest severity/source/confidence fields. flood_depth_cm
-- is nullable and stays NULL until the VLM contract emits a measurement again
-- (#608 P2 retired depth); NULL means unmeasured, never zero.
--
-- Both statements are transactional and idempotent: a partial replay on a
-- database that already ran this migration is a no-op. schema_migrations is
-- written by the Go migrator after the statements commit.

DROP TABLE IF EXISTS hotset_verdict_history;
DROP TABLE IF EXISTS flood_verdict_history;

CREATE TABLE IF NOT EXISTS flood_verdict_history_v2 (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id      TEXT NOT NULL,
    flood_severity TEXT NOT NULL,
    flood_depth_cm REAL,
    source         TEXT NOT NULL DEFAULT '',
    confidence     REAL NOT NULL DEFAULT 0.0,
    observed_at    TIMESTAMP NOT NULL,
    recorded_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_flood_verdict_history_v2_camera_observed
    ON flood_verdict_history_v2(camera_id, observed_at);

CREATE INDEX IF NOT EXISTS idx_flood_verdict_history_v2_observed
    ON flood_verdict_history_v2(observed_at);
