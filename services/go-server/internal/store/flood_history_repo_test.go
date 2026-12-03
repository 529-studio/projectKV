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

func TestFloodHistoryRepo_RecordSeverityOnly(t *testing.T) {
	repo, db := openTestFloodHistoryDB(t)
	ctx := context.Background()

	observed := time.Date(2026, 11, 24, 10, 0, 0, 0, time.UTC)
	rec := store.FloodHistoryRecord{
		CameraID:      "cam-1",
		FloodSeverity: "FLOODED_SHALLOW",
		ObservedAt:    observed,
	}
	if err := repo.Record(ctx, rec); err != nil {
		t.Fatalf("Record failed: %v", err)
	}

	var severity string
	var depth sql.NullFloat64
	var hazard sql.NullInt64
	if err := db.QueryRow(`SELECT flood_severity, flood_depth_cm, flood_hazard_level
		FROM flood_verdict_history WHERE camera_id = 'cam-1'`).Scan(&severity, &depth, &hazard); err != nil {
		t.Fatalf("query failed: %v", err)
	}
	if severity != "FLOODED_SHALLOW" {
		t.Errorf("severity = %q, want FLOODED_SHALLOW", severity)
	}
	if depth.Valid || hazard.Valid {
		t.Errorf("expected depth/hazard to be NULL after the P2 cutover, got depth=%v hazard=%v", depth, hazard)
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
	if err := db.QueryRow("SELECT COUNT(*) FROM flood_verdict_history WHERE camera_id = 'cam-dup'").Scan(&count); err != nil {
		t.Fatalf("count failed: %v", err)
	}
	if count != 1 {
		t.Fatalf("expected count 1 after duplicate record, got %d", count)
	}
}
