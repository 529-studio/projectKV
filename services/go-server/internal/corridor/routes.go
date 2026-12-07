// Package corridor provides arterial corridor geometry definitions and route analytics.
package corridor

import (
	"strings"
	"time"
)

// CorridorDefinition holds the static geographic geometry and operational attributes of an arterial corridor.
type CorridorDefinition struct {
	Key              string       `json:"key"`
	DisplayName      string       `json:"display_name"`
	Description      string       `json:"description"`
	LengthKm         float64      `json:"length_km"`
	FreeFlowSpeedKmh float64      `json:"free_flow_speed_kmh"`
	Aliases          []string     `json:"aliases,omitempty"`
	Coordinates      [][2]float64 `json:"coordinates"` // [longitude, latitude] in WGS84
}

// ArterialCorridors contains pre-computed canonical arterial corridors in Ho Chi Minh City.
var ArterialCorridors = map[string]CorridorDefinition{
	"vo_van_kiet": {
		Key:              "vo_van_kiet",
		DisplayName:      "Đại lộ Võ Văn Kiệt",
		Description:      "Bình Tân - Quận 1 - Hầm Thủ Thiêm",
		LengthKm:         13.5,
		FreeFlowSpeedKmh: 40.0,
		Aliases:          []string{"vo-van-kiet"},
		Coordinates: [][2]float64{
			{106.600972, 10.716993}, {106.620777, 10.726674}, {106.630342, 10.731848}, {106.647035, 10.741921},
			{106.657556, 10.747957}, {106.665372, 10.750589}, {106.666344, 10.750591}, {106.670813, 10.749950},
			{106.673230, 10.749179}, {106.674410, 10.749069}, {106.675035, 10.749200}, {106.675623, 10.749551},
			{106.676004, 10.750026}, {106.676668, 10.751485}, {106.677558, 10.752021}, {106.681000, 10.752371},
			{106.684140, 10.751572}, {106.684772, 10.751599}, {106.685345, 10.751827}, {106.685988, 10.752345},
			{106.686799, 10.753713}, {106.689512, 10.756320}, {106.692451, 10.758645}, {106.695586, 10.760666},
			{106.698113, 10.763832}, {106.697303, 10.765094}, {106.699686, 10.767172}, {106.700618, 10.765905},
			{106.700123, 10.765518},
		},
	},
	"mai_chi_tho": {
		Key:              "mai_chi_tho",
		DisplayName:      "Đường Mai Chí Thọ",
		Description:      "Hầm Thủ Thiêm - Nút giao An Phú",
		LengthKm:         6.5,
		FreeFlowSpeedKmh: 45.0,
		Aliases:          []string{"mai-chi-tho"},
		Coordinates: [][2]float64{
			{106.716715, 10.771316}, {106.716812, 10.770948}, {106.720141, 10.771922}, {106.727710, 10.775540},
			{106.726854, 10.776928}, {106.728047, 10.777522}, {106.731617, 10.798118}, {106.733239, 10.798725},
			{106.733396, 10.799976}, {106.745869, 10.801906}, {106.750596, 10.803500}, {106.754214, 10.806138},
		},
	},
	"dien_bien_phu": {
		Key:              "dien_bien_phu",
		DisplayName:      "Đường Điện Biên Phủ",
		Description:      "Ngã 7 Lý Thái Tổ - Hàng Xanh - Cầu Sài Gòn",
		LengthKm:         6.8,
		FreeFlowSpeedKmh: 35.0,
		Aliases:          []string{"dien-bien-phu"},
		Coordinates: [][2]float64{
			{106.679062, 10.772697}, {106.683277, 10.769049}, {106.688200, 10.774275}, {106.683874, 10.776894},
			{106.707214, 10.799815}, {106.709770, 10.801040}, {106.713400, 10.801270}, {106.715979, 10.800461},
			{106.718996, 10.798740},
		},
	},
	"nguyen_huu_canh": {
		Key:              "nguyen_huu_canh",
		DisplayName:      "Đường Nguyễn Hữu Cảnh",
		Description:      "Tôn Đức Thắng - Hầm chui - Cầu Sài Gòn",
		LengthKm:         3.2,
		FreeFlowSpeedKmh: 35.0,
		Aliases:          []string{"nguyen-huu-canh"},
		Coordinates: [][2]float64{
			{106.706246, 10.782647}, {106.706396, 10.782534}, {106.707885, 10.784254}, {106.708214, 10.784277},
			{106.708198, 10.784617}, {106.708992, 10.785899}, {106.709956, 10.788306}, {106.710453, 10.788958},
			{106.711713, 10.789522}, {106.715159, 10.788925}, {106.716616, 10.789213}, {106.717738, 10.789995},
			{106.718254, 10.790836}, {106.718405, 10.794852}, {106.718809, 10.795771}, {106.720961, 10.797652},
			{106.722785, 10.796477},
		},
	},
	"cong_hoa": {
		Key:              "cong_hoa",
		DisplayName:      "Đường Cộng Hòa",
		Description:      "Lăng Cha Cả - Mũi Tàu Trường Chinh",
		LengthKm:         4.5,
		FreeFlowSpeedKmh: 30.0,
		Aliases:          []string{"cong-hoa"},
		Coordinates: [][2]float64{
			{106.634877, 10.807057}, {106.636159, 10.806100}, {106.638230, 10.803150}, {106.639530, 10.802544},
			{106.654460, 10.801472}, {106.657320, 10.800901}, {106.658251, 10.801125}, {106.658278, 10.801547},
			{106.660637, 10.801509}, {106.660703, 10.800950},
		},
	},
	"pham_van_dong": {
		Key:              "pham_van_dong",
		DisplayName:      "Đường Phạm Văn Đồng",
		Description:      "Sân bay TSN - Cầu Bình Lợi - Linh Đông",
		LengthKm:         12.0,
		FreeFlowSpeedKmh: 45.0,
		Aliases:          []string{"pham-van-dong"},
		Coordinates: [][2]float64{
			{106.689195, 10.819270}, {106.680775, 10.814952}, {106.678441, 10.814327}, {106.678302, 10.813794},
			{106.678849, 10.813637}, {106.688922, 10.819021}, {106.719424, 10.827247}, {106.722263, 10.828803},
			{106.733962, 10.837916}, {106.743734, 10.840889}, {106.745745, 10.840808}, {106.755025, 10.851097},
			{106.754598, 10.853307}, {106.755269, 10.854832}, {106.757293, 10.857618}, {106.758896, 10.858520},
			{106.760919, 10.860907}, {106.760873, 10.863459}, {106.762238, 10.866406}, {106.761900, 10.866798},
			{106.761626, 10.866534},
		},
	},
	"nam_ky_khoi_nghia": {
		Key:              "nam_ky_khoi_nghia",
		DisplayName:      "Nam Kỳ Khởi Nghĩa - Nguyễn Văn Trỗi",
		Description:      "Quận 1 - Sân bay Tân Sơn Nhất",
		LengthKm:         4.8,
		FreeFlowSpeedKmh: 30.0,
		Aliases:          []string{"nam-ky-khoi-nghia", "nguyen-van-troi", "nam_ky_khoi_nghia_nguyen_van_troi"},
		Coordinates: [][2]float64{
			{106.684925, 10.788755}, {106.699046, 10.775821}, {106.700086, 10.773414}, {106.698339, 10.771395},
			{106.698435, 10.771329}, {106.700060, 10.773082},
		},
	},
	"cach_mang_thang_tam": {
		Key:              "cach_mang_thang_tam",
		DisplayName:      "Đường Cách Mạng Tháng 8",
		Description:      "Ngã 6 Phù Đổng - Ngã 4 Bảy Hiền",
		LengthKm:         5.5,
		FreeFlowSpeedKmh: 25.0,
		Aliases:          []string{"cach-mang-thang-tam", "cmtt"},
		Coordinates: [][2]float64{
			{106.660238, 10.789398}, {106.659704, 10.789671}, {106.659987, 10.790259}, {106.659565, 10.790484},
			{106.659842, 10.791415}, {106.660247, 10.791221}, {106.660518, 10.791720}, {106.661892, 10.791270},
			{106.661972, 10.791478}, {106.663363, 10.791424}, {106.666289, 10.790403}, {106.666539, 10.790164},
			{106.666528, 10.789399}, {106.667921, 10.788660}, {106.674276, 10.786536}, {106.678164, 10.783928},
			{106.680331, 10.784067}, {106.680025, 10.780930}, {106.678638, 10.779429}, {106.677074, 10.780264},
			{106.671943, 10.778300}, {106.672370, 10.777155}, {106.671989, 10.776860}, {106.671928, 10.775091},
			{106.677299, 10.774436}, {106.684289, 10.768114}, {106.689177, 10.773352}, {106.690089, 10.773101},
		},
	},
	"nguyen_van_linh": {
		Key:              "nguyen_van_linh",
		DisplayName:      "Đại lộ Nguyễn Văn Linh",
		Description:      "Quốc lộ 1 - Phú Mỹ Hưng - Huỳnh Tấn Phát",
		LengthKm:         17.8,
		FreeFlowSpeedKmh: 45.0,
		Aliases:          []string{"nguyen-van-linh"},
		Coordinates: [][2]float64{
			{106.595310, 10.690328}, {106.594831, 10.690103}, {106.594357, 10.690143}, {106.594201, 10.689915},
			{106.594260, 10.689628}, {106.594634, 10.689474}, {106.595328, 10.689815}, {106.600603, 10.691305},
			{106.628162, 10.698853}, {106.629807, 10.699528}, {106.631753, 10.700670}, {106.634199, 10.702519},
			{106.655703, 10.719352}, {106.659691, 10.722319}, {106.664066, 10.724831}, {106.668404, 10.726497},
			{106.671166, 10.727189}, {106.673642, 10.727610}, {106.696423, 10.728339}, {106.715141, 10.728665},
			{106.716699, 10.728972}, {106.718014, 10.729527}, {106.719278, 10.730360}, {106.720490, 10.731453},
			{106.721120, 10.732439}, {106.721475, 10.733423}, {106.721766, 10.736354}, {106.721870, 10.746724},
			{106.722043, 10.748014}, {106.722462, 10.749253}, {106.723417, 10.750721}, {106.724842, 10.751837},
			{106.726357, 10.752459}, {106.728329, 10.752566},
		},
	},
	"quoc_lo_1": {
		Key:              "quoc_lo_1",
		DisplayName:      "Quốc lộ 1",
		Description:      "Bến xe Miền Tây - An Sương - Suối Tiên",
		LengthKm:         32.0,
		FreeFlowSpeedKmh: 50.0,
		Aliases:          []string{"quoc-lo-1", "ql1"},
		Coordinates: [][2]float64{
			{106.555821, 10.656254}, {106.560698, 10.659027}, {106.562184, 10.659354}, {106.562995, 10.660343},
			{106.568932, 10.664050}, {106.577882, 10.671284}, {106.592028, 10.684170}, {106.594634, 10.689474},
			{106.629807, 10.699528}, {106.659691, 10.722319}, {106.663952, 10.724775}, {106.668404, 10.726497},
			{106.673470, 10.727599}, {106.700506, 10.728231}, {106.699948, 10.734327}, {106.702453, 10.749934},
			{106.701971, 10.755066}, {106.698510, 10.759633}, {106.703800, 10.763384}, {106.701095, 10.765655},
			{106.701875, 10.767110}, {106.704254, 10.768881}, {106.716786, 10.771060}, {106.721255, 10.772492},
			{106.750384, 10.787603}, {106.751378, 10.789526}, {106.753959, 10.803737}, {106.756424, 10.810102},
			{106.759104, 10.822863}, {106.773080, 10.847839}, {106.776931, 10.851464}, {106.795449, 10.862398},
			{106.796956, 10.862942}, {106.797329, 10.861892}, {106.796694, 10.861559}, {106.796040, 10.861877},
			{106.792828, 10.866002}, {106.790920, 10.866893}, {106.788434, 10.867265},
		},
	},
}

// PassabilityVerdict represents the high-level motorcycle passability verdict for a corridor.
type PassabilityVerdict string

const (
	PassabilityPassable   PassabilityVerdict = "PASSABLE"   // THÔNG THOÁNG
	PassabilityCaution    PassabilityVerdict = "CAUTION"    // CẢNH BÁO XE GẦM THẤP / ÙN TẮC
	PassabilityImpassable PassabilityVerdict = "IMPASSABLE" // NGUY CƠ CHẾT MÁY / THỦY KÍCH
	PassabilityUnknown    PassabilityVerdict = "UNKNOWN"    // CHƯA ĐỦ DỮ LIỆU
)

// CorridorRouteSummary provides aggregated travel duration and passability verdict.
type CorridorRouteSummary struct {
	RoadKey            string             `json:"road_key"`
	DisplayName        string             `json:"display_name"`
	Description        string             `json:"description"`
	LengthKm           float64            `json:"length_km"`
	FreeFlowSpeedKmh   float64            `json:"free_flow_speed_kmh"`
	FreeFlowSeconds    int                `json:"free_flow_seconds"`
	EstimatedSeconds   int                `json:"estimated_seconds"`
	DelaySeconds       int                `json:"delay_seconds"`
	WorstSeverity      string             `json:"worst_severity"`       // "CLEAR" | "MODERATE" | "HEAVY" | "CONGESTED" | "UNKNOWN"
	WorstFloodSeverity string             `json:"worst_flood_severity"` // "DRY" | "WET" | "FLOODED_SHALLOW" | "FLOODED_DEEP" | "UNKNOWN"
	PassabilityVerdict PassabilityVerdict `json:"passability_verdict"`
	StatusColor        string             `json:"status_color"` // "#22c55e" | "#eab308" | "#ef4444" | "#71717a"
	TotalCameras       int                `json:"total_cameras"`
	VerifiedCameras    int                `json:"verified_cameras"`
	CoveragePct        float64            `json:"coverage_pct"`
	ChokepointCount    int                `json:"chokepoint_count"`
	TidalGates         []TidalGate        `json:"tidal_gates,omitempty"`
}

// TidalGateStatus represents the operational state of a regional tidal control sluice gate.
type TidalGateStatus string

const (
	TidalGateClosedPumping TidalGateStatus = "CLOSED_PUMPING"
	TidalGateOpenGravity   TidalGateStatus = "OPEN_GRAVITY"
	TidalGateMaintenance   TidalGateStatus = "MAINTENANCE"
)

// TidalGate models municipal tidal sluice gate telemetry mapped to an arterial corridor.
type TidalGate struct {
	GateID           string          `json:"gate_id"`
	Name             string          `json:"name"`
	Status           TidalGateStatus `json:"status"`
	StatusTextVI     string          `json:"status_text_vi"`
	StatusTextEN     string          `json:"status_text_en"`
	UpstreamLevelM   float64         `json:"upstream_level_m"`
	DownstreamLevelM float64         `json:"downstream_level_m"`
	PumpActive       bool            `json:"pump_active"`
	ObservedAt       time.Time       `json:"observed_at"`
}

// TidalGateDef maps a static floodgate identifier and human-readable Vietnamese name.
type TidalGateDef struct {
	GateID  string
	Name    string
	Station string
}

// CorridorTidalGateMapping associates canonical arterial corridors with municipal tidal gates.
var CorridorTidalGateMapping = map[string][]TidalGateDef{
	"nguyen_huu_canh": {
		{GateID: "cong_nhieu_loc_thi_nghe", Name: "Cống Nhiêu Lộc - Thị Nghè", Station: "phu_an"},
	},
	"dien_bien_phu": {
		{GateID: "cong_nhieu_loc_thi_nghe", Name: "Cống Nhiêu Lộc - Thị Nghè", Station: "phu_an"},
	},
	"xo_viet_nghe_tinh": {
		{GateID: "cong_nhieu_loc_thi_nghe", Name: "Cống Nhiêu Lộc - Thị Nghè", Station: "phu_an"},
	},
	"vo_van_kiet": {
		{GateID: "cong_ben_nghe", Name: "Cống Bến Nghé", Station: "phu_an"},
	},
	"huynh_tan_phat": {
		{GateID: "cong_tan_thuan", Name: "Cống Tân Thuận", Station: "nha_be"},
		{GateID: "cong_muong_chuoi", Name: "Cống Mương Chuối", Station: "nha_be"},
	},
	"quoc_lo_50": {
		{GateID: "cong_cay_kho", Name: "Cống Cây Khô", Station: "nha_be"},
	},
	"mai_chi_tho": {
		{GateID: "cong_phu_xuan", Name: "Cống Phú Xuân", Station: "nha_be"},
	},
}

// GeoJSONGeometry models the geometry of a GeoJSON feature.
type GeoJSONGeometry struct {
	Type        string      `json:"type"` // "LineString" | "Point"
	Coordinates interface{} `json:"coordinates"`
}

// GeoJSONFeature models a single GeoJSON feature with properties.
type GeoJSONFeature struct {
	Type       string                 `json:"type"` // "Feature"
	Geometry   GeoJSONGeometry        `json:"geometry"`
	Properties map[string]interface{} `json:"properties"`
}

// GeoJSONFeatureCollection models a standard GeoJSON FeatureCollection.
type GeoJSONFeatureCollection struct {
	Type     string           `json:"type"` // "FeatureCollection"
	Features []GeoJSONFeature `json:"features"`
}

// CommuteHazardBottleneck isolates the single most severe hazard along a commuter journey.
type CommuteHazardBottleneck struct {
	CameraID      string `json:"camera_id"`
	Name          string `json:"name"`
	Severity      string `json:"severity"`
	FloodSeverity string `json:"flood_severity"`
	CorridorKey   string `json:"corridor_key"`
	CorridorName  string `json:"corridor_name"`
	Description   string `json:"description"`
}

// DetourSuggestion represents a recommended alternative bypass corridor when the primary route is impassable or hazardous.
type DetourSuggestion struct {
	OriginalCorridorKey   string             `json:"original_corridor_key"`
	OriginalCorridorName  string             `json:"original_corridor_name,omitempty"`
	DetourCorridorKey     string             `json:"detour_corridor_key"`
	DetourCorridorName    string             `json:"detour_corridor_name"`
	DetourPath            []string           `json:"detour_path,omitempty"`
	DetourPathNames       []string           `json:"detour_path_names,omitempty"`
	PassabilityVerdict    PassabilityVerdict `json:"passability_verdict"`
	DelaySeconds          int                `json:"delay_seconds"`
	EstimatedDeltaSeconds int                `json:"estimated_delta_seconds"`
	IsDryRoute            bool               `json:"is_dry_route"`
	Reason                string             `json:"reason"`
}

// CommuteEvaluationResponse aggregates safety passability, travel duration, delays, worst bottleneck, and detour options for a multi-corridor journey.
type CommuteEvaluationResponse struct {
	PassabilityVerdict PassabilityVerdict       `json:"passability_verdict"`
	StatusColor        string                   `json:"status_color"`
	TotalDistanceKm    float64                  `json:"total_distance_km"`
	FreeFlowSeconds    int                      `json:"free_flow_seconds"`
	EstimatedSeconds   int                      `json:"estimated_seconds"`
	DelaySeconds       int                      `json:"delay_seconds"`
	WorstBottleneck    *CommuteHazardBottleneck `json:"worst_bottleneck,omitempty"`
	Detour             *DetourSuggestion        `json:"detour,omitempty"`
	Detours            []DetourSuggestion       `json:"detours,omitempty"`
	Corridors          []CorridorRouteSummary   `json:"corridors"`
}

// LookupCorridor finds a registered arterial corridor definition by roadKey or alias.
func LookupCorridor(key string) (*CorridorDefinition, bool) {
	norm := normalizeCorridorKey(key)
	if norm == "" {
		return nil, false
	}
	if def, ok := ArterialCorridors[norm]; ok {
		return &def, true
	}
	for _, def := range ArterialCorridors {
		for _, alias := range def.Aliases {
			if normalizeCorridorKey(alias) == norm {
				return &def, true
			}
		}
	}
	return nil, false
}

func normalizeCorridorKey(k string) string {
	k = strings.ToLower(strings.TrimSpace(k))
	k = strings.ReplaceAll(k, "-", "_")
	return k
}
