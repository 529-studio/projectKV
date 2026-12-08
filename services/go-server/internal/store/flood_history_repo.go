package store

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"time"
)

// FloodHistoryRecord represents one append-only flood observation. The live
// contract (migration 0017) stores the Gemini severity label plus provenance.
// FloodDepthCM is nullable: NULL means the VLM did not measure a depth, never
// that the road is dry. Depth measurement was retired by #608 P2.
type FloodHistoryRecord struct {
	CameraID      string
	FloodSeverity string
	FloodDepthCM  *float64
	Source        string
	Confidence    float64
	ObservedAt    time.Time
}

// FloodHistoryRepo provides append-only recording of flood observations in
// flood_verdict_history_v2.
type FloodHistoryRepo struct {
	db *sql.DB
}

// NewFloodHistoryRepo constructs a new FloodHistoryRepo backed by db.
func NewFloodHistoryRepo(db *sql.DB) *FloodHistoryRepo {
	return &FloodHistoryRepo{db: db}
}

// Record inserts one flood observation. Duplicate (camera_id, observed_at)
// entries are ignored idempotently.
func (r *FloodHistoryRepo) Record(ctx context.Context, h FloodHistoryRecord) error {
	if r == nil || r.db == nil {
		return fmt.Errorf("flood history repo db is nil")
	}
	if strings.TrimSpace(h.CameraID) == "" {
		return fmt.Errorf("flood history camera id is empty")
	}
	if strings.TrimSpace(h.FloodSeverity) == "" {
		return fmt.Errorf("flood history severity is empty for camera %s", h.CameraID)
	}
	observedAt := h.ObservedAt
	if observedAt.IsZero() {
		return fmt.Errorf("flood history observed_at is zero for camera %s", h.CameraID)
	}

	query := fmt.Sprintf(`INSERT INTO %s
		(camera_id, flood_severity, flood_depth_cm, source, confidence, observed_at, recorded_at)
		VALUES (?, ?, ?, ?, ?, ?, ?)
		ON CONFLICT(camera_id, observed_at) DO NOTHING`, TableFloodVerdictHistoryV2)

	_, err := r.db.ExecContext(ctx, query,
		h.CameraID,
		h.FloodSeverity,
		h.FloodDepthCM,
		h.Source,
		h.Confidence,
		observedAt.UTC().Format(TimestampFixedLayout),
		time.Now().UTC().Format(TimestampFixedLayout),
	)
	if err != nil {
		return fmt.Errorf("record flood history %s: %w", h.CameraID, err)
	}
	return nil
}

// PurgeOlderThan deletes flood observations older than cutoff in chunks of
// batchSize to avoid long table locks. Returns the total number of deleted rows.
func (r *FloodHistoryRepo) PurgeOlderThan(ctx context.Context, cutoff time.Time, batchSize int) (int64, error) {
	if r == nil || r.db == nil {
		return 0, fmt.Errorf("flood history repo db is nil")
	}
	if cutoff.IsZero() {
		return 0, fmt.Errorf("flood history cutoff time is zero")
	}
	if batchSize <= 0 {
		batchSize = 5000
	}

	cutoffStr := cutoff.UTC().Format(TimestampFixedLayout)
	var totalDeleted int64
	for {
		query := fmt.Sprintf(`DELETE FROM %s WHERE rowid IN (
			SELECT rowid FROM %s WHERE observed_at < ? LIMIT ?
		)`, TableFloodVerdictHistoryV2, TableFloodVerdictHistoryV2)

		res, err := r.db.ExecContext(ctx, query, cutoffStr, batchSize)
		if err != nil {
			return totalDeleted, fmt.Errorf("purge flood history batch: %w", err)
		}
		rowsAffected, err := res.RowsAffected()
		if err != nil {
			return totalDeleted, fmt.Errorf("purge flood history rows affected: %w", err)
		}
		totalDeleted += rowsAffected
		if rowsAffected < int64(batchSize) {
			break
		}
	}
	return totalDeleted, nil
}
