package store

import (
	"context"
	"database/sql"
	"fmt"
	"math"
	"time"
)

// VerdictHistory is one append-only Hot Set observation for a camera. It maps
// 1-to-1 with a row in hotset_verdict_history_v2. The #608 P2 contract keeps
// only the severity label, confidence, and provenance; PCU, saturation index,
// direction, region, depth, and hazard are not part of the observation.
type VerdictHistory struct {
	CameraID   string
	Severity   string
	Confidence float64
	Source     string
	ObservedAt time.Time
}

// VerdictHistoryRepo appends Hot Set verdicts to hotset_verdict_history_v2
// using hand-written SQL (no ORM, per docs/GO_BACKEND_ARCHITECTURE.md).
type VerdictHistoryRepo struct {
	db *sql.DB
}

// NewVerdictHistoryRepo constructs a VerdictHistoryRepo backed by db.
func NewVerdictHistoryRepo(db *sql.DB) *VerdictHistoryRepo {
	return &VerdictHistoryRepo{db: db}
}

// TimestampFixedLayout is a fixed-width RFC3339 layout with 9-digit fractional seconds.
// Fixed width guarantees that SQLite's ASCII lexical sorting (`ORDER BY observed_at`)
// is strictly equivalent to chronological sorting, preventing variable-width RFC3339Nano anomalies.
const TimestampFixedLayout = "2006-01-02T15:04:05.000000000Z"

// Record inserts one observation. Duplicate (camera_id, observed_at) pairs are
// ignored so a restart, a retried fan-out, or a pre-seed cannot inflate the
// time series. Timestamps are bound as explicit RFC3339Nano UTC strings.
func (r *VerdictHistoryRepo) Record(ctx context.Context, h VerdictHistory) error {
	if r == nil || r.db == nil {
		return fmt.Errorf("verdict history repo db is nil")
	}
	if h.CameraID == "" {
		return fmt.Errorf("verdict history camera id is empty")
	}
	if h.Severity == "" {
		return fmt.Errorf("verdict history severity is empty for camera %s", h.CameraID)
	}
	observedAt := h.ObservedAt
	if observedAt.IsZero() {
		return fmt.Errorf("verdict history observed_at is zero for camera %s", h.CameraID)
	}

	query := fmt.Sprintf(`INSERT INTO %s
		(camera_id, severity, confidence, source, observed_at, recorded_at)
		VALUES (?, ?, ?, ?, ?, ?)
		ON CONFLICT(camera_id, observed_at) DO NOTHING`, TableHotsetVerdictHistoryV2)

	_, err := r.db.ExecContext(ctx, query,
		h.CameraID,
		h.Severity,
		h.Confidence,
		h.Source,
		observedAt.UTC().Format(TimestampFixedLayout),
		time.Now().UTC().Format(TimestampFixedLayout),
	)
	if err != nil {
		return fmt.Errorf("record verdict history %s: %w", h.CameraID, err)
	}
	return nil
}

// ObservationBounds holds the boundary timestamps for an observation window.
type ObservationBounds struct {
	Earliest *time.Time `json:"earliest,omitempty"`
	Latest   *time.Time `json:"latest,omitempty"`
}

// CoverageReport represents the continuous data accumulation and bin coverage statistics.
type CoverageReport struct {
	CameraID           string            `json:"camera_id,omitempty"`
	Window             string            `json:"window"`
	BinIntervalMinutes int               `json:"bin_interval_minutes"`
	ExpectedBins       int               `json:"expected_bins"`
	ObservedBins       int               `json:"observed_bins"`
	CoverageRatio      float64           `json:"coverage_ratio"`
	TotalObservations  int               `json:"total_observations"`
	ObservationBounds  ObservationBounds `json:"observation_bounds"`
	LongestGapSeconds  int64             `json:"longest_gap_seconds"`
	Status             string            `json:"status"`
	CamerasCount       int               `json:"cameras_count,omitempty"`
}

// GetCoverage evaluates continuous time-series history for cameraID (or all cameras if empty)
// over window ending at now (defaults to time.Now().UTC()). Bin interval is fixed to 10 minutes.
func (r *VerdictHistoryRepo) GetCoverage(ctx context.Context, cameraID string, window time.Duration, now time.Time) (*CoverageReport, error) {
	if r == nil || r.db == nil {
		return nil, fmt.Errorf("verdict history repo db is nil")
	}
	if window <= 0 {
		window = 72 * time.Hour
	}
	if now.IsZero() {
		now = time.Now().UTC()
	}

	binIntervalMinutes := 10
	expectedBins := int(math.Ceil(window.Minutes() / float64(binIntervalMinutes)))
	if expectedBins < 1 {
		expectedBins = 1
	}
	since := now.Add(-window)
	sinceStr := since.UTC().Format(TimestampFixedLayout)
	nowStr := now.UTC().Format(TimestampFixedLayout)

	if cameraID != "" {
		query := fmt.Sprintf(`SELECT observed_at FROM %s
			WHERE camera_id = ? AND observed_at >= ? AND observed_at <= ?
			ORDER BY observed_at ASC`, TableHotsetVerdictHistoryV2)

		rows, err := r.db.QueryContext(ctx, query, cameraID, sinceStr, nowStr)
		if err != nil {
			return nil, fmt.Errorf("query coverage timestamps for %s: %w", cameraID, err)
		}
		defer rows.Close()

		var timestamps []time.Time
		for rows.Next() {
			var obsStr string
			if err := rows.Scan(&obsStr); err != nil {
				return nil, fmt.Errorf("scan coverage timestamp: %w", err)
			}
			if t, ok := parseHistoryTime(obsStr); ok {
				timestamps = append(timestamps, t.UTC())
			}
		}
		if err := rows.Err(); err != nil {
			return nil, fmt.Errorf("iterate coverage timestamps: %w", err)
		}

		return calculateCameraCoverage(cameraID, window, binIntervalMinutes, expectedBins, since, timestamps), nil
	}

	// Aggregate across all cameras.
	query := fmt.Sprintf(`SELECT camera_id, observed_at FROM %s
		WHERE observed_at >= ? AND observed_at <= ?
		ORDER BY observed_at ASC`, TableHotsetVerdictHistoryV2)

	rows, err := r.db.QueryContext(ctx, query, sinceStr, nowStr)
	if err != nil {
		return nil, fmt.Errorf("query aggregate coverage timestamps: %w", err)
	}
	defer rows.Close()

	byCam := make(map[string][]time.Time)
	for rows.Next() {
		var camID, obsStr string
		if err := rows.Scan(&camID, &obsStr); err != nil {
			return nil, fmt.Errorf("scan aggregate coverage timestamp: %w", err)
		}
		if t, ok := parseHistoryTime(obsStr); ok {
			byCam[camID] = append(byCam[camID], t.UTC())
		}
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate aggregate coverage timestamps: %w", err)
	}

	if len(byCam) == 0 {
		return &CoverageReport{
			Window:             window.String(),
			BinIntervalMinutes: binIntervalMinutes,
			ExpectedBins:       expectedBins,
			CoverageRatio:      0.0,
			TotalObservations:  0,
			LongestGapSeconds:  int64(window.Seconds()),
			Status:             "insufficient_history",
			CamerasCount:       0,
		}, nil
	}

	totalObs := 0
	sumRatio := 0.0
	sumBins := 0
	var globalEarliest, globalLatest *time.Time
	maxGap := int64(0)

	for camID, tsList := range byCam {
		rep := calculateCameraCoverage(camID, window, binIntervalMinutes, expectedBins, since, tsList)
		totalObs += rep.TotalObservations
		sumRatio += rep.CoverageRatio
		sumBins += rep.ObservedBins
		if rep.LongestGapSeconds > maxGap {
			maxGap = rep.LongestGapSeconds
		}
		if rep.ObservationBounds.Earliest != nil {
			if globalEarliest == nil || rep.ObservationBounds.Earliest.Before(*globalEarliest) {
				globalEarliest = rep.ObservationBounds.Earliest
			}
		}
		if rep.ObservationBounds.Latest != nil {
			if globalLatest == nil || rep.ObservationBounds.Latest.After(*globalLatest) {
				globalLatest = rep.ObservationBounds.Latest
			}
		}
	}

	camCount := len(byCam)
	avgRatio := sumRatio / float64(camCount)
	avgBins := int(math.Round(float64(sumBins) / float64(camCount)))
	status := "ok"
	if avgRatio < 0.80 {
		status = "insufficient_history"
	}

	return &CoverageReport{
		Window:             window.String(),
		BinIntervalMinutes: binIntervalMinutes,
		ExpectedBins:       expectedBins,
		ObservedBins:       avgBins,
		CoverageRatio:      math.Round(avgRatio*10000) / 10000,
		TotalObservations:  totalObs,
		ObservationBounds:  ObservationBounds{Earliest: globalEarliest, Latest: globalLatest},
		LongestGapSeconds:  maxGap,
		Status:             status,
		CamerasCount:       camCount,
	}, nil
}

func parseHistoryTime(raw string) (time.Time, bool) {
	t, err := time.Parse(time.RFC3339Nano, raw)
	if err != nil {
		t, err = time.Parse(time.RFC3339, raw)
		if err != nil {
			return time.Time{}, false
		}
	}
	return t, true
}

// DefaultCoverageBinInterval is the fixed bin width the coverage endpoint
// reports. Ten minutes keeps a 24h window at 144 comparable bins.
const DefaultCoverageBinInterval = 10 * time.Minute

// BinCoverage summarises how many equal-width bins of a window contain at least
// one observation.
type BinCoverage struct {
	// BinInterval is the width of one bin.
	BinInterval time.Duration
	// ExpectedBins is the number of bins that fit in the window.
	ExpectedBins int
	// ObservedBins is the number of bins that contain at least one timestamp.
	ObservedBins int
}

// Ratio returns ObservedBins/ExpectedBins clamped to [0, 1].
func (c BinCoverage) Ratio() float64 {
	if c.ExpectedBins <= 0 {
		return 0
	}
	r := float64(c.ObservedBins) / float64(c.ExpectedBins)
	if r > 1 {
		return 1
	}
	if r < 0 {
		return 0
	}
	return r
}

// MeasureBinCoverage counts the bins of [since, since+window) that contain at
// least one observation.
func MeasureBinCoverage(timestamps []time.Time, since time.Time, window, binInterval time.Duration) BinCoverage {
	if binInterval <= 0 {
		binInterval = DefaultCoverageBinInterval
	}
	expectedBins := 1
	if window > 0 {
		expectedBins = int(math.Ceil(window.Minutes() / binInterval.Minutes()))
		if expectedBins < 1 {
			expectedBins = 1
		}
	}

	seen := make(map[int]struct{}, expectedBins)
	for _, t := range timestamps {
		if t.Before(since) {
			continue
		}
		b := int(t.Sub(since) / binInterval)
		if b >= 0 && b < expectedBins {
			seen[b] = struct{}{}
		}
	}

	return BinCoverage{
		BinInterval:  binInterval,
		ExpectedBins: expectedBins,
		ObservedBins: len(seen),
	}
}

func calculateCameraCoverage(cameraID string, window time.Duration, binIntervalMinutes int, expectedBins int, since time.Time, timestamps []time.Time) *CoverageReport {
	if len(timestamps) == 0 {
		return &CoverageReport{
			CameraID:           cameraID,
			Window:             window.String(),
			BinIntervalMinutes: binIntervalMinutes,
			ExpectedBins:       expectedBins,
			CoverageRatio:      0.0,
			TotalObservations:  0,
			LongestGapSeconds:  int64(window.Seconds()),
			Status:             "insufficient_history",
		}
	}

	binCov := MeasureBinCoverage(timestamps, since, window, time.Duration(binIntervalMinutes)*time.Minute)
	coverageRatio := binCov.Ratio()

	longestGap := int64(0)
	for i := 1; i < len(timestamps); i++ {
		gap := int64(timestamps[i].Sub(timestamps[i-1]).Seconds())
		if gap > longestGap {
			longestGap = gap
		}
	}

	earliest := timestamps[0]
	latest := timestamps[len(timestamps)-1]

	status := "ok"
	if coverageRatio < 0.80 {
		status = "insufficient_history"
	}

	return &CoverageReport{
		CameraID:           cameraID,
		Window:             window.String(),
		BinIntervalMinutes: binIntervalMinutes,
		ExpectedBins:       expectedBins,
		ObservedBins:       binCov.ObservedBins,
		CoverageRatio:      math.Round(coverageRatio*10000) / 10000,
		TotalObservations:  len(timestamps),
		ObservationBounds:  ObservationBounds{Earliest: &earliest, Latest: &latest},
		LongestGapSeconds:  longestGap,
		Status:             status,
	}
}

// DefaultHistoryRetentionDays is the retention window applied to the Hot Set
// and flood time series when HISTORY_RETENTION_DAYS is unset or invalid.
const DefaultHistoryRetentionDays = 14

// RetentionCutoff returns the inclusive purge boundary: now minus days.
// Non-positive values fall back to DefaultHistoryRetentionDays rather than
// deleting every row or disabling retention silently.
func RetentionCutoff(now time.Time, days int) time.Time {
	if days <= 0 {
		days = DefaultHistoryRetentionDays
	}
	return now.UTC().Add(-time.Duration(days) * 24 * time.Hour)
}

// PurgeOlderThan deletes observations older than cutoff in chunks of batchSize to avoid long table locks.
// Returns the total number of deleted rows.
func (r *VerdictHistoryRepo) PurgeOlderThan(ctx context.Context, cutoff time.Time, batchSize int) (int64, error) {
	if r == nil || r.db == nil {
		return 0, fmt.Errorf("verdict history repo db is nil")
	}
	if cutoff.IsZero() {
		return 0, fmt.Errorf("cutoff time is zero")
	}
	if batchSize <= 0 {
		batchSize = 5000
	}

	cutoffStr := cutoff.UTC().Format(TimestampFixedLayout)
	var totalDeleted int64

	for {
		query := fmt.Sprintf(`DELETE FROM %s WHERE rowid IN (
			SELECT rowid FROM %s WHERE observed_at < ? LIMIT ?
		)`, TableHotsetVerdictHistoryV2, TableHotsetVerdictHistoryV2)

		res, err := r.db.ExecContext(ctx, query, cutoffStr, batchSize)
		if err != nil {
			return totalDeleted, fmt.Errorf("purge batch: %w", err)
		}
		rowsAffected, err := res.RowsAffected()
		if err != nil {
			return totalDeleted, fmt.Errorf("rows affected: %w", err)
		}
		totalDeleted += rowsAffected
		if rowsAffected < int64(batchSize) {
			break
		}
	}

	return totalDeleted, nil
}
