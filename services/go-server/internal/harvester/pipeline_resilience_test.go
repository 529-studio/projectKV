package harvester_test

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/harvester"
)

// resilienceFetcher serves per-camera frames or errors and counts requests.
type resilienceFetcher struct {
	mu     sync.Mutex
	frames map[string][]byte
	errs   map[string]error
	fail   bool
	calls  int
}

func (f *resilienceFetcher) FetchSnapshot(ctx context.Context, cam harvester.Camera) ([]byte, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	if f.fail {
		return nil, errors.New("upstream timed out")
	}
	if err, ok := f.errs[cam.ID]; ok {
		return nil, err
	}
	if frame, ok := f.frames[cam.ID]; ok {
		return frame, nil
	}
	return nil, errors.New("camera not found")
}

func (f *resilienceFetcher) setFail(fail bool) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.fail = fail
}

func (f *resilienceFetcher) callCount() int {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.calls
}

func TestPipeline_HarvestReportCounterAccuracy(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &resilienceFetcher{
		frames: map[string][]byte{
			"cam_good": generateMockJPEG(25000),
			"cam_bad":  generateMockJPEG(1200), // below the 20 KB floor
		},
		errs: map[string]error{"cam_dead": errors.New("snapshot returned status 503")},
	}
	pipeline := harvester.NewPipeline(fetcher, &mockVisionPredictor{}, newMockStorageUploader(), 4, loc)

	cameras := []harvester.Camera{
		{ID: "cam_good", IsOnline: true},
		{ID: "cam_bad", IsOnline: true},
		{ID: "cam_dead", IsOnline: true},
		{ID: "cam_offline", IsOnline: false},
		{ID: "cam_ghost", IsOnline: true, IsGhost: true},
	}

	report, err := pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil)
	if err != nil {
		t.Fatalf("harvest returned error: %v", err)
	}

	if report.Total != 5 || report.Eligible != 3 || report.SkippedOffline != 2 {
		t.Errorf("unexpected report totals: %+v", report)
	}
	if report.Harvested != 1 {
		t.Errorf("expected 1 harvested camera, got %d", report.Harvested)
	}
	if report.UnknownFallbacks != 2 || report.StaleFallbacks != 0 || report.BreakerSkipped != 0 {
		t.Errorf("unexpected degraded breakdown: %+v", report)
	}
	if report.Degraded != 2 {
		t.Errorf("expected 2 degraded cameras, got %d", report.Degraded)
	}

	stats := pipeline.Stats()
	if stats.Degraded != 2 || stats.UnknownFallbacks != 2 || stats.StaleFallbacks != 0 || stats.BreakerSkipped != 0 {
		t.Errorf("unexpected cumulative stats: %+v", stats)
	}
}

func TestPipeline_BreakerStopsDeadCameraAfterThreshold(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &resilienceFetcher{fail: true}
	pipeline := harvester.NewPipeline(fetcher, &mockVisionPredictor{}, newMockStorageUploader(), 1, loc)
	cameras := []harvester.Camera{{ID: "cam_dead", IsOnline: true}}

	for run := 1; run <= 3; run++ {
		report, err := pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil)
		if err != nil {
			t.Fatalf("run %d: harvest returned error: %v", run, err)
		}
		if report.UnknownFallbacks != 1 || report.BreakerSkipped != 0 {
			t.Fatalf("run %d: expected one unknown fallback, got %+v", run, report)
		}
	}

	callsBeforeSkip := fetcher.callCount()
	report, err := pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil)
	if err != nil {
		t.Fatalf("skipped run returned error: %v", err)
	}
	if report.BreakerSkipped != 1 || report.UnknownFallbacks != 0 {
		t.Fatalf("expected the open breaker to skip the camera, got %+v", report)
	}
	if got := fetcher.callCount(); got != callsBeforeSkip {
		t.Fatalf("open breaker issued %d new upstream calls, want 0", got-callsBeforeSkip)
	}
	if report.Degraded != 1 {
		t.Fatalf("expected one degraded camera on the skipped run, got %d", report.Degraded)
	}

	stats := pipeline.Stats()
	if stats.BreakerSkipped != 1 || stats.UnknownFallbacks != 3 || stats.Degraded != 4 {
		t.Fatalf("unexpected cumulative stats: %+v", stats)
	}
}

func TestPipeline_StaleFallbackBoundExpiry(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &resilienceFetcher{frames: map[string][]byte{"cam_1": generateMockJPEG(25000)}}
	pipeline := harvester.NewPipeline(fetcher, &mockVisionPredictor{}, newMockStorageUploader(), 1, loc)
	pipeline.SetStaleFallbackWindow(500 * time.Millisecond)
	cameras := []harvester.Camera{{ID: "cam_1", IsOnline: true}}

	if report, err := pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil); err != nil || report.Harvested != 1 {
		t.Fatalf("initial harvest failed: report=%+v err=%v", report, err)
	}

	fetcher.setFail(true)

	report, err := pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil)
	if err != nil {
		t.Fatalf("stale run returned error: %v", err)
	}
	if report.StaleFallbacks != 1 || report.UnknownFallbacks != 0 {
		t.Fatalf("expected a stale fallback inside the window, got %+v", report)
	}
	if report.Degraded != 1 || report.Harvested != 0 {
		t.Fatalf("stale fallback must count as degraded and not harvested: %+v", report)
	}

	time.Sleep(650 * time.Millisecond)

	report, err = pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil)
	if err != nil {
		t.Fatalf("expired run returned error: %v", err)
	}
	if report.UnknownFallbacks != 1 || report.StaleFallbacks != 0 {
		t.Fatalf("expected unknown fallback after the stale bound expired, got %+v", report)
	}

	stats := pipeline.Stats()
	if stats.StaleFallbacks != 1 || stats.UnknownFallbacks != 1 || stats.Degraded != 2 {
		t.Fatalf("unexpected cumulative stats: %+v", stats)
	}
}

// blockingFetcher waits for the per-camera context deadline without mutating
// shared state, so the burst test is race-safe.
type blockingFetcher struct{}

func (b *blockingFetcher) FetchSnapshot(ctx context.Context, cam harvester.Camera) ([]byte, error) {
	<-ctx.Done()
	return nil, ctx.Err()
}

func TestPipeline_SlowUpstreamBurstFailsFastWithinOneBudget(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	pipeline := harvester.NewPipeline(&blockingFetcher{}, &mockVisionPredictor{}, newMockStorageUploader(), 15, loc)
	pipeline.SetSnapshotFetchTimeout(50 * time.Millisecond)

	cameras := make([]harvester.Camera, 0, 15)
	for i := range 15 {
		cameras = append(cameras, harvester.Camera{ID: "cam_" + string(rune('a'+i)), IsOnline: true})
	}

	started := time.Now()
	report, err := pipeline.HarvestCamerasReport(context.Background(), cameras, harvester.ScopeScheduled, nil)
	elapsed := time.Since(started)

	if err != nil {
		t.Fatalf("burst harvest returned error: %v", err)
	}
	if report.Degraded != 15 || report.Harvested != 0 {
		t.Fatalf("expected all 15 slow cameras degraded, got %+v", report)
	}
	if elapsed > time.Second {
		t.Fatalf("slow burst took %s; each camera must fail inside its own fetch budget", elapsed)
	}
}

func TestCoordinator_StatusExposesDegradedTotals(t *testing.T) {
	loc := time.FixedZone("ICT", 7*3600)
	fetcher := &resilienceFetcher{
		frames: map[string][]byte{"cam_live": generateMockJPEG(25000)},
		errs:   map[string]error{"cam_dead": errors.New("snapshot returned status 503")},
	}
	coord, err := harvester.New(harvester.Config{
		Enabled:       true,
		ScheduleHours: "07:30",
		Concurrency:   2,
		TimeLocation:  loc,
	}, harvester.Dependencies{
		Fetcher:       fetcher,
		Predictor:     &mockVisionPredictor{},
		Storage:       newMockStorageUploader(),
		HotsetCameras: []harvester.Camera{{ID: "cam_live", IsOnline: true}, {ID: "cam_dead", IsOnline: true}},
	})
	if err != nil {
		t.Fatalf("failed to construct coordinator: %v", err)
	}

	if _, err := coord.RunScheduledHarvest(context.Background()); err != nil {
		t.Fatalf("harvest returned error: %v", err)
	}

	status := coord.Status()
	if status.Totals.CamerasDegraded != 1 {
		t.Errorf("expected 1 lifetime degraded camera, got %d", status.Totals.CamerasDegraded)
	}
	if status.Totals.CamerasFailed != 1 {
		t.Errorf("expected 1 lifetime failed camera, got %d", status.Totals.CamerasFailed)
	}
	stats := coord.Pipeline().Stats()
	if stats.Degraded != 1 || stats.UnknownFallbacks != 1 {
		t.Errorf("unexpected pipeline stats: %+v", stats)
	}
}
