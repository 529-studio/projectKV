package hotset

import (
	"sync"
	"time"
)

// Defaults for Hot Set per-camera feed resilience. The shared CircuitBreaker
// guards the inference engine; these values guard one camera's upstream feed.
const (
	// DefaultCameraFailureThreshold opens a camera's breaker after this many
	// consecutive feed failures.
	DefaultCameraFailureThreshold = 3
	// DefaultCameraBreakerCooldown parks a dead camera for this long before a
	// single half-open probe is allowed.
	DefaultCameraBreakerCooldown = 2 * time.Minute
	// DefaultStaleFallbackWindow bounds how old the last good verdict may be
	// before a failed feed degrades to UNKNOWN instead of a stale verdict.
	DefaultStaleFallbackWindow = 5 * time.Minute
)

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

// cameraBreaker tracks consecutive feed failures per camera. A single dead
// feed must never park another camera, so this state is keyed by camera and
// kept separate from the shared engine breaker.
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

func (b *cameraBreaker) setClock(now func() time.Time) {
	if now == nil {
		now = time.Now
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	b.now = now
}

// allow reports whether the camera may be analysed. An open breaker whose
// cooldown elapsed transitions to half-open and grants one probe.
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

// cancelProbe releases a half-open probe that was granted but produced an
// outcome unrelated to the feed (an engine or storage failure). Without this
// the entry would stay HALF_OPEN with probing set, rejecting every future
// dispatch and parking a healthy camera indefinitely.
func (b *cameraBreaker) cancelProbe(cameraID string) {
	b.mu.Lock()
	defer b.mu.Unlock()

	e, ok := b.entries[cameraID]
	if ok && e.state == cameraBreakerHalfOpen {
		e.probing = false
	}
}

func (b *cameraBreaker) recordSuccess(cameraID string) {
	b.mu.Lock()
	defer b.mu.Unlock()
	delete(b.entries, cameraID)
}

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

func (b *cameraBreaker) state(cameraID string) cameraBreakerState {
	b.mu.Lock()
	defer b.mu.Unlock()

	e, ok := b.entries[cameraID]
	if !ok {
		return cameraBreakerClosed
	}
	return e.state
}

// verdictStaleCache retains the last positive verdict per camera. It is used
// only to serve a bounded stale status when a feed fails; degraded verdicts are
// never stored, so scavenging an UNKNOWN cannot pin a camera to UNKNOWN.
type verdictStaleCache struct {
	mu      sync.Mutex
	window  time.Duration
	now     func() time.Time
	entries map[string]Verdict
}

func newVerdictStaleCache(window time.Duration, now func() time.Time) *verdictStaleCache {
	if window < 0 {
		window = 0
	}
	if now == nil {
		now = time.Now
	}
	return &verdictStaleCache{
		window:  window,
		now:     now,
		entries: make(map[string]Verdict),
	}
}

func (c *verdictStaleCache) setWindow(window time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if window < 0 {
		window = 0
	}
	c.window = window
}

func (c *verdictStaleCache) store(v Verdict) {
	if isDegradedVerdictSource(v.Source) {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.entries[v.CameraID] = v
}

func (c *verdictStaleCache) bound() time.Duration {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.window
}

func (c *verdictStaleCache) lookup(cameraID string) (Verdict, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()

	v, ok := c.entries[cameraID]
	if !ok {
		return Verdict{}, false
	}
	obs := v.ObservedAt
	if obs.IsZero() {
		obs = v.Timestamp
	}
	if obs.IsZero() || c.now().Sub(obs) > c.window {
		return Verdict{}, false
	}
	return v, true
}

func isDegradedVerdictSource(source string) bool {
	switch source {
	case "", "fallback", "circuit_breaker", "budget_breaker", "stale_fallback", "camera_breaker":
		return true
	default:
		return false
	}
}
