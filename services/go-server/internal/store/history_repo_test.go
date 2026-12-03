package store_test

import (
	"context"
	"database/sql"
	"path/filepath"
	"testing"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/store"
)

func openTestHistoryDB(t *testing.T) (*store.VerdictHistoryRepo, *sql.DB) {
	t.Helper()
	dbPath := filepath.Join(t.TempDir(), "test_history.db")
	db, err := store.NewDB(dbPath)
	if err != nil {
		t.Fatalf("open sqlite with migrations: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	return store.NewVerdictHistoryRepo(db), db
}

func TestVerdictHistoryRepo_RecordPersistsHonestShape(t *testing.T) {
	repo, db := openTestHistoryDB(t)
	ctx := context.Background()

	observed := time.Date(2026, time.November, 5, 7, 30, 15, 123456789, time.FixedZone("ICT", 7*60*60))
	h := store.VerdictHistory{
		CameraID:   "cam-vo-van-kiet",
		Severity:   "MODERATE",
		Confidence: 0.91,
		Source:     "onnx",
		ObservedAt: observed,
	}
	if err := repo.Record(ctx, h); err != nil {
		t.Fatalf("Record: %v", err)
	}

	var gotCamera, gotSev, gotSrc, gotObs, gotRec string
	var gotConf float64
	row := db.QueryRow(`SELECT camera_id, severity, confidence, source, observed_at, recorded_at
		FROM hotset_verdict_history_v2`)
	if err := row.Scan(&gotCamera, &gotSev, &gotConf, &gotSrc, &gotObs, &gotRec); err != nil {
		t.Fatalf("scan history row: %v", err)
	}
	if gotCamera != h.CameraID || gotSev != h.Severity || gotSrc != h.Source || gotConf != h.Confidence {
		t.Errorf("unexpected fields: camera=%q severity=%q source=%q confidence=%f", gotCamera, gotSev, gotSrc, gotConf)
	}
	wantObs := observed.UTC().Format(time.RFC3339Nano)
	if gotObs != wantObs {
		t.Errorf("expected observed_at %q, got %q", wantObs, gotObs)
	}
	if _, err := time.Parse(time.RFC3339Nano, gotRec); err != nil {
		t.Errorf("recorded_at is not RFC3339Nano: %q (%v)", gotRec, err)
	}
}

func TestVerdictHistoryRepo_DuplicateObservationIsIgnored(t *testing.T) {
	repo, db := openTestHistoryDB(t)
	ctx := context.Background()
	observed := time.Date(2026, time.November, 5, 8, 0, 0, 0, time.UTC)

	first := store.VerdictHistory{
		CameraID:   "cam-1",
		Severity:   "CLEAR",
		Confidence: 0.80,
		Source:     "onnx",
		ObservedAt: observed,
	}
	second := first
	second.Severity = "CONGESTED"

	if err := repo.Record(ctx, first); err != nil {
		t.Fatalf("first Record: %v", err)
	}
	if err := repo.Record(ctx, second); err != nil {
		t.Fatalf("second Record: %v", err)
	}

	var count int
	if err := db.QueryRow(`SELECT COUNT(*) FROM hotset_verdict_history_v2`).Scan(&count); err != nil {
		t.Fatalf("count rows: %v", err)
	}
	if count != 1 {
		t.Fatalf("expected 1 row after duplicate record, got %d", count)
	}
	var severity string
	if err := db.QueryRow(`SELECT severity FROM hotset_verdict_history_v2`).Scan(&severity); err != nil {
		t.Fatalf("select severity: %v", err)
	}
	if severity != "CLEAR" {
		t.Errorf("expected first write to win, got severity %q", severity)
	}
}

func TestVerdictHistoryRepo_RejectsInvalidObservation(t *testing.T) {
	repo, _ := openTestHistoryDB(t)
	ctx := context.Background()

	cases := []struct {
		name string
		h    store.VerdictHistory
	}{
		{name: "empty camera", h: store.VerdictHistory{Severity: "CLEAR", ObservedAt: time.Now()}},
		{name: "empty severity", h: store.VerdictHistory{CameraID: "cam-1", ObservedAt: time.Now()}},
		{name: "zero observed_at", h: store.VerdictHistory{CameraID: "cam-1", Severity: "CLEAR"}},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if err := repo.Record(ctx, tc.h); err == nil {
				t.Fatal("expected an error")
			}
		})
	}
}

func TestVerdictHistoryRepo_GetCoverage(t *testing.T) {
	repo, _ := openTestHistoryDB(t)
	ctx := context.Background()
	now := time.Date(2026, time.November, 5, 12, 0, 0, 0, time.UTC)

	for i := range 6 {
		observed := now.Add(-5*time.Minute - time.Duration(i*10)*time.Minute)
		if err := repo.Record(ctx, store.VerdictHistory{
			CameraID:   "cam-1",
			Severity:   "MODERATE",
			Confidence: 0.8,
			Source:     "onnx",
			ObservedAt: observed,
		}); err != nil {
			t.Fatalf("Record: %v", err)
		}
	}

	rep, err := repo.GetCoverage(ctx, "cam-1", time.Hour, now)
	if err != nil {
		t.Fatalf("GetCoverage: %v", err)
	}
	if rep.TotalObservations != 6 {
		t.Errorf("TotalObservations = %d, want 6", rep.TotalObservations)
	}
	if rep.ExpectedBins != 6 {
		t.Errorf("ExpectedBins = %d, want 6", rep.ExpectedBins)
	}
	if rep.CoverageRatio != 1.0 {
		t.Errorf("CoverageRatio = %f, want 1.0", rep.CoverageRatio)
	}
	if rep.Status != "ok" {
		t.Errorf("Status = %q, want ok", rep.Status)
	}

	agg, err := repo.GetCoverage(ctx, "", time.Hour, now)
	if err != nil {
		t.Fatalf("aggregate GetCoverage: %v", err)
	}
	if agg.CamerasCount != 1 || agg.TotalObservations != 6 {
		t.Errorf("aggregate report = %+v", agg)
	}
}

func TestVerdictHistoryRepo_PurgeOlderThan(t *testing.T) {
	repo, db := openTestHistoryDB(t)
	ctx := context.Background()
	cutoff := time.Date(2026, time.November, 5, 10, 0, 0, 0, time.UTC)

	for _, observed := range []time.Time{cutoff.Add(-time.Hour), cutoff.Add(time.Hour)} {
		if err := repo.Record(ctx, store.VerdictHistory{
			CameraID:   "cam-1",
			Severity:   "CLEAR",
			Confidence: 0.8,
			Source:     "onnx",
			ObservedAt: observed,
		}); err != nil {
			t.Fatalf("Record: %v", err)
		}
	}

	deleted, err := repo.PurgeOlderThan(ctx, cutoff, 100)
	if err != nil {
		t.Fatalf("PurgeOlderThan: %v", err)
	}
	if deleted != 1 {
		t.Fatalf("deleted = %d, want 1", deleted)
	}
	var count int
	if err := db.QueryRow(`SELECT COUNT(*) FROM hotset_verdict_history_v2`).Scan(&count); err != nil {
		t.Fatalf("count: %v", err)
	}
	if count != 1 {
		t.Errorf("remaining rows = %d, want 1", count)
	}
}

func TestMeasureBinCoverage(t *testing.T) {
	since := time.Date(2026, time.November, 5, 10, 0, 0, 0, time.UTC)
	timestamps := []time.Time{
		since.Add(1 * time.Minute),
		since.Add(11 * time.Minute),
		since.Add(21 * time.Minute),
	}
	cov := store.MeasureBinCoverage(timestamps, since, 60*time.Minute, 10*time.Minute)
	if cov.ObservedBins != 3 || cov.ExpectedBins != 6 {
		t.Errorf("coverage = %+v, want 3/6", cov)
	}
}
