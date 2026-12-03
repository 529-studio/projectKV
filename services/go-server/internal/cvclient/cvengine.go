package cvclient

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/hotset"
)

// Default retry policy for POST /predict. A redeploy of the inference worker
// closes the listening socket for a second or two; without retries a single
// missed frame per camera is enough to mark the whole hot set UNKNOWN.
const (
	defaultPredictAttempts = 4
	defaultPredictBackoff  = 300 * time.Millisecond
	defaultMaxFrameSkips   = 10
)

// EngineShedError reports that cv-engine rejected or timed out an inference
// request due to load shedding (HTTP 429 or 503 with reason=queue_timeout),
// rather than running without a loaded model.
type EngineShedError struct {
	StatusCode int
	Reason     string
}

func (e EngineShedError) Error() string {
	if e.Reason != "" {
		return fmt.Sprintf("cv-engine overloaded (HTTP %d, reason=%s)", e.StatusCode, e.Reason)
	}
	return fmt.Sprintf("cv-engine overloaded (HTTP %d)", e.StatusCode)
}

type cvRejectPayload struct {
	Status string `json:"status"`
	Reason string `json:"reason"`
	Source string `json:"source"`
}

type cachedFrameEntry struct {
	hash    [32]byte
	skips   int
	verdict hotset.Verdict
}

// cvPredictResponse is the JSON payload returned by POST /predict v2.
type cvPredictResponse struct {
	SchemaVersion   int     `json:"schema_version"`
	Status          string  `json:"status"`
	TrafficSeverity string  `json:"traffic_severity"`
	Confidence      float64 `json:"confidence"`
	// Source is present only on standby responses; non-empty means no-model.
	Source string `json:"source"`
}

// CVEngineOption configures an optional parameter for CVEngineAnalyzer.
type CVEngineOption func(*CVEngineAnalyzer)

// WithPredictRetry overrides the retry policy used when POST /predict fails at
// the transport layer (connection refused, reset, timeout). Non-positive values
// keep the current setting, so callers can tune only one dimension.
func WithPredictRetry(attempts int, backoff time.Duration) CVEngineOption {
	return func(a *CVEngineAnalyzer) {
		if attempts > 0 {
			a.attempts = attempts
		}
		if backoff > 0 {
			a.backoff = backoff
		}
	}
}

// WithFrameDedup configures the pre-inference SHA-256 deduplication gate.
// Consecutive identical snapshots for the same camera reuse the previous
// verdict up to maxSkips cycles before forcing a heartbeat inference. Passing
// maxSkips <= 0 disables pre-inference deduplication.
func WithFrameDedup(maxSkips int) CVEngineOption {
	return func(a *CVEngineAnalyzer) {
		if maxSkips <= 0 {
			a.maxFrameSkips = 0
		} else {
			a.maxFrameSkips = maxSkips
		}
	}
}

// CVEngineAnalyzer calls the self-hosted ONNX Runtime cv-engine microservice at
// url (CV_ENGINE_URL). It implements hotset.Analyzer.
//
// Protocol:
//  1. GET cam.SnapshotURL → raw JPEG bytes.
//  2. POST url+"/predict" with body = JPEG bytes, Content-Type: application/octet-stream.
//  3. HTTP 503 with source=="standby_dummy" / reason=="no_model" → error (no model loaded);
//     HTTP 429 or 503 with reason=="queue_timeout" → EngineShedError (overloaded).
//  4. Non-200 → error.
//  5. 200 → parse the v2 contract → hotset.Verdict{Source: "onnx"}.
type CVEngineAnalyzer struct {
	url           string
	client        *http.Client
	attempts      int
	backoff       time.Duration
	maxFrameSkips int
	frameCacheMu  sync.Mutex
	frameCache    map[string]cachedFrameEntry
	dedupSkips    atomic.Uint64
}

// Ensure CVEngineAnalyzer satisfies hotset.Analyzer at compile time.
var _ hotset.Analyzer = (*CVEngineAnalyzer)(nil)

// NewCVEngineAnalyzer constructs a CVEngineAnalyzer pointing at url.
// If client is nil, SharedClient is used.
func NewCVEngineAnalyzer(url string, client *http.Client, opts ...CVEngineOption) *CVEngineAnalyzer {
	if client == nil {
		client = SharedClient
	}
	a := &CVEngineAnalyzer{
		url:           url,
		client:        client,
		attempts:      defaultPredictAttempts,
		backoff:       defaultPredictBackoff,
		maxFrameSkips: defaultMaxFrameSkips,
		frameCache:    make(map[string]cachedFrameEntry),
	}
	for _, opt := range opts {
		opt(a)
	}
	return a
}

// FrameDedupSkips returns the cumulative number of POST /predict calls skipped
// by the pre-inference frame deduplication gate. A zero value after a sustained
// run means byte-identical snapshots are not occurring (see Issue #593: the
// upstream OSD clock makes most "static" frames byte-different), so the gate is
// not contributing and the counter is the evidence for that claim.
func (a *CVEngineAnalyzer) FrameDedupSkips() uint64 {
	return a.dedupSkips.Load()
}

// Health statuses reported by CVEngineAnalyzer.ProbeHealth. They describe the
// cv-engine process itself, never a camera feed (see FeedError for that).
const (
	// CVEngineStatusHealthy means the engine answered 200 with a model loaded,
	// so POST /predict can serve real inference.
	CVEngineStatusHealthy = "healthy"
	// CVEngineStatusDegraded means the engine answered 200 but reports
	// model_loaded=false: it is up in standby mode and cannot serve inference.
	CVEngineStatusDegraded = "degraded"
	// CVEngineStatusUnhealthy means the engine could not be probed at all
	// (network failure, non-200 status, or an unparseable payload).
	CVEngineStatusUnhealthy = "unhealthy"

	// defaultCVEngineServiceName is reported when /health omits the service
	// name; the analyzer already knows which service it is talking to.
	defaultCVEngineServiceName = "cv-engine"

	// snapshotUserAgent identifies the proxy on camera snapshot fetches and on
	// health probes. Cameras and WAFs in front of them drop requests without a
	// browser-like User-Agent.
	snapshotUserAgent = "Mozilla/5.0 (compatible; CameraViewProxy/1.0)"
)

// CVEngineHealth is a point-in-time health report for the cv-engine service,
// as returned by CVEngineAnalyzer.ProbeHealth.
type CVEngineHealth struct {
	// Status is one of CVEngineStatusHealthy, CVEngineStatusDegraded or
	// CVEngineStatusUnhealthy. It is derived from ModelLoaded, never copied
	// verbatim from the /health payload, so a standby engine can never be
	// reported as healthy.
	Status string `json:"status"`
	// Service is the service name reported by /health, defaulting to
	// "cv-engine" when the payload omits it.
	Service string `json:"service"`
	// Backend is the inference runtime reported by the engine (e.g. "ort").
	Backend string `json:"backend"`
	// ModelLoaded reports whether an inference model is loaded. False means
	// the engine is running in standby.
	ModelLoaded bool `json:"model_loaded"`
	// LatencyMs is the round-trip duration of the health probe itself,
	// measured in milliseconds.
	LatencyMs float64 `json:"latency_ms"`
	// Error carries the failure reason when Status is unhealthy (or the reason
	// the engine gave for being degraded). Empty on a healthy engine.
	Error string `json:"error,omitempty"`
	// CheckedAt is when the probe started.
	CheckedAt time.Time `json:"checked_at"`
}

// cvHealthResponse is the subset of the cv-engine GET /health payload the API
// consumes. Unknown keys are ignored so the engine may add diagnostics freely.
type cvHealthResponse struct {
	Service     string `json:"service"`
	Backend     string `json:"backend"`
	ModelLoaded bool   `json:"model_loaded"`
	Error       string `json:"error,omitempty"`
}

// ProbeHealth performs GET url+"/health" and maps the response onto
// CVEngineHealth.
//
// Status derivation follows the payload, not the engine's own opinion:
// model_loaded=true is healthy, model_loaded=false is degraded. A transport
// failure, a non-200 status, or a payload that cannot be decoded is unhealthy
// and the CVEngineHealth is returned populated (Status, Error, CheckedAt,
// LatencyMs) together with a non-nil error, so callers may either log the
// structured report or short-circuit on err.
func (a *CVEngineAnalyzer) ProbeHealth(ctx context.Context) (CVEngineHealth, error) {
	healthURL := strings.TrimSuffix(a.url, "/") + "/health"
	health := CVEngineHealth{
		Service:   defaultCVEngineServiceName,
		CheckedAt: time.Now(),
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodGet, healthURL, nil)
	if err != nil {
		return unhealthyHealth(health, fmt.Errorf("cv-engine health: build request for %s: %w", healthURL, err))
	}
	req.Header.Set("User-Agent", snapshotUserAgent)

	start := time.Now()
	resp, err := a.client.Do(req)
	health.LatencyMs = float64(time.Since(start).Microseconds()) / 1000.0
	if err != nil {
		return unhealthyHealth(health, fmt.Errorf("cv-engine health: GET %s: %w", healthURL, err))
	}
	defer resp.Body.Close()

	if resp.StatusCode != http.StatusOK {
		return unhealthyHealth(health, fmt.Errorf("cv-engine health: GET %s returned status %d", healthURL, resp.StatusCode))
	}

	var payload cvHealthResponse
	if err := json.NewDecoder(resp.Body).Decode(&payload); err != nil {
		return unhealthyHealth(health, fmt.Errorf("cv-engine health: decode response: %w", err))
	}

	if payload.Service != "" {
		health.Service = payload.Service
	}
	health.Backend = payload.Backend
	health.ModelLoaded = payload.ModelLoaded
	health.Error = payload.Error

	if payload.ModelLoaded {
		health.Status = CVEngineStatusHealthy
	} else {
		health.Status = CVEngineStatusDegraded
	}
	return health, nil
}

// unhealthyHealth stamps base with the unhealthy status and the cause text,
// returning it alongside cause so the caller gets both report and error.
func unhealthyHealth(base CVEngineHealth, cause error) (CVEngineHealth, error) {
	base.Status = CVEngineStatusUnhealthy
	base.Error = cause.Error()
	return base, cause
}

// unknownVerdict returns a zero-confidence UNKNOWN verdict for cam, used on
// all error paths so callers always receive a typed value even on failure.
func unknownVerdict(camID string) hotset.Verdict {
	now := time.Now()
	return hotset.Verdict{
		CameraID:      camID,
		Severity:      hotset.SeverityUnknown,
		FloodSeverity: hotset.SeverityUnknown,
		Confidence:    0,
		Source:        "onnx",
		Timestamp:     now,
		ObservedAt:    now,
	}
}

// FeedError marks a failure that originated in the camera feed (fetching or
// reading cam.SnapshotURL) rather than in the cv-engine service. Callers that
// sample verdicts can therefore tell "this camera is unreachable" from "the
// inference worker is down" without string matching, and park only the camera
// that is actually broken.
//
// The value receivers keep both FeedError and *FeedError assignable to error;
// Analyze wraps a *FeedError, so `var fe *FeedError; errors.As(err, &fe)` and
// `var marker interface{ IsFeedError() bool }; errors.As(err, &marker)` both
// succeed.
type FeedError struct {
	// CameraID is the camera whose snapshot could not be obtained.
	CameraID string
	// URL is the snapshot URL that failed.
	URL string
	// Err is the underlying cause.
	Err error
}

// Error implements error.
func (e FeedError) Error() string {
	where := e.URL
	if e.CameraID != "" {
		where = fmt.Sprintf("%s (%s)", e.CameraID, e.URL)
	}
	switch {
	case where == "":
		return fmt.Sprintf("cv-engine: camera feed failure: %v", e.Err)
	case e.Err == nil:
		return fmt.Sprintf("cv-engine: camera feed failure: %s", where)
	default:
		return fmt.Sprintf("cv-engine: camera feed failure: %s: %v", where, e.Err)
	}
}

// Unwrap exposes the underlying cause to errors.Is and errors.As.
func (e FeedError) Unwrap() error { return e.Err }

// IsFeedError marks the error as a camera feed failure. Consumers may assert
// with errors.As against an interface{ IsFeedError() bool } target, which keeps
// this package's callers decoupled from the concrete type.
func (e FeedError) IsFeedError() bool { return true }

// newFeedError wraps a snapshot-phase failure for cam.
func newFeedError(camID, snapshotURL string, err error) *FeedError {
	return &FeedError{CameraID: camID, URL: snapshotURL, Err: err}
}

// Analyze fetches the camera snapshot via cam.SnapshotURL, then POSTs the
// frame bytes to the cv-engine /predict endpoint and maps the v2 response to
// a hotset.Verdict.
//
// Every failure while obtaining the frame is returned as a *FeedError; failures
// from /predict are plain errors, so a caller can distinguish a broken camera
// from a broken inference service.
func (a *CVEngineAnalyzer) Analyze(ctx context.Context, cam hotset.Camera) (hotset.Verdict, error) {
	// Step 1: fetch the cached snapshot frame. Every failure here belongs to the
	// camera feed, so each one is wrapped in a *FeedError.
	snapReq, err := http.NewRequestWithContext(ctx, http.MethodGet, cam.SnapshotURL, nil)
	if err != nil {
		return unknownVerdict(cam.ID), newFeedError(cam.ID, cam.SnapshotURL,
			fmt.Errorf("build snapshot request: %w", err))
	}
	snapReq.Header.Set("User-Agent", snapshotUserAgent)
	snapResp, err := a.client.Do(snapReq)
	if err != nil {
		return unknownVerdict(cam.ID), newFeedError(cam.ID, cam.SnapshotURL,
			fmt.Errorf("fetch snapshot: %w", err))
	}
	defer snapResp.Body.Close()

	if snapResp.StatusCode != http.StatusOK {
		return unknownVerdict(cam.ID), newFeedError(cam.ID, cam.SnapshotURL,
			fmt.Errorf("snapshot returned status %d", snapResp.StatusCode))
	}

	jpegBytes, err := io.ReadAll(snapResp.Body)
	if err != nil {
		return unknownVerdict(cam.ID), newFeedError(cam.ID, cam.SnapshotURL,
			fmt.Errorf("read snapshot body: %w", err))
	}
	if len(jpegBytes) == 0 {
		return unknownVerdict(cam.ID), newFeedError(cam.ID, cam.SnapshotURL,
			errors.New("snapshot body is empty"))
	}

	var frameHash [32]byte
	if a.maxFrameSkips > 0 && cam.ID != "" {
		frameHash = sha256.Sum256(jpegBytes)
		a.frameCacheMu.Lock()
		entry, ok := a.frameCache[cam.ID]
		if ok && entry.hash == frameHash && entry.skips < a.maxFrameSkips {
			firstSkip := entry.skips == 0
			entry.skips++
			a.frameCache[cam.ID] = entry
			a.frameCacheMu.Unlock()
			a.dedupSkips.Add(1)
			if firstSkip {
				log.Printf("[CV] pre-inference dedup engaged: camera=%s frame unchanged, reusing verdict for up to %d cycle(s) before heartbeat inference",
					cam.ID, a.maxFrameSkips)
			}

			now := time.Now()
			reused := entry.verdict
			reused.Timestamp = now
			reused.ObservedAt = now
			reused.RawFrame = jpegBytes
			return reused, nil
		}
		a.frameCacheMu.Unlock()
	}

	// Step 2: POST the raw JPEG bytes to /predict.
	predictURL := a.url + "/predict"
	predResp, err := a.postPredict(ctx, predictURL, jpegBytes, cam.ID)
	if err != nil {
		return unknownVerdict(cam.ID), err
	}
	if predResp == nil || predResp.Body == nil {
		return unknownVerdict(cam.ID), errors.New("cv-engine: nil predict response")
	}
	defer predResp.Body.Close()

	// Step 3: discriminate standby (no model loaded) from load-shedding / queue timeout.
	if predResp.StatusCode == http.StatusTooManyRequests || predResp.StatusCode == http.StatusServiceUnavailable {
		rejectReason := strings.TrimSpace(predResp.Header.Get("X-CV-Reject-Reason"))
		var rejectBody cvRejectPayload
		if rawErr, readErr := io.ReadAll(io.LimitReader(predResp.Body, 4096)); readErr == nil && len(rawErr) > 0 {
			_ = json.Unmarshal(rawErr, &rejectBody)
		}
		if rejectReason == "" {
			rejectReason = strings.TrimSpace(rejectBody.Reason)
		}

		isShed := predResp.StatusCode == http.StatusTooManyRequests ||
			rejectBody.Status == "shed" ||
			rejectReason == "queue_timeout" ||
			rejectReason == "queue_full_backpressure" ||
			rejectReason == "stale_frame_dropped"

		if isShed && rejectBody.Source != "standby_dummy" && rejectReason != "no_model" {
			return unknownVerdict(cam.ID), &EngineShedError{
				StatusCode: predResp.StatusCode,
				Reason:     rejectReason,
			}
		}
		if predResp.StatusCode == http.StatusServiceUnavailable {
			return unknownVerdict(cam.ID), fmt.Errorf("cv-engine standby: no model loaded (HTTP 503 from %s)", predictURL)
		}
	}

	if predResp.StatusCode != http.StatusOK {
		return unknownVerdict(cam.ID), fmt.Errorf("cv-engine /predict: status %d", predResp.StatusCode)
	}

	// Step 4: parse the v2 JSON verdict.
	var resp cvPredictResponse
	if err := json.NewDecoder(predResp.Body).Decode(&resp); err != nil {
		return unknownVerdict(cam.ID), fmt.Errorf("cv-engine: decode predict response: %w", err)
	}

	// Guard: source=="standby_dummy" on a 200 response is also rejected.
	if resp.Source == "standby_dummy" {
		return unknownVerdict(cam.ID), fmt.Errorf("cv-engine standby: source=standby_dummy, no model loaded")
	}
	if resp.SchemaVersion != 0 && resp.SchemaVersion != 2 {
		return unknownVerdict(cam.ID), fmt.Errorf("cv-engine: unsupported predict schema_version %d", resp.SchemaVersion)
	}

	now := time.Now()
	verdict := hotset.Verdict{
		CameraID:      cam.ID,
		Severity:      resp.TrafficSeverity,
		FloodSeverity: hotset.SeverityUnknown,
		Confidence:    resp.Confidence,
		Source:        "onnx",
		Timestamp:     now,
		ObservedAt:    now,
		RawFrame:      jpegBytes,
	}
	if a.maxFrameSkips > 0 && cam.ID != "" {
		a.frameCacheMu.Lock()
		a.frameCache[cam.ID] = cachedFrameEntry{
			hash:    frameHash,
			skips:   0,
			verdict: verdict,
		}
		a.frameCacheMu.Unlock()
	}
	return verdict, nil
}

// postPredict sends the JPEG body to the predict endpoint with
// application/octet-stream, retrying only transport-level failures with linear
// backoff. `cameraID` travels as X-Camera-ID for engine-side correlation.
func (a *CVEngineAnalyzer) postPredict(ctx context.Context, url string, body []byte, cameraID string) (*http.Response, error) {
	attempts := a.attempts
	if attempts < 1 {
		attempts = 1
	}

	var lastErr error
	for attempt := 1; attempt <= attempts; attempt++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
		if err != nil {
			return nil, fmt.Errorf("cv-engine: build predict request: %w", err)
		}
		req.Header.Set("Content-Type", "application/octet-stream")
		if cameraID != "" {
			req.Header.Set("X-Camera-ID", cameraID)
		}

		resp, err := a.client.Do(req)
		if err == nil {
			return resp, nil
		}
		lastErr = err

		if attempt == attempts || !isRetryableTransportError(ctx, err) {
			break
		}

		wait := time.Duration(attempt) * a.backoff
		select {
		case <-ctx.Done():
			return nil, fmt.Errorf("cv-engine: POST /predict: %w", ctx.Err())
		case <-time.After(wait):
		}
	}

	return nil, fmt.Errorf("cv-engine: POST /predict failed after %d attempt(s): %w", attempts, lastErr)
}

// isRetryableTransportError reports whether err is a transient connection-level
// failure worth another attempt. Context cancellation, deadlines, and I/O
// timeouts are never retried so a slow/saturated worker is not hit 4x harder.
func isRetryableTransportError(ctx context.Context, err error) bool {
	if err == nil || ctx.Err() != nil {
		return false
	}
	if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
		return false
	}
	var netErr net.Error
	if errors.As(err, &netErr) {
		return !netErr.Timeout()
	}
	return false
}
