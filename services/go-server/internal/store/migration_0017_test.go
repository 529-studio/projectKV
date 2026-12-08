package store_test

import (
	"database/sql"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/store"
)

func openMigrationTestDB(t *testing.T) (*sql.DB, string) {
	t.Helper()
	dbPath := filepath.Join(t.TempDir(), "migration_0017.db")
	db, err := store.NewDB(dbPath)
	if err != nil {
		t.Fatalf("NewDB: %v", err)
	}
	t.Cleanup(func() { _ = db.Close() })
	return db, dbPath
}

func TestMigration0017_DropsRetiredTablesAndCreatesFloodV2(t *testing.T) {
	db, _ := openMigrationTestDB(t)

	for _, table := range []string{"hotset_verdict_history", "flood_verdict_history"} {
		var count int
		if err := db.QueryRow("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?", table).Scan(&count); err != nil {
			t.Fatalf("sqlite_master %s: %v", table, err)
		}
		if count != 0 {
			t.Errorf("retired table %q still exists", table)
		}
	}

	var count int
	if err := db.QueryRow("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='flood_verdict_history_v2'").Scan(&count); err != nil {
		t.Fatalf("sqlite_master flood v2: %v", err)
	}
	if count != 1 {
		t.Fatalf("flood_verdict_history_v2 not created")
	}

	var version int
	if err := db.QueryRow("SELECT MAX(version) FROM schema_migrations").Scan(&version); err != nil {
		t.Fatalf("schema_migrations: %v", err)
	}
	if version != 17 {
		t.Fatalf("schema_migrations max version = %d, want 17", version)
	}

	if err := store.AssertSchemaReady(db); err != nil {
		t.Fatalf("AssertSchemaReady after 0017: %v", err)
	}
}

func TestMigration0017_IsIdempotent(t *testing.T) {
	db, dbPath := openMigrationTestDB(t)

	// Replaying the exact migration text on an already-migrated database must
	// succeed and leave the schema unchanged.
	content, err := os.ReadFile("migrations/0017_retire_legacy_verdict_history.sql")
	if err != nil {
		t.Fatalf("read migration: %v", err)
	}
	if _, err := db.Exec(string(content)); err != nil {
		t.Fatalf("replay migration: %v", err)
	}
	if err := store.AssertSchemaReady(db); err != nil {
		t.Fatalf("AssertSchemaReady after replay: %v", err)
	}

	// Re-opening the same database runs the migrator again; version 17 is
	// already recorded, so the statements must not re-execute destructively.
	_ = db.Close()
	reopened, err := store.NewDB(dbPath)
	if err != nil {
		t.Fatalf("reopen NewDB: %v", err)
	}
	defer func() { _ = reopened.Close() }()
	if err := store.AssertSchemaReady(reopened); err != nil {
		t.Fatalf("AssertSchemaReady after reopen: %v", err)
	}
}

func TestAssertSchemaReady_RejectsRetiredHotsetShape(t *testing.T) {
	db, _ := openMigrationTestDB(t)

	if _, err := db.Exec(`CREATE TABLE hotset_verdict_history (
		id INTEGER PRIMARY KEY AUTOINCREMENT,
		camera_id TEXT NOT NULL,
		pcu_total REAL,
		saturation_index REAL,
		severity TEXT NOT NULL,
		confidence REAL NOT NULL DEFAULT 0.0,
		source TEXT NOT NULL DEFAULT '',
		observed_at TIMESTAMP NOT NULL,
		recorded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
		direction TEXT NOT NULL DEFAULT '',
		region_id TEXT NOT NULL DEFAULT ''
	)`); err != nil {
		t.Fatalf("create old hotset table: %v", err)
	}

	err := store.AssertSchemaReady(db)
	if err == nil {
		t.Fatal("expected AssertSchemaReady to reject the retired hotset_verdict_history shape")
	}
}

func TestAssertSchemaReady_RejectsRetiredFloodShape(t *testing.T) {
	db, _ := openMigrationTestDB(t)

	if _, err := db.Exec(`CREATE TABLE flood_verdict_history (
		id INTEGER PRIMARY KEY AUTOINCREMENT,
		camera_id TEXT NOT NULL,
		flood_depth_cm REAL,
		flood_hazard_level INTEGER,
		flood_severity TEXT NOT NULL DEFAULT '',
		flood_depth_confidence TEXT NOT NULL DEFAULT '',
		flood_calibration_ref TEXT NOT NULL DEFAULT '',
		observed_at TIMESTAMP NOT NULL,
		recorded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
	)`); err != nil {
		t.Fatalf("create old flood table: %v", err)
	}

	err := store.AssertSchemaReady(db)
	if err == nil {
		t.Fatal("expected AssertSchemaReady to reject the retired flood_verdict_history shape")
	}
}

func TestAssertSchemaReady_AllowsHonestFloodTableNameReuse(t *testing.T) {
	db, _ := openMigrationTestDB(t)

	// A future table may reuse the retired name if it does not carry any of the
	// old columns; the guard is shape-based, not name-based.
	if _, err := db.Exec(`CREATE TABLE flood_verdict_history (
		camera_id TEXT NOT NULL PRIMARY KEY,
		flood_severity TEXT NOT NULL,
		observed_at TIMESTAMP NOT NULL
	)`); err != nil {
		t.Fatalf("create honest flood table: %v", err)
	}

	if err := store.AssertSchemaReady(db); err != nil {
		t.Fatalf("AssertSchemaReady should allow an honest reuse of the name: %v", err)
	}
}

func TestRetentionCutoffFromConfig(t *testing.T) {
	now := mustTime(t, "2026-12-08T12:00:00Z")
	if got, want := store.RetentionCutoff(now, 14), mustTime(t, "2026-11-24T12:00:00Z"); !got.Equal(want) {
		t.Fatalf("RetentionCutoff(14) = %s, want %s", got, want)
	}
	if got, want := store.RetentionCutoff(now, 7), mustTime(t, "2026-12-01T12:00:00Z"); !got.Equal(want) {
		t.Fatalf("RetentionCutoff(7) = %s, want %s", got, want)
	}
	// Non-positive values fall back to the 14-day default rather than purging
	// everything or nothing.
	if got, want := store.RetentionCutoff(now, 0), mustTime(t, "2026-11-24T12:00:00Z"); !got.Equal(want) {
		t.Fatalf("RetentionCutoff(0) = %s, want default %s", got, want)
	}
}

func mustTime(t *testing.T, value string) (out time.Time) {
	t.Helper()
	parsed, err := time.Parse(time.RFC3339, value)
	if err != nil {
		t.Fatalf("parse %q: %v", value, err)
	}
	return parsed
}
