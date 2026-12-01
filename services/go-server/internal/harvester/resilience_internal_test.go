package harvester

import (
	"context"
	"errors"
	"io"
	"sync"
	"testing"
	"time"
)

type fakeClock struct {
	mu  sync.Mutex
	now time.Time
}

func newFakeClock() *fakeClock {
	return &fakeClock{now: time.Date(2026, 12, 1, 6, 0, 0, 0, time.UTC)}
}

func (c *fakeClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.now
}

func (c *fakeClock) Advance(d time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.now = c.now.Add(d)
}

func TestCameraBreaker_OpenHalfOpenReset(t *testing.T) {
	clock := newFakeClock()
	breaker := newCameraBreaker(3, time.Minute, clock.Now)

	for i := 0; i < 3; i++ {
		if !breaker.allow("cam-1") {
			t.Fatalf("closed breaker rejected attempt %d", i+1)
		}
		breaker.recordFailure("cam-1")
	}
	if state := breaker.state("cam-1"); state != cameraBreakerOpen {
		t.Fatalf("expected OPEN after 3 failures, got %v", state)
	}
	if breaker.allow("cam-1") {
		t.Fatal("open breaker admitted a call before cooldown elapsed")
	}

	clock.Advance(time.Minute)
	if !breaker.allow("cam-1") {
		t.Fatal("expected the first half-open probe to be admitted")
	}
	if breaker.allow("cam-1") {
		t.Fatal("half-open breaker admitted a second concurrent probe")
	}

	// A failed probe must reopen the breaker and restart the cooldown.
	breaker.recordFailure("cam-1")
	if state := breaker.state("cam-1"); state != cameraBreakerOpen {
		t.Fatalf("expected OPEN after failed probe, got %v", state)
	}
	if breaker.allow("cam-1") {
		t.Fatal("reopened breaker admitted a call before the cooldown elapsed")
	}

	clock.Advance(time.Minute)
	if !breaker.allow("cam-1") {
		t.Fatal("expected a probe after the second cooldown")
	}
	breaker.recordSuccess("cam-1")
	if state := breaker.state("cam-1"); state != cameraBreakerClosed {
		t.Fatalf("expected CLOSED after successful probe, got %v", state)
	}
	if !breaker.allow("cam-1") {
		t.Fatal("closed breaker rejected a call")
	}
}

func TestCameraBreaker_CancelProbeReleasesHalfOpenSlot(t *testing.T) {
	clock := newFakeClock()
	breaker := newCameraBreaker(1, time.Minute, clock.Now)
	breaker.recordFailure("cam-1")
	clock.Advance(time.Minute)

	if !breaker.allow("cam-1") {
		t.Fatal("expected half-open probe")
	}
	breaker.cancelProbe("cam-1")
	if state := breaker.state("cam-1"); state != cameraBreakerHalfOpen {
		t.Fatalf("expected HALF_OPEN after probe release, got %v", state)
	}
	if !breaker.allow("cam-1") {
		t.Fatal("expected a new probe after the previous one was released")
	}
}

func TestStaleFrameCache_BoundedExpiry(t *testing.T) {
	clock := newFakeClock()
	cache := newStaleFrameCache(30*time.Second, clock.Now)
	cache.record("cam-1", []byte("frame"))

	if _, ok := cache.lookup("cam-1"); !ok {
		t.Fatal("expected freshly recorded frame to be reusable")
	}
	clock.Advance(31 * time.Second)
	if _, ok := cache.lookup("cam-1"); ok {
		t.Fatal("expired frame must not be reusable")
	}
}

type retryScriptFetcher struct {
	mu    sync.Mutex
	calls int
	err   error
	frame []byte
}

func (f *retryScriptFetcher) FetchSnapshot(ctx context.Context, cam Camera) ([]byte, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	if f.calls == 1 {
		return nil, f.err
	}
	return f.frame, nil
}

func TestFetchSnapshot_RetriesTransientErrorInsideBudget(t *testing.T) {
	fetcher := &retryScriptFetcher{err: errors.New("temporary 503"), frame: make([]byte, MinJPEGSizeBytes)}
	pipeline := NewPipeline(fetcher, &stubPredictor{}, &stubStorage{}, 1, nil)
	pipeline.fetchAttempts = 2
	pipeline.retryJitter = func(time.Duration) time.Duration { return 5 * time.Millisecond }

	started := time.Now()
	frame, err := pipeline.fetchSnapshot(context.Background(), Camera{ID: "cam-1"}, 200*time.Millisecond)
	if err != nil {
		t.Fatalf("expected retry to succeed, got %v", err)
	}
	if len(frame) != MinJPEGSizeBytes {
		t.Fatalf("unexpected frame length %d", len(frame))
	}
	if fetcher.calls != 2 {
		t.Fatalf("expected 2 fetch attempts, got %d", fetcher.calls)
	}
	if elapsed := time.Since(started); elapsed > 200*time.Millisecond {
		t.Fatalf("retry exceeded the fetch budget: %s", elapsed)
	}
}

type deadlineErrorFetcher struct {
	calls int
}

func (f *deadlineErrorFetcher) FetchSnapshot(ctx context.Context, cam Camera) ([]byte, error) {
	f.calls++
	return nil, context.DeadlineExceeded
}

func TestFetchSnapshot_DoesNotRetryExhaustedSlowCamera(t *testing.T) {
	fetcher := &deadlineErrorFetcher{}
	pipeline := NewPipeline(fetcher, &stubPredictor{}, &stubStorage{}, 1, nil)
	pipeline.retryJitter = func(time.Duration) time.Duration { return 5 * time.Millisecond }

	_, err := pipeline.fetchSnapshot(context.Background(), Camera{ID: "cam-1"}, 100*time.Millisecond)
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("expected deadline error, got %v", err)
	}
	if fetcher.calls != 1 {
		t.Fatalf("a slow camera must not be retried, got %d attempts", fetcher.calls)
	}
}

type stubPredictor struct{}

func (p *stubPredictor) Predict(ctx context.Context, cam Camera, frame []byte) (*PredictionResult, error) {
	return &PredictionResult{TrafficSeverity: "CLEAR", Confidence: 0.5}, nil
}

type stubStorage struct{}

func (s *stubStorage) Put(ctx context.Context, path string, data io.Reader) error {
	return nil
}
