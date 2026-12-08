package main

import (
	"os"
	"path/filepath"
	"testing"
)

func TestLoadFloodChokepoints_LoadsAuthenticFixture(t *testing.T) {
	path := filepath.Join("..", "..", "tools", "eval", "fixtures", "flood_chokepoints.json")
	byID, list, err := loadFloodChokepoints(path)
	if err != nil {
		t.Fatalf("loadFloodChokepoints: %v", err)
	}
	if len(list) != 10 {
		t.Fatalf("chokepoints = %d, want 10", len(list))
	}
	if len(byID) != len(list) {
		t.Fatalf("map size %d != list size %d", len(byID), len(list))
	}
	for _, cp := range list {
		if byID[cp.CameraID].CameraID != cp.CameraID {
			t.Errorf("chokepoint %q missing from map", cp.CameraID)
		}
	}
}

func TestLoadFloodChokepoints_MissingFixtureFails(t *testing.T) {
	if _, _, err := loadFloodChokepoints(filepath.Join(t.TempDir(), "absent.json")); err == nil {
		t.Fatal("expected an error for a missing fixture")
	}
}

func TestLoadFloodChokepoints_EmptyFixtureFails(t *testing.T) {
	path := filepath.Join(t.TempDir(), "empty.json")
	if err := os.WriteFile(path, []byte(`{"chokepoints":[]}`), 0o600); err != nil {
		t.Fatalf("write fixture: %v", err)
	}
	if _, _, err := loadFloodChokepoints(path); err == nil {
		t.Fatal("expected an error for an empty chokepoint list")
	}
}
