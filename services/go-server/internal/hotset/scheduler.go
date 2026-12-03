// Package hotset implements the Hot Set Pool scheduler described in
// docs/SYSTEM_DESIGN.md: inference/analysis runs on a fixed schedule against
// a small, bounded set of cameras (actively viewed + pinned + fixed critical
// choke points), completely decoupled from how many users are looking at
// any given camera. Whether 1 person or 100,000 people view a camera,
// analysis for that camera still runs exactly once per interval.
package hotset

import (
	"context"
	"errors"
	"log/slog"
	"sync"
	"sync/atomic"
	"time"
)

// RoadwayRegion represents a directional carriageway polygon and its allocated
// capacity share forwarded to the inference engine (ADR-012 D1).
type RoadwayRegion struct {
	RegionID      string      `json:"region_id"`
	Direction     string      `json:"direction"` // "a" (approaching/near) or "b" (receding/far)
	Polygon       [][]float64 `json:"polygon"`   // Normalized [[x, y], ...] in [0, 1] range
	CapacityShare float64     `json:"capacity_share"`
}

// VehicleCounts represents detected vehicle counts broken down by classification.
type VehicleCounts struct {
	Motorcycle int `json:"motorcycle"`
	Car        int `json:"car"`
	Bus        int `json:"bus"`
	Truck      int `json:"truck"`
	Container  int `json:"container"`
}

// Total returns the raw sum of all vehicle counts regardless of class.
func (v VehicleCounts) Total() int {
	return v.Motorcycle + v.Car + v.Bus + v.Truck + v.Container
}

// DirectionalVerdict captures traffic and flood metrics for one directional
// carriageway of a corridor (ADR-012 D1).
type DirectionalVerdict struct {
	Direction       string        `json:"direction"` // "a" or "b"
	RegionID        string        `json:"region_id"`
	Severity        string        `json:"severity"` // "CLEAR" | "MODERATE" | "HEAVY" | "CONGESTED"
	SaturationIndex float64       `json:"saturation_index"`
	PCUTotal        float64       `json:"pcu_total"`
	CapacityShare   float64       `json:"capacity_share"`
	VehicleCounts   VehicleCounts `json:"vehicle_counts,omitempty"`
	WaterRatio      float64       `json:"water_ratio,omitempty"`
}

// Camera is the minimal identity needed to schedule analysis for a feed.
// SnapshotURL points at the already-cached proxy endpoint (services/node-server
// or its Go successor), never directly at the upstream DOT portal.
type Camera struct {
	ID          string
	Name        string
	SnapshotURL string
	// Zone is used later by the notification layer to route alerts to
	// subscribers of that geographic area (see internal/notify).
	Zone              string
	BaseCapacity      float64
	Regions           []RoadwayRegion
	DirectionCoverage string
	IsCorridor        bool
}

// Analyzer is the pluggable adapter interface. Concrete implementations:
// mock (Phase 1 testing), Cloud Vision API (Gemini/GPT-4V, Phase 1 flood MVP),
// self-hosted ONNX/YOLO via the Python cv-engine service (Phase 2).
// This mirrors the "Pluggable Adapter Pattern" in SYSTEM_DESIGN.md so the
// scheduler and API contract never change as the backend model evolves.
type Analyzer interface {
	// Analyze fetches/receives the current snapshot for cam and returns a
	// verdict. Implementations must respect ctx cancellation/deadline.
	Analyze(ctx context.Context, cam Camera) (Verdict, error)
}

// feedErrorMarker is the optional interface an Analyzer error implements to
// distinguish a broken camera feed (snapshot unreachable, HTTP error, empty
// body) from an inference-engine outage. The scheduler must never open the
// shared circuit breaker for a single camera's dead feed: doing so would park
// every other camera in the Hot Set behind an OPEN breaker even though the
// analyzer itself is healthy.
type feedErrorMarker interface {
	IsFeedError() bool
}

// isFeedError reports whether err (or any error it wraps) is a camera feed
// failure. It uses errors.As so wrapped feed errors are still recognised
// without importing the analyzer package that owns the concrete type.
func isFeedError(err error) bool {
	var marker feedErrorMarker
	if errors.As(err, &marker) {
		return marker.IsFeedError()
	}
	return false
}

// Verdict is intentionally generic so the same scheduler serves both traffic
// congestion analysis and flood detection — only the Analyzer implementation
// and the meaning of Severity differ.
type Verdict struct {
	CameraID        string               `json:"camera_id"`
	Severity        string               `json:"severity"`                 // Traffic severity: e.g. "CLEAR" | "MODERATE" | "HEAVY" | "CONGESTED"
	FloodSeverity   string               `json:"flood_severity,omitempty"` // Flood severity: "DRY" | "WET" | "FLOODED_SHALLOW" | "FLOODED_DEEP" | "UNKNOWN"
	Confidence      float64              `json:"confidence"`
	Source          string               `json:"source"` // "mock" | "vlm" | "onnx"
	ObservedAt      time.Time            `json:"observed_at"`
	Stale           bool                 `json:"stale"`
	Timestamp       time.Time            `json:"timestamp"`
	RawFrame        []byte               `json:"-"` // Direct analyzed frame bytes (unexported from JSON)
	SaturationIndex float64              `json:"saturation_index"`
	PCUTotal        float64              `json:"pcu_total"`
	Directions      []DirectionalVerdict `json:"directions,omitempty"`

	// Physical hazard layer (Issue #401, ADR-013 D6).
	//
	// Pointers are mandatory: `omitempty` on a bare float64 would erase a measured
	// 0.0 and make "dry, verified" indistinguishable from "never measured". Because
	// TrafficStatusResponse, FloodStatusResponse and HotsetStatusResponse all marshal
	// this struct, these five tags carry the fields to every endpoint at once.
	FloodDepthCm         *float64 `json:"flood_depth_cm,omitempty"`     // nil unmeasured; 0.0 measured dry
	FloodHazardLevel     *int     `json:"flood_hazard_level,omitempty"` // 1|2|3; nil unknown
	FloodHazardBasis     string   `json:"flood_hazard_basis,omitempty"`
	FloodDepthConfidence string   `json:"flood_depth_confidence,omitempty"`
	FloodCalibrationRef  string   `json:"flood_calibration_ref,omitempty"`
}

// SeverityRank maps severity strings to a numerical rank for worst-direction pinning (ADR-012 D1).
func SeverityRank(s string) int {
	switch s {
	case SeverityCongested:
		return 4
	case SeverityHeavy:
		return 3
	case SeverityModerate:
		return 2
	case SeverityClear:
		return 1
	default:
		return 0
	}
}

// OnVerdict is called for every successful analysis result. The caller
// (main wiring) is expected to fan this out to the state store and, when a
// verdict crosses an alert threshold, to the notification service.
type OnVerdict func(Verdict)

// Registry tracks which cameras currently belong to the Hot Set: cameras
// with active viewers, pinned cameras, plus a fixed list of critical points
// (e.g. Cat Lai, My Thuy, An Suong, and known flood hotspots). It is the
// caller's responsibility to call Touch whenever a client views or pins a
// camera; entries expire from the "active viewer" bucket automatically.
type Registry struct {
	mu        sync.Mutex
	fixed     map[string]Camera // never expires: critical choke points / flood hotspots
	active    map[string]activeEntry
	activeTTL time.Duration
	onTouch   func(camID string)
}

type activeEntry struct {
	cam       Camera
	expiresAt time.Time
}

func NewRegistry(fixed []Camera, activeTTL time.Duration) *Registry {
	f := make(map[string]Camera, len(fixed))
	for _, c := range fixed {
		f[c.ID] = c
	}
	return &Registry{
		fixed:     f,
		active:    make(map[string]activeEntry),
		activeTTL: activeTTL,
	}
}

// SetOnTouch registers an optional callback invoked whenever Touch is called.
// Used by Scheduler to immediately reset adaptive cadence backoff when a viewer
// accesses a camera.
func (r *Registry) SetOnTouch(fn func(camID string)) {
	r.mu.Lock()
	r.onTouch = fn
	r.mu.Unlock()
}

// Touch marks cam as actively viewed/pinned, extending its presence in the
// Hot Set for activeTTL from now. Call this from the HTTP handler that
// serves a camera snapshot/view request, and separately when a camera is
// pinned to the dock (pins should probably use a longer TTL than casual
// views — pass a Registry per bucket, or extend this type with two TTLs,
// if that distinction matters for your traffic pattern).
func (r *Registry) Touch(cam Camera) {
	r.mu.Lock()
	r.active[cam.ID] = activeEntry{cam: cam, expiresAt: time.Now().Add(r.activeTTL)}
	cb := r.onTouch
	r.mu.Unlock()
	if cb != nil {
		cb(cam.ID)
	}
}

// Snapshot returns the current Hot Set: all fixed cameras plus any active
// camera whose TTL has not yet expired. Expired entries are pruned here.
func (r *Registry) Snapshot() []Camera {
	r.mu.Lock()
	defer r.mu.Unlock()

	now := time.Now()
	out := make([]Camera, 0, len(r.fixed)+len(r.active))
	for _, c := range r.fixed {
		out = append(out, c)
	}
	for id, e := range r.active {
		if now.After(e.expiresAt) {
			delete(r.active, id)
			continue
		}
		if _, isFixed := r.fixed[id]; isFixed {
			continue // avoid double-counting
		}
		out = append(out, e.cam)
	}
	return out
}

// SchedulerStats aggregates per-cycle camera resilience counters since start.
type SchedulerStats struct {
	Cycles           int64 `json:"cycles"`
	Analyzed         int64 `json:"cameras_analyzed"`
	Degraded         int64 `json:"cameras_degraded"`
	BreakerSkipped   int64 `json:"breaker_skipped"`
	StaleFallbacks   int64 `json:"stale_fallbacks"`
	UnknownFallbacks int64 `json:"unknown_fallbacks"`
}

// CycleStats is the per-cycle summary emitted as one structured log line.
type CycleStats struct {
	Cameras          int           `json:"cameras"`
	Analyzed         int           `json:"analyzed"`
	Degraded         int           `json:"degraded"`
	BreakerSkipped   int           `json:"breaker_skipped"`
	StaleFallbacks   int           `json:"stale_fallbacks"`
	UnknownFallbacks int           `json:"unknown_fallbacks"`
	Duration         time.Duration `json:"duration"`
}

// cadenceState tracks the adaptive off-peak backoff for a single camera.
type cadenceState struct {
	consecutiveClear int
	nextAnalyzeAt    time.Time
}

// Scheduler runs Analyzer.Analyze against the current Hot Set on a fixed
// interval, with a bounded worker pool so a slow upstream (Cloud Vision API,
// or an overloaded cv-engine) cannot cause unbounded goroutine growth.
type Scheduler struct {
	registry      *Registry
	analyzer      Analyzer
	interval      time.Duration
	maxParallel   int
	dispatchDelay time.Duration
	onVerdict     OnVerdict
	budget        *AnalysisBudget
	breaker       *CircuitBreaker
	store         *Store
	watchdog      *Watchdog
	log           *slog.Logger

	cameraBreaker *cameraBreaker
	lastGood      *verdictStaleCache

	statsMu       sync.Mutex
	lastCycle     CycleStats
	cycles        atomic.Int64
	analyzedTotal atomic.Int64
	degradedTotal atomic.Int64
	breakerSkips  atomic.Int64
	staleTotal    atomic.Int64
	unknownTotal  atomic.Int64

	cadenceMu         sync.Mutex
	cadenceMaxBackoff time.Duration
	cadenceStepsToMax int
	cadence           map[string]cadenceState
	corridorIDs       map[string]bool
	nowFn             func() time.Time
}

func NewScheduler(registry *Registry, analyzer Analyzer, interval time.Duration, maxParallel int, onVerdict OnVerdict, log *slog.Logger) *Scheduler {
	if log == nil {
		log = slog.Default()
	}
	s := &Scheduler{
		registry:          registry,
		analyzer:          analyzer,
		interval:          interval,
		maxParallel:       maxParallel,
		onVerdict:         onVerdict,
		breaker:           NewCircuitBreaker(3, 15*time.Second),
		log:               log,
		cameraBreaker:     newCameraBreaker(DefaultCameraFailureThreshold, DefaultCameraBreakerCooldown, time.Now),
		lastGood:          newVerdictStaleCache(DefaultStaleFallbackWindow, time.Now),
		cadenceStepsToMax: 10,
		cadence:           make(map[string]cadenceState),
		corridorIDs:       make(map[string]bool),
		nowFn:             time.Now,
	}
	if registry != nil {
		registry.SetOnTouch(s.ResetCameraCadence)
	}
	return s
}

// SetCameraBreakerClock injects the clock used by per-camera breaker cooldowns.
// It exists for deterministic simulations that advance a simulated day.
func (s *Scheduler) SetCameraBreakerClock(now func() time.Time) {
	if s.cameraBreaker != nil {
		s.cameraBreaker.setClock(now)
	}
}

// SetStaleFallbackWindow bounds how old a last good verdict may be before a
// failed feed degrades to UNKNOWN. Values <= 0 disable stale reuse. Call it
// during wiring, before Run or Cycle starts.
func (s *Scheduler) SetStaleFallbackWindow(d time.Duration) {
	if d < 0 {
		d = 0
	}
	if s.lastGood != nil {
		s.lastGood.setWindow(d)
	}
}

// Stats returns cumulative camera resilience counters.
func (s *Scheduler) Stats() SchedulerStats {
	return SchedulerStats{
		Cycles:           s.cycles.Load(),
		Analyzed:         s.analyzedTotal.Load(),
		Degraded:         s.degradedTotal.Load(),
		BreakerSkipped:   s.breakerSkips.Load(),
		StaleFallbacks:   s.staleTotal.Load(),
		UnknownFallbacks: s.unknownTotal.Load(),
	}
}

// LastCycle returns the summary of the most recently completed cycle.
func (s *Scheduler) LastCycle() CycleStats {
	s.statsMu.Lock()
	defer s.statsMu.Unlock()
	return s.lastCycle
}

// SetCircuitBreaker attaches a custom CircuitBreaker to the scheduler.
func (s *Scheduler) SetCircuitBreaker(cb *CircuitBreaker) {
	s.breaker = cb
}

// Breaker returns the current CircuitBreaker attached to the scheduler.
func (s *Scheduler) Breaker() *CircuitBreaker {
	return s.breaker
}

// SetBudget wires an optional daily analyzer budget. When the budget is
// exhausted the scheduler degrades to UNKNOWN verdicts without invoking the
// analyzer.
func (s *Scheduler) SetBudget(b *AnalysisBudget) {
	s.budget = b
}

// SetStore attaches a hotset.Store to the scheduler so verdicts are cached in-memory.
func (s *Scheduler) SetStore(st *Store) {
	s.store = st
}

// Store returns the attached hotset.Store.
func (s *Scheduler) Store() *Store {
	return s.store
}

// SetWatchdog attaches an operational alert watchdog. The scheduler reports
// per-camera feed outcomes to it so a feed that stops advancing can raise an
// [OPS_ALERT] dropout after the configured five-minute window.
func (s *Scheduler) SetWatchdog(w *Watchdog) {
	s.watchdog = w
}

// SetDispatchDelay configures an optional spacing delay between successive
// camera dispatches in a cycle to smooth bursts against single-vCPU workers.
func (s *Scheduler) SetDispatchDelay(d time.Duration) {
	if d < 0 {
		d = 0
	}
	s.dispatchDelay = d
}

// SetAdaptiveCadence enables per-camera polling backoff during sustained CLEAR
// windows (Issue #593). Non-corridor cameras back off linearly from s.interval
// up to maxBackoff over stepsToMax consecutive CLEAR verdicts. Passing
// maxBackoff <= s.interval disables adaptive backoff.
func (s *Scheduler) SetAdaptiveCadence(maxBackoff time.Duration, stepsToMax int) {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	s.cadenceMaxBackoff = maxBackoff
	if stepsToMax <= 0 {
		stepsToMax = 10
	}
	s.cadenceStepsToMax = stepsToMax
}

// SetCorridorCameras marks the given camera IDs as priority corridor cameras
// that must remain on the base polling interval regardless of CLEAR streaks.
func (s *Scheduler) SetCorridorCameras(ids []string) {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	m := make(map[string]bool, len(ids))
	for _, id := range ids {
		if id != "" {
			m[id] = true
		}
	}
	s.corridorIDs = m
}

// now returns the scheduler clock, defaulting to wall time when a Scheduler
// was built without NewScheduler (mostly zero-value test fixtures).
func (s *Scheduler) now() time.Time {
	s.cadenceMu.Lock()
	fn := s.nowFn
	s.cadenceMu.Unlock()
	if fn == nil {
		return time.Now()
	}
	return fn()
}

// SetClock overrides the clock used for adaptive cadence scheduling (for tests).
func (s *Scheduler) SetClock(fn func() time.Time) {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	if fn == nil {
		s.nowFn = time.Now
		return
	}
	s.nowFn = fn
}

// ResetCameraCadence immediately clears adaptive backoff for camID so it is
// analysed on the very next cycle (e.g. when a viewer touches the camera).
func (s *Scheduler) ResetCameraCadence(camID string) {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	delete(s.cadence, camID)
}

// ResetAllCadence clears adaptive backoff for all cameras (e.g. on rain/tide
// triggers).
func (s *Scheduler) ResetAllCadence() {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	clear(s.cadence)
}

func (s *Scheduler) isCameraDue(cam Camera, now time.Time) bool {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	if s.cadenceMaxBackoff <= s.interval {
		return true
	}
	if cam.IsCorridor || s.corridorIDs[cam.ID] {
		return true
	}
	st, ok := s.cadence[cam.ID]
	if !ok || st.nextAnalyzeAt.IsZero() {
		return true
	}
	return !now.Before(st.nextAnalyzeAt)
}

func (s *Scheduler) recordCadenceOutcome(cam Camera, v Verdict, now time.Time) {
	s.cadenceMu.Lock()
	defer s.cadenceMu.Unlock()
	if s.cadenceMaxBackoff <= s.interval {
		return
	}
	if cam.IsCorridor || s.corridorIDs[cam.ID] {
		return
	}
	isClear := v.Severity == SeverityClear &&
		(v.FloodSeverity == "" || v.FloodSeverity == SeverityDry) &&
		!v.Stale
	if !isClear {
		delete(s.cadence, cam.ID)
		return
	}
	st := s.cadence[cam.ID]
	st.consecutiveClear++
	step := st.consecutiveClear
	if step > s.cadenceStepsToMax {
		step = s.cadenceStepsToMax
	}
	delay := s.interval + (s.cadenceMaxBackoff-s.interval)*time.Duration(step)/time.Duration(s.cadenceStepsToMax)
	st.nextAnalyzeAt = now.Add(delay)
	s.cadence[cam.ID] = st
}

// Watchdog returns the attached operational alert watchdog, or nil.
func (s *Scheduler) Watchdog() *Watchdog {
	return s.watchdog
}

// Run blocks until ctx is cancelled. Intended to be started once from main
// in its own goroutine: `go scheduler.Run(ctx)`.
func (s *Scheduler) Run(ctx context.Context) {
	// Execute first analysis cycle immediately upon startup so Hot Set and H3
	// aggregators are populated right away without waiting for the first ticker interval.
	s.runOnce(ctx)

	ticker := time.NewTicker(s.interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			s.log.Info("hotset scheduler stopping")
			return
		case <-ticker.C:
			s.runOnce(ctx)
		}
	}
}

// Cycle executes exactly one analysis cycle across the current Hot Set and
// returns after every scheduled camera has been processed. Run calls it on each
// tick; it is exported so operational verification harnesses can drive the real
// scheduler against a deterministic simulated clock instead of sleeping through
// 24 hours of wall time.
func (s *Scheduler) Cycle(ctx context.Context) {
	s.runOnce(ctx)
}

func (s *Scheduler) runOnce(ctx context.Context) {
	cameras := s.registry.Snapshot()
	if len(cameras) == 0 {
		return
	}

	if s.watchdog != nil {
		ids := make([]string, 0, len(cameras))
		for _, cam := range cameras {
			ids = append(ids, cam.ID)
		}
		s.watchdog.SetHotSet(ids)
	}

	now := s.now()
	dueCameras := make([]Camera, 0, len(cameras))
	for _, cam := range cameras {
		if s.isCameraDue(cam, now) {
			dueCameras = append(dueCameras, cam)
		}
	}
	cycleStarted := time.Now()
	sem := make(chan struct{}, s.maxParallel)
	var wg sync.WaitGroup
	var analyzed, degraded, breakerSkipped, staleFallbacks, unknownFallbacks int64

	for idx, cam := range dueCameras {
		if s.dispatchDelay > 0 && idx > 0 {
			select {
			case <-ctx.Done():
				break
			case <-time.After(s.dispatchDelay):
			}
			if ctx.Err() != nil {
				break
			}
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(cam Camera) {
			defer wg.Done()
			defer func() { <-sem }()

			// Per-camera timeout so one stuck upstream call cannot delay
			// the entire cycle or pile up across ticks.
			callCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
			defer cancel()

			if s.budget != nil && !s.budget.Allow() {
				s.publish(s.unknownVerdict(cam.ID, "budget_breaker", time.Now()))
				return
			}

			if s.breaker != nil && !s.breaker.Allow() {
				s.publish(s.unknownVerdict(cam.ID, "circuit_breaker", time.Now()))
				return
			}

			// A camera whose own feed has repeatedly failed is parked here
			// instead of spending a fetch timeout every cycle. The watchdog is
			// still told the feed is down so its dropout clock keeps running.
			if s.cameraBreaker != nil && !s.cameraBreaker.allow(cam.ID) {
				now := time.Now()
				atomic.AddInt64(&degraded, 1)
				atomic.AddInt64(&breakerSkipped, 1)
				if s.watchdog != nil {
					s.watchdog.ObserveCameraFeedFailure(cam.ID)
				}
				if stale, ok := s.reusableVerdict(cam.ID, now); ok {
					atomic.AddInt64(&staleFallbacks, 1)
					stale.Stale = true
					stale.Source = "camera_breaker"
					stale.Timestamp = now
					s.publish(stale)
				} else {
					atomic.AddInt64(&unknownFallbacks, 1)
					s.publish(s.unknownVerdict(cam.ID, "camera_breaker", now))
				}
				return
			}

			verdict, err := s.analyzer.Analyze(callCtx, cam)
			if err != nil {
				// A dead camera feed must not poison the shared breaker: the
				// analyzer never reached the inference engine, so other cameras
				// in the Hot Set are still perfectly serviceable. Only genuine
				// engine-class failures (timeouts, 5xx, standby) may advance
				// the breaker.
				feedErr := isFeedError(err)
				if s.breaker != nil && !feedErr {
					s.breaker.RecordFailure(err)
				}
				now := time.Now()
				if feedErr {
					atomic.AddInt64(&degraded, 1)
					if s.cameraBreaker != nil {
						s.cameraBreaker.recordFailure(cam.ID)
					}
					if s.watchdog != nil {
						s.watchdog.ObserveCameraFeedFailure(cam.ID)
					}
					if stale, ok := s.reusableVerdict(cam.ID, now); ok {
						atomic.AddInt64(&staleFallbacks, 1)
						age := now.Sub(stale.ObservedAt)
						if stale.ObservedAt.IsZero() {
							age = now.Sub(stale.Timestamp)
						}
						stale.Stale = true
						stale.Source = "stale_fallback"
						stale.Timestamp = now
						s.publish(stale)
						s.log.Warn("feed unavailable, serving bounded stale verdict",
							"camera", cam.ID, "verdict_age_seconds", int(age.Seconds()), "error", err)
					} else {
						atomic.AddInt64(&unknownFallbacks, 1)
						s.publish(s.unknownVerdict(cam.ID, "fallback", now))
						s.log.Warn("feed unavailable, degrading camera to unknown", "camera", cam.ID, "error", err)
					}
				} else {
					// An engine-class failure says nothing about this feed, so
					// it must not park the camera; release the half-open probe
					// so the next cycle can retry it.
					if s.cameraBreaker != nil {
						s.cameraBreaker.cancelProbe(cam.ID)
					}
					s.publish(s.unknownVerdict(cam.ID, "fallback", now))
					s.log.Warn("analysis failed, degrading to unknown", "camera", cam.ID, "error", err)
				}
				return
			}

			if s.breaker != nil {
				s.breaker.RecordSuccess()
			}
			if s.cameraBreaker != nil {
				s.cameraBreaker.recordSuccess(cam.ID)
			}
			if s.watchdog != nil {
				s.watchdog.ObserveCameraSuccess(cam.ID)
			}
			s.recordCadenceOutcome(cam, verdict, s.now())

			if verdict.ObservedAt.IsZero() {
				verdict.ObservedAt = time.Now()
			}
			if verdict.Timestamp.IsZero() {
				verdict.Timestamp = verdict.ObservedAt
			}
			if s.lastGood != nil {
				s.lastGood.store(verdict)
			}
			s.publish(verdict)
			atomic.AddInt64(&analyzed, 1)
		}(cam)
	}

	wg.Wait()

	cycle := CycleStats{
		Cameras:          len(cameras),
		Analyzed:         int(atomic.LoadInt64(&analyzed)),
		Degraded:         int(atomic.LoadInt64(&degraded)),
		BreakerSkipped:   int(atomic.LoadInt64(&breakerSkipped)),
		StaleFallbacks:   int(atomic.LoadInt64(&staleFallbacks)),
		UnknownFallbacks: int(atomic.LoadInt64(&unknownFallbacks)),
		Duration:         time.Since(cycleStarted),
	}

	s.cycles.Add(1)
	s.analyzedTotal.Add(int64(cycle.Analyzed))
	s.degradedTotal.Add(int64(cycle.Degraded))
	s.breakerSkips.Add(int64(cycle.BreakerSkipped))
	s.staleTotal.Add(int64(cycle.StaleFallbacks))
	s.unknownTotal.Add(int64(cycle.UnknownFallbacks))
	s.statsMu.Lock()
	s.lastCycle = cycle
	s.statsMu.Unlock()

	logFn := s.log.Debug
	if cycle.Degraded > 0 {
		logFn = s.log.Warn
	}
	logFn("hotset cycle: camera feed health",
		"cameras", cycle.Cameras,
		"analyzed", cycle.Analyzed,
		"degraded", cycle.Degraded,
		"breaker_skipped", cycle.BreakerSkipped,
		"stale_fallbacks", cycle.StaleFallbacks,
		"unknown_fallbacks", cycle.UnknownFallbacks,
		"duration_ms", cycle.Duration.Milliseconds())
}

func (s *Scheduler) publish(v Verdict) {
	if s.store != nil {
		s.store.Set(v)
	}
	if s.onVerdict != nil {
		s.onVerdict(v)
	}
}

func (s *Scheduler) unknownVerdict(cameraID, source string, now time.Time) Verdict {
	return Verdict{
		CameraID:      cameraID,
		Severity:      SeverityUnknown,
		FloodSeverity: SeverityUnknown,
		Confidence:    0,
		Source:        source,
		ObservedAt:    now,
		Stale:         true,
		Timestamp:     now,
	}
}

// reusableVerdict returns the last positive verdict for a camera if it is
// still inside the staleness bound. It never returns an UNKNOWN or degraded
// verdict, so a fallback cannot resurrect itself indefinitely.
func (s *Scheduler) reusableVerdict(cameraID string, now time.Time) (Verdict, bool) {
	if s.lastGood != nil {
		if v, ok := s.lastGood.lookup(cameraID); ok {
			return v, true
		}
	}
	if s.store != nil {
		if v, ok := s.store.Get(cameraID); ok && !isDegradedVerdictSource(v.Source) {
			obs := v.ObservedAt
			if obs.IsZero() {
				obs = v.Timestamp
			}
			window := time.Duration(0)
			if s.lastGood != nil {
				window = s.lastGood.bound()
			}
			if !obs.IsZero() && now.Sub(obs) <= window {
				if s.lastGood != nil {
					s.lastGood.store(v)
				}
				return v, true
			}
		}
	}
	return Verdict{}, false
}
