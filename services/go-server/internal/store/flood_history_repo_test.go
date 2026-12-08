package store_test

import (
	"context"
	"database/sql"
	"path/filepath"
	"testing"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/store"
)

func openTestFloodHistoryDB(t *testing.T) (*store.FloodHistoryRepo, *sql.DB) {
	t.Helper()
	dbPath := filepath.Join(t.TempDir(), "test_flood_history.db")
	db, err := store.NewDB(dbPath)
	if err != nil {
		t.Fatalf("open sqlite with migrations: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	return store.NewFloodHistoryRepo(db), db
}

func TestFloodHistoryRepo_RecordHonestShape(t *testing.T) {
	repo, db := openTestFloodHistoryDB(t)
	ctx := context.Background()

	depth := 12.5
	observed := time.Date(2026, 11, 24, 10, 0, 0, 0, time.UTC)
	rec := store.FloodHistoryRecord{
		CameraID:      "cam-1",
		FloodSeverity: "FLOODED_SHALLOW",
		FloodDepthCM:  &depth,
		Source:        "vlm",
		Confidence:    0.82,
		ObservedAt:    observed,
	}
	if err := repo.Record(ctx, rec); err != nil {
		t.Fatalf("Record failed: %v", err)
	}

	var severity, source, observedAt string
	var confidence float64
	var gotDepth sql.NullFloat64
	if err := db.QueryRow(`SELECT flood_severity, flood_depth_cm, source, confidence, observed_at
		FROM flood_verdict_history_v2 WHERE camera_id = 'cam-1'`).Scan(
		&severity, &gotDepth, &source, &confidence, &observedAt,
	); err != nil {
		t.Fatalf("query failed: %v", err)
	}
	if severity != "FLOODED_SHALLOW" || source != "vlm" || confidence != 0.82 {
		t.Errorf("unexpected row: severity=%q source=%q confidence=%v", severity, source, confidence)
	}
	if !gotDepth.Valid || gotDepth.Float64 != depth {
		t.Errorf("flood_depth_cm = %v, want %v", gotDepth, depth)
	}
	parsedObserved, err := time.Parse(time.RFC3339, observedAt)
	if err != nil {
		t.Fatalf("parse observed_at %q: %v", observedAt, err)
	}
	if !parsedObserved.Equal(observed) {
		t.Errorf("observed_at = %q, want %s", observedAt, observed.Format(time.RFC3339))
	}

	var hazardCols int
	if err := db.QueryRow(`SELECT COUNT(*) FROM pragma_table_info('flood_verdict_history_v2') WHERE name = 'flood_hazard_level'`).Scan(&hazardCols); err != nil {
		t.Fatalf("pragma query failed: %v", err)
	}
	if hazardCols != 0 {
		t.Errorf("flood_hazard_level must not exist in the honest schema")
	}
}

func TestFloodHistoryRepo_NullDepthMeansUnmeasured(t *testing.T) {
	repo, db := openTestFloodHistoryDB(t)
	rec := store.FloodHistoryRecord{
		CameraID:      "cam-nodepth",
		FloodSeverity: "WET",
		Source:        "vlm",
		Confidence:    0.6,
		ObservedAt:    time.Date(2026, 11, 24, 10, 5, 0, 0, time.UTC),
	}
	if err := repo.Record(context.Background(), rec); err != nil {
		t.Fatalf("Record failed: %v", err)
	}
	var depth sql.NullFloat64
	if err := db.QueryRow(`SELECT flood_depth_cm FROM flood_verdict_history_v2 WHERE camera_id = 'cam-nodepth'`).Scan(&depth); err != nil {
		t.Fatalf("query failed: %v", err)
	}
	if depth.Valid {
		t.Errorf("expected NULL depth, got %v", depth.Float64)
	}
}

func TestFloodHistoryRepo_RejectsEmptySeverity(t *testing.T) {
	repo, _ := openTestFloodHistoryDB(t)
	err := repo.Record(context.Background(), store.FloodHistoryRecord{
		CameraID:   "cam-empty",
		ObservedAt: time.Now().UTC(),
	})
	if err == nil {
		t.Fatal("expected an error for an empty flood severity")
	}
}

func TestFloodHistoryRepo_IdempotentOnConflict(t *testing.T) {
	repo, db := openTestFloodHistoryDB(t)
	ctx := context.Background()

	observed := time.Date(2026, 11, 24, 10, 0, 0, 0, time.UTC)
	r := store.FloodHistoryRecord{
		CameraID:      "cam-dup",
		FloodSeverity: "WET",
		ObservedAt:    observed,
	}

	if err := repo.Record(ctx, r); err != nil {
		t.Fatalf("first Record failed: %v", err)
	}
	if err := repo.Record(ctx, r); err != nil {
		t.Fatalf("second duplicate Record failed: %v", err)
	}

	var count int
	if err := db.QueryRow("SELECT COUNT(*) FROM flood_verdict_history_v2 WHERE camera_id = 'cam-dup'").Scan(&count); err != nil {
		t.Fatalf("count failed: %v", err)
	}
	if count != 1 {
		t.Fatalf("expected count 1 after duplicate record, got %d", count)
	}
}

func TestFloodHistoryRepo_PurgeOlderThan(t *testing.T) {
	repo, db := openTestFloodHistoryDB(t)
	ctx := context.Background()
	now := time.Date(2026, 12, 8, 12, 0, 0, 0, time.UTC)

	old := store.FloodHistoryRecord{CameraID: "cam-old", FloodSeverity: "WET", ObservedAt: now.Add(-15 * 24 * time.Hour)}
	recent := store.FloodHistoryRecord{CameraID: "cam-recent", FloodSeverity: "DRY", ObservedAt: now.Add(-2 * 24 * time.Hour)}
	for _, rec := range []store.FloodHistoryRecord{old, recent} {
		if err := repo.Record(ctx, rec); err != nil {
			t.Fatalf("Record %s: %v", rec.CameraID, err)
		}
	}

	deleted, err := repo.PurgeOlderThan(ctx, now.Add(-14*24*time.Hour), 100)
	if err != nil {
		t.Fatalf("PurgeOlderThan: %v", err)
	}
	if deleted != 1 {
		t.Fatalf("deleted = %d, want 1", deleted)
	}

	var remaining int
	if err := db.QueryRow("SELECT COUNT(*) FROM flood_verdict_history_v2").Scan(&remaining); err != nil {
		t.Fatalf("count: %v", err)
	}
	if remaining != 1 {
		t.Fatalf("remaining = %d, want 1", remaining)
	}
}
