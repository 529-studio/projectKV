-- Migration: 0016_hotset_verdict_history_v2.sql
-- Honest Hot Set observation series (#608 P2).
--
-- The original hotset_verdict_history carried PCU totals, saturation indexes,
-- directions, and region IDs. Those values are not part of the perception
-- contract: the engine emits a severity label and confidence for the whole
-- frame. Keep the historical table read-only and write the honest shape here.
--
-- Design notes:
--   * observed_at is the upstream frame observation time, written as a fixed
--     RFC3339Nano UTC string so lexical ordering matches chronological order.
--   * UNIQUE(camera_id, observed_at) makes the writer idempotent across
--     restarts and repeated fan-outs.
--   * No depth/hazard columns; the VLM flood path persists severity through
--     flood_verdict_history instead.

CREATE TABLE IF NOT EXISTS hotset_verdict_history_v2 (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id    TEXT NOT NULL,
    severity     TEXT NOT NULL,
    confidence   REAL NOT NULL DEFAULT 0.0,
    source       TEXT NOT NULL DEFAULT '',
    observed_at  TIMESTAMP NOT NULL,
    recorded_at  TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_hotset_verdict_history_v2_camera_observed
    ON hotset_verdict_history_v2(camera_id, observed_at);

CREATE INDEX IF NOT EXISTS idx_hotset_verdict_history_v2_observed
    ON hotset_verdict_history_v2(observed_at);
