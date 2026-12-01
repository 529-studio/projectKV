package hotset

import (
	"context"
	"errors"
	"sync"
	"testing"
	"time"
)

type controllableAnalyzer struct {
	mu      sync.Mutex
	fail    bool
	failOn  string
	calls   int
	verdict Verdict
}

func (a *controllableAnalyzer) Analyze(ctx context.Context, cam Camera) (Verdict, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.calls++
	if a.fail && (a.failOn == "" || a.failOn == cam.ID) {
		return Verdict{}, feedError{cameraID: cam.ID, reason: "snapshot timeout"}
	}
	v := a.verdict
	v.CameraID = cam.ID
	return v, nil
}

func (a *controllableAnalyzer) setFail(fail bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.fail = fail
}

func (a *controllableAnalyzer) callCount() int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.calls
}

func TestCameraBreaker_OpenHalfOpenReset(t *testing.T) {
	clock := newFakeClock(time.Date(2026, 12, 1, 6, 0, 0, 0, time.UTC))
	breaker := newCameraBreaker(3, time.Minute, clock.Now)

	for i := range 3 {
		if !breaker.allow("cam-1") {
			t.Fatalf("closed breaker rejected attempt %d", i+1)
		}
		breaker.recordFailure("cam-1")
	}
	if state := breaker.state("cam-1"); state != cameraBreakerOpen {
		t.Fatalf("expected OPEN after 3 feed failures, got %v", state)
	}
	if breaker.allow("cam-1") {
		t.Fatal("open breaker admitted a call before cooldown")
	}

	clock.Advance(time.Minute)
	if !breaker.allow("cam-1") {
		t.Fatal("expected one half-open probe after cooldown")
	}
	if breaker.allow("cam-1") {
		t.Fatal("half-open breaker admitted a second concurrent probe")
	}

	breaker.recordFailure("cam-1")
	if state := breaker.state("cam-1"); state != cameraBreakerOpen {
		t.Fatalf("expected OPEN after failed probe, got %v", state)
	}

	clock.Advance(time.Minute)
	if !breaker.allow("cam-1") {
		t.Fatal("expected probe after second cooldown")
	}
	breaker.recordSuccess("cam-1")
	if state := breaker.state("cam-1"); state != cameraBreakerClosed {
		t.Fatalf("expected CLOSED after successful probe, got %v", state)
	}
}

func TestScheduler_CameraBreakerParksDeadFeedAndKeepsLastGood(t *testing.T) {
	clock := newFakeClock(time.Date(2026, 12, 1, 6, 0, 0, 0, time.UTC))
	cam := Camera{ID: "cam-1", Name: "Cam 1"}
	reg := NewRegistry([]Camera{cam}, time.Hour)
	analyzer := &controllableAnalyzer{verdict: Verdict{
		Severity:      SeverityModerate,
		FloodSeverity: SeverityDry,
		Confidence:    0.9,
		Source:        "onnx",
	}}
	sched := NewScheduler(reg, analyzer, time.Minute, 1, nil, discardLogger())
	store := NewStore(3 * time.Minute)
	sched.SetStore(store)
	sched.SetCameraBreakerClock(clock.Now)

	ctx := context.Background()

	// Cycle 1: healthy feed, seeds the last-good verdict.
	sched.Cycle(ctx)

	// Cycles 2-4: feed failures serve the bounded stale verdict.
	analyzer.setFail(true)
	for i := range 3 {
		sched.Cycle(ctx)
		v, ok := store.Get(cam.ID)
		if !ok {
			t.Fatalf("failure cycle %d: no verdict stored", i+2)
		}
		if v.Source != "stale_fallback" || !v.Stale || v.Severity != SeverityModerate {
			t.Fatalf("failure cycle %d: expected stale last-good verdict, got %+v", i+2, v)
		}
	}

	callsBeforeSkip := analyzer.callCount()
	// Cycle 5: the per-camera breaker is open, so analysis is skipped.
	sched.Cycle(ctx)
	if got := analyzer.callCount(); got != callsBeforeSkip {
		t.Fatalf("open breaker issued %d analyzer calls, want 0", got-callsBeforeSkip)
	}
	v, _ := store.Get(cam.ID)
	if v.Source != "camera_breaker" || !v.Stale || v.Severity != SeverityModerate {
		t.Fatalf("breaker skip must preserve the last good verdict, got %+v", v)
	}

	stats := sched.Stats()
	if stats.Cycles != 5 || stats.Analyzed != 1 || stats.Degraded != 4 ||
		stats.BreakerSkipped != 1 || stats.StaleFallbacks != 4 || stats.UnknownFallbacks != 0 {
		t.Fatalf("unexpected stats after breaker open: %+v", stats)
	}

	// Cycle 6: after the cooldown the half-open probe succeeds and resets state.
	clock.Advance(DefaultCameraBreakerCooldown)
	analyzer.setFail(false)
	sched.Cycle(ctx)
	v, _ = store.Get(cam.ID)
	if v.Source != "onnx" || v.Stale {
		t.Fatalf("expected fresh onnx verdict after recovery, got %+v", v)
	}
	if state := sched.cameraBreaker.state(cam.ID); state != cameraBreakerClosed {
		t.Fatalf("expected camera breaker CLOSED after recovery, got %v", state)
	}

	// Cycle 7: steady state keeps analysing.
	sched.Cycle(ctx)
	stats = sched.Stats()
	if stats.Cycles != 7 || stats.Analyzed != 3 || stats.Degraded != 4 || stats.BreakerSkipped != 1 {
		t.Fatalf("unexpected stats after recovery: %+v", stats)
	}
}

func TestScheduler_StaleFallbackBoundExpiry(t *testing.T) {
	cam := Camera{ID: "cam-1"}
	cases := []struct {
		name      string
		observed  time.Time
		wantStale bool
	}{
		{name: "inside bound", observed: time.Now().Add(-30 * time.Second), wantStale: true},
		{name: "outside bound", observed: time.Now().Add(-10 * time.Minute), wantStale: false},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			reg := NewRegistry([]Camera{cam}, time.Hour)
			analyzer := &controllableAnalyzer{fail: true}
			sched := NewScheduler(reg, analyzer, time.Minute, 1, nil, discardLogger())
			store := NewStore(3 * time.Minute)
			store.Set(Verdict{
				CameraID:      cam.ID,
				Severity:      SeverityHeavy,
				FloodSeverity: SeverityDry,
				Confidence:    0.8,
				Source:        "onnx",
				ObservedAt:    tc.observed,
				Timestamp:     tc.observed,
			})
			sched.SetStore(store)
			sched.SetStaleFallbackWindow(2 * time.Minute)

			sched.Cycle(context.Background())

			v, _ := store.Get(cam.ID)
			if tc.wantStale {
				if v.Source != "stale_fallback" || v.Severity != SeverityHeavy {
					t.Fatalf("expected stale fallback, got %+v", v)
				}
				if stats := sched.Stats(); stats.StaleFallbacks != 1 || stats.UnknownFallbacks != 0 {
					t.Fatalf("unexpected stats: %+v", stats)
				}
				return
			}

			if v.Source != "fallback" || v.Severity != SeverityUnknown {
				t.Fatalf("expected unknown fallback after bound expiry, got %+v", v)
			}
			if stats := sched.Stats(); stats.StaleFallbacks != 0 || stats.UnknownFallbacks != 1 {
				t.Fatalf("unexpected stats: %+v", stats)
			}
		})
	}
}

func TestScheduler_EngineFailureDuringHalfOpenProbeDoesNotParkCamera(t *testing.T) {
	clock := newFakeClock(time.Date(2026, 12, 1, 6, 0, 0, 0, time.UTC))
	reg := NewRegistry([]Camera{{ID: "cam-1", Name: "Cam 1"}}, time.Hour)
	analyzer := &phaseAnalyzer{mode: analyzerFeedFailure}
	sched := NewScheduler(reg, analyzer, time.Minute, 1, nil, discardLogger())
	sched.SetCameraBreakerClock(clock.Now)

	ctx := context.Background()
	for range DefaultCameraFailureThreshold {
		sched.Cycle(ctx)
	}
	if state := sched.cameraBreaker.state("cam-1"); state != cameraBreakerOpen {
		t.Fatalf("expected OPEN after %d feed failures, got %v", DefaultCameraFailureThreshold, state)
	}

	// The cooldown elapses and the probe reaches the inference engine, which is
	// down. That is not evidence about the feed, so the probe must be released.
	clock.Advance(DefaultCameraBreakerCooldown)
	analyzer.setMode(analyzerEngineFailure)
	sched.Cycle(ctx)
	if state := sched.cameraBreaker.state("cam-1"); state != cameraBreakerHalfOpen {
		t.Fatalf("expected HALF_OPEN after engine-class probe failure, got %v", state)
	}

	analyzer.setMode(analyzerSuccess)
	callsBefore := analyzer.callCount()
	sched.Cycle(ctx)
	if got := analyzer.callCount(); got != callsBefore+1 {
		t.Fatalf("camera was parked after an engine failure during the probe: analyzer calls %d -> %d", callsBefore, got)
	}
	if state := sched.cameraBreaker.state("cam-1"); state != cameraBreakerClosed {
		t.Fatalf("expected CLOSED after the recovered probe, got %v", state)
	}
}

const (
	analyzerSuccess = iota
	analyzerFeedFailure
	analyzerEngineFailure
)

// phaseAnalyzer switches between healthy, feed-failure, and engine-failure
// outcomes so a test can drive a camera through breaker transitions.
type phaseAnalyzer struct {
	mu    sync.Mutex
	mode  int
	calls int
}

func (a *phaseAnalyzer) Analyze(ctx context.Context, cam Camera) (Verdict, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.calls++
	switch a.mode {
	case analyzerFeedFailure:
		return Verdict{}, feedError{cameraID: cam.ID, reason: "snapshot timeout"}
	case analyzerEngineFailure:
		return Verdict{}, errors.New("cv-engine unavailable")
	default:
		return Verdict{
			Severity:      SeverityClear,
			FloodSeverity: SeverityDry,
			Confidence:    0.9,
			Source:        "onnx",
		}, nil
	}
}

func (a *phaseAnalyzer) setMode(mode int) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.mode = mode
}

func (a *phaseAnalyzer) callCount() int {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.calls
}

func TestScheduler_CycleCounterAccuracy(t *testing.T) {
	cameras := []Camera{{ID: "cam_live"}, {ID: "cam_dead"}}
	reg := NewRegistry(cameras, time.Hour)
	analyzer := &controllableAnalyzer{
		fail:   true,
		failOn: "cam_dead",
		verdict: Verdict{
			Severity:      SeverityClear,
			FloodSeverity: SeverityDry,
			Source:        "onnx",
		},
	}
	sched := NewScheduler(reg, analyzer, time.Minute, 2, nil, discardLogger())

	sched.Cycle(context.Background())

	cycle := sched.LastCycle()
	if cycle.Cameras != 2 || cycle.Analyzed != 1 || cycle.Degraded != 1 ||
		cycle.BreakerSkipped != 0 || cycle.StaleFallbacks != 0 || cycle.UnknownFallbacks != 1 {
		t.Fatalf("unexpected cycle stats: %+v", cycle)
	}

	stats := sched.Stats()
	if stats.Cycles != 1 || stats.Analyzed != 1 || stats.Degraded != 1 ||
		stats.BreakerSkipped != 0 || stats.StaleFallbacks != 0 || stats.UnknownFallbacks != 1 {
		t.Fatalf("unexpected cumulative stats: %+v", stats)
	}
}
