package store

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"time"
)

// FloodHistoryRecord represents one append-only flood observation. Only the
// flood severity label is persisted; depth/hazard columns predate the #608 P2
// contract and are no longer written or read.
type FloodHistoryRecord struct {
	CameraID      string
	FloodSeverity string
	ObservedAt    time.Time
}

// FloodHistoryRepo provides append-only recording of flood observations.
type FloodHistoryRepo struct {
	db *sql.DB
}

// NewFloodHistoryRepo constructs a new FloodHistoryRepo backed by db.
func NewFloodHistoryRepo(db *sql.DB) *FloodHistoryRepo {
	return &FloodHistoryRepo{db: db}
}

// Record inserts one flood observation into flood_verdict_history.
// Duplicate (camera_id, observed_at) entries are ignored idempotently.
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
		(camera_id, flood_severity, observed_at, recorded_at)
		VALUES (?, ?, ?, ?)
		ON CONFLICT(camera_id, observed_at) DO NOTHING`, TableFloodVerdictHistory)

	_, err := r.db.ExecContext(ctx, query,
		h.CameraID,
		h.FloodSeverity,
		observedAt.UTC().Format(TimestampFixedLayout),
		time.Now().UTC().Format(TimestampFixedLayout),
	)
	if err != nil {
		return fmt.Errorf("record flood history %s: %w", h.CameraID, err)
	}
	return nil
}
