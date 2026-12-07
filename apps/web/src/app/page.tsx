'use client';
import dynamic from 'next/dynamic';
import { useState, useMemo, useEffect, useCallback, useRef } from 'react';
import type L from 'leaflet';
import { useCameras, Camera } from '../hooks/useCameras';
import { useTraffic } from '../hooks/useTraffic';
import { useHotsetStatus } from '../hooks/useHotsetStatus';
import { useFlood } from '../hooks/useFlood';
import { useWeather } from '../hooks/useWeather';
import { useRainHexRadar } from '../hooks/useRainHexRadar';
import { useGeolocation } from '../hooks/useGeolocation';
import { FLOOD_I18N } from '../utils/floodUtils';
import { buildNearMeResults, isWithinBounds, FLY_TO_ZOOM } from '../utils/geoDistance';
import {
  MAP_CONFIG,
  MOBILE_SEARCH_I18N,
  NEAR_ME_I18N,
  PINNED_DOCK_CAP,
  PINNED_DOCK_I18N,
  SUBSCRIPTION_I18N,
} from '../config/constants';
import type { TargetSelection } from '../utils/subscriptionUtils';
import LandingOverlay from '../components/LandingOverlay';
import CameraModal from '../components/CameraModal';
import NearMeModal from '../components/NearMeModal';
import SubscriptionModal from '../components/SubscriptionModal';
import PinnedDock from '../components/PinnedDock';
import MapLegend from '../components/MapLegend';
import MobileCameraDrawer from '../components/MobileCameraDrawer';
import TrafficSyncBanner from '../components/TrafficSyncBanner';
import WeatherWidget from '../components/WeatherWidget';
import PhuongTreeFilter, {
  computeFilteredCameraIds,
  computeActiveFilterLabel,
} from '../components/PhuongTreeFilter';
import { getCameraSequence } from '../utils/cameraSequence';
import type { ActiveLensMode } from '../components/HexOverlay';
import CameraFilter from '../components/CameraFilter';
import { isCameraOffline, isWaterwayCamera } from '../utils/cameraFilterUtils';
import { extractCorridor } from '../utils/phuongFormatters';
import { toRoadKey } from '../utils/corridorUtils';
import { useCorridorRoute, fetchCorridorRoute } from '../hooks/useCorridorRoute';
import { useHourlyForecast } from '../hooks/useHourlyForecast';
import { useCommuteRoute } from '../hooks/useCommuteRoute';
import { generateNavigationAlerts } from '../utils/navigationAlertUtils';
import type { NavigationHazardAlert } from '../types/navigation';
import type { CheckpointCamera, CorridorRouteResponse } from '../types/corridor';

const MapComponent = dynamic(() => import('../components/MapComponent'), { ssr: false });
const HexOverlay = dynamic(() => import('../components/HexOverlay'), { ssr: false });
const CorridorRouteLayer = dynamic(() => import('../components/CorridorRouteLayer'), { ssr: false });
const CorridorOverviewCard = dynamic(() => import('../components/CorridorOverviewCard'), { ssr: false });
const NavigationAlerts = dynamic(() => import('../components/NavigationAlerts'), { ssr: false });
const HourlyTimelineScrubber = dynamic(() => import('../components/HourlyTimelineScrubber'), { ssr: false });
const MyRouteCard = dynamic(() => import('../components/MyRouteCard'), { ssr: false });
const MyRouteSetupModal = dynamic(() => import('../components/MyRouteSetupModal'), { ssr: false });
const NotificationDrawer = dynamic(() => import('../components/NotificationDrawer'), { ssr: false });

/** A fix younger than this is reused instead of starting a new GPS request (AC2). */
const NEAR_ME_FIX_MAX_AGE_MS = 60_000;

export default function Home() {
  const { cameras, loading, error, markCameraGhost, refetch: refetchCameras } = useCameras();
  const { verdicts, hexCells, analysisEnabled, appEnv, loading: trafficLoading } = useTraffic();
  const { hotsetStatus } = useHotsetStatus();
  const {
    floodVerdicts,
    floodHexCells,
    userFloodReports,
    floodedCameraIds,
    floodedCameraCount,
    wetCameraIds,
    wetCameraCount,
    loading: floodLoading,
  } = useFlood();
  const { weather, radar, loading: weatherLoading } = useWeather();
  const { rainRadarHexCells, loading: rainRadarLoading } = useRainHexRadar(radar, weather, cameras, floodVerdicts);

  // S12-T2 / Issue #400: one geolocation instance for the whole page.
  const geo = useGeolocation();
  const [nearMeOpen, setNearMeOpen] = useState(false);
  // S12-T4 / Issue #402: citizen alert subscription dialog.
  const [subscriptionOpen, setSubscriptionOpen] = useState(false);
  const [subscriptionTarget, setSubscriptionTarget] = useState<TargetSelection>({ type: 'all', id: '' });
  const hasFlownToFixRef = useRef(false);

  const [map, setMap] = useState<L.Map | null>(null);
  // S9 (Issue #144): Independent 1-lens switcher ('flood' | 'radar' | 'traffic' | 'off')
  // Default to 'traffic' for commuter arterial saturation flow
  const [activeLens, setActiveLens] = useState<ActiveLensMode>('traffic');
  const [isFloodFilterActive, setIsFloodFilterActive] = useState(false);
  // Store only the selected camera id and derive the live object from the
  // cameras array so runtime updates (e.g. markCameraGhost) propagate instantly.
  const [selectedCameraId, setSelectedCameraId] = useState<string | null>(null);
  const selectedCamera = useMemo(
    () => (selectedCameraId ? cameras.find(c => c.id === selectedCameraId) ?? null : null),
    [selectedCameraId, cameras]
  );
  const handleSelectCamera = useCallback((cam: Camera | null) => {
    setSelectedCameraId(cam ? cam.id : null);
  }, []);
  const [searchTerm, setSearchTerm] = useState('');
  const [pinnedCameraIds, setPinnedCameraIds] = useState<string[]>([]);
  const [pinNotice, setPinNotice] = useState<string | null>(null);
  const [legendOpen, setLegendOpen] = useState(false);
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [shouldFocusSearch, setShouldFocusSearch] = useState(false);
  const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(false);

  useEffect(() => {
    if (typeof window !== 'undefined' && window.innerWidth < 1024) {
      setIsSidebarCollapsed(true);
    }
  }, []);

  // Hierarchical Filter State (D3 - Issue #41)
  const [selectedPhuong, setSelectedPhuong] = useState<string | null>(null);
  const [selectedCorridor, setSelectedCorridor] = useState<string | null>(null);
  const [lang, setLang] = useState<'vi' | 'en'>('vi');

  // S17-T2 / S17-T3 (Issue #507): Corridor polyline visibility and card dismissal state
  const [showCorridorRoute, setShowCorridorRoute] = useState(true);
  const [isCorridorCardDismissed, setIsCorridorCardDismissed] = useState(false);
  // S18-T1 / Issue #523: Turn-by-turn navigation hazard alerts toggle
  const [showNavigationAlerts, setShowNavigationAlerts] = useState(false);

  // S17-T2 / Issue #511: Hourly tidal & convective rain timeline scrubber state
  const [selectedHourOffset, setSelectedHourOffset] = useState<number>(0);
  const { forecast: hourlyForecast } = useHourlyForecast();

  // Offline cameras filter default & persistence (S7-T2 / Issue #247)
  const [hideOfflineCameras, setHideOfflineCameras] = useState(true);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const saved = localStorage.getItem('warded_hide_offline_cameras');
    if (saved !== null) {
      setHideOfflineCameras(saved === 'true');
    }
  }, []);

  const handleToggleHideOffline = useCallback(() => {
    setHideOfflineCameras(prev => {
      const next = !prev;
      if (typeof window !== 'undefined') {
        localStorage.setItem('warded_hide_offline_cameras', String(next));
      }
      return next;
    });
  }, []);

  // Pinned camera list & order persistence (ADR-004 §A4/S5)
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const saved = localStorage.getItem('warded_pinned_camera_ids');
    if (saved) {
      try {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed)) {
          setPinnedCameraIds(parsed.slice(0, PINNED_DOCK_CAP));
        }
      } catch {
        // ignore malformed storage
      }
    }
  }, []);

  // Active Lens default & persistence (ADR-004 §D11 / S9 Issue #144 / S14 Issue #454)
  const hasUserSelectedLensRef = useRef(false);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const savedLens = localStorage.getItem('warded_active_lens');
    if (savedLens === 'flood' || savedLens === 'radar' || savedLens === 'traffic' || savedLens === 'off') {
      hasUserSelectedLensRef.current = true;
      setActiveLens(savedLens as ActiveLensMode);
      return;
    }
    // Backward compatibility for legacy 'warded_hex_mode'
    const savedMode = localStorage.getItem('warded_hex_mode');
    if (savedMode === 'traffic' || savedMode === 'flood') {
      hasUserSelectedLensRef.current = true;
      setActiveLens(savedMode);
    }
  }, []);

  // Smart Context-Aware Default Lens (Issue #454)
  // For users without explicit saved choice: switch to 'radar' on active rain/flooding, otherwise keep 'traffic'.
  useEffect(() => {
    if (hasUserSelectedLensRef.current) return;
    const isRaining = Boolean(
      weather && (weather.rain_mm > 0.2 || weather.precipitation_probability_percent >= 60),
    );
    const hasActiveFlooding = Array.from(floodVerdicts.values()).some(
      (v) => v && (v.flood_severity === 'FLOODED_SHALLOW' || v.flood_severity === 'FLOODED_DEEP'),
    );

    if (isRaining || hasActiveFlooding) {
      setActiveLens('radar');
    }
  }, [weather, floodVerdicts]);

  const handleModeChange = useCallback((newMode: ActiveLensMode) => {
    hasUserSelectedLensRef.current = true;
    setActiveLens(newMode);
    if (typeof window !== 'undefined') {
      localStorage.setItem('warded_active_lens', newMode);
    }
  }, []);

  // URL sync for active filter (ADR-004 stretch goal)
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const params = new URLSearchParams(window.location.search);
    const p = params.get('phuong');
    const c = params.get('corridor');
    if (p) setSelectedPhuong(p);
    if (c) {
      setSelectedCorridor(c);
      setIsCorridorCardDismissed(false);
      setShowCorridorRoute(true);
    }
  }, []);

  const handleSelectCorridor = useCallback((corridor: string | null) => {
    setSelectedCorridor(corridor);
    if (corridor) {
      setIsCorridorCardDismissed(false);
      setShowCorridorRoute(true);
    }
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const url = new URL(window.location.href);
    if (selectedPhuong) {
      url.searchParams.set('phuong', selectedPhuong);
    } else {
      url.searchParams.delete('phuong');
    }
    if (selectedCorridor) {
      url.searchParams.set('corridor', selectedCorridor);
    } else {
      url.searchParams.delete('corridor');
    }
    const newSearch = url.searchParams.toString();
    const newPath = newSearch ? `${url.pathname}?${newSearch}` : url.pathname;
    window.history.replaceState({}, '', newPath);
  }, [selectedPhuong, selectedCorridor]);

  const isFiltered = Boolean(selectedPhuong || selectedCorridor || isFloodFilterActive);
  const filterKey = useMemo(
    () => `${selectedPhuong || ''}|${selectedCorridor || ''}|${isFloodFilterActive ? 'flood' : ''}`,
    [selectedPhuong, selectedCorridor, isFloodFilterActive],
  );

  const handleFilterClear = useCallback(() => {
    setSelectedPhuong(null);
    setSelectedCorridor(null);
    setIsFloodFilterActive(false);
    setIsCorridorCardDismissed(false);
    if (map) {
      map.flyTo(
        MAP_CONFIG.DEFAULT_CENTER as L.LatLngTuple,
        MAP_CONFIG.DEFAULT_ZOOM,
        { duration: 0.8 }
      );
    }
  }, [map]);

  // Escape key clears open camera modal first, then active filter (Issue #65).
  // The Near-Me and subscription sheets own Esc while they are open.
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (nearMeOpen || subscriptionOpen) return;
        if (selectedCameraId) {
          handleSelectCamera(null);
        } else if (isFiltered) {
          handleFilterClear();
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [nearMeOpen, subscriptionOpen, selectedCameraId, isFiltered, handleFilterClear, handleSelectCamera]);

  // Set of camera IDs matching the active filter for focus dimming (ADR-004 A3)
  const filteredCameraIds = useMemo(() => {
    const baseSet = computeFilteredCameraIds(cameras, selectedPhuong, selectedCorridor);
    if (!isFloodFilterActive) return baseSet;
    const floodOrWetIds = new Set<string>();
    if (floodedCameraIds) floodedCameraIds.forEach(id => floodOrWetIds.add(id));
    if (wetCameraIds) wetCameraIds.forEach(id => floodOrWetIds.add(id));

    if (!baseSet) return floodOrWetIds;
    const intersected = new Set<string>();
    baseSet.forEach(id => {
      if (floodOrWetIds.has(id)) intersected.add(id);
    });
    return intersected;
  }, [cameras, selectedPhuong, selectedCorridor, isFloodFilterActive, floodedCameraIds, wetCameraIds]);

  // Active filter label for on-map chip
  const activeFilterLabel = useMemo(() => {
    const baseLabel = computeActiveFilterLabel(selectedPhuong, selectedCorridor, lang);
    const floodLabel = floodedCameraCount > 0
      ? FLOOD_I18N.FILTER_CHIP[lang](floodedCameraCount)
      : (lang === 'vi' ? `Camera đường ướt (${wetCameraCount})` : `Wet cameras (${wetCameraCount})`);
    if (isFloodFilterActive && baseLabel) {
      return `${baseLabel} • ${floodLabel}`;
    }
    if (isFloodFilterActive) {
      return floodLabel;
    }
    return baseLabel;
  }, [selectedPhuong, selectedCorridor, lang, isFloodFilterActive, floodedCameraCount, wetCameraCount]);

  // Filter out offline / no-signal cameras by default for map hygiene (S7-T2 / Issue #247).
  // Non-road waterway monitoring cameras beneath bridge footings are permanently excluded.
  const displayCameras = useMemo(() => {
    const roadCameras = cameras.filter(c => !isWaterwayCamera(c));
    if (!hideOfflineCameras) return roadCameras;
    return roadCameras.filter(c => !isCameraOffline(c));
  }, [cameras, hideOfflineCameras]);

  const visibleCameraCount = useMemo(() => {
    if (isFiltered && filteredCameraIds) {
      return displayCameras.filter(c => filteredCameraIds.has(c.id)).length;
    }
    return displayCameras.length;
  }, [displayCameras, isFiltered, filteredCameraIds]);

  // S15-T2: Commuter Route & Corridor Overview State
  const activeRoadKey = useMemo(() => {
    return selectedCorridor ? toRoadKey(selectedCorridor) : null;
  }, [selectedCorridor]);

  const { route: corridorRoute } = useCorridorRoute(activeRoadKey);

  const corridorCameras = useMemo(() => {
    if (!selectedCorridor) return [];
    return displayCameras.filter(c => {
      const corr = c.road_name ? c.road_name.trim() : extractCorridor(c.displayName, c.title);
      return corr === selectedCorridor || (activeRoadKey ? toRoadKey(corr) === activeRoadKey : false);
    });
  }, [displayCameras, selectedCorridor, activeRoadKey]);

  // S17-T4 / Issue #512: Commuter personal route glance & avoidance
  const {
    config: commuteConfig,
    evaluation: commuteEvaluation,
    isSetupOpen: isCommuteSetupOpen,
    setIsSetupOpen: setIsCommuteSetupOpen,
    isDismissed: isCommuteDismissed,
    setIsDismissed: setIsCommuteDismissed,
    saveConfig: saveCommuteConfig,
    clearConfig: clearCommuteConfig,
    toggleDirection: toggleCommuteDirection,
    selectPreset: selectCommutePreset,
    presets: commutePresets,
  } = useCommuteRoute({
    weather,
    corridorSummaries: corridorRoute?.summary ? [corridorRoute.summary] : [],
  });

  // Fetch primary + suggested detour GeoJSON routes when MyRouteCard is visible without an active single corridor
  const [commutePrimaryRoutes, setCommutePrimaryRoutes] = useState<CorridorRouteResponse[]>([]);
  const [commuteDetourRoutes, setCommuteDetourRoutes] = useState<CorridorRouteResponse[]>([]);
  const commuteCorridorKeys = useMemo(
    () => (commuteConfig && !isCommuteDismissed && !selectedCorridor ? commuteConfig.selectedCorridors : []),
    [commuteConfig, isCommuteDismissed, selectedCorridor]
  );
  const topDetourKey = useMemo(
    () =>
      commuteConfig && !isCommuteDismissed && !selectedCorridor
        ? commuteEvaluation?.detour?.detour_corridor_key || commuteEvaluation?.detours?.[0]?.detour_corridor_key || null
        : null,
    [commuteConfig, isCommuteDismissed, selectedCorridor, commuteEvaluation]
  );

  useEffect(() => {
    let cancelled = false;
    if (commuteCorridorKeys.length === 0) {
      setCommutePrimaryRoutes([]);
      setCommuteDetourRoutes([]);
      return;
    }

    Promise.all(commuteCorridorKeys.slice(0, 4).map((k) => fetchCorridorRoute(k))).then((res) => {
      if (!cancelled) {
        setCommutePrimaryRoutes(res.filter((r): r is CorridorRouteResponse => r !== null));
      }
    });

    if (topDetourKey) {
      fetchCorridorRoute(topDetourKey).then((alt) => {
        if (!cancelled) {
          setCommuteDetourRoutes(alt ? [alt] : []);
        }
      });
    } else {
      setCommuteDetourRoutes([]);
    }

    return () => {
      cancelled = true;
    };
  }, [commuteCorridorKeys, topDetourKey]);

  const handleSelectCameraById = useCallback(
    (camId: string) => {
      const found = cameras.find(c => c.id === camId);
      if (found) {
        handleSelectCamera(found);
      }
    },
    [cameras, handleSelectCamera]
  );

  // S18-T1 / Issue #523: Sequential Turn-by-Turn Navigation Hazard Alerts along polyline
  const navigationAlerts = useMemo(() => {
    if (!corridorRoute?.geojson?.features) return [];
    const lineFeature = corridorRoute.geojson.features.find(f => f.geometry.type === 'LineString');
    if (!lineFeature) return [];
    const polylineCoords = lineFeature.geometry.coordinates as [number, number][];

    const checkpoints: CheckpointCamera[] = corridorRoute.geojson.features
      .filter(f => f.geometry.type === 'Point')
      .map(f => {
        const p = (f.properties || {}) as Record<string, unknown>;
        const coords = f.geometry.coordinates as [number, number];
        return {
          camera_id: String(p.camera_id || ''),
          name: String(p.name || ''),
          severity: String(p.severity || 'CLEAR'),
          flood_severity: p.flood_severity ? String(p.flood_severity) : undefined,
          stale: Boolean(p.stale),
          coordinates: coords,
        };
      });

    return generateNavigationAlerts({
      polylineCoordinates: polylineCoords,
      checkpoints,
      userPosition: geo.fix ? [geo.fix.longitude, geo.fix.latitude] : undefined,
    });
  }, [corridorRoute, geo.fix]);

  const handleSelectNavigationAlert = useCallback(
    (alert: NavigationHazardAlert) => {
      if (map) {
        map.flyTo([alert.coordinates[0], alert.coordinates[1]], 16, { animate: true });
      }
      handleSelectCameraById(alert.id);
    },
    [map, handleSelectCameraById]
  );

  // S17-T2 / S17-T3 (Issue #507): Controls embedded in MapComponent filter badge for corridor
  const corridorFilterControls = useMemo(() => {
    if (!selectedCorridor) return null;
    return (
      <div className="flex items-center gap-1.5 ml-1">
        <button
          type="button"
          onClick={() => setShowCorridorRoute(prev => !prev)}
          className={`min-h-[44px] px-2.5 py-1 text-xs rounded border transition-colors flex items-center gap-1.5 ${
            showCorridorRoute
              ? 'bg-zinc-900 border-zinc-500 text-zinc-100 font-medium hover:bg-zinc-800 hover:border-zinc-400'
              : 'bg-zinc-950 border-zinc-800 text-zinc-500 hover:text-zinc-200 hover:bg-zinc-900'
          }`}
          title={
            showCorridorRoute
              ? lang === 'vi'
                ? 'Tắt đường kẻ lộ trình'
                : 'Hide route line'
              : lang === 'vi'
              ? 'Bật đường kẻ lộ trình'
              : 'Show route line'
          }
          aria-label={
            showCorridorRoute
              ? lang === 'vi'
                ? 'Tắt đường kẻ lộ trình'
                : 'Hide route line'
              : lang === 'vi'
              ? 'Bật đường kẻ lộ trình'
              : 'Show route line'
          }
        >
          <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
            {showCorridorRoute ? (
              <>
                <path strokeLinecap="round" strokeLinejoin="round" d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
                <path strokeLinecap="round" strokeLinejoin="round" d="M2.458 12C3.732 7.943 7.523 5 12 5c4.478 0 8.268 2.943 9.542 7-1.274 4.057-5.064 7-9.542 7-4.477 0-8.268-2.943-9.542-7z" />
              </>
            ) : (
              <path strokeLinecap="round" strokeLinejoin="round" d="M13.875 18.825A10.05 10.05 0 0112 19c-4.478 0-8.268-2.943-9.543-7a9.97 9.97 0 011.563-3.029m5.858.908a3 3 0 114.243 4.243M9.878 9.878l4.242 4.242M9.88 9.88l-3.29-3.29m7.532 7.532l3.29 3.29M3 3l18 18" />
            )}
          </svg>
          <span>{showCorridorRoute ? (lang === 'vi' ? 'Tắt line' : 'Hide line') : (lang === 'vi' ? 'Bật line' : 'Show line')}</span>
        </button>
        {isCorridorCardDismissed && (
          <button
            type="button"
            onClick={() => setIsCorridorCardDismissed(false)}
            className="min-h-[44px] px-2.5 py-1 text-xs rounded bg-zinc-800/90 hover:bg-zinc-700/90 text-zinc-300 hover:text-zinc-100 transition-colors flex items-center gap-1.5"
            title={lang === 'vi' ? 'Xem lại thông tin trục đường' : 'Show corridor details'}
            aria-label={lang === 'vi' ? 'Xem thẻ thông tin' : 'Show details'}
          >
            <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" strokeWidth={2} viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z" />
            </svg>
            <span>{lang === 'vi' ? 'Xem thẻ' : 'Details'}</span>
          </button>
        )}
      </div>
    );
  }, [selectedCorridor, showCorridorRoute, isCorridorCardDismissed, lang]);

  // S12-T2 / Issue #400 — proximity list derived from the live fix. Coordinates
  // never leave the browser: no fetch, no storage, no logging.
  const nearMeOrigin = useMemo(
    () => (geo.fix ? { latitude: geo.fix.latitude, longitude: geo.fix.longitude } : null),
    [geo.fix]
  );

  const nearMeResults = useMemo(() => {
    if (!nearMeOrigin) return [];
    return buildNearMeResults({
      origin: nearMeOrigin,
      cameras,
      floodVerdicts,
      trafficVerdicts: verdicts,
      hideOffline: hideOfflineCameras,
    });
  }, [nearMeOrigin, cameras, floodVerdicts, verdicts, hideOfflineCameras]);

  const nearMeOfflineCount = useMemo(() => {
    if (!nearMeOrigin) return 0;
    const withOffline = buildNearMeResults({
      origin: nearMeOrigin,
      cameras,
      floodVerdicts,
      trafficVerdicts: verdicts,
      hideOffline: false,
    });
    return Math.max(0, withOffline.length - nearMeResults.length);
  }, [nearMeOrigin, cameras, floodVerdicts, verdicts, nearMeResults.length]);

  const isNearMeOutsideServiceArea = useMemo(
    () =>
      geo.fix
        ? !isWithinBounds(geo.fix, MAP_CONFIG.MAX_BOUNDS as [[number, number], [number, number]])
        : false,
    [geo.fix]
  );

  const applyNearMeView = useCallback((targetMap: L.Map, latitude: number, longitude: number) => {
    const reduceMotion =
      typeof window !== 'undefined' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduceMotion) {
      targetMap.setView([latitude, longitude], FLY_TO_ZOOM);
    } else {
      targetMap.flyTo([latitude, longitude], FLY_TO_ZOOM, { duration: 0.8 });
    }
  }, []);

  // Pan to the first fix of each "Near me" activation; watch updates while the
  // sheet stays open never re-center the map. If the map is not ready yet the
  // effect re-runs when `map` arrives.
  useEffect(() => {
    if (!nearMeOpen || !map || !geo.fix || hasFlownToFixRef.current) return;
    hasFlownToFixRef.current = true;
    applyNearMeView(map, geo.fix.latitude, geo.fix.longitude);
  }, [nearMeOpen, map, geo.fix, applyNearMeView]);

  // Watch only while the sheet is open and permission has been granted.
  const { startWatch: startGeoWatch, stopWatch: stopGeoWatch } = geo;
  useEffect(() => {
    if (nearMeOpen && geo.status === 'success') {
      startGeoWatch();
      return () => stopGeoWatch();
    }
    return undefined;
  }, [nearMeOpen, geo.status, startGeoWatch, stopGeoWatch]);

  const handleNearMeTrigger = useCallback(() => {
    // Each activation may center the map once on its first fix; watch fixes
    // that follow never move the map (E11).
    hasFlownToFixRef.current = false;
    setSubscriptionOpen(false);
    setNearMeOpen(true);
    const fix = geo.fix;
    const isFresh = Boolean(fix) && Date.now() - (fix ? fix.timestamp : 0) < NEAR_ME_FIX_MAX_AGE_MS;
    if (!isFresh) geo.request();
  }, [geo]);

  const handleNearMeClose = useCallback(() => {
    setNearMeOpen(false);
  }, []);

  const handleSubscriptionOpen = useCallback(() => {
    setNearMeOpen(false);
    setSubscriptionTarget({ type: 'all', id: '' });
    setSubscriptionOpen(true);
  }, []);

  const handleSubscriptionClose = useCallback(() => {
    setSubscriptionOpen(false);
  }, []);

  // S19-T2 / Issue #550: citizen notification preference drawer
  const [notificationDrawerOpen, setNotificationDrawerOpen] = useState(false);
  const [drawerCorridorKey, setDrawerCorridorKey] = useState<string | undefined>(undefined);

  const handleNearMeRecenter = useCallback(() => {
    const fix = geo.fix;
    if (!fix || !map) {
      geo.request();
      return;
    }
    applyNearMeView(map, fix.latitude, fix.longitude);
  }, [geo, map, applyNearMeView]);

  const handleNearMeCameraClick = useCallback((cam: Camera) => {
    setNearMeOpen(false);
    handleSelectCamera(cam);
  }, [handleSelectCamera]);

  // Retry preserves the GPS state: a camera catalog failure refetches only the
  // catalog, a geolocation failure re-requests only the position.
  const handleNearMeRetryCameras = useCallback(() => {
    refetchCameras();
  }, [refetchCameras]);

  const handleNearMeRetryGeo = useCallback(() => {
    geo.refresh();
  }, [geo]);

  const handleNearMeRetry = useCallback(() => {
    if (error && nearMeResults.length === 0) {
      refetchCameras();
      return;
    }
    geo.refresh();
  }, [error, nearMeResults.length, refetchCameras, geo]);

  const handleNearMeBackToCity = useCallback(() => {
    setNearMeOpen(false);
    if (!map) return;
    map.flyTo(
      MAP_CONFIG.DEFAULT_CENTER as [number, number],
      MAP_CONFIG.DEFAULT_ZOOM,
      { duration: 0.8 }
    );
  }, [map]);

  const pinnedCameras = useMemo(() => {
    return pinnedCameraIds.map(id => cameras.find(c => c.id === id)).filter(Boolean) as Camera[];
  }, [pinnedCameraIds, cameras]);

  const togglePin = useCallback((camId: string) => {
    setPinnedCameraIds(prev => {
      if (prev.includes(camId)) {
        const next = prev.filter(id => id !== camId);
        if (typeof window !== 'undefined') {
          localStorage.setItem('warded_pinned_camera_ids', JSON.stringify(next));
        }
        return next;
      }
      if (prev.length >= PINNED_DOCK_CAP) {
        setPinNotice(PINNED_DOCK_I18N.PIN_CAP_REACHED[lang]);
        setTimeout(() => setPinNotice(null), 3500);
        return prev;
      }
      const next = [...prev, camId];
      if (typeof window !== 'undefined') {
        localStorage.setItem('warded_pinned_camera_ids', JSON.stringify(next));
      }
      return next;
    });
  }, [lang]);

  const handleClearPins = useCallback(() => {
    setPinnedCameraIds([]);
    if (typeof window !== 'undefined') {
      localStorage.removeItem('warded_pinned_camera_ids');
    }
  }, []);

  const handleReorderPins = useCallback((newOrder: string[]) => {
    setPinnedCameraIds(newOrder);
    if (typeof window !== 'undefined') {
      localStorage.setItem('warded_pinned_camera_ids', JSON.stringify(newOrder));
    }
  }, []);

  const selectedCameraVerdict = useMemo(() => {
    if (!selectedCamera) return undefined;
    const tv = verdicts.get(selectedCamera.id);
    const fv = floodVerdicts.get(selectedCamera.id);
    if (!tv && !fv) return undefined;
    return {
      ...(tv || {}),
      ...(fv || {}),
      camera_id: selectedCamera.id,
      severity: tv?.severity || 'CLEAR',
      flood_severity: fv?.flood_severity || tv?.flood_severity,
      confidence: tv?.confidence ?? fv?.confidence ?? 1.0,
      timestamp: fv?.timestamp || tv?.timestamp || new Date().toISOString(),
    };
  }, [selectedCamera, verdicts, floodVerdicts]);

  const cameraSequence = useMemo(() => {
    return getCameraSequence({
      currentCamera: selectedCamera,
      allCameras: cameras,
      pinnedCameras,
      selectedCorridor,
      lang,
    });
  }, [selectedCamera, cameras, pinnedCameras, selectedCorridor, lang]);

  return (
    <div className="flex h-screen w-full overflow-hidden bg-zinc-950 font-sans text-zinc-300">
      <LandingOverlay />
      
      {/* SIDEBAR — Desktop persistent (collapsible) / Tablet overlay drawer */}
      {!isSidebarCollapsed && (
        <>
          <div
            className="hidden md:block lg:hidden fixed inset-0 z-[890] bg-black/50 backdrop-blur-[1px]"
            onClick={() => setIsSidebarCollapsed(true)}
            aria-hidden="true"
          />
          <aside className="hidden md:flex fixed inset-y-0 left-0 z-[900] w-80 lg:static lg:z-10 lg:w-72 xl:w-80 border-r border-zinc-800 bg-zinc-950 flex-col shrink-0 shadow-2xl lg:shadow-none">
            <div className="px-3 py-2.5 border-b border-zinc-800 bg-zinc-950 shrink-0 flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 min-w-0">
                <img src="/wared-icon.png" alt="Warded Logo" className="w-5 h-5 object-contain shrink-0" />
                <div className="min-w-0">
                  <h1 className="text-base font-mono font-bold text-white tracking-tight leading-none">Warded</h1>
                  <p className="text-[10px] font-mono text-zinc-500 mt-0.5 truncate">
                    {lang === 'vi' ? 'Giao thông & ngập đô thị TP.HCM' : 'HCMC Urban Traffic & Flood'}
                  </p>
                </div>
              </div>
            </div>
            <div className="flex-1 min-h-0 overflow-hidden">
              <PhuongTreeFilter
                cameras={cameras}
                verdicts={verdicts}
                floodVerdicts={floodVerdicts}
                floodedCameraIds={floodedCameraIds}
                wetCameraIds={wetCameraIds}
                wetCameraCount={wetCameraCount}
                isFloodFilterActive={isFloodFilterActive}
                onToggleFloodFilter={() => setIsFloodFilterActive(prev => !prev)}
                loading={loading}
                error={error}
                selectedPhuong={selectedPhuong}
                selectedCorridor={selectedCorridor}
                onSelectPhuong={setSelectedPhuong}
                onSelectCorridor={handleSelectCorridor}
                onCameraClick={handleSelectCamera}
                searchTerm={searchTerm}
                onSearchChange={setSearchTerm}
                lang={lang}
                onLangChange={setLang}
                onCollapseSidebar={() => setIsSidebarCollapsed(true)}
              />
            </div>
          </aside>
        </>
      )}

      {/* MAP WORKSPACE */}
      <main className="flex-1 flex flex-col h-full relative overflow-hidden bg-zinc-950">
        <div className="flex-1 w-full min-h-0 relative">
          <MapComponent
            cameras={displayCameras}
            verdicts={verdicts}
            floodVerdicts={floodVerdicts}
            userFloodReports={userFloodReports}
            activeLens={activeLens}
            hotsetStatus={hotsetStatus}
            onCameraClick={handleSelectCamera}
            selectedCamera={selectedCamera}
            isFiltered={isFiltered}
            filterKey={filterKey}
            filteredCameraIds={filteredCameraIds}
            onFilterClear={handleFilterClear}
            activeFilterLabel={activeFilterLabel}
            filterExtraControl={corridorFilterControls}
            lang={lang}
            appEnv={appEnv}
            onMapReady={setMap}
            nearMeLocation={geo.fix}
            hexOverlayEnabled={activeLens !== 'off'}
            hasPinnedCameras={pinnedCameras.length > 0}
            cameraFilterControl={
              isSidebarCollapsed ? (
                <button
                  type="button"
                  onClick={() => setIsSidebarCollapsed(false)}
                  className="h-11 px-3 flex items-center gap-2 rounded-lg border border-zinc-700 bg-zinc-950/95 text-zinc-100 hover:border-zinc-500 hover:text-white shadow-2xl backdrop-blur-md transition-colors cursor-pointer font-mono text-xs font-semibold shrink-0"
                  aria-label={lang === 'vi' ? 'Mở danh sách camera & tuyến đường' : 'Open camera & corridor sidebar'}
                >
                  <span>»</span>
                  <span>{lang === 'vi' ? 'Danh sách' : 'Explorer'}</span>
                </button>
              ) : null
            }
            weatherControl={
              <div className="flex items-center gap-1.5">
                {/* S17-T4 / Issue #512: Commuter My-Route Trigger */}
                <button
                  type="button"
                  onClick={() => {
                    if (!commuteConfig) {
                      setIsCommuteSetupOpen(true);
                    } else {
                      setIsCommuteDismissed(prev => !prev);
                    }
                  }}
                  aria-label={lang === 'vi' ? 'Lộ trình của tôi' : 'My Commute Route'}
                  title={lang === 'vi' ? 'Lộ trình của tôi' : 'My Commute Route'}
                  className="flex h-11 min-w-[44px] px-2.5 items-center justify-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-950/95 text-zinc-200 shadow-2xl backdrop-blur-md transition-colors hover:border-zinc-500 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-zinc-100 active:bg-zinc-900 cursor-pointer text-xs font-medium"
                >
                  <svg
                    className="h-4 w-4 shrink-0 text-zinc-100"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    viewBox="0 0 24 24"
                    aria-hidden="true"
                  >
                    <path strokeLinecap="round" strokeLinejoin="round" d="M9 20l-5.447-2.724A1 1 0 013 16.382V5.618a1 1 0 011.447-.894L9 7m0 13l6-3m-6 3V7m6 10l4.553 2.276A1 1 0 0021 18.382V7.618a1 1 0 00-.553-.894L15 4m0 13V4m0 0L9 7" />
                  </svg>
                  <span className="hidden xl:inline">{lang === 'vi' ? 'Lộ trình' : 'Route'}</span>
                  {commuteConfig && (
                    <span
                      className={`h-2 w-2 rounded-full shrink-0 ${
                        commuteEvaluation?.status_color === '#ef4444'
                          ? 'bg-rose-500 animate-pulse'
                          : commuteEvaluation?.status_color === '#eab308'
                          ? 'bg-amber-500'
                          : 'bg-emerald-500'
                      }`}
                    />
                  )}
                </button>

                {/* Alert subscription bell + quick Web Push indicator */}
                <button
                  type="button"
                  onClick={handleSubscriptionOpen}
                  aria-label={SUBSCRIPTION_I18N.TITLE[lang]}
                  title={SUBSCRIPTION_I18N.TITLE[lang]}
                  aria-haspopup="dialog"
                  aria-expanded={subscriptionOpen}
                  className="relative flex h-11 w-11 min-w-[44px] items-center justify-center rounded-lg border border-zinc-700 bg-zinc-950/95 text-zinc-200 shadow-2xl backdrop-blur-md transition-colors hover:border-zinc-500 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-zinc-100 active:bg-zinc-900 cursor-pointer"
                >
                  <svg
                    className="h-4 w-4 shrink-0"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    viewBox="0 0 24 24"
                    aria-hidden="true"
                  >
                    <path d="M18 8a6 6 0 1 0-12 0c0 6-2 7-2 7h16s-2-1-2-7" />
                    <path d="M10.5 20a2 2 0 0 0 3 0" />
                  </svg>
                  <span className="absolute top-2 right-2 w-1.5 h-1.5 rounded-full bg-zinc-100" />
                </button>

                {/* Near Me GPS proximity */}
                <button
                  type="button"
                  onClick={handleNearMeTrigger}
                  aria-label={NEAR_ME_I18N.BUTTON_ARIA[lang]}
                  title={NEAR_ME_I18N.BUTTON_LABEL[lang]}
                  aria-haspopup="dialog"
                  aria-expanded={nearMeOpen}
                  className="flex h-11 min-w-[44px] px-2.5 items-center justify-center gap-1.5 rounded-lg border border-zinc-700 bg-zinc-950/95 font-mono text-xs font-semibold text-zinc-200 shadow-2xl backdrop-blur-md transition-colors hover:border-zinc-500 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-zinc-100 active:bg-zinc-900 cursor-pointer"
                >
                  <svg
                    className="h-4 w-4 shrink-0"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    viewBox="0 0 24 24"
                    aria-hidden="true"
                  >
                    <circle cx="12" cy="12" r="7" />
                    <circle cx="12" cy="12" r="2" />
                    <path d="M12 2v3M12 19v3M2 12h3M19 12h3" />
                  </svg>
                  <span className="hidden xl:inline">{NEAR_ME_I18N.BUTTON_LABEL[lang]}</span>
                </button>

                <WeatherWidget
                  weather={weather}
                  loading={weatherLoading}
                  lang={lang}
                />
              </div>
            }
            legendControl={
              <MapLegend
                isOpen={legendOpen}
                onToggle={() => setLegendOpen(prev => !prev)}
                analysisEnabled={analysisEnabled}
                lensMode={activeLens}
                verdictsCount={verdicts.size}
                lang={lang}
                floodLoading={floodLoading}
                radarLoading={rainRadarLoading}
                trafficLoading={trafficLoading}
                cameraFilterSlot={
                  <CameraFilter
                    hideOfflineCameras={hideOfflineCameras}
                    onToggleHideOffline={handleToggleHideOffline}
                    visibleCount={visibleCameraCount}
                    totalCount={cameras.length}
                    lang={lang}
                  />
                }
                onOpenPushSettings={() => {
                  setLegendOpen(false);
                  setNotificationDrawerOpen(true);
                }}
              />
            }
          >
            <HexOverlay
              map={map}
              hexCells={hexCells}
              floodHexCells={floodHexCells}
              radarHexCells={rainRadarHexCells}
              mode={activeLens}
              onModeChange={handleModeChange}
              lang={lang}
              floodLoading={floodLoading}
              radarLoading={rainRadarLoading}
              trafficLoading={trafficLoading}
            />
            <CorridorRouteLayer
              map={map}
              routeData={corridorRoute}
              multiPrimaryRoutes={selectedCorridor ? undefined : commutePrimaryRoutes}
              alternateRoutes={selectedCorridor ? undefined : commuteDetourRoutes}
              verdicts={verdicts}
              floodVerdicts={floodVerdicts}
              onRouteSelect={() => setIsCorridorCardDismissed(false)}
              onCameraClick={handleSelectCameraById}
              lang={lang}
              showPolyline={showCorridorRoute}
            />
          </MapComponent>

        {/* OVERLAY STACK — card, mobile FAB row, timeline scrubber and dock are siblings in one column,
            so nothing ever overlaps on iPhone SE (375x667) or iPhone 16 (393x852). */}
        <div className={`absolute inset-x-0 bottom-0 pointer-events-none z-[800] flex flex-col ${
          pinnedCameras.length === 0 ? 'pb-[calc(0.5rem+env(safe-area-inset-bottom,0px))]' : ''
        }`}>
          {/* CORRIDOR OVERVIEW CARD */}
          {selectedCorridor && corridorRoute?.summary && !isCorridorCardDismissed && (
            <div className="w-full px-3 pb-3 flex justify-end">
              <CorridorOverviewCard
                summary={corridorRoute.summary}
                corridorCameras={corridorCameras}
                onClose={() => setIsCorridorCardDismissed(true)}
                onCameraClick={handleSelectCamera}
                lang={lang}
                showPolyline={showCorridorRoute}
                onTogglePolyline={() => setShowCorridorRoute(prev => !prev)}
                onToggleNavigationAlerts={() => setShowNavigationAlerts(prev => !prev)}
                showNavigationAlerts={showNavigationAlerts}
              />
            </div>
          )}

          {/* S18-T1 / Issue #523: Sequential Turn-by-Turn Navigation Hazard Alerts */}
          {showNavigationAlerts && navigationAlerts.length > 0 && selectedCorridor && (
            <div className="w-full px-3 pb-3">
              <NavigationAlerts
                corridorName={corridorRoute?.summary?.display_name || selectedCorridor}
                alerts={navigationAlerts}
                onSelectAlert={handleSelectNavigationAlert}
                onClose={() => setShowNavigationAlerts(false)}
                lang={lang}
              />
            </div>
          )}

          {/* S17-T4 / Issue #512: Commuter My-Route Card */}
          {commuteConfig && !isCommuteDismissed && !selectedCorridor && (
            <div className="w-full px-3 pb-3">
              <MyRouteCard
                config={commuteConfig}
                evaluation={commuteEvaluation}
                onClose={() => setIsCommuteDismissed(true)}
                onOpenSetup={() => setIsCommuteSetupOpen(true)}
                onToggleDirection={toggleCommuteDirection}
                onSelectDetour={(detourKey) => {
                  handleSelectCorridor(detourKey);
                }}
                onSubscribeRoute={(corridorKey) => {
                  setDrawerCorridorKey(corridorKey || commuteConfig.selectedCorridors?.[0] || 'nguyen_huu_canh');
                  setNotificationDrawerOpen(true);
                }}
                lang={lang}
              />
            </div>
          )}

          {/* MOBILE ACTION FAB ROW — Legend (?), Near-Me GPS, and Quick Search above timeline & dock */}
          <div className="md:hidden flex items-center justify-between px-3 pb-2 pl-[calc(0.75rem+env(safe-area-inset-left,0px))] pr-[calc(0.75rem+env(safe-area-inset-right,0px))] pointer-events-none">
            <div className="flex items-center gap-2 pointer-events-auto">
              <MapLegend
                isOpen={legendOpen}
                onToggle={() => setLegendOpen(prev => !prev)}
                analysisEnabled={analysisEnabled}
                lensMode={activeLens}
                verdictsCount={verdicts.size}
                lang={lang}
                floodLoading={floodLoading}
                radarLoading={rainRadarLoading}
                trafficLoading={trafficLoading}
                cameraFilterSlot={
                  <CameraFilter
                    hideOfflineCameras={hideOfflineCameras}
                    onToggleHideOffline={handleToggleHideOffline}
                    visibleCount={visibleCameraCount}
                    totalCount={cameras.length}
                    lang={lang}
                  />
                }
                onOpenPushSettings={() => {
                  setLegendOpen(false);
                  setNotificationDrawerOpen(true);
                }}
              />
              <button
                type="button"
                onClick={handleNearMeTrigger}
                aria-label={NEAR_ME_I18N.BUTTON_ARIA[lang]}
                title={NEAR_ME_I18N.BUTTON_LABEL[lang]}
                aria-haspopup="dialog"
                aria-expanded={nearMeOpen}
                className="z-[840] w-12 h-12 min-w-[48px] min-h-[48px] bg-zinc-950/95 border border-zinc-700 hover:border-zinc-400 text-zinc-100 rounded-lg flex items-center justify-center shadow-2xl backdrop-blur-md transition-all active:scale-95 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-zinc-100"
              >
                <svg
                  className="w-5 h-5"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.8"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <circle cx="12" cy="12" r="7" />
                  <circle cx="12" cy="12" r="2" />
                  <path d="M12 2v3M12 19v3M2 12h3M19 12h3" />
                </svg>
              </button>
            </div>

            <button
              type="button"
              onClick={() => {
                setShouldFocusSearch(true);
                setMobileDrawerOpen(true);
              }}
              className="pointer-events-auto z-[830] w-12 h-12 min-w-[48px] min-h-[48px] bg-zinc-950/95 border border-zinc-700 hover:border-zinc-400 text-white rounded-lg flex items-center justify-center shadow-2xl transition-all active:scale-95 cursor-pointer backdrop-blur-md"
              aria-label={MOBILE_SEARCH_I18N.TRIGGER_LABEL[lang]}
              title={MOBILE_SEARCH_I18N.TRIGGER_LABEL[lang]}
            >
              <svg
                className="w-4 h-4 text-zinc-200"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <circle cx="11" cy="11" r="7" />
                <line x1="21" y1="21" x2="16.65" y2="16.65" />
              </svg>
            </button>
          </div>

          {/* S17-T2 / Issue #511: Hourly Tidal & Convective Rain Timeline Scrubber */}
          <div className="w-full px-3 pb-2">
            <HourlyTimelineScrubber
              forecast={hourlyForecast}
              selectedHour={selectedHourOffset}
              onSelectHour={setSelectedHourOffset}
              lang={lang}
            />
          </div>

          {/* BOTTOM DOCK */}
          <PinnedDock 
            pinnedCameras={pinnedCameras} 
            onUnpin={togglePin} 
            onClear={handleClearPins}
            onReorder={handleReorderPins}
            onCameraClick={handleSelectCamera}
            lang={lang}
            verdicts={verdicts}
            floodVerdicts={floodVerdicts}
            pinNotice={pinNotice}
            appEnv={appEnv}
          />
        </div>

        {/* FLOATING STATUS PILL — Non-blocking background AI sync notification */}
        <TrafficSyncBanner
          analysisEnabled={analysisEnabled}
          verdictsCount={verdicts.size}
          lang={lang}
        />

        {/* MOBILE FLOATING QUICK SEARCH & WEATHER HEADER (hidden on md+, 2-row layout for 375px+ screens) */}
        <div className="md:hidden absolute top-[calc(0.75rem+env(safe-area-inset-top,0px))] left-[calc(0.75rem+env(safe-area-inset-left,0px))] right-[calc(0.75rem+env(safe-area-inset-right,0px))] z-[810] pointer-events-none flex flex-col gap-1.5">
          {/* Row 1: Search + Notification Bell + My Route */}
          <div className="flex items-center gap-2 pointer-events-auto">
            <button
              type="button"
              onClick={() => {
                setShouldFocusSearch(true);
                setMobileDrawerOpen(true);
              }}
              className="flex-1 min-w-0 min-h-[48px] flex items-center justify-between gap-2 px-3 py-2 bg-zinc-950/95 border border-zinc-700 hover:border-zinc-500 rounded-lg text-left shadow-2xl backdrop-blur-md transition-all cursor-pointer group active:scale-[0.99]"
              aria-label={MOBILE_SEARCH_I18N.TRIGGER_LABEL[lang]}
            >
              <div className="flex items-center gap-2 min-w-0">
                <svg
                  className="w-4 h-4 text-zinc-400 group-hover:text-white shrink-0 transition-colors"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  viewBox="0 0 24 24"
                  aria-hidden="true"
                >
                  <circle cx="11" cy="11" r="7" />
                  <line x1="21" y1="21" x2="16.65" y2="16.65" />
                </svg>
                <span className="text-xs font-mono text-zinc-400 group-hover:text-zinc-200 truncate">
                  {searchTerm ? searchTerm : MOBILE_SEARCH_I18N.PLACEHOLDER[lang]}
                </span>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <span className="text-[10px] font-mono font-medium text-zinc-400 bg-zinc-900 border border-zinc-800 px-1.5 py-0.5 rounded">
                  {MOBILE_SEARCH_I18N.BADGE[lang]}
                </span>
              </div>
            </button>

            {/* S12-T4 / Issue #402: subscription bell */}
            <button
              type="button"
              onClick={handleSubscriptionOpen}
              aria-label={SUBSCRIPTION_I18N.TITLE[lang]}
              title={SUBSCRIPTION_I18N.TITLE[lang]}
              aria-haspopup="dialog"
              aria-expanded={subscriptionOpen}
              className="shrink-0 w-12 h-12 min-w-[48px] min-h-[48px] flex items-center justify-center rounded-lg bg-zinc-950/95 border border-zinc-700 hover:border-zinc-400 text-zinc-100 shadow-2xl backdrop-blur-md transition-all active:scale-95 cursor-pointer focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-zinc-100"
            >
              <svg
                className="w-5 h-5"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <path d="M18 8a6 6 0 1 0-12 0c0 6-2 7-2 7h16s-2-1-2-7" />
                <path d="M10.5 20a2 2 0 0 0 3 0" />
              </svg>
            </button>

            {/* S17-T4 / Issue #512: Commuter My-Route Trigger (mobile) */}
            <button
              type="button"
              onClick={() => {
                if (!commuteConfig) {
                  setIsCommuteSetupOpen(true);
                } else {
                  setIsCommuteDismissed(prev => !prev);
                }
              }}
              aria-label={lang === 'vi' ? 'Lộ trình của tôi' : 'My Commute Route'}
              title={lang === 'vi' ? 'Lộ trình của tôi' : 'My Commute Route'}
              className="shrink-0 w-12 h-12 min-w-[48px] min-h-[48px] flex items-center justify-center rounded-lg bg-zinc-950/95 border border-zinc-700 hover:border-zinc-400 text-zinc-100 shadow-2xl backdrop-blur-md transition-all active:scale-95 cursor-pointer relative"
            >
              <svg
                className="w-5 h-5 text-zinc-100"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                viewBox="0 0 24 24"
                aria-hidden="true"
              >
                <path strokeLinecap="round" strokeLinejoin="round" d="M9 20l-5.447-2.724A1 1 0 013 16.382V5.618a1 1 0 011.447-.894L9 7m0 13l6-3m-6 3V7m6 10l4.553 2.276A1 1 0 0021 18.382V7.618a1 1 0 00-.553-.894L15 4m0 13V4m0 0L9 7" />
              </svg>
              {commuteConfig && (
                <span
                  className={`absolute top-2 right-2 w-2 h-2 rounded-full ${
                    commuteEvaluation?.status_color === '#ef4444'
                      ? 'bg-rose-500 animate-pulse'
                      : commuteEvaluation?.status_color === '#eab308'
                      ? 'bg-amber-500'
                      : 'bg-emerald-500'
                  }`}
                />
              )}
            </button>
          </div>

          {/* Row 2: Weather Widget */}
          <div className="flex items-center justify-end gap-2 pointer-events-auto">
            <div className="shrink-0">
              <WeatherWidget
                weather={weather}
                loading={weatherLoading}
                lang={lang}
              />
            </div>
          </div>
        </div>
        </div>

        {/* MOBILE CAMERA DRAWER */}
        <MobileCameraDrawer
          cameras={cameras}
          verdicts={verdicts}
          floodVerdicts={floodVerdicts}
          floodedCameraIds={floodedCameraIds}
          wetCameraIds={wetCameraIds}
          wetCameraCount={wetCameraCount}
          isFloodFilterActive={isFloodFilterActive}
          onToggleFloodFilter={() => setIsFloodFilterActive(prev => !prev)}
          loading={loading}
          error={error}
          isOpen={mobileDrawerOpen}
          onClose={() => {
            setMobileDrawerOpen(false);
            setShouldFocusSearch(false);
          }}
          onCameraClick={handleSelectCamera}
          selectedPhuong={selectedPhuong}
          selectedCorridor={selectedCorridor}
          onSelectPhuong={setSelectedPhuong}
          onSelectCorridor={handleSelectCorridor}
          searchTerm={searchTerm}
          onSearchChange={setSearchTerm}
          lang={lang}
          onLangChange={setLang}
          autoFocusSearch={shouldFocusSearch}
        />
      </main>

      {/* MODAL — global viewport overlay */}
      {/* S17-T4 / Issue #512: Commuter My-Route Setup Modal */}
      <MyRouteSetupModal
        isOpen={isCommuteSetupOpen}
        onClose={() => setIsCommuteSetupOpen(false)}
        config={commuteConfig}
        presets={commutePresets}
        onSave={saveCommuteConfig}
        onClear={clearCommuteConfig}
        onSelectPreset={selectCommutePreset}
        lang={lang}
      />

      {/* S12-T4 / Issue #402: citizen subscription dialog. Opening it closes the
          Near-Me sheet (and vice versa) so two focus traps never coexist. */}
      <SubscriptionModal
        isOpen={subscriptionOpen}
        onClose={handleSubscriptionClose}
        lang={lang}
        initialTarget={subscriptionTarget}
        botUsernameFallback={process.env.NEXT_PUBLIC_TELEGRAM_BOT_USERNAME}
      />

      {/* S19-T2 / Issue #550: citizen notification preference drawer */}
      <NotificationDrawer
        isOpen={notificationDrawerOpen}
        onClose={() => setNotificationDrawerOpen(false)}
        lang={lang}
        initialCorridorKey={drawerCorridorKey}
      />

      {/* S12-T2 / Issue #400: sheet renders under CameraModal (z-[9999]) and is
          closed before a row opens the camera detail modal. */}
      <NearMeModal
        isOpen={nearMeOpen}
        onClose={handleNearMeClose}
        status={geo.status}
        fix={geo.fix}
        geoError={geo.error}
        results={nearMeResults}
        offlineCountInRadius={nearMeOfflineCount}
        camerasLoading={loading}
        camerasError={error}
        hideOffline={hideOfflineCameras}
        isOutsideServiceArea={isNearMeOutsideServiceArea}
        lang={lang}
        onLangChange={setLang}
        onRetry={handleNearMeRetry}
        onRetryCameras={handleNearMeRetryCameras}
        onRetryGeo={handleNearMeRetryGeo}
        onRecenter={handleNearMeRecenter}
        onToggleOffline={handleToggleHideOffline}
        onCameraClick={handleNearMeCameraClick}
        onViewFullMap={handleNearMeClose}
        onBackToCity={handleNearMeBackToCity}
      />

      <CameraModal 
        camera={selectedCamera} 
        verdict={selectedCameraVerdict} 
        userFloodReport={selectedCameraId ? userFloodReports.get(selectedCameraId) : undefined}
        onClose={() => handleSelectCamera(null)} 
        isPinned={selectedCamera ? pinnedCameraIds.includes(selectedCamera.id) : false}
        onTogglePin={() => selectedCamera && togglePin(selectedCamera.id)}
        lang={lang}
        onLangChange={setLang}
        appEnv={appEnv}
        analysisEnabled={analysisEnabled}
        pinCapReached={pinnedCameraIds.length >= PINNED_DOCK_CAP}
        onPrevCamera={() => cameraSequence.prevCamera && handleSelectCamera(cameraSequence.prevCamera as Camera)}
        onNextCamera={() => cameraSequence.nextCamera && handleSelectCamera(cameraSequence.nextCamera as Camera)}
        hasPrevCamera={Boolean(cameraSequence.prevCamera)}
        hasNextCamera={Boolean(cameraSequence.nextCamera)}
        sequenceLabel={cameraSequence.contextLabel}
        onGhostDetected={markCameraGhost}
      />
    </div>
  );
}
