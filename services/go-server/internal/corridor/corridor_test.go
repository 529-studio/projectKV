package corridor

import (
	"encoding/json"
	"math"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/529-studio/projectKV/services/go-server/internal/camera"
	"github.com/529-studio/projectKV/services/go-server/internal/hotset"
	"github.com/gin-gonic/gin"
)

// mockCameraProvider implements CameraProvider for testing.
type mockCameraProvider struct {
	cameras []camera.Camera
}

func (m *mockCameraProvider) All() []camera.Camera {
	return m.cameras
}

// mockVerdictProvider implements VerdictProvider for testing.
type mockVerdictProvider struct {
	verdicts []hotset.Verdict
}

func (m *mockVerdictProvider) GetLatest() []hotset.Verdict {
	return m.verdicts
}

func sampleCameras() []camera.Camera {
	return []camera.Camera{
		{
			ID:          "cam-1",
			DisplayName: "Võ Văn Kiệt - Ký Con",
			RoadKey:     "vo_van_kiet",
			RoadKeys:    []string{"vo_van_kiet", "ky_con"},
		},
		{
			ID:          "cam-2",
			DisplayName: "Võ Văn Kiệt - Cầu Calmette",
			RoadKey:     "vo_van_kiet",
			RoadKeys:    []string{"vo_van_kiet", "cau_calmette"},
		},
		{
			ID:          "cam-3",
			DisplayName: "Điện Biên Phủ - Pasteur",
			RoadKey:     "dien_bien_phu",
			RoadKeys:    []string{"dien_bien_phu", "pasteur"},
		},
		{
			ID:          "cam-4",
			DisplayName: "Pasteur - Lê Thánh Tôn",
			RoadKey:     "pasteur",
			RoadKeys:    []string{"pasteur", "le_thanh_ton"},
		},
	}
}

func TestGetStatus_CongestionEvaluation(t *testing.T) {
	now := time.Now()
	obs1 := now.Add(-30 * time.Second)
	obs2 := now.Add(-60 * time.Second)

	cameras := sampleCameras()
	verdicts := []hotset.Verdict{
		{
			CameraID:   "cam-1",
			Severity:   "CLEAR",
			ObservedAt: obs1,
			Source:     "vlm",
		},
		{
			CameraID:   "cam-2",
			Severity:   "CONGESTED",
			ObservedAt: obs2,
			Source:     "vlm",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	status, ok := svc.GetStatus("vo_van_kiet")
	if !ok || status == nil {
		t.Fatalf("expected status for vo_van_kiet, got ok=%v", ok)
	}

	if status.WorstSeverity != "CONGESTED" {
		t.Errorf("expected worst severity CONGESTED, got %s", status.WorstSeverity)
	}
	if status.TotalCameras != 2 {
		t.Errorf("expected total 2 cameras, got %d", status.TotalCameras)
	}
	if status.VerifiedCameras != 2 {
		t.Errorf("expected 2 verified cameras, got %d", status.VerifiedCameras)
	}
	if status.CoveragePct != 100.0 {
		t.Errorf("expected coverage 100%%, got %.1f", status.CoveragePct)
	}
	if status.OldestObservationAgeS == nil || *status.OldestObservationAgeS < 55 {
		t.Errorf("expected oldest observation ~60s, got %v", status.OldestObservationAgeS)
	}
}

func TestGetStatus_HonestyRules_NoData(t *testing.T) {
	cameras := sampleCameras()
	// No verdicts at all
	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: []hotset.Verdict{}}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	status, ok := svc.GetStatus("vo_van_kiet")
	if !ok || status == nil {
		t.Fatalf("expected status for vo_van_kiet, got ok=%v", ok)
	}

	// Honesty rules: never says "OK to go", unverified = UNKNOWN, coverage = 0%
	if status.WorstSeverity != "UNKNOWN" {
		t.Errorf("expected UNKNOWN for unverified corridor, got %s", status.WorstSeverity)
	}
	if status.CoveragePct != 0.0 {
		t.Errorf("expected 0%% coverage, got %.1f", status.CoveragePct)
	}
	if status.OldestObservationAgeS != nil {
		t.Errorf("expected nil oldest observation age, got %v", status.OldestObservationAgeS)
	}
	if status.VerifiedCameras != 0 {
		t.Errorf("expected 0 verified cameras, got %d", status.VerifiedCameras)
	}
	for _, c := range status.Cameras {
		if c.Severity != "UNKNOWN" {
			t.Errorf("expected unverified camera to have severity UNKNOWN, got %s", c.Severity)
		}
	}
}

func TestGetStatus_StalenessFiltering(t *testing.T) {
	now := time.Now()
	// Stale observation (> 180s)
	obsStale := now.Add(-300 * time.Second)

	cameras := sampleCameras()
	verdicts := []hotset.Verdict{
		{
			CameraID:   "cam-1",
			Severity:   "CLEAR",
			ObservedAt: obsStale,
			Source:     "vlm",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	status, ok := svc.GetStatus("vo_van_kiet")
	if !ok || status == nil {
		t.Fatalf("expected status for vo_van_kiet, got ok=%v", ok)
	}

	// Stale camera must NOT contribute to verified count or worst severity
	if status.WorstSeverity != "UNKNOWN" {
		t.Errorf("expected UNKNOWN for stale corridor, got %s", status.WorstSeverity)
	}
	if status.VerifiedCameras != 0 {
		t.Errorf("expected 0 verified cameras for stale data, got %d", status.VerifiedCameras)
	}
	if status.CoveragePct != 0.0 {
		t.Errorf("expected 0%% coverage, got %.1f", status.CoveragePct)
	}

	// Stale flag must be true on the camera
	var foundCam1 bool
	for _, c := range status.Cameras {
		if c.CameraID == "cam-1" {
			foundCam1 = true
			if !c.Stale {
				t.Errorf("expected cam-1 to have Stale=true")
			}
		}
	}
	if !foundCam1 {
		t.Errorf("expected cam-1 in cameras list")
	}
}

func TestGetStatus_MockProvenanceFiltering(t *testing.T) {
	now := time.Now()
	obs := now.Add(-20 * time.Second)

	cameras := sampleCameras()
	verdicts := []hotset.Verdict{
		{
			CameraID:   "cam-1",
			Severity:   "CLEAR",
			ObservedAt: obs,
			Source:     "mock",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}

	// 1. In production: mock verdicts must be filtered out
	svcProd := NewService(camProv, verdProv, "production", 180*time.Second)
	statusProd, ok := svcProd.GetStatus("vo_van_kiet")
	if !ok || statusProd == nil {
		t.Fatalf("expected status in prod")
	}
	if statusProd.VerifiedCameras != 0 || statusProd.WorstSeverity != "UNKNOWN" {
		t.Errorf("production must ignore mock verdicts: verified=%d, worst=%s",
			statusProd.VerifiedCameras, statusProd.WorstSeverity)
	}

	// 2. In dev: mock verdicts are accepted
	svcDev := NewService(camProv, verdProv, "dev", 180*time.Second)
	statusDev, ok := svcDev.GetStatus("vo_van_kiet")
	if !ok || statusDev == nil {
		t.Fatalf("expected status in dev")
	}
	if statusDev.VerifiedCameras != 1 || statusDev.WorstSeverity != "CLEAR" {
		t.Errorf("dev must accept mock verdicts: verified=%d, worst=%s",
			statusDev.VerifiedCameras, statusDev.WorstSeverity)
	}
}

func TestGetStatus_PartialCoverage(t *testing.T) {
	now := time.Now()
	obs := now.Add(-40 * time.Second)

	cameras := sampleCameras()
	// Only cam-1 has a verdict; cam-2 does not
	verdicts := []hotset.Verdict{
		{
			CameraID:   "cam-1",
			Severity:   "MODERATE",
			ObservedAt: obs,
			Source:     "vlm",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	status, ok := svc.GetStatus("vo_van_kiet")
	if !ok || status == nil {
		t.Fatalf("expected status")
	}

	if status.WorstSeverity != "MODERATE" {
		t.Errorf("expected MODERATE, got %s", status.WorstSeverity)
	}
	if status.TotalCameras != 2 {
		t.Errorf("expected 2 total, got %d", status.TotalCameras)
	}
	if status.VerifiedCameras != 1 {
		t.Errorf("expected 1 verified, got %d", status.VerifiedCameras)
	}
	if status.CoveragePct != 50.0 {
		t.Errorf("expected 50%% coverage, got %.1f", status.CoveragePct)
	}
}

func TestGetStatus_NonExistentRoad(t *testing.T) {
	camProv := &mockCameraProvider{cameras: sampleCameras()}
	verdProv := &mockVerdictProvider{verdicts: []hotset.Verdict{}}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	status, ok := svc.GetStatus("non_existent_road_key_123")
	if ok || status != nil {
		t.Errorf("expected ok=false for non-existent road, got ok=%v", ok)
	}
}

func TestListRoads(t *testing.T) {
	cameras := sampleCameras()
	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: []hotset.Verdict{}}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	resp := svc.ListRoads()
	if resp.Total == 0 || len(resp.Roads) == 0 {
		t.Fatalf("expected non-empty roads list")
	}

	// vo_van_kiet appears in 2 cameras, pasteur in 2 cameras
	var voVanKietCount, pasteurCount int
	for _, r := range resp.Roads {
		if r.RoadKey == "vo_van_kiet" {
			voVanKietCount = r.CameraCount
		}
		if r.RoadKey == "pasteur" {
			pasteurCount = r.CameraCount
		}
	}
	if voVanKietCount != 2 {
		t.Errorf("expected vo_van_kiet to have 2 cameras, got %d", voVanKietCount)
	}
	if pasteurCount != 2 {
		t.Errorf("expected pasteur to have 2 cameras, got %d", pasteurCount)
	}
}

func TestHandler_HTTPRoutes(t *testing.T) {
	gin.SetMode(gin.TestMode)

	cameras := sampleCameras()
	verdicts := []hotset.Verdict{
		{
			CameraID:   "cam-1",
			Severity:   "CLEAR",
			ObservedAt: time.Now().Add(-10 * time.Second),
			Source:     "vlm",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)
	handler := NewHandler(svc)

	r := gin.New()
	api := r.Group("/api")
	handler.RegisterRoutes(api)

	// 1. GET /api/roads/:road_key/status -> 200
	req := httptest.NewRequest(http.MethodGet, "/api/roads/vo_van_kiet/status", nil)
	w := httptest.NewRecorder()
	r.ServeHTTP(w, req)
	if w.Code != http.StatusOK {
		t.Errorf("expected 200, got %d: %s", w.Code, w.Body.String())
	}
	var st CorridorStatus
	if err := json.Unmarshal(w.Body.Bytes(), &st); err != nil {
		t.Fatalf("failed to unmarshal JSON: %v", err)
	}
	if st.RoadKey != "vo_van_kiet" {
		t.Errorf("expected road_key=vo_van_kiet, got %s", st.RoadKey)
	}

	// 1.5 GET /api/roads/status-summary -> 200
	reqSum := httptest.NewRequest(http.MethodGet, "/api/roads/status-summary", nil)
	wSum := httptest.NewRecorder()
	r.ServeHTTP(wSum, reqSum)
	if wSum.Code != http.StatusOK {
		t.Errorf("expected 200 for /api/roads/status-summary, got %d", wSum.Code)
	}
	var sumMap map[string]CorridorStatus
	if err := json.Unmarshal(wSum.Body.Bytes(), &sumMap); err != nil {
		t.Fatalf("failed to unmarshal JSON summary: %v", err)
	}
	if _, ok := sumMap["vo_van_kiet"]; !ok {
		t.Errorf("expected vo_van_kiet in summary map")
	}

	// 2. GET /api/roads/unknown/status -> 404
	req404 := httptest.NewRequest(http.MethodGet, "/api/roads/unknown_road_xyz/status", nil)
	w404 := httptest.NewRecorder()
	r.ServeHTTP(w404, req404)
	if w404.Code != http.StatusNotFound {
		t.Errorf("expected 404 for unknown road, got %d", w404.Code)
	}

	// 3. GET /api/roads -> 200
	reqRoads := httptest.NewRequest(http.MethodGet, "/api/roads", nil)
	wRoads := httptest.NewRecorder()
	r.ServeHTTP(wRoads, reqRoads)
	if wRoads.Code != http.StatusOK {
		t.Errorf("expected 200 for /api/roads, got %d", wRoads.Code)
	}
	var roadsResp RoadsResponse
	if err := json.Unmarshal(wRoads.Body.Bytes(), &roadsResp); err != nil {
		t.Fatalf("failed to unmarshal roads response: %v", err)
	}
	if roadsResp.Total == 0 {
		t.Errorf("expected total > 0")
	}

	// 4. GET /api/roads/:road_key/route -> 200
	reqRoute := httptest.NewRequest(http.MethodGet, "/api/roads/vo_van_kiet/route", nil)
	wRoute := httptest.NewRecorder()
	r.ServeHTTP(wRoute, reqRoute)
	if wRoute.Code != http.StatusOK {
		t.Errorf("expected 200 for /api/roads/:road_key/route, got %d: %s", wRoute.Code, wRoute.Body.String())
	}

	// 5. GET /api/corridors/overview -> 200
	reqOverview := httptest.NewRequest(http.MethodGet, "/api/corridors/overview", nil)
	wOverview := httptest.NewRecorder()
	r.ServeHTTP(wOverview, reqOverview)
	if wOverview.Code != http.StatusOK {
		t.Errorf("expected 200 for /api/corridors/overview, got %d: %s", wOverview.Code, wOverview.Body.String())
	}
}

func TestGetRoute_PassableAndGeoJSON(t *testing.T) {
	now := time.Now()
	cameras := sampleCameras()
	verdicts := []hotset.Verdict{
		{
			CameraID:   "cam-1",
			Severity:   "CLEAR",
			ObservedAt: now.Add(-20 * time.Second),
			Source:     "onnx",
		},
		{
			CameraID:   "cam-2",
			Severity:   "CLEAR",
			ObservedAt: now.Add(-10 * time.Second),
			Source:     "onnx",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	geoJSON, summary, ok := svc.GetRoute("vo_van_kiet")
	if !ok {
		t.Fatalf("expected GetRoute to succeed for vo_van_kiet")
	}

	if summary.PassabilityVerdict != PassabilityPassable {
		t.Errorf("expected PASSABLE, got %s", summary.PassabilityVerdict)
	}
	if summary.StatusColor != "#22c55e" {
		t.Errorf("expected green #22c55e, got %s", summary.StatusColor)
	}
	if summary.FreeFlowSeconds <= 0 {
		t.Errorf("expected positive free flow seconds")
	}
	if summary.EstimatedSeconds < summary.FreeFlowSeconds {
		t.Errorf("estimated seconds cannot be less than free flow seconds")
	}

	// Verify GeoJSON structure
	if geoJSON.Type != "FeatureCollection" {
		t.Errorf("expected FeatureCollection, got %s", geoJSON.Type)
	}
	if len(geoJSON.Features) < 1 {
		t.Fatalf("expected at least 1 feature (LineString)")
	}

	lineFeature := geoJSON.Features[0]
	if lineFeature.Geometry.Type != "LineString" {
		t.Errorf("first feature must be LineString, got %s", lineFeature.Geometry.Type)
	}
}

func TestGetRoute_ImpassableFlood(t *testing.T) {
	now := time.Now()
	cameras := sampleCameras()
	verdicts := []hotset.Verdict{
		{
			CameraID:      "cam-1",
			Severity:      "CONGESTED",
			FloodSeverity: "FLOODED_DEEP",
			ObservedAt:    now.Add(-15 * time.Second),
			Source:        "onnx",
		},
	}

	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	_, summary, ok := svc.GetRoute("vo_van_kiet")
	if !ok {
		t.Fatalf("expected GetRoute to succeed")
	}

	if summary.PassabilityVerdict != PassabilityImpassable {
		t.Errorf("expected IMPASSABLE for 26.5cm flood, got %s", summary.PassabilityVerdict)
	}
	if summary.StatusColor != "#ef4444" {
		t.Errorf("expected red #ef4444, got %s", summary.StatusColor)
	}
	if summary.DelaySeconds < 600 {
		t.Errorf("expected delay penalty for deep flood, got %d", summary.DelaySeconds)
	}
}

func TestGetCorridorsOverview(t *testing.T) {
	cameras := sampleCameras()
	camProv := &mockCameraProvider{cameras: cameras}
	verdProv := &mockVerdictProvider{verdicts: nil}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	overview := svc.GetCorridorsOverview()
	if len(overview) == 0 {
		t.Fatalf("expected non-empty corridors overview")
	}
	foundVoVanKiet := false
	for _, item := range overview {
		if item.RoadKey == "vo_van_kiet" {
			foundVoVanKiet = true
			if item.LengthKm <= 0 {
				t.Errorf("expected positive length for vo_van_kiet")
			}
		}
	}
	if !foundVoVanKiet {
		t.Errorf("expected vo_van_kiet in corridors overview")
	}
}

// testHaversineKm calculates great-circle distance between two (lon, lat) points in kilometers.
func testHaversineKm(lon1, lat1, lon2, lat2 float64) float64 {
	const r = 6371.0
	phi1 := lat1 * math.Pi / 180.0
	phi2 := lat2 * math.Pi / 180.0
	dphi := (lat2 - lat1) * math.Pi / 180.0
	dlam := (lon2 - lon1) * math.Pi / 180.0
	a := math.Sin(dphi/2)*math.Sin(dphi/2) + math.Cos(phi1)*math.Cos(phi2)*math.Sin(dlam/2)*math.Sin(dlam/2)
	return 2 * r * math.Asin(math.Sqrt(a))
}

// TestArterialCorridors_GeometryInvariants enforces physical road continuity, bounds sanity, and absence of zig-zags.
func TestArterialCorridors_GeometryInvariants(t *testing.T) {
	if len(ArterialCorridors) == 0 {
		t.Fatalf("ArterialCorridors map is empty")
	}

	// HCMC urban bounding box
	const (
		minLon = 106.30
		maxLon = 107.00
		minLat = 10.30
		maxLat = 11.20
		// Max allowed gap between two consecutive points on an arterial road (km)
		maxSegmentKm = 4.5
		// Max allowed reversal angle between adjacent segments (degrees)
		maxReversalAngleDeg = 110.0
	)

	for key, corridor := range ArterialCorridors {
		t.Run(key, func(t *testing.T) {
			coords := corridor.Coordinates
			if len(coords) < 2 {
				t.Fatalf("corridor %s must have at least 2 points, got %d", key, len(coords))
			}

			var totalPolylineKm float64
			for i := 0; i < len(coords); i++ {
				lon, lat := coords[i][0], coords[i][1]
				if lon < minLon || lon > maxLon || lat < minLat || lat > maxLat {
					t.Errorf("corridor %s point %d (lon=%.6f, lat=%.6f) out of HCMC bounds [%.2f..%.2f, %.2f..%.2f]",
						key, i, lon, lat, minLon, maxLon, minLat, maxLat)
				}

				if i > 0 {
					prevLon, prevLat := coords[i-1][0], coords[i-1][1]
					segDist := testHaversineKm(prevLon, prevLat, lon, lat)
					totalPolylineKm += segDist
					if segDist > maxSegmentKm {
						t.Errorf("corridor %s segment %d->%d distance %.2f km exceeds max allowed %.2f km",
							key, i-1, i, segDist, maxSegmentKm)
					}
				}

				if i > 0 && i < len(coords)-1 {
					prevLon, prevLat := coords[i-1][0], coords[i-1][1]
					nextLon, nextLat := coords[i+1][0], coords[i+1][1]
					v1x, v1y := lon-prevLon, lat-prevLat
					v2x, v2y := nextLon-lon, nextLat-lat
					dot := v1x*v2x + v1y*v2y
					m1 := math.Hypot(v1x, v1y)
					m2 := math.Hypot(v2x, v2y)
					if m1 > 0 && m2 > 0 {
						cosTheta := dot / (m1 * m2)
						if cosTheta < -1.0 {
							cosTheta = -1.0
						} else if cosTheta > 1.0 {
							cosTheta = 1.0
						}
						angleDeg := math.Acos(cosTheta) * 180.0 / math.Pi
						if angleDeg > maxReversalAngleDeg {
							t.Errorf("corridor %s point %d has zig-zag reversal angle %.1f° > %.1f° at (%.6f, %.6f)",
								key, i, angleDeg, maxReversalAngleDeg, lon, lat)
						}
					}
				}
			}

			// Validate total polyline distance against declared LengthKm (within 50% - 150%)
			if corridor.LengthKm > 0 {
				ratio := totalPolylineKm / corridor.LengthKm
				if ratio < 0.50 || ratio > 1.50 {
					t.Errorf("corridor %s polyline sum %.2f km deviates excessively from declared length %.2f km (ratio=%.2f)",
						key, totalPolylineKm, corridor.LengthKm, ratio)
				}
			}
		})
	}
}

func TestEvaluateCommute_MultiCorridorAndDetour(t *testing.T) {
	gin.SetMode(gin.TestMode)
	now := time.Now()

	cams := []camera.Camera{
		{
			ID:          "cam-nhc-1",
			DisplayName: "Nguyễn Hữu Cảnh - Ung Văn Khiêm",
			RoadKey:     "nguyen_huu_canh",
			RoadKeys:    []string{"nguyen_huu_canh"},
		},
		{
			ID:          "cam-dbp-1",
			DisplayName: "Điện Biên Phủ - Hàng Xanh",
			RoadKey:     "dien_bien_phu",
			RoadKeys:    []string{"dien_bien_phu"},
		},
	}

	verdicts := []hotset.Verdict{
		{
			CameraID:      "cam-nhc-1",
			Severity:      "CONGESTED",
			FloodSeverity: "FLOODED_DEEP",
			ObservedAt:    now.Add(-10 * time.Second),
			Source:        "onnx",
		},
		{
			CameraID:      "cam-dbp-1",
			Severity:      "CLEAR",
			FloodSeverity: "DRY",
			ObservedAt:    now.Add(-10 * time.Second),
			Source:        "onnx",
		},
	}

	camProv := &mockCameraProvider{cameras: cams}
	verdProv := &mockVerdictProvider{verdicts: verdicts}
	svc := NewService(camProv, verdProv, "production", 180*time.Second)

	// 1. Commute evaluating only Nguyen Huu Canh.
	eval := svc.EvaluateCommute([]string{"nguyen_huu_canh"})
	if eval.PassabilityVerdict != PassabilityImpassable {
		t.Errorf("expected Nguyen Huu Canh to be IMPASSABLE on FLOODED_DEEP, got %s", eval.PassabilityVerdict)
	}
	if eval.WorstBottleneck == nil {
		t.Fatalf("expected worst bottleneck to be populated")
	}
	if eval.WorstBottleneck.CameraID != "cam-nhc-1" {
		t.Errorf("expected bottleneck cam-nhc-1, got %s", eval.WorstBottleneck.CameraID)
	}

	// Detour check: Nguyen Huu Canh impassable -> suggests Dien Bien Phu!
	if eval.Detour == nil {
		t.Fatalf("expected detour suggestion to Dien Bien Phu, got nil")
	}
	if eval.Detour.DetourCorridorKey != "dien_bien_phu" {
		t.Errorf("expected detour key dien_bien_phu, got %s", eval.Detour.DetourCorridorKey)
	}
	if eval.Detour.PassabilityVerdict != PassabilityPassable {
		t.Errorf("expected detour to be PASSABLE, got %s", eval.Detour.PassabilityVerdict)
	}

	// 2. HTTP handler test
	handler := NewHandler(svc)
	router := gin.New()
	handler.RegisterRoutes(router.Group("/api"))

	// Missing corridors -> 400
	req400 := httptest.NewRequest(http.MethodGet, "/api/corridors/commute-eval", nil)
	w400 := httptest.NewRecorder()
	router.ServeHTTP(w400, req400)
	if w400.Code != http.StatusBadRequest {
		t.Errorf("expected 400 for missing corridors param, got %d", w400.Code)
	}

	// Valid corridors -> 200
	req200 := httptest.NewRequest(http.MethodGet, "/api/corridors/commute-eval?corridors=nguyen_huu_canh", nil)
	w200 := httptest.NewRecorder()
	router.ServeHTTP(w200, req200)
	if w200.Code != http.StatusOK {
		t.Errorf("expected 200 for valid corridors, got %d", w200.Code)
	}

	var httpResp CommuteEvaluationResponse
	if err := json.Unmarshal(w200.Body.Bytes(), &httpResp); err != nil {
		t.Fatalf("failed to unmarshal JSON response: %v", err)
	}
	if httpResp.PassabilityVerdict != PassabilityImpassable {
		t.Errorf("expected IMPASSABLE from API, got %s", httpResp.PassabilityVerdict)
	}
	if httpResp.Detour == nil || httpResp.Detour.DetourCorridorKey != "dien_bien_phu" {
		t.Errorf("expected detour to dien_bien_phu from API, got %+v", httpResp.Detour)
	}
	if len(httpResp.Detours) != 1 || httpResp.Detours[0].DetourCorridorKey != "dien_bien_phu" || !httpResp.Detours[0].IsDryRoute {
		t.Errorf("expected 1 dry detour to dien_bien_phu in detours[], got %+v", httpResp.Detours)
	}
}

func TestEvaluateCommute_MultiPointRankedDetours(t *testing.T) {
	now := time.Now()

	cams := []camera.Camera{
		{ID: "cam-nhc", DisplayName: "NHC", RoadKey: "nguyen_huu_canh", RoadKeys: []string{"nguyen_huu_canh"}},
		{ID: "cam-dbp", DisplayName: "DBP", RoadKey: "dien_bien_phu", RoadKeys: []string{"dien_bien_phu"}},
		{ID: "cam-pvd", DisplayName: "PVD", RoadKey: "pham_van_dong", RoadKeys: []string{"pham_van_dong"}},
		{ID: "cam-vvk", DisplayName: "VVK", RoadKey: "vo_van_kiet", RoadKeys: []string{"vo_van_kiet"}},
		{ID: "cam-nvl", DisplayName: "NVL", RoadKey: "nguyen_van_linh", RoadKeys: []string{"nguyen_van_linh"}},
	}

	verdicts := []hotset.Verdict{
		{CameraID: "cam-nhc", Severity: "CONGESTED", FloodSeverity: "FLOODED_DEEP", ObservedAt: now.Add(-10 * time.Second)},
		{CameraID: "cam-dbp", Severity: "MODERATE", FloodSeverity: "FLOODED_SHALLOW", ObservedAt: now.Add(-10 * time.Second)},
		{CameraID: "cam-pvd", Severity: "CLEAR", FloodSeverity: "DRY", ObservedAt: now.Add(-10 * time.Second)},
		{CameraID: "cam-vvk", Severity: "CONGESTED", FloodSeverity: "FLOODED_DEEP", ObservedAt: now.Add(-10 * time.Second)},
		{CameraID: "cam-nvl", Severity: "CLEAR", FloodSeverity: "DRY", ObservedAt: now.Add(-10 * time.Second)},
	}

	svc := NewService(&mockCameraProvider{cameras: cams}, &mockVerdictProvider{verdicts: verdicts}, "production", 180*time.Second)

	// Multi-corridor hazardous route (NHC + VVK):
	// - VVK has direct 1-hop DRY detour: nguyen_van_linh (PASSABLE)
	// - NHC has 1-hop CAUTION safer fallback: dien_bien_phu (shallower flood), and 2-hop chain dien_bien_phu -> pham_van_dong
	res := svc.EvaluateCommute([]string{"nguyen_huu_canh", "vo_van_kiet"})
	if len(res.Detours) < 2 {
		t.Fatalf("expected at least 2 ranked detours across hazardous corridors, got %d (%+v)", len(res.Detours), res.Detours)
	}
	if res.Detour == nil || res.Detour.DetourCorridorKey != "nguyen_van_linh" || !res.Detour.IsDryRoute {
		t.Fatalf("expected top-ranked detour to be dry 1-hop nguyen_van_linh, got %+v", res.Detour)
	}

	foundTwoHop := false
	for _, d := range res.Detours {
		if d.OriginalCorridorKey == "nguyen_huu_canh" && len(d.DetourPath) == 2 && d.DetourPath[0] == "dien_bien_phu" && d.DetourPath[1] == "pham_van_dong" {
			foundTwoHop = true
		}
	}
	if !foundTwoHop {
		t.Errorf("expected 2-hop multi-point bypass [dien_bien_phu, pham_van_dong] in detours, got %+v", res.Detours)
	}
}

type mockTidePredictor struct {
	fixedHeight float64
}

func (m *mockTidePredictor) PredictTide(station string, t time.Time) float64 {
	return m.fixedHeight
}

func TestTidalGatesEvaluation(t *testing.T) {
	cams := []camera.Camera{
		{ID: "cam-nhc", RoadKey: "nguyen_huu_canh"},
		{ID: "cam-htp", RoadKey: "huynh_tan_phat"},
	}

	// 1. High tide (>= 1.40m) -> CLOSED_PUMPING
	svcHigh := NewService(
		&mockCameraProvider{cameras: cams},
		&mockVerdictProvider{},
		"test",
		60*time.Second,
		WithTidePredictor(&mockTidePredictor{fixedHeight: 1.58}),
	)

	summaryNHC, ok := svcHigh.GetCorridorRouteSummary("nguyen_huu_canh")
	if !ok || summaryNHC == nil {
		t.Fatalf("expected nguyen_huu_canh summary")
	}
	if len(summaryNHC.TidalGates) != 1 {
		t.Fatalf("expected 1 tidal gate on nguyen_huu_canh, got %d", len(summaryNHC.TidalGates))
	}
	g1 := summaryNHC.TidalGates[0]
	if g1.GateID != "cong_nhieu_loc_thi_nghe" || g1.Status != TidalGateClosedPumping || !g1.PumpActive {
		t.Errorf("unexpected high tide gate status: %+v", g1)
	}
	if g1.DownstreamLevelM != 1.58 || g1.UpstreamLevelM != 0.75 {
		t.Errorf("unexpected gate levels: upstream=%f downstream=%f", g1.UpstreamLevelM, g1.DownstreamLevelM)
	}

	// 2. Low tide (< 1.40m) -> OPEN_GRAVITY
	svcLow := NewService(
		&mockCameraProvider{cameras: cams},
		&mockVerdictProvider{},
		"test",
		60*time.Second,
		WithTidePredictor(&mockTidePredictor{fixedHeight: 0.95}),
	)

	summaryHTP, ok := svcLow.GetCorridorRouteSummary("huynh_tan_phat")
	if !ok || summaryHTP == nil {
		t.Fatalf("expected huynh_tan_phat summary")
	}
	if len(summaryHTP.TidalGates) != 2 {
		t.Fatalf("expected 2 tidal gates on huynh_tan_phat, got %d", len(summaryHTP.TidalGates))
	}
	for _, g := range summaryHTP.TidalGates {
		if g.Status != TidalGateOpenGravity || g.PumpActive {
			t.Errorf("expected OPEN_GRAVITY with PumpActive=false, got %+v", g)
		}
	}
}

func TestOrderCoordsAlongCorridor_NorthSouth(t *testing.T) {
	// Scrambled north-south street points spanning higher latitude delta than longitude delta
	scrambled := [][2]float64{
		{106.695, 10.785},
		{106.701, 10.770},
		{106.690, 10.798},
		{106.698, 10.777},
	}

	ordered := orderCoordsAlongCorridor(scrambled)
	if len(ordered) != len(scrambled) {
		t.Fatalf("expected %d points, got %d", len(scrambled), len(ordered))
	}

	// Starting from southernmost point (lat=10.770) should monotonically climb northward without zig-zags
	for i := 1; i < len(ordered); i++ {
		if ordered[i][1] <= ordered[i-1][1] {
			t.Errorf("expected monotonic southward-to-northward progression, step %d: prev=%.4f cur=%.4f",
				i, ordered[i-1][1], ordered[i][1])
		}
	}
}
