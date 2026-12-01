package harvester

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"sync"
	"sync/atomic"
	"time"
)

// Minimum JPEG size: 20 KB (20,480 bytes) per ADR-009 / Issue #262.
const MinJPEGSizeBytes = 20480

// DefaultSnapshotFetchTimeout bounds a single snapshot download. A dead or
// hanging camera must fail fast instead of occupying one of the Pipeline's
// concurrency slots for the whole harvest run and starving healthy cameras.
const DefaultSnapshotFetchTimeout = 5 * time.Second

// IsValidJPEG checks SOI magic bytes (0xFF, 0xD8) and minimum size constraint.
func IsValidJPEG(data []byte) bool {
	if len(data) < MinJPEGSizeBytes {
		return false
	}
	return data[0] == 0xFF && data[1] == 0xD8
}

// IsRainWeatherCode returns true if code indicates drizzle, rain, or thunderstorm.
func IsRainWeatherCode(code int) bool {
	switch code {
	case 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99:
		return true
	default:
		return false
	}
}

// DetermineTimeOfDay maps an ICT timestamp to day, night, or dawn_dusk.
func DetermineTimeOfDay(t time.Time) string {
	mins := t.Hour()*60 + t.Minute()
	switch {
	case mins >= 330 && mins < 390: // 05:30 to 06:30
		return "dawn_dusk"
	case mins >= 390 && mins < 1050: // 06:30 to 17:30
		return "day"
	case mins >= 1050 && mins < 1110: // 17:30 to 18:30
		return "dawn_dusk"
	default:
		return "night"
	}
}

// DetermineWaterlineDepth maps meteorological condition to physical waterline depth anchors.
// Deprecated: weather-based flood/depth guessing causes answer key pollution (Lesson 39).
// When rain is active without computer vision puddle segmentation, flood and depth
// default to UNKNOWN pending human certification or vision segmentation.
func DetermineWaterlineDepth(weather *WeatherInfo) (flood, depth, anchor, weatherCond string) {
	if weather == nil || (weather.RainfallMm < 0.10 && !IsRainWeatherCode(weather.WeatherCode)) {
		return "NONE", "DRY", "dry", "dry"
	}

	weatherCond = "rain"
	if weather.RainfallMm >= 5.0 || weather.WeatherCode >= 65 {
		weatherCond = "heavy_rain"
	}

	return "UNKNOWN", "UNKNOWN", "unknown", weatherCond
}

// DetermineTrafficSeverity maps inference prediction to traffic density and queue reason.
func DetermineTrafficSeverity(res *PredictionResult) (severity, queueReason string) {
	if res == nil {
		return "CLEAR", "free_flow"
	}

	severity = res.TrafficSeverity
	if severity == "" {
		switch {
		case res.SaturationIndex >= 0.80:
			severity = "CONGESTED"
		case res.SaturationIndex >= 0.60:
			severity = "HEAVY"
		case res.SaturationIndex >= 0.30:
			severity = "MODERATE"
		default:
			severity = "CLEAR"
		}
	}

	switch severity {
	case "HEAVY", "CONGESTED":
		queueReason = "bottleneck"
	default:
		queueReason = "free_flow"
	}

	return severity, queueReason
}

// Pipeline executes concurrent frame ingestion, local inference, schema validation, and R2 streaming.
type Pipeline struct {
	fetcher         SnapshotFetcher
	predictor       VisionPredictor
	storage         StorageUploader
	concurrency     int
	loc             *time.Location
	snapshotTimeout time.Duration

	breaker       *cameraBreaker
	staleFrames   *staleFrameCache
	fetchAttempts int
	retryJitter   func(time.Duration) time.Duration

	degradedTotal         atomic.Int64
	breakerSkipsTotal     atomic.Int64
	staleFallbacksTotal   atomic.Int64
	unknownFallbacksTotal atomic.Int64
}

// NewPipeline constructs a new ingestion Pipeline.
func NewPipeline(fetcher SnapshotFetcher, predictor VisionPredictor, storage StorageUploader, concurrency int, loc *time.Location) *Pipeline {
	if concurrency <= 0 {
		concurrency = 15
	}
	if loc == nil {
		loc = time.FixedZone("ICT", 7*3600)
	}
	return &Pipeline{
		fetcher:         fetcher,
		predictor:       predictor,
		storage:         storage,
		concurrency:     concurrency,
		loc:             loc,
		snapshotTimeout: DefaultSnapshotFetchTimeout,
		breaker:         newCameraBreaker(DefaultCameraFailureThreshold, DefaultCameraBreakerCooldown, time.Now),
		staleFrames:     newStaleFrameCache(DefaultStaleFallbackWindow, time.Now),
		fetchAttempts:   DefaultFetchAttempts,
		retryJitter:     defaultRetryJitter,
	}
}

// SetStaleFallbackWindow overrides how old the last validated frame may be
// before a failed fetch is reported as unknown instead of a stale fallback.
// Values < 0 are clamped to zero.
func (p *Pipeline) SetStaleFallbackWindow(d time.Duration) {
	p.staleFrames.setWindow(d)
}

// Stats returns the cumulative degraded-camera counters.
func (p *Pipeline) Stats() PipelineStats {
	return PipelineStats{
		Degraded:         p.degradedTotal.Load(),
		BreakerSkipped:   p.breakerSkipsTotal.Load(),
		StaleFallbacks:   p.staleFallbacksTotal.Load(),
		UnknownFallbacks: p.unknownFallbacksTotal.Load(),
	}
}

// defaultRetryJitter spreads retries over a bounded random pause so a burst of
// cameras that failed at the same instant does not retry in lockstep.
func defaultRetryJitter(remaining time.Duration) time.Duration {
	limit := DefaultRetryJitterCap
	if half := remaining / 2; half < limit {
		limit = half
	}
	if limit <= 0 {
		return 0
	}
	return time.Duration(rand.Int64N(int64(limit)))
}

// SetSnapshotFetchTimeout overrides the per-camera snapshot fetch budget.
// It exists for tests and for deployments whose upstream is known to be slower
// than DefaultSnapshotFetchTimeout; values <= 0 restore the default.
func (p *Pipeline) SetSnapshotFetchTimeout(d time.Duration) {
	if d <= 0 {
		d = DefaultSnapshotFetchTimeout
	}
	p.snapshotTimeout = d
}

// processOutcome classifies one camera attempt for the run summary counters.
type processOutcome uint8

const (
	processSucceeded processOutcome = iota
	processStaleFallback
	processFeedFailed
	processFailed
)

// fetchSnapshot performs the snapshot request inside one shared per-camera
// budget. A transient error gets one jittered retry; a request that consumes
// the whole budget is not retried, so a slow camera fails instead of holding
// its worker slot for a second attempt.
func (p *Pipeline) fetchSnapshot(ctx context.Context, cam Camera, budget time.Duration) ([]byte, error) {
	deadline := time.Now().Add(budget)
	fetchCtx, cancelFetch := context.WithTimeout(ctx, budget)
	defer cancelFetch()

	attempts := p.fetchAttempts
	if attempts < 1 {
		attempts = 1
	}
	jitter := p.retryJitter
	if jitter == nil {
		jitter = defaultRetryJitter
	}

	var lastErr error
	for attempt := range attempts {
		if err := ctx.Err(); err != nil {
			return nil, err
		}

		frame, err := p.fetcher.FetchSnapshot(fetchCtx, cam)
		if err == nil {
			return frame, nil
		}
		lastErr = err

		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		// The fetch budget is exhausted: retrying would only extend the slot
		// occupancy of a camera that is already slow.
		if errors.Is(err, context.DeadlineExceeded) || attempt == attempts-1 {
			break
		}
		remaining := time.Until(deadline)
		if remaining <= 0 {
			break
		}

		wait := jitter(remaining)
		if wait > remaining {
			wait = remaining
		}
		if wait > 0 {
			timer := time.NewTimer(wait)
			select {
			case <-timer.C:
			case <-ctx.Done():
				timer.Stop()
				return nil, ctx.Err()
			case <-fetchCtx.Done():
				timer.Stop()
				return nil, lastErr
			}
		}
		if time.Until(deadline) <= 0 {
			break
		}
	}
	return nil, lastErr
}

// ProcessCamera executes the full single-camera harvesting pipeline:
// download -> JPEG validation -> inference -> PCU / waterline mapping -> Draft-07 validation -> R2 upload.
func (p *Pipeline) ProcessCamera(ctx context.Context, cam Camera, scope Scope, weather *WeatherInfo) error {
	_, err := p.processCamera(ctx, cam, scope, weather)
	return err
}

func (p *Pipeline) processCamera(ctx context.Context, cam Camera, scope Scope, weather *WeatherInfo) (processOutcome, error) {
	// Step 1: Download frame, bounded so a dead feed cannot hold a worker slot.
	timeout := p.snapshotTimeout
	if timeout <= 0 {
		timeout = DefaultSnapshotFetchTimeout
	}
	frameData, err := p.fetchSnapshot(ctx, cam, timeout)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) && ctx.Err() == nil {
			err = fmt.Errorf("fetch frame: camera %s timed out after %s: %w", cam.ID, timeout, err)
		} else {
			err = fmt.Errorf("fetch frame: %w", err)
		}
		// A cancelled harvest window is not evidence that the camera is dead.
		if ctx.Err() != nil {
			return processFailed, err
		}
		if _, ok := p.staleFrames.lookup(cam.ID); ok {
			return processStaleFallback, err
		}
		return processFeedFailed, err
	}

	// Step 2: Validate frame integrity (magic bytes 0xFFD8 and size >= 20 KB)
	if !IsValidJPEG(frameData) {
		return processFailed, fmt.Errorf("invalid JPEG frame: size %d bytes (min %d bytes) or missing SOI marker", len(frameData), MinJPEGSizeBytes)
	}
	// Retained for bounded stale classification only; it is never re-uploaded
	// under a new timestamp because that would pollute the ground-truth set.
	p.staleFrames.record(cam.ID, frameData)

	// Step 3: Run OpenVINO inference
	pred, err := p.predictor.Predict(ctx, cam, frameData)
	if err != nil {
		slog.Warn("harvester: prediction failed, using fallback clear", "camera_id", cam.ID, "err", err)
		pred = &PredictionResult{
			TrafficSeverity: "CLEAR",
			Confidence:      0.5,
		}
	}

	// Step 4: Map directional PCU and environmental anchors
	trafficSev, queueReason := DetermineTrafficSeverity(pred)
	floodSev, waterlineDepth, floodAnchor, weatherCond := DetermineWaterlineDepth(weather)

	nowICT := time.Now().In(p.loc)
	timeOfDay := DetermineTimeOfDay(nowICT)
	dateStr := nowICT.Format("2006-01-02")
	unixTs := nowICT.Unix()

	frameID := fmt.Sprintf("%s_%d", cam.ID, unixTs)
	framePath := fmt.Sprintf("proofs/%s/%s/%d_sample.jpg", dateStr, cam.ID, unixTs)
	labelPath := fmt.Sprintf("labels/%s/cam_%s_%d.json", dateStr, cam.ID, unixTs)

	manifest := GroundTruthManifest{
		FrameID:     frameID,
		CameraID:    cam.ID,
		CameraName:  cam.Name(),
		ImagePath:   framePath,
		Annotator:   "auto_harvester",
		AnnotatedAt: nowICT.UTC().Format(time.RFC3339),
		Notes:       fmt.Sprintf("Triggered by %s; vehicles_detected=%d", scope, pred.VehiclesDetected),
		Labels: LabelsPayload{
			Traffic:               trafficSev,
			CarriagewayDirection:  "bidirectional",
			TrafficDirA:           trafficSev,
			TrafficDirB:           trafficSev,
			IsWaitingRedLight:     false,
			QueueReason:           queueReason,
			Flood:                 floodSev,
			WaterlineDepth:        waterlineDepth,
			FloodSubmersionAnchor: floodAnchor,
			TimeOfDay:             timeOfDay,
			Weather:               weatherCond,
		},
	}

	// Step 5: Draft-07 schema validation
	if err := ValidateDraft07(&manifest); err != nil {
		return processFailed, fmt.Errorf("manifest schema validation failed: %w", err)
	}

	manifestBytes, err := json.MarshalIndent(manifest, "", "  ")
	if err != nil {
		return processFailed, fmt.Errorf("marshal manifest: %w", err)
	}

	// Step 6: Stream to Cloudflare R2 object storage
	if err := p.storage.Put(ctx, framePath, bytes.NewReader(frameData)); err != nil {
		return processFailed, fmt.Errorf("upload frame to %s: %w", framePath, err)
	}

	if err := p.storage.Put(ctx, labelPath, bytes.NewReader(manifestBytes)); err != nil {
		return processFailed, fmt.Errorf("upload label to %s: %w", labelPath, err)
	}

	return processSucceeded, nil
}

// HarvestReport summarises one harvest run for observability and per-slot
// bookkeeping. Degraded is the number of eligible cameras that produced no
// fresh frame, broken down by why.
type HarvestReport struct {
	Scope            string        `json:"scope"`
	Total            int           `json:"total"`
	Eligible         int           `json:"eligible"`
	SkippedOffline   int           `json:"skipped_offline"`
	Harvested        int           `json:"harvested"`
	Degraded         int           `json:"degraded"`
	BreakerSkipped   int           `json:"breaker_skipped"`
	StaleFallbacks   int           `json:"stale_fallbacks"`
	UnknownFallbacks int           `json:"unknown_fallbacks"`
	Duration         time.Duration `json:"duration"`
}

// HarvestCameras runs the pipeline across all given cameras concurrently bounded by semaphore.
// Cameras the catalog marks offline, or ghost placeholders with no live feed,
// are skipped before scheduling: queueing them would only occupy a concurrency
// slot until the snapshot request fails.
func (p *Pipeline) HarvestCameras(ctx context.Context, cameras []Camera, scope Scope, weather *WeatherInfo) (int, error) {
	report, err := p.HarvestCamerasReport(ctx, cameras, scope, weather)
	return report.Harvested, err
}

// HarvestCamerasReport is HarvestCameras plus the degraded-camera breakdown.
// A camera whose circuit breaker is open is skipped before it can acquire a
// semaphore slot, so a dead or stalled feed cannot keep burning worker slots
// for the rest of the harvest window.
func (p *Pipeline) HarvestCamerasReport(ctx context.Context, cameras []Camera, scope Scope, weather *WeatherInfo) (HarvestReport, error) {
	started := time.Now()
	report := HarvestReport{Scope: string(scope), Total: len(cameras)}

	eligible := make([]Camera, 0, len(cameras))
	skipped := 0
	for _, cam := range cameras {
		if !cam.IsOnline || cam.IsGhost {
			skipped++
			continue
		}
		eligible = append(eligible, cam)
	}
	report.Eligible = len(eligible)
	report.SkippedOffline = skipped
	if skipped > 0 {
		slog.Debug("harvester: skipping offline/ghost cameras", "scope", scope, "skipped", skipped, "eligible", len(eligible))
	}
	if len(eligible) == 0 {
		report.Duration = time.Since(started)
		p.logHarvestSummary(report)
		return report, nil
	}

	sem := make(chan struct{}, p.concurrency)
	var wg sync.WaitGroup
	var harvested, breakerSkipped, staleFallbacks, unknownFallbacks int64

harvestLoop:
	for _, cam := range eligible {
		if !p.breaker.allow(cam.ID) {
			atomic.AddInt64(&breakerSkipped, 1)
			p.breakerSkipsTotal.Add(1)
			continue
		}

		select {
		case sem <- struct{}{}:
		case <-ctx.Done():
			p.breaker.cancelProbe(cam.ID)
			break harvestLoop
		}

		wg.Add(1)
		go func(c Camera) {
			defer func() {
				<-sem
				wg.Done()
			}()

			outcome, err := p.processCamera(ctx, c, scope, weather)
			switch outcome {
			case processSucceeded:
				p.breaker.recordSuccess(c.ID)
				atomic.AddInt64(&harvested, 1)
			case processStaleFallback:
				p.breaker.recordFailure(c.ID)
				atomic.AddInt64(&staleFallbacks, 1)
				slog.Warn("harvester: camera feed degraded, last good frame retained",
					"camera_id", c.ID, "scope", scope, "err", err)
			case processFeedFailed:
				p.breaker.recordFailure(c.ID)
				atomic.AddInt64(&unknownFallbacks, 1)
				slog.Warn("harvester: camera harvest failed", "camera_id", c.ID, "scope", scope, "err", err)
			default:
				// Validation, inference, or storage failures are not evidence
				// that the camera feed is dead, so they must not park it. The
				// probe still has to be released: leaving `probing` set would
				// reject every future dispatch and park a healthy feed forever.
				p.breaker.cancelProbe(c.ID)
				atomic.AddInt64(&unknownFallbacks, 1)
				slog.Warn("harvester: camera harvest failed", "camera_id", c.ID, "scope", scope, "err", err)
			}
		}(cam)
	}

	wg.Wait()

	report.Harvested = int(atomic.LoadInt64(&harvested))
	report.BreakerSkipped = int(atomic.LoadInt64(&breakerSkipped))
	report.StaleFallbacks = int(atomic.LoadInt64(&staleFallbacks))
	report.UnknownFallbacks = int(atomic.LoadInt64(&unknownFallbacks))
	report.Degraded = report.BreakerSkipped + report.StaleFallbacks + report.UnknownFallbacks
	report.Duration = time.Since(started)

	// Breaker skips were already counted at dispatch time; only the per-run
	// outcomes are added here.
	p.degradedTotal.Add(int64(report.Degraded))
	p.staleFallbacksTotal.Add(int64(report.StaleFallbacks))
	p.unknownFallbacksTotal.Add(int64(report.UnknownFallbacks))

	p.logHarvestSummary(report)
	return report, ctx.Err()
}

func (p *Pipeline) logHarvestSummary(report HarvestReport) {
	attrs := []any{
		"scope", report.Scope,
		"total", report.Total,
		"eligible", report.Eligible,
		"harvested", report.Harvested,
		"degraded", report.Degraded,
		"breaker_skipped", report.BreakerSkipped,
		"stale_fallbacks", report.StaleFallbacks,
		"unknown_fallbacks", report.UnknownFallbacks,
		"duration_ms", report.Duration.Milliseconds(),
	}
	if report.Degraded > 0 {
		slog.Warn("harvester: harvest run degraded", attrs...)
		return
	}
	slog.Info("harvester: harvest run complete", attrs...)
}
