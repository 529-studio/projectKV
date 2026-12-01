package harvester

import (
	"sync"
	"time"
)

// Defaults for the per-camera resilience layer. They are deliberately short:
// a camera that cannot answer within a harvest slot must stop consuming one of
// the bounded worker slots instead of being retried for the whole slot.
const (
	// DefaultCameraFailureThreshold is the number of consecutive fetch or
	// harvest failures that opens a camera's circuit breaker.
	DefaultCameraFailureThreshold = 3
	// DefaultCameraBreakerCooldown is how long an open breaker parks a camera
	// before allowing a single half-open probe.
	DefaultCameraBreakerCooldown = 2 * time.Minute
	// DefaultStaleFallbackWindow bounds how old the last good frame may be
	// before it stops being reusable as the camera's degraded state.
	DefaultStaleFallbackWindow = 15 * time.Minute
	// DefaultFetchAttempts is the total number of snapshot requests per camera
	// per harvest attempt (one initial request plus one bounded retry).
	DefaultFetchAttempts = 2
	// DefaultRetryJitterCap caps the randomised pause between fetch attempts.
	DefaultRetryJitterCap = 100 * time.Millisecond
)

// cameraBreakerState is the lifecycle state of a per-camera circuit breaker.
type cameraBreakerState uint8

const (
	cameraBreakerClosed cameraBreakerState = iota
	cameraBreakerOpen
	cameraBreakerHalfOpen
)

type cameraBreakerEntry struct {
	state    cameraBreakerState
	failures int
	openedAt time.Time
	probing  bool
}

// cameraBreaker tracks consecutive failures per camera independently of every
// other camera. Unlike the analyzer-wide breaker in hotset, a dead feed must
// only park the camera that owns it.
type cameraBreaker struct {
	mu        sync.Mutex
	threshold int
	cooldown  time.Duration
	now       func() time.Time
	entries   map[string]*cameraBreakerEntry
}

func newCameraBreaker(threshold int, cooldown time.Duration, now func() time.Time) *cameraBreaker {
	if threshold <= 0 {
		threshold = DefaultCameraFailureThreshold
	}
	if cooldown <= 0 {
		cooldown = DefaultCameraBreakerCooldown
	}
	if now == nil {
		now = time.Now
	}
	return &cameraBreaker{
		threshold: threshold,
		cooldown:  cooldown,
		now:       now,
		entries:   make(map[string]*cameraBreakerEntry),
	}
}

// allow reports whether the camera may be dispatched. An open breaker whose
// cooldown has elapsed transitions to half-open and permits exactly one probe;
// concurrent callers are rejected until that probe records an outcome.
func (b *cameraBreaker) allow(cameraID string) bool {
	b.mu.Lock()
	defer b.mu.Unlock()

	e, ok := b.entries[cameraID]
	if !ok {
		return true
	}

	switch e.state {
	case cameraBreakerOpen:
		if b.now().Sub(e.openedAt) >= b.cooldown {
			e.state = cameraBreakerHalfOpen
			e.probing = true
			return true
		}
		return false
	case cameraBreakerHalfOpen:
		if e.probing {
			return false
		}
		e.probing = true
		return true
	default:
		return true
	}
}

// cancelProbe releases a half-open probe that was granted but never executed
// (for example because the harvest context was cancelled before dispatch).
func (b *cameraBreaker) cancelProbe(cameraID string) {
	b.mu.Lock()
	defer b.mu.Unlock()

	e, ok := b.entries[cameraID]
	if ok && e.state == cameraBreakerHalfOpen {
		e.probing = false
	}
}

// recordSuccess clears all failure state for the camera.
func (b *cameraBreaker) recordSuccess(cameraID string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	delete(b.entries, cameraID)
}

// recordFailure advances the camera's consecutive-failure count and opens the
// breaker at the configured threshold. A failed half-open probe reopens it.
func (b *cameraBreaker) recordFailure(cameraID string) {
	b.mu.Lock()
	defer b.mu.Unlock()

	e, ok := b.entries[cameraID]
	if !ok {
		e = &cameraBreakerEntry{}
		b.entries[cameraID] = e
	}

	now := b.now()
	if e.state == cameraBreakerHalfOpen || e.state == cameraBreakerOpen {
		e.state = cameraBreakerOpen
		e.openedAt = now
		e.probing = false
		e.failures++
		return
	}

	e.failures++
	if e.failures >= b.threshold {
		e.state = cameraBreakerOpen
		e.openedAt = now
	}
}

// state reports the current breaker state without transitioning it.
func (b *cameraBreaker) state(cameraID string) cameraBreakerState {
	b.mu.Lock()
	defer b.mu.Unlock()

	e, ok := b.entries[cameraID]
	if !ok {
		return cameraBreakerClosed
	}
	return e.state
}

type lastGoodFrame struct {
	frame []byte
	at    time.Time
}

// staleFrameCache retains the last validated frame per camera so a failed
// fetch can be classified as a bounded stale degradation instead of an
// immediate unknown. Frames are never re-uploaded as fresh ground truth.
type staleFrameCache struct {
	mu      sync.RWMutex
	window  time.Duration
	now     func() time.Time
	entries map[string]lastGoodFrame
}

func newStaleFrameCache(window time.Duration, now func() time.Time) *staleFrameCache {
	if window < 0 {
		window = 0
	}
	if now == nil {
		now = time.Now
	}
	return &staleFrameCache{
		window:  window,
		now:     now,
		entries: make(map[string]lastGoodFrame),
	}
}

func (c *staleFrameCache) setWindow(window time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if window < 0 {
		window = 0
	}
	c.window = window
}

func (c *staleFrameCache) record(cameraID string, frame []byte) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.entries[cameraID] = lastGoodFrame{frame: frame, at: c.now()}
}

func (c *staleFrameCache) lookup(cameraID string) (lastGoodFrame, bool) {
	c.mu.RLock()
	defer c.mu.RUnlock()

	e, ok := c.entries[cameraID]
	if !ok {
		return lastGoodFrame{}, false
	}
	if c.now().Sub(e.at) > c.window {
		return lastGoodFrame{}, false
	}
	return e, true
}

// PipelineStats is the cumulative resilience counter set exposed for
// observability. All values are lifetime totals since process start.
type PipelineStats struct {
	Degraded         int64 `json:"degraded"`
	BreakerSkipped   int64 `json:"breaker_skipped"`
	StaleFallbacks   int64 `json:"stale_fallbacks"`
	UnknownFallbacks int64 `json:"unknown_fallbacks"`
}
