package harvester_test

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/harvester"
)

// generateMockJPEG creates a valid JPEG byte slice with SOI marker of at least minBytes size.
func generateMockJPEG(size int) []byte {
	if size < 2 {
		size = 2
	}
	buf := make([]byte, size)
	buf[0] = 0xFF
	buf[1] = 0xD8
	for i := 2; i < size; i++ {
		buf[i] = 0xAA
	}
	return buf
}

// MockWeatherProvider implements harvester.WeatherProvider.
type mockWeatherProvider struct {
	mu   sync.Mutex
	info *harvester.WeatherInfo
	err  error
}

func (m *mockWeatherProvider) GetWeather(ctx context.Context) (*harvester.WeatherInfo, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.info, m.err
}

func (m *mockWeatherProvider) setWeather(info *harvester.WeatherInfo, err error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.info = info
	m.err = err
}

// MockSnapshotFetcher implements harvester.SnapshotFetcher.
type mockSnapshotFetcher struct {
	mu     sync.Mutex
	frames map[string][]byte
	err    error
}

func (m *mockSnapshotFetcher) FetchSnapshot(ctx context.Context, cam harvester.Camera) ([]byte, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.err != nil {
		return nil, m.err
	}
	if data, ok := m.frames[cam.ID]; ok {
		return data, nil
	}
	return generateMockJPEG(25000), nil
}

// MockVisionPredictor implements harvester.VisionPredictor.
type mockVisionPredictor struct {
	mu        sync.Mutex
	result    *harvester.PredictionResult
	err       error
	callCount int64
}

func (m *mockVisionPredictor) Predict(ctx context.Context, cam harvester.Camera, frame []byte) (*harvester.PredictionResult, error) {
	atomic.AddInt64(&m.callCount, 1)
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.err != nil {
		return nil, m.err
	}
	if m.result != nil {
		return m.result, nil
	}
	return &harvester.PredictionResult{
		TrafficSeverity:  "CLEAR",
		Confidence:       0.88,
		VehiclesDetected: 15,
		VehicleCounts: harvester.VehicleCounts{
			Motorcycle: 10,
			Car:        5,
		},
		LatencyMs: 20.0,
	}, nil
}

// MockStorageUploader implements harvester.StorageUploader.
type mockStorageUploader struct {
	mu      sync.Mutex
	uploads map[string][]byte
	err     error
}

func newMockStorageUploader() *mockStorageUploader {
	return &mockStorageUploader{
		uploads: make(map[string][]byte),
	}
}

func (m *mockStorageUploader) Put(ctx context.Context, path string, data io.Reader) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.err != nil {
		return m.err
	}
	b, err := io.ReadAll(data)
	if err != nil {
		return err
	}
	m.uploads[path] = b
	return nil
}

func (m *mockStorageUploader) count() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return len(m.uploads)
}

func TestIsValidJPEG(t *testing.T) {
	t.Run("Valid JPEG >= 20KB", func(t *testing.T) {
		valid := generateMockJPEG(20480)
		if !harvester.IsValidJPEG(valid) {
			t.Errorf("expected valid JPEG to pass check")
		}
	})

	t.Run("Truncated JPEG < 20KB", func(t *testing.T) {
		truncated := generateMockJPEG(10000)
		if harvester.IsValidJPEG(truncated) {
			t.Errorf("expected truncated JPEG (< 20KB) to fail check")
		}
	})

	t.Run("Missing SOI marker", func(t *testing.T) {
		corrupt := make([]byte, 25000)
		corrupt[0] = 0x00
		corrupt[1] = 0x00
		if harvester.IsValidJPEG(corrupt) {
			t.Errorf("expected missing SOI marker to fail check")
		}
	})
}

func TestValidateDraft07(t *testing.T) {
	validManifest := func() *harvester.GroundTruthManifest {
		return &harvester.GroundTruthManifest{
			FrameID:     "cam_01_1729060000",
			CameraID:    "cam_01",
			CameraName:  "Võ Văn Kiệt - Ký Con",
			ImagePath:   "proofs/2026-10-16/cam_01/1729060000_sample.jpg",
			Annotator:   "auto_harvester",
			AnnotatedAt: time.Now().UTC().Format(time.RFC3339),
			Labels: harvester.LabelsPayload{
				Traffic:               "CLEAR",
				CarriagewayDirection:  "bidirectional",
				TrafficDirA:           "CLEAR",
				TrafficDirB:           "CLEAR",
				QueueReason:           "free_flow",
				Flood:                 "NONE",
				WaterlineDepth:        "DRY",
				FloodSubmersionAnchor: "dry",
				TimeOfDay:             "day",
				Weather:               "dry",
				QualityTags:           []string{"occluded"},
			},
		}
	}

	t.Run("Valid Manifest passes", func(t *testing.T) {
		m := validManifest()
		if err := harvester.ValidateDraft07(m); err != nil {
			t.Fatalf("expected valid manifest to pass, got: %v", err)
		}
	})

	t.Run("Valid Manifest with polygon annotations passes", func(t *testing.T) {
		m := validManifest()
		m.Annotations = []harvester.ManifestPolygon{
			{
				Class:   "roadway",
				Polygon: [][]float64{{0.10, 0.95}, {0.90, 0.95}, {0.65, 0.40}, {0.35, 0.40}},
				Source:  "sam_prelabel",
			},
			{
				Class:   "water_puddle",
				Polygon: [][]float64{{0.15, 0.95}, {0.85, 0.95}, {0.62, 0.48}, {0.38, 0.48}},
			},
		}
		if err := harvester.ValidateDraft07(m); err != nil {
			t.Fatalf("expected manifest with valid polygons to pass, got: %v", err)
		}
	})

	t.Run("Invalid polygon annotations rejected", func(t *testing.T) {
		m := validManifest()
		m.Annotations = []harvester.ManifestPolygon{
			{Class: "aeroplane", Polygon: [][]float64{{0.1, 0.1}, {0.2, 0.2}, {0.3, 0.3}}},
		}
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on non-canonical polygon class")
		}

		m = validManifest()
		m.Annotations = []harvester.ManifestPolygon{
			{Class: "car", Polygon: [][]float64{{0.1, 0.1}, {0.2, 0.2}}},
		}
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on polygon with fewer than 3 vertices")
		}

		m = validManifest()
		m.Annotations = []harvester.ManifestPolygon{
			{Class: "bus", Polygon: [][]float64{{150.0, 950.0}, {850.0, 950.0}, {500.0, 480.0}}},
		}
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on pixel (non-normalized) polygon coordinates")
		}

		m = validManifest()
		m.Annotations = []harvester.ManifestPolygon{
			{Class: "truck", Polygon: [][]float64{{0.1, 0.1, 0.1}, {0.2, 0.2}, {0.3, 0.3}}},
		}
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on ragged vertex")
		}
	})

	t.Run("Missing root fields", func(t *testing.T) {
		m := validManifest()
		m.FrameID = ""
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on missing frame_id")
		}

		m = validManifest()
		m.ImagePath = ""
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on missing image_path")
		}

		m = validManifest()
		m.Annotator = ""
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on missing annotator")
		}
	})

	t.Run("Invalid annotator", func(t *testing.T) {
		m := validManifest()
		m.Annotator = "human_user"
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error when annotator is not 'auto_harvester'")
		}
	})

	t.Run("Invalid timestamp", func(t *testing.T) {
		m := validManifest()
		m.AnnotatedAt = "not-a-timestamp"
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on non-RFC3339 timestamp")
		}
	})

	t.Run("Invalid traffic enum", func(t *testing.T) {
		m := validManifest()
		m.Labels.Traffic = "SUPER_JAMMED"
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on invalid traffic enum")
		}
	})

	t.Run("Invalid flood enum", func(t *testing.T) {
		m := validManifest()
		m.Labels.Flood = "WATER_EVERYWHERE"
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on invalid flood enum")
		}
	})

	t.Run("Invalid quality tag enum", func(t *testing.T) {
		m := validManifest()
		m.Labels.QualityTags = []string{"blurry_camera"}
		if err := harvester.ValidateDraft07(m); err == nil {
			t.Errorf("expected error on invalid quality tag")
		}
	})
}

func TestDetermineTimeOfDay(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)

	tests := []struct {
		hour int
		min  int
		want string
	}{
		{6, 0, "dawn_dusk"},  // 05:30 - 06:30
		{9, 30, "day"},       // 06:30 - 17:30
		{12, 0, "day"},       // midday
		{18, 0, "dawn_dusk"}, // 17:30 - 18:30
		{21, 0, "night"},     // night
		{2, 0, "night"},      // night
	}

	for _, tt := range tests {
		timestamp := time.Date(2026, 10, 16, tt.hour, tt.min, 0, 0, loc)
		got := harvester.DetermineTimeOfDay(timestamp)
		if got != tt.want {
			t.Errorf("DetermineTimeOfDay(%02d:%02d) = %q, want %q", tt.hour, tt.min, got, tt.want)
		}
	}
}

func TestDetermineWaterlineDepth(t *testing.T) {
	t.Run("Nil or dry weather", func(t *testing.T) {
		f, d, a, w := harvester.DetermineWaterlineDepth(nil)
		if f != "NONE" || d != "DRY" || a != "dry" || w != "dry" {
			t.Errorf("unexpected dry values: f=%s d=%s a=%s w=%s", f, d, a, w)
		}

		f, d, a, w = harvester.DetermineWaterlineDepth(&harvester.WeatherInfo{RainfallMm: 0.0, WeatherCode: 0})
		if f != "NONE" || d != "DRY" || a != "dry" || w != "dry" {
			t.Errorf("unexpected dry values: f=%s d=%s a=%s w=%s", f, d, a, w)
		}
	})

	t.Run("Light rain (< 5.0 mm/h)", func(t *testing.T) {
		f, d, a, w := harvester.DetermineWaterlineDepth(&harvester.WeatherInfo{RainfallMm: 2.5, WeatherCode: 61})
		if f != "UNKNOWN" || d != "UNKNOWN" || a != "unknown" || w != "rain" {
			t.Errorf("unexpected light rain values: f=%s d=%s a=%s w=%s", f, d, a, w)
		}
	})

	t.Run("Heavy rain (>= 5.0 mm/h)", func(t *testing.T) {
		f, d, a, w := harvester.DetermineWaterlineDepth(&harvester.WeatherInfo{RainfallMm: 12.0, WeatherCode: 65})
		if f != "UNKNOWN" || d != "UNKNOWN" || a != "unknown" || w != "heavy_rain" {
			t.Errorf("unexpected heavy rain values: f=%s d=%s a=%s w=%s", f, d, a, w)
		}
	})
}

func TestDetermineTrafficSeverity(t *testing.T) {
	t.Run("engine label is authoritative", func(t *testing.T) {
		cases := []struct {
			label   string
			wantSev string
			wantQR  string
		}{
			{label: "CLEAR", wantSev: "CLEAR", wantQR: "free_flow"},
			{label: "MODERATE", wantSev: "MODERATE", wantQR: "free_flow"},
			{label: "HEAVY", wantSev: "HEAVY", wantQR: "bottleneck"},
			{label: "CONGESTED", wantSev: "CONGESTED", wantQR: "bottleneck"},
			{label: "UNKNOWN", wantSev: "UNKNOWN", wantQR: "unknown"},
		}
		for _, tc := range cases {
			sev, qr := harvester.DetermineTrafficSeverity(&harvester.PredictionResult{TrafficSeverity: tc.label})
			if sev != tc.wantSev || qr != tc.wantQR {
				t.Errorf("label %q: got %s/%s, want %s/%s", tc.label, sev, qr, tc.wantSev, tc.wantQR)
			}
		}
	})

	t.Run("missing label is UNKNOWN", func(t *testing.T) {
		sev, qr := harvester.DetermineTrafficSeverity(&harvester.PredictionResult{})
		if sev != "UNKNOWN" || qr != "unknown" {
			t.Errorf("expected UNKNOWN/unknown, got %s/%s", sev, qr)
		}
		sev, qr = harvester.DetermineTrafficSeverity(nil)
		if sev != "UNKNOWN" || qr != "unknown" {
			t.Errorf("nil result: expected UNKNOWN/unknown, got %s/%s", sev, qr)
		}
	})
}

func TestParseScheduleSlots(t *testing.T) {
	t.Run("Default slots", func(t *testing.T) {
		slots := harvester.ParseScheduleSlots("")
		if len(slots) != 3 {
			t.Fatalf("expected 3 slots, got %d", len(slots))
		}
		if slots[0].String() != "07:30" || slots[1].String() != "12:00" || slots[2].String() != "17:30" {
			t.Errorf("unexpected slots: %+v", slots)
		}
	})

	t.Run("Integer hours mapped to peak minutes", func(t *testing.T) {
		slots := harvester.ParseScheduleSlots("7,12,17")
		if len(slots) != 3 {
			t.Fatalf("expected 3 slots, got %d", len(slots))
		}
		if slots[0].String() != "07:30" || slots[1].String() != "12:00" || slots[2].String() != "17:30" {
			t.Errorf("unexpected slots: %+v", slots)
		}
	})

	t.Run("Custom HH:MM slots", func(t *testing.T) {
		slots := harvester.ParseScheduleSlots("08:15,13:45,19:00")
		if len(slots) != 3 {
			t.Fatalf("expected 3 slots, got %d", len(slots))
		}
		if slots[0].String() != "08:15" || slots[1].String() != "13:45" || slots[2].String() != "19:00" {
			t.Errorf("unexpected slots: %+v", slots)
		}
	})

	t.Run("Quoted string from env file", func(t *testing.T) {
		slots := harvester.ParseScheduleSlots(`"07:30,12:00,15:00,16:00,17:30"`)
		if len(slots) != 5 {
			t.Fatalf("expected 5 slots, got %d", len(slots))
		}
		if slots[0].String() != "07:30" || slots[1].String() != "12:00" || slots[4].String() != "17:30" {
			t.Errorf("unexpected slots: %+v", slots)
		}
	})
}

func TestScheduler_Deduplication(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	sched := harvester.NewScheduler("07:30,12:00", loc, nil, 0)

	t1 := time.Date(2026, 10, 16, 7, 30, 10, 0, loc)
	slot, ok := sched.ShouldTrigger(t1)
	if !ok || slot != "07:30" {
		t.Errorf("expected slot 07:30 to trigger, got ok=%v, slot=%s", ok, slot)
	}

	// Immediate re-check at same slot should NOT trigger again today
	_, ok = sched.ShouldTrigger(t1.Add(10 * time.Second))
	if ok {
		t.Errorf("expected duplicate trigger on same day to be blocked")
	}

	// Next day at 07:30 should trigger
	t2 := time.Date(2026, 10, 17, 7, 30, 5, 0, loc)
	slot, ok = sched.ShouldTrigger(t2)
	if !ok || slot != "07:30" {
		t.Errorf("expected slot 07:30 on next day to trigger, got ok=%v, slot=%s", ok, slot)
	}
}

func TestWatcher_TriggerAndCooldown(t *testing.T) {
	weather := &mockWeatherProvider{}
	watcher := harvester.NewWatcher(weather, 60, 5*time.Minute, nil)

	ctx := context.Background()

	// 1. Dry weather -> should not trigger
	weather.setWeather(&harvester.WeatherInfo{RainfallMm: 0.0, WeatherCode: 0}, nil)
	triggered, _, err := watcher.CheckTrigger(ctx)
	if err != nil || triggered {
		t.Fatalf("expected no trigger in dry weather, got triggered=%v, err=%v", triggered, err)
	}

	// 2. Rain occurs (0.5 mm/h) -> should trigger
	weather.setWeather(&harvester.WeatherInfo{RainfallMm: 0.5, WeatherCode: 61}, nil)
	triggered, info, err := watcher.CheckTrigger(ctx)
	if err != nil || !triggered || info == nil {
		t.Fatalf("expected rain trigger, got triggered=%v, info=%v, err=%v", triggered, info, err)
	}

	// 3. Immediate subsequent check during downpour -> sliding cooldown must block re-trigger
	weather.setWeather(&harvester.WeatherInfo{RainfallMm: 2.0, WeatherCode: 63}, nil)
	triggered, _, err = watcher.CheckTrigger(ctx)
	if err != nil || triggered {
		t.Fatalf("expected sliding window cooldown to block re-trigger, got triggered=%v", triggered)
	}
}

func TestPipeline_HarvestCameras(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &mockSnapshotFetcher{
		frames: map[string][]byte{
			"cam_good": generateMockJPEG(25000),
			"cam_bad":  generateMockJPEG(5000), // < 20KB, should be discarded
		},
	}
	predictor := &mockVisionPredictor{}
	storage := newMockStorageUploader()

	pipeline := harvester.NewPipeline(fetcher, predictor, storage, 5, loc)

	cameras := []harvester.Camera{
		{ID: "cam_good", DisplayName: "Cam Good", SnapshotURL: "https://example.com/good", IsOnline: true},
		{ID: "cam_bad", DisplayName: "Cam Bad", SnapshotURL: "https://example.com/bad", IsOnline: true},
	}

	weather := &harvester.WeatherInfo{
		RainfallMm:  1.2,
		WeatherCode: 61,
	}

	successCount, err := pipeline.HarvestCameras(context.Background(), cameras, harvester.ScopeRain, weather)
	if err != nil {
		t.Fatalf("pipeline execution failed: %v", err)
	}

	if successCount != 1 {
		t.Errorf("expected 1 successful camera harvested, got %d", successCount)
	}

	// Storage should contain 2 items for cam_good (1 frame JPEG + 1 label JSON)
	if storage.count() != 2 {
		t.Errorf("expected exactly 2 items uploaded to storage, got %d", storage.count())
	}

	// Verify label content
	today := time.Now().In(loc).Format("2006-01-02")
	var labelJSON []byte
	var foundLabel bool
	for k, v := range storage.uploads {
		if bytes.HasPrefix([]byte(k), []byte(fmt.Sprintf("labels/%s/cam_cam_good_", today))) {
			labelJSON = v
			foundLabel = true
			break
		}
	}

	if !foundLabel {
		t.Fatalf("expected label JSON file for cam_good not found in storage uploads")
	}

	var manifest harvester.GroundTruthManifest
	if err := json.Unmarshal(labelJSON, &manifest); err != nil {
		t.Fatalf("failed to unmarshal uploaded label manifest: %v", err)
	}

	if err := harvester.ValidateDraft07(&manifest); err != nil {
		t.Errorf("uploaded manifest failed Draft-07 schema validation: %v", err)
	}

	if manifest.Annotator != "auto_harvester" {
		t.Errorf("expected annotator 'auto_harvester', got %q", manifest.Annotator)
	}
	if manifest.Labels.FloodSubmersionAnchor != "unknown" {
		t.Errorf("expected anchor 'unknown', got %q", manifest.Labels.FloodSubmersionAnchor)
	}
	if manifest.Labels.Flood != "UNKNOWN" {
		t.Errorf("expected flood 'UNKNOWN', got %q", manifest.Labels.Flood)
	}
}

func TestPipeline_HarvestCameras_SkipsOfflineAndGhost(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &mockSnapshotFetcher{}
	predictor := &mockVisionPredictor{}
	storage := newMockStorageUploader()
	pipeline := harvester.NewPipeline(fetcher, predictor, storage, 2, loc)

	cameras := []harvester.Camera{
		{ID: "cam_online", DisplayName: "Online", SnapshotURL: "https://example.com/online", IsOnline: true},
		{ID: "cam_offline", DisplayName: "Offline", SnapshotURL: "https://example.com/offline", IsOnline: false},
		{ID: "cam_ghost", DisplayName: "Ghost", SnapshotURL: "https://example.com/ghost", IsOnline: true, IsGhost: true},
	}

	count, err := pipeline.HarvestCameras(context.Background(), cameras, harvester.ScopeScheduled, nil)
	if err != nil {
		t.Fatalf("harvest returned error: %v", err)
	}
	if count != 1 {
		t.Errorf("expected only the online camera to be harvested, got %d", count)
	}
	if got := atomic.LoadInt64(&predictor.callCount); got != 1 {
		t.Errorf("expected inference to run once, got %d", got)
	}
	if got := storage.count(); got != 2 {
		t.Errorf("expected 2 uploads for the single online camera, got %d", got)
	}
	for path := range storage.uploads {
		if !strings.Contains(path, "cam_online") {
			t.Errorf("unexpected upload for a filtered camera: %s", path)
		}
	}
}

// hangingSnapshotFetcher blocks until the context deadline, simulating a dead
// camera whose snapshot endpoint accepts the connection and never responds.
type hangingSnapshotFetcher struct {
	deadlineSeen time.Duration
}

func (h *hangingSnapshotFetcher) FetchSnapshot(ctx context.Context, cam harvester.Camera) ([]byte, error) {
	if dl, ok := ctx.Deadline(); ok {
		h.deadlineSeen = time.Until(dl)
	}
	<-ctx.Done()
	return nil, ctx.Err()
}

func TestPipeline_ProcessCamera_SnapshotFetchTimeoutFailsFast(t *testing.T) {
	if harvester.DefaultSnapshotFetchTimeout != 5*time.Second {
		t.Fatalf("expected DefaultSnapshotFetchTimeout=5s, got %s", harvester.DefaultSnapshotFetchTimeout)
	}

	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &hangingSnapshotFetcher{}
	pipeline := harvester.NewPipeline(fetcher, &mockVisionPredictor{}, newMockStorageUploader(), 1, loc)
	// Keep the test fast while exercising the same timeout path.
	pipeline.SetSnapshotFetchTimeout(50 * time.Millisecond)

	start := time.Now()
	err := pipeline.ProcessCamera(context.Background(), harvester.Camera{ID: "cam_dead", IsOnline: true}, harvester.ScopeScheduled, nil)
	elapsed := time.Since(start)

	if err == nil {
		t.Fatal("expected timeout error for hanging snapshot fetch")
	}
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Errorf("expected wrapped context.DeadlineExceeded, got %v", err)
	}
	if !strings.Contains(err.Error(), "timed out") {
		t.Errorf("expected explicit timeout context in error, got %v", err)
	}
	if elapsed > 2*time.Second {
		t.Errorf("snapshot fetch timeout did not fail fast: took %s", elapsed)
	}
	if fetcher.deadlineSeen <= 0 || fetcher.deadlineSeen > time.Second {
		t.Errorf("expected a short fetch deadline to be applied, saw %s", fetcher.deadlineSeen)
	}
}

func TestCoordinator_LifecycleAndManualHarvest(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	weather := &mockWeatherProvider{
		info: &harvester.WeatherInfo{RainfallMm: 0.0, WeatherCode: 0},
	}
	fetcher := &mockSnapshotFetcher{
		frames: map[string][]byte{
			"c1": generateMockJPEG(25000),
			"c2": generateMockJPEG(25000),
		},
	}
	predictor := &mockVisionPredictor{}
	storage := newMockStorageUploader()

	hotsetCams := []harvester.Camera{
		{ID: "c1", RoadKeys: []string{"vo_van_kiet", "ky_con"}, IsOnline: true},
	}
	rainCams := []harvester.Camera{
		{ID: "c2", RoadKeys: []string{"huynh_tan_phat"}, IsOnline: true},
	}

	cfg := harvester.Config{
		Enabled:             true,
		ScheduleHours:       "07:30,12:00,17:30",
		RainCooldownMinutes: 60,
		Concurrency:         10,
		WatcherInterval:     100 * time.Millisecond,
		TimeLocation:        loc,
	}

	coord, err := harvester.New(cfg, harvester.Dependencies{
		Weather:       weather,
		Fetcher:       fetcher,
		Predictor:     predictor,
		Storage:       storage,
		HotsetCameras: hotsetCams,
		RainCameras:   rainCams,
	})
	if err != nil {
		t.Fatalf("failed to construct coordinator: %v", err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	if err := coord.Start(ctx); err != nil {
		t.Fatalf("failed to start coordinator: %v", err)
	}

	// Trigger manual scheduled harvest
	count, err := coord.RunScheduledHarvest(ctx)
	if err != nil {
		t.Errorf("RunScheduledHarvest returned error: %v", err)
	}
	if count != 1 {
		t.Errorf("expected 1 harvested camera, got %d", count)
	}

	// Trigger manual rain harvest
	count, err = coord.RunRainHarvest(ctx)
	if err != nil {
		t.Errorf("RunRainHarvest returned error: %v", err)
	}
	if count != 1 {
		t.Errorf("expected 1 harvested camera, got %d", count)
	}

	coord.Stop()
}

func TestCameraFiltering(t *testing.T) {
	allCams := []harvester.Camera{
		{ID: "cam_hotset", RoadKeys: []string{"vo_van_kiet", "ky_con"}},
		{ID: "cam_not_hotset", RoadKeys: []string{"vo_van_kiet"}}, // len == 1, not intersection
		{ID: "cam_flood", RoadKeys: []string{"huynh_tan_phat"}},
		{ID: "cam_other", RoadKeys: []string{"random_street"}},
	}

	hotset := harvester.FilterHotsetCameras(allCams)
	if len(hotset) != 1 || hotset[0].ID != "cam_hotset" {
		t.Errorf("unexpected hotset filtered result: %+v", hotset)
	}

	flood := harvester.FilterFloodCorridorCameras(allCams)
	// cam_hotset (vo_van_kiet), cam_not_hotset (vo_van_kiet), and cam_flood (huynh_tan_phat)
	if len(flood) != 3 {
		t.Errorf("expected 3 flood corridor cameras, got %d", len(flood))
	}
}

type slowSnapshotFetcher struct {
	delay time.Duration
}

func (s *slowSnapshotFetcher) FetchSnapshot(ctx context.Context, cam harvester.Camera) ([]byte, error) {
	select {
	case <-time.After(s.delay):
		return generateMockJPEG(25000), nil
	case <-ctx.Done():
		return nil, ctx.Err()
	}
}

func TestHarvester_ContextCancellationCleanShutdown(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)

	// Fetcher takes 20ms per snapshot to simulate network delay
	fetcher := &slowSnapshotFetcher{delay: 20 * time.Millisecond}
	predictor := &mockVisionPredictor{}
	storage := newMockStorageUploader()

	// Concurrency = 2, total cameras = 20
	pipeline := harvester.NewPipeline(fetcher, predictor, storage, 2, loc)

	cameras := make([]harvester.Camera, 20)
	for i := 0; i < 20; i++ {
		cameras[i] = harvester.Camera{
			ID:          fmt.Sprintf("cam_%d", i),
			DisplayName: fmt.Sprintf("Camera %d", i),
			IsOnline:    true,
		}
	}

	ctx, cancel := context.WithCancel(context.Background())

	// Cancel context after 15ms while workers are active and others are queued on semaphore
	go func() {
		time.Sleep(15 * time.Millisecond)
		cancel()
	}()

	start := time.Now()
	successCount, err := pipeline.HarvestCameras(ctx, cameras, harvester.ScopeScheduled, nil)
	duration := time.Since(start)

	if err == nil || err != context.Canceled {
		t.Errorf("expected context.Canceled, got %v", err)
	}

	// Must exit promptly (< 200ms) rather than running all 20 cameras sequentially/concurrently
	if duration > 200*time.Millisecond {
		t.Errorf("shutdown took too long: %v (expected < 200ms)", duration)
	}

	if successCount >= 20 {
		t.Errorf("expected fewer than 20 successful harvests, got %d", successCount)
	}
}

// TestScheduler_CatchupSlots verifies Issue #299 boot-time catch-up: slots
// missed within the window fire once, older slots are skipped, and already
// fired slots are not repeated.
func TestScheduler_CatchupSlots(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	now := time.Date(2026, 10, 25, 8, 0, 0, 0, loc)

	t.Run("slot missed within window fires once", func(t *testing.T) {
		s := harvester.NewScheduler("07:30,12:00", loc, nil, 2*time.Hour)
		missed := s.CatchupSlots(now)
		if len(missed) != 1 || missed[0] != "07:30" {
			t.Fatalf("expected catch-up of 07:30, got %v", missed)
		}
		// Second call must not fire again.
		if again := s.CatchupSlots(now); len(again) != 0 {
			t.Fatalf("expected no repeat catch-up, got %v", again)
		}
	})

	t.Run("slot older than window is not fired", func(t *testing.T) {
		s := harvester.NewScheduler("05:30,12:00", loc, nil, 2*time.Hour)
		if missed := s.CatchupSlots(now); len(missed) != 0 {
			t.Fatalf("expected no catch-up for 05:30 (2.5h old), got %v", missed)
		}
	})

	t.Run("future slot is not fired", func(t *testing.T) {
		s := harvester.NewScheduler("12:00", loc, nil, 2*time.Hour)
		if missed := s.CatchupSlots(now); len(missed) != 0 {
			t.Fatalf("expected no catch-up for future 12:00, got %v", missed)
		}
	})

	t.Run("catchup disabled", func(t *testing.T) {
		s := harvester.NewScheduler("07:30", loc, nil, 0)
		if missed := s.CatchupSlots(now); len(missed) != 0 {
			t.Fatalf("expected no catch-up when disabled, got %v", missed)
		}
	})
}

// TestScheduler_NextSlot verifies next-slot computation across today/tomorrow.
func TestScheduler_NextSlot(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)

	s := harvester.NewScheduler("07:30,12:00,17:30", loc, nil, 0)

	// Before all slots today -> today's first.
	label, at := s.NextSlot(time.Date(2026, 10, 25, 6, 0, 0, 0, loc))
	if label != "07:30" || at.In(loc).Day() != 25 {
		t.Fatalf("expected 07:30 today, got %s %v", label, at)
	}

	// Between slots -> today's next.
	label, at = s.NextSlot(time.Date(2026, 10, 25, 13, 0, 0, 0, loc))
	if label != "17:30" || at.In(loc).Day() != 25 {
		t.Fatalf("expected 17:30 today, got %s %v", label, at)
	}

	// After last slot -> tomorrow's first.
	label, at = s.NextSlot(time.Date(2026, 10, 25, 23, 0, 0, 0, loc))
	if label != "07:30" || at.In(loc).Day() != 26 {
		t.Fatalf("expected 07:30 tomorrow, got %s %v", label, at)
	}
}

// TestCoordinator_StatusSnapshot verifies the observability payload assembled
// for GET /api/harvester/status: slots, next slot, per-slot run records, rain
// watcher state, and lifetime totals.
func TestCoordinator_StatusSnapshot(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &mockSnapshotFetcher{}
	predictor := &mockVisionPredictor{}
	storage := newMockStorageUploader()

	cfg := harvester.Config{
		Enabled:             true,
		ScheduleHours:       "07:30,12:00",
		RainCooldownMinutes: 60,
		Concurrency:         5,
		TimeLocation:        loc,
	}

	coord, err := harvester.New(cfg, harvester.Dependencies{
		Weather:       &mockWeatherProvider{},
		Fetcher:       fetcher,
		Predictor:     predictor,
		Storage:       storage,
		HotsetCameras: []harvester.Camera{{ID: "c1", IsOnline: true}, {ID: "c2", IsOnline: true}},
		RainCameras:   []harvester.Camera{{ID: "c1", IsOnline: true}},
	})
	if err != nil {
		t.Fatalf("failed to construct coordinator: %v", err)
	}

	status := coord.Status()
	if !status.Enabled {
		t.Error("expected enabled=true")
	}
	if len(status.ScheduleSlots) != 2 || status.ScheduleSlots[0] != "07:30" {
		t.Errorf("unexpected schedule slots: %v", status.ScheduleSlots)
	}
	if status.NextSlot == "" || status.NextSlotAt.IsZero() {
		t.Error("expected next slot to be computed")
	}
	if status.Totals.ScheduledRuns != 0 {
		t.Errorf("expected zero scheduled runs initially, got %d", status.Totals.ScheduledRuns)
	}

	// Simulate a scheduled run for slot 07:30.
	if _, err := coord.RunScheduledHarvest(context.Background()); err != nil {
		t.Fatalf("scheduled harvest failed: %v", err)
	}

	status = coord.Status()
	if status.Totals.ScheduledRuns != 1 {
		t.Errorf("expected 1 scheduled run recorded, got %d", status.Totals.ScheduledRuns)
	}
	if status.Totals.CamerasHarvested != 2 {
		t.Errorf("expected 2 harvested cameras recorded, got %d", status.Totals.CamerasHarvested)
	}
	if !status.RainWatcher.Enabled || status.RainWatcher.CooldownMinutes != 60 {
		t.Errorf("unexpected rain watcher status: %+v", status.RainWatcher)
	}
}

func TestCoordinator_MissedSlotWatchdog(t *testing.T) {
	fetcher := &mockSnapshotFetcher{frames: map[string][]byte{"c1": generateMockJPEG(25000)}}
	predictor := &mockVisionPredictor{result: &harvester.PredictionResult{TrafficSeverity: "CLEAR"}}
	storage := &mockStorageUploader{uploads: make(map[string][]byte)}

	loc := time.FixedZone("ICT", 7*3600)
	now := time.Now().In(loc)

	// Pick a slot that is already overdue today: one hour back, clamped to
	// local midnight. Between 00:00 and 00:15 no overdue slot exists today, so
	// the watchdog has nothing to flag and the scenario is untestable.
	midnight := time.Date(now.Year(), now.Month(), now.Day(), 0, 0, 0, 0, loc)
	elapsedToday := now.Sub(midnight)
	if elapsedToday < 16*time.Minute {
		t.Skip("no slot older than the 15-minute watchdog grace period exists before 00:15 local time")
	}
	overdueBy := time.Hour
	if elapsedToday < time.Hour {
		overdueBy = elapsedToday
	}
	slotStr := now.Add(-overdueBy).Format("15:04")

	coord, err := harvester.New(harvester.Config{
		Enabled:             true,
		ScheduleHours:       slotStr,
		RainCooldownMinutes: 60,
		Concurrency:         2,
		TimeLocation:        loc,
	}, harvester.Dependencies{
		Weather:       &mockWeatherProvider{},
		Fetcher:       fetcher,
		Predictor:     predictor,
		Storage:       storage,
		HotsetCameras: []harvester.Camera{{ID: "c1", IsOnline: true}},
		RainCameras:   []harvester.Camera{{ID: "c1", IsOnline: true}},
	})
	if err != nil {
		t.Fatalf("failed to construct coordinator: %v", err)
	}

	// Because slot was 1 hour ago and not run, watchdog must flag it in MissedSlots
	status := coord.Status()
	found := false
	for _, s := range status.MissedSlots {
		if s == slotStr {
			found = true
			break
		}
	}
	if !found {
		t.Errorf("expected slot %s to be flagged in MissedSlots, got %v", slotStr, status.MissedSlots)
	}
	if status.LastSuccessAt != nil {
		t.Errorf("expected nil LastSuccessAt before any runs, got %v", status.LastSuccessAt)
	}

	// Now execute a successful run for this slot
	if _, err := coord.RunScheduledHarvest(context.Background()); err != nil {
		t.Fatalf("run harvest: %v", err)
	}

	status = coord.Status()
	if status.LastSuccessAt == nil {
		t.Errorf("expected non-nil LastSuccessAt after successful run")
	}
	if status.HistoryCoverageHours < 0 {
		t.Errorf("expected non-negative HistoryCoverageHours, got %f", status.HistoryCoverageHours)
	}
}
