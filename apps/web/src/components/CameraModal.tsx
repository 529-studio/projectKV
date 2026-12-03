import { useState, useEffect, useRef, useCallback } from 'react';
import { Camera } from '../hooks/useCameras';
import { TrafficVerdict } from '../hooks/useTraffic';
import ForecastTimeline from './ForecastTimeline';
import { API_ENDPOINTS, FEATURE_FLAGS, FLOOD_REPORT_I18N, FLOOD_VERIFY_I18N, FUNCTIONAL_COLORS, HAZARD_I18N, getApiUrl, USER_FLOOD_REPORT_I18N, VERDICT_I18N } from '../config/constants';
import {
  HAZARD_METER_MAX_CM,
  formatDepthCm,
  getHazardBadgeStyle,
  levelFromDepthCm,
  resolveHazard,
} from '../utils/hazardUtils';
import {
  FLOOD_MODAL_I18N,
  isDryRoadSeverity,
  isWetRoadSeverity,
  type UserFloodReport,
  isUserReportActive,
  getUserReportRemainingMinutes,
} from '../utils/floodUtils';
import {
  calculateCooldownRemaining,
  getFloodVerifyButtonText,
  isFloodVerifyDisabled,
  getFloodReportButtonText,
  isFloodReportDisabled,
  getCameraReportCooldown,
  setCameraReportCooldown,
  CAMERA_ZOOM_I18N,
  clampZoomScale,
  nextTapZoom,
  clampPanOffset,
  selectBaselineSnapshot,
  type SnapshotCompareMode,
  type ArchivedSnapshotCandidate,
} from '../utils/cameraModalUtils';

// Module-level timestamp tracking so 15s cooldown persists across modal closes and reopens (Issue #223)
let lastFloodVerifyTimestamp = 0;

interface CameraModalProps {
  camera: Camera | null;
  verdict: TrafficVerdict | undefined;
  userFloodReport?: UserFloodReport;
  onClose: () => void;
  isPinned: boolean;
  onTogglePin: () => void;
  lang?: 'vi' | 'en';
  onLangChange?: (lang: 'vi' | 'en') => void;
  appEnv?: string;
  analysisEnabled?: boolean;
  pinCapReached?: boolean;
  onPrevCamera?: () => void;
  onNextCamera?: () => void;
  hasPrevCamera?: boolean;
  hasNextCamera?: boolean;
  sequenceLabel?: string;
  onGhostDetected?: (id: string) => void;
}

export default function CameraModal({
  camera,
  verdict,
  userFloodReport,
  onClose,
  isPinned,
  onTogglePin,
  lang = 'vi',
  onLangChange,
  appEnv = 'production',
  analysisEnabled = false,
  pinCapReached = false,
  onPrevCamera,
  onNextCamera,
  hasPrevCamera = false,
  hasNextCamera = false,
  sequenceLabel,
  onGhostDetected,
}: CameraModalProps) {
  const [imgError, setImgError] = useState(false);
  const [fetchTimestamp, setFetchTimestamp] = useState<number>(Date.now());
  const [elapsedSeconds, setElapsedSeconds] = useState(0);
  const [osdTime, setOsdTime] = useState<string | null>(null);
  const [isVerifyingFlood, setIsVerifyingFlood] = useState(false);
  const [cooldownRemaining, setCooldownRemaining] = useState<number>(() =>
    calculateCooldownRemaining(lastFloodVerifyTimestamp)
  );
  const [floodVerifyResult, setFloodVerifyResult] = useState<{
    camera_id: string;
    camera_name: string;
    flood_severity: string;
    confidence: number;
    description?: string;
    source: string;
    verified_at: string;
  } | null>(null);
  const [floodVerifyError, setFloodVerifyError] = useState<string | null>(null);
  const [isReportingFlood, setIsReportingFlood] = useState(false);
  const [reportCooldownRemaining, setReportCooldownRemaining] = useState<number>(() =>
    camera?.id ? getCameraReportCooldown(camera.id) : 0
  );
  const [floodReportFeedback, setFloodReportFeedback] = useState<{ text: string; isError?: boolean } | null>(null);
  const mountTimeRef = useRef<number>(Date.now());
  // Camera id whose ghost probe is currently in flight (prevents duplicate probes).
  const probeInFlightRef = useRef<string | null>(null);

  // Tap/pinch zoom & time-lapse compare state (Issue #580)
  const [zoomScale, setZoomScale] = useState<number>(1);
  const [panOffset, setPanOffset] = useState<{ x: number; y: number }>({ x: 0, y: 0 });
  const [compareMode, setCompareMode] = useState<SnapshotCompareMode>('live');
  const [splitPercent, setSplitPercent] = useState<number>(50);
  const [baselineSnapshot, setBaselineSnapshot] = useState<ArchivedSnapshotCandidate | null>(null);
  const imageContainerRef = useRef<HTMLDivElement | null>(null);
  const touchGestureRef = useRef<{
    pinchStartDist: number | null;
    pinchStartScale: number;
    dragStartX: number;
    dragStartY: number;
    panStartX: number;
    panStartY: number;
  }>({
    pinchStartDist: null,
    pinchStartScale: 1,
    dragStartX: 0,
    dragStartY: 0,
    panStartX: 0,
    panStartY: 0,
  });

  // Language rendered inside the modal (AC16 / M10). The modal can switch its own
  // copy — labels, advice and the decimal separator — with no refetch, and reports
  // the switch so the parent list stays in sync.
  const [currentLang, setCurrentLang] = useState<'vi' | 'en'>(lang);

  useEffect(() => {
    setCurrentLang(lang);
  }, [lang]);

  const handleToggleLang = useCallback(() => {
    const next: 'vi' | 'en' = currentLang === 'vi' ? 'en' : 'vi';
    setCurrentLang(next);
    onLangChange?.(next);
  }, [currentLang, onLangChange]);

  // Active 1-second interval countdown when cooldown is active
  useEffect(() => {
    if (cooldownRemaining <= 0) return;
    const timer = setInterval(() => {
      setCooldownRemaining(prev => {
        if (prev <= 1) {
          clearInterval(timer);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [cooldownRemaining]);

  // Active 1-second interval countdown for 30s human report cooldown (Issue #248 / S7-T3)
  useEffect(() => {
    if (reportCooldownRemaining <= 0) return;
    const timer = setInterval(() => {
      setReportCooldownRemaining(prev => {
        if (prev <= 1) {
          clearInterval(timer);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [reportCooldownRemaining]);

  // Auto-dismiss verification error after 4 seconds to maintain clean UI (Option A)
  useEffect(() => {
    if (!floodVerifyError) return;
    const timer = setTimeout(() => {
      setFloodVerifyError(null);
    }, 4000);
    return () => clearTimeout(timer);
  }, [floodVerifyError]);

  // Auto-dismiss flood report feedback chip after 3 seconds (Issue #248 / S7-T3)
  useEffect(() => {
    if (!floodReportFeedback) return;
    const timer = setTimeout(() => {
      setFloodReportFeedback(null);
    }, 3000);
    return () => clearTimeout(timer);
  }, [floodReportFeedback]);

  useEffect(() => {
    mountTimeRef.current = Date.now();
    setImgError(false);
    setFetchTimestamp(Date.now());
    setElapsedSeconds(0);
    setOsdTime(null);
    setIsVerifyingFlood(false);
    setFloodVerifyResult(null);
    setFloodVerifyError(null);
    setCooldownRemaining(calculateCooldownRemaining(lastFloodVerifyTimestamp));
    setIsReportingFlood(false);
    setFloodReportFeedback(null);
    setReportCooldownRemaining(camera?.id ? getCameraReportCooldown(camera.id) : 0);
    setZoomScale(1);
    setPanOffset({ x: 0, y: 0 });
    setCompareMode('live');
    setSplitPercent(50);
    setBaselineSnapshot(null);
    if (typeof window !== 'undefined') {
      window.getSelection()?.removeAllRanges();
    }
  }, [camera?.id]);

  const handleVerifyFlood = useCallback(async () => {
    if (!camera?.id || isVerifyingFlood || cooldownRemaining > 0) return;
    lastFloodVerifyTimestamp = Date.now();
    setCooldownRemaining(15);
    setIsVerifyingFlood(true);
    setFloodVerifyError(null);

    try {
      const url = `${getApiUrl(API_ENDPOINTS.FLOOD_VERIFY)}?camera_id=${encodeURIComponent(camera.id)}`;
      const res = await fetch(url, { method: 'POST' });
      if (!res.ok) {
        if (res.status === 429) {
          setFloodVerifyError(currentLang === 'vi' ? FLOOD_VERIFY_I18N.RATE_LIMITED.vi : FLOOD_VERIFY_I18N.RATE_LIMITED.en);
        } else {
          setFloodVerifyError(currentLang === 'vi' ? FLOOD_VERIFY_I18N.ERROR_GENERIC.vi : FLOOD_VERIFY_I18N.ERROR_GENERIC.en);
        }
        res.json().then(errJson => {
          if (errJson?.error && typeof window !== 'undefined') {
            console.warn('[flood-verify] failed:', errJson.error);
          }
        }).catch(() => {});
        return;
      }
      const data = await res.json();
      setFloodVerifyResult(data);
    } catch (err) {
      if (typeof window !== 'undefined') {
        console.warn('[flood-verify] network error:', err);
      }
      setFloodVerifyError(currentLang === 'vi' ? FLOOD_VERIFY_I18N.ERROR_GENERIC.vi : FLOOD_VERIFY_I18N.ERROR_GENERIC.en);
    } finally {
      setIsVerifyingFlood(false);
    }
  }, [camera?.id, isVerifyingFlood, cooldownRemaining, currentLang]);

  const handleReportFlood = useCallback(async () => {
    if (!camera?.id || isReportingFlood || reportCooldownRemaining > 0) return;
    setCameraReportCooldown(camera.id, Date.now());
    setReportCooldownRemaining(30);
    setIsReportingFlood(true);
    setFloodReportFeedback(null);

    try {
      const url = getApiUrl(API_ENDPOINTS.REPORT_FLOOD(camera.id));
      const res = await fetch(url, { method: 'POST' });
      if (res.ok || res.status === 200 || res.status === 201) {
        setFloodReportFeedback({
          text: currentLang === 'vi' ? FLOOD_REPORT_I18N.SUCCESS_CHIP.vi : FLOOD_REPORT_I18N.SUCCESS_CHIP.en,
          isError: false,
        });
      } else if (res.status === 429) {
        setFloodReportFeedback({
          text: currentLang === 'vi' ? FLOOD_REPORT_I18N.RATE_LIMITED.vi : FLOOD_REPORT_I18N.RATE_LIMITED.en,
          isError: false,
        });
      } else {
        setFloodReportFeedback({
          text: currentLang === 'vi' ? FLOOD_REPORT_I18N.ERROR_GENERIC.vi : FLOOD_REPORT_I18N.ERROR_GENERIC.en,
          isError: true,
        });
      }
    } catch (err) {
      if (typeof window !== 'undefined') {
        console.warn('[report-flood] network error:', err);
      }
      setFloodReportFeedback({
        text: currentLang === 'vi' ? FLOOD_REPORT_I18N.ERROR_GENERIC.vi : FLOOD_REPORT_I18N.ERROR_GENERIC.en,
        isError: true,
      });
    } finally {
      setIsReportingFlood(false);
    }
  }, [camera?.id, isReportingFlood, reportCooldownRemaining, currentLang]);

  const handleBackdropClick = (e: React.MouseEvent) => {
    if (e.target !== e.currentTarget) return;
    // Guard against synthetic ghost click dispatched by mobile browser right after opening
    if (Date.now() - mountTimeRef.current < 350) return;
    onClose();
  };

  // Arrow key navigation for previous / next camera in sequence
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'ArrowLeft') {
        if (hasPrevCamera && onPrevCamera) {
          e.preventDefault();
          onPrevCamera();
        }
      } else if (e.key === 'ArrowRight') {
        if (hasNextCamera && onNextCamera) {
          e.preventDefault();
          onNextCamera();
        }
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [hasPrevCamera, hasNextCamera, onPrevCamera, onNextCamera]);

  useEffect(() => {
    if (!camera?.isOnline || camera?.isGhost) return;
    const interval = setInterval(() => {
      setElapsedSeconds(prev => {
        if (prev >= 15) {
          setImgError(false);
          setFetchTimestamp(Date.now());
          return 0;
        }
        return prev + 1;
      });
    }, 1000);
    return () => clearInterval(interval);
  }, [camera?.id, camera?.isOnline, camera?.isGhost]);

  useEffect(() => {
    if (!camera?.id || !camera.isOnline || camera.isGhost) {
      setOsdTime(null);
      return;
    }
    fetch(getApiUrl(`/api/snapshot/${encodeURIComponent(camera.id)}/osd`))
      .then(res => res.ok ? res.json() : null)
      .then(data => {
        if (data && data.timestamp) {
          setOsdTime(data.timestamp);
        }
      })
      .catch(() => {});
  }, [camera?.id, fetchTimestamp, camera?.isOnline, camera?.isGhost]);

  // Fetch archived baseline snapshot for before-flood vs current compare (Issue #580)
  useEffect(() => {
    if (!camera?.id || !camera.isOnline || camera.isGhost) {
      setBaselineSnapshot(null);
      return;
    }
    let active = true;
    const today = new Date().toISOString().slice(0, 10);
    fetch(
      getApiUrl(
        `${API_ENDPOINTS.ARCHIVER_SNAPSHOTS}?date=${today}&camera_id=${encodeURIComponent(camera.id)}&limit=20`
      )
    )
      .then(res => (res.ok ? res.json() : null))
      .then(data => {
        if (!active || !data) return;
        const list = Array.isArray(data.snapshots)
          ? data.snapshots
          : Array.isArray(data.items)
            ? data.items
            : [];
        setBaselineSnapshot(selectBaselineSnapshot(list, camera.id));
      })
      .catch(() => {
        if (active) setBaselineSnapshot(null);
      });
    return () => {
      active = false;
    };
  }, [camera?.id, camera?.isOnline, camera?.isGhost]);

  const handleToggleTapZoom = useCallback(() => {
    setZoomScale(prev => {
      const next = nextTapZoom(prev);
      if (next <= 1) {
        setPanOffset({ x: 0, y: 0 });
      }
      return next;
    });
  }, []);

  const handleResetZoom = useCallback(() => {
    setZoomScale(1);
    setPanOffset({ x: 0, y: 0 });
  }, []);

  const handleTouchStart = useCallback(
    (e: React.TouchEvent<HTMLDivElement>) => {
      if (e.touches.length === 2) {
        const dx = e.touches[0].clientX - e.touches[1].clientX;
        const dy = e.touches[0].clientY - e.touches[1].clientY;
        touchGestureRef.current.pinchStartDist = Math.hypot(dx, dy);
        touchGestureRef.current.pinchStartScale = zoomScale;
      } else if (e.touches.length === 1 && zoomScale > 1) {
        touchGestureRef.current.dragStartX = e.touches[0].clientX;
        touchGestureRef.current.dragStartY = e.touches[0].clientY;
        touchGestureRef.current.panStartX = panOffset.x;
        touchGestureRef.current.panStartY = panOffset.y;
      }
    },
    [zoomScale, panOffset]
  );

  const handleTouchMove = useCallback(
    (e: React.TouchEvent<HTMLDivElement>) => {
      const box = imageContainerRef.current?.getBoundingClientRect();
      const width = box?.width || 390;
      const height = box?.height || 220;

      if (e.touches.length === 2 && touchGestureRef.current.pinchStartDist) {
        const dx = e.touches[0].clientX - e.touches[1].clientX;
        const dy = e.touches[0].clientY - e.touches[1].clientY;
        const dist = Math.hypot(dx, dy);
        const ratio = dist / touchGestureRef.current.pinchStartDist;
        const nextScale = clampZoomScale(touchGestureRef.current.pinchStartScale * ratio);
        setZoomScale(nextScale);
        setPanOffset(prev => clampPanOffset(prev.x, prev.y, nextScale, width, height));
      } else if (e.touches.length === 1 && zoomScale > 1) {
        const dx = e.touches[0].clientX - touchGestureRef.current.dragStartX;
        const dy = e.touches[0].clientY - touchGestureRef.current.dragStartY;
        setPanOffset(
          clampPanOffset(
            touchGestureRef.current.panStartX + dx,
            touchGestureRef.current.panStartY + dy,
            zoomScale,
            width,
            height
          )
        );
      }
    },
    [zoomScale]
  );

  const handleTouchEnd = useCallback(() => {
    touchGestureRef.current.pinchStartDist = null;
  }, []);

  const handleRefresh = () => {
    setImgError(false);
    setFetchTimestamp(Date.now());
    setElapsedSeconds(0);
  };

  // When the <img> fails to render, probe the proxy once to distinguish a known
  // offline camera (503 GHOST_CAMERA) from a genuine transient network error.
  // A ghost response is promoted into shared client state so the map, sidebar
  // and dock all reflect the real field signal loss immediately.
  const handleImageError = useCallback(() => {
    const id = camera?.id;
    if (!id || !onGhostDetected) {
      setImgError(true);
      return;
    }
    if (probeInFlightRef.current === id) return;
    probeInFlightRef.current = id;
    fetch(`${getApiUrl(API_ENDPOINTS.SNAPSHOT(id))}?probe=${Date.now()}`)
      .then(async (res) => {
        if (res.status === 503) {
          const body = await res.json().catch(() => null);
          if (body && body.is_ghost) {
            onGhostDetected(id);
            return;
          }
        }
        setImgError(true);
      })
      .catch(() => setImgError(true))
      .finally(() => {
        if (probeInFlightRef.current === id) {
          probeInFlightRef.current = null;
        }
      });
  }, [camera?.id, onGhostDetected]);

  if (!camera) return null;

  const hasRealVerdict = Boolean(verdict && verdict.severity);
  const severity = hasRealVerdict ? verdict!.severity : 'UNKNOWN';
  let severityLabel = currentLang === 'vi' ? 'THÔNG THOÁNG' : 'CLEAR';
  let severityColor: string = FUNCTIONAL_COLORS.CLEAR;
  
  if (severity === 'MODERATE') {
    severityLabel = currentLang === 'vi' ? 'ĐÔNG XE' : 'MODERATE';
    severityColor = FUNCTIONAL_COLORS.MODERATE;
  } else if (severity === 'HEAVY' || severity === 'CONGESTED') {
    severityLabel = currentLang === 'vi' ? 'ÙN TẮC' : 'CONGESTED';
    severityColor = FUNCTIONAL_COLORS.CONGESTED;
  }

  const isActuallyAvailable = camera.isOnline && !camera.isGhost && !imgError;

  // Physical hazard block (Issue #401, spec §6.2). `resolveHazard` returns null for a
  // pre-contract or pre-migration verdict, in which case the legacy flood badge keeps
  // rendering untouched (AC14). It never invents Level 1 for missing data.
  const hazard = FEATURE_FLAGS.ENABLE_FLOOD_DEPTH_HAZARD ? resolveHazard(verdict) : null;
  const hazardLevel = hazard?.level ?? null;
  const hazardStyle = getHazardBadgeStyle(hazardLevel);
  const hazardLabel = hazardLevel
    ? HAZARD_I18N[`LEVEL_${hazardLevel}` as 'LEVEL_1' | 'LEVEL_2' | 'LEVEL_3'][currentLang]
    : null;
  const hazardDepthText = formatDepthCm(hazard?.depthCm, currentLang);
  const hazardRefText = (() => {
    switch (verdict?.flood_calibration_ref) {
      case 'MOTORCYCLE_110CM':
        return HAZARD_I18N.REF_MOTORCYCLE[currentLang];
      case 'CURB_15CM':
        return HAZARD_I18N.REF_CURB[currentLang];
      case 'CAMERA_OVERRIDE':
        return HAZARD_I18N.REF_OVERRIDE[currentLang];
      default:
        return null;
    }
  })();
  // Advice must describe the level, not just the number: a measured 8 cm pool that
  // traffic is avoiding is Level 3, and quoting the "over 20 cm" sentence would be a
  // fabricated measurement. Avoidance wording never states a centimetre value (AC10).
  const hazardDepthLevel =
    hazard?.depthCm !== null && hazard?.depthCm !== undefined
      ? levelFromDepthCm(hazard.depthCm)
      : null;
  const hazardIsAvoidanceDriven =
    hazard?.basis === 'AVOIDANCE_INFERRED' ||
    (hazardLevel !== null && hazardDepthLevel !== null && hazardLevel > hazardDepthLevel);
  const hazardAdvice = hazardLevel
    ? hazardIsAvoidanceDriven
      ? HAZARD_I18N.AVOIDANCE_ADVICE[currentLang]
      : hazard?.depthCm !== null && hazard?.depthCm !== undefined
        ? HAZARD_I18N[
            `LEVEL_${hazardLevel}_ADVICE` as 'LEVEL_1_ADVICE' | 'LEVEL_2_ADVICE' | 'LEVEL_3_ADVICE'
          ][currentLang]
        : // A band sentence quotes its band; without a measured depth it would be a
          // claim we cannot support, so the block shows only the label and the
          // "depth not measurable" line.
          null
    : null;
  const hazardMeterPercent =
    hazard?.depthCm !== null && hazard?.depthCm !== undefined
      ? Math.min(100, Math.max(0, (hazard.depthCm / HAZARD_METER_MAX_CM) * 100))
      : 0;
  const hazardIsStale = Boolean(verdict?.stale);

  return (
    <div 
      className="fixed inset-0 z-[9999] flex items-center justify-center bg-black/80 backdrop-blur-sm p-3 sm:p-4 select-none"
      onClick={handleBackdropClick}
    >
      <div 
        className="bg-zinc-950 border border-zinc-700 shadow-2xl rounded-lg w-full max-w-2xl max-h-[92vh] overflow-hidden flex flex-col font-mono text-zinc-300 select-none"
        onClick={(e) => e.stopPropagation()}
      >
        
        {/* HEADER */}
        <div className="px-4 py-3 bg-zinc-900 border-b border-zinc-800 flex justify-between items-start select-none">
          <div className="flex-1 min-w-0 mr-2">
            <div className="flex items-center gap-2 flex-wrap">
              <h2 className="text-white font-bold text-base sm:text-lg break-words leading-snug">{camera.displayName || camera.title}</h2>
              {sequenceLabel && (
                <span
                  className="px-2 py-0.5 rounded border border-zinc-700 bg-zinc-800 text-zinc-300 text-xs font-bold tracking-wide shrink-0"
                  title={currentLang === 'vi' ? 'Vị trí trong danh sách camera' : 'Camera sequence position'}
                >
                  [{sequenceLabel}]
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2 mt-1 text-xs text-zinc-400">
              {osdTime ? (
                <>
                  <span className="text-emerald-400 font-bold tracking-wide">
                    {currentLang === 'vi' ? 'THỰC ĐỊA:' : 'LIVE OSD:'} {osdTime}
                  </span>
                  <span className="text-zinc-600">•</span>
                </>
              ) : null}
              {verdict?.observed_at ? (
                <>
                  <span className="text-zinc-400">
                    {currentLang === 'vi' ? 'QUAN SÁT:' : 'OBSERVED:'}{' '}
                    {new Date(verdict.observed_at).toLocaleTimeString(currentLang === 'vi' ? 'vi-VN' : 'en-US')}
                  </span>
                  <span className="text-zinc-600">•</span>
                </>
              ) : null}
              <span>
                {currentLang === 'vi' ? 'TẢI VỀ:' : 'FETCHED:'}{' '}
                {new Date(fetchTimestamp).toLocaleTimeString(currentLang === 'vi' ? 'vi-VN' : 'en-US')}
              </span>
              <span className="text-zinc-600">•</span>
              <span>
                {elapsedSeconds === 0
                  ? currentLang === 'vi'
                    ? 'vừa xong'
                    : 'just now'
                  : `${elapsedSeconds}s ${currentLang === 'vi' ? 'trước' : 'ago'}`}
              </span>
              {(camera.isOnline && !camera.isGhost) && (
                <button
                  onClick={handleRefresh}
                  className="text-zinc-400 hover:text-white underline text-[11px] ml-1"
                  title={currentLang === 'vi' ? 'Tải lại khung hình mới nhất' : 'Reload latest frame'}
                >
                  [{currentLang === 'vi' ? '↻ LÀM MỚI' : '↻ REFRESH'}]
                </button>
              )}
            </div>
            <div className="flex flex-wrap gap-2 mt-2 text-xs font-bold items-center">
              {camera.isGhost ? (
                <span className="px-2 py-0.5 rounded border bg-amber-950/70 border-amber-800 text-amber-400">
                  {currentLang === 'vi' ? 'MẤT TÍN HIỆU THỰC ĐỊA' : 'NO FIELD SIGNAL'}
                </span>
              ) : isActuallyAvailable ? (
                <span className="px-2 py-0.5 rounded border bg-zinc-800 border-zinc-600 text-white">
                  {currentLang === 'vi' ? 'HOẠT ĐỘNG' : 'ONLINE'}
                </span>
              ) : (
                <span className="px-2 py-0.5 rounded border bg-red-950/70 border-red-800 text-red-400">
                  {currentLang === 'vi' ? 'MẤT KẾT NỐI' : 'OFFLINE'}
                </span>
              )}

              {camera.duplicateOf && (
                <span
                  className="px-2 py-0.5 rounded border bg-zinc-900 border-zinc-700 text-zinc-400 text-[11px]"
                  title={
                    currentLang === 'vi'
                      ? `Trùng nguồn video với camera ID: ${camera.duplicateOf}`
                      : `Duplicate video feed with camera ID: ${camera.duplicateOf}`
                  }
                >
                  {currentLang === 'vi'
                    ? `[TRÙNG NGUỒN VỚI: ${camera.duplicateOf.slice(0, 8)}...]`
                    : `[DUPLICATE OF: ${camera.duplicateOf.slice(0, 8)}...]`}
                </span>
              )}

              {/* CROWDSOURCED FLOOD REPORT BADGE (S8-T7) */}
              {userFloodReport && isUserReportActive(userFloodReport) && (
                <span
                  className="px-2 py-0.5 rounded border border-amber-500/80 bg-amber-950/40 text-amber-300 text-xs font-bold inline-flex items-center gap-1.5"
                  title={userFloodReport.escalated ? USER_FLOOD_REPORT_I18N.BADGE_ESCALATED[currentLang] : USER_FLOOD_REPORT_I18N.BADGE_CANDIDATE[currentLang]}
                >
                  <span className={`w-1.5 h-1.5 rounded-full bg-amber-400 ${userFloodReport.escalated ? 'animate-ping' : ''}`} />
                  <span>
                    {userFloodReport.escalated
                      ? USER_FLOOD_REPORT_I18N.BADGE_ESCALATED[currentLang]
                      : USER_FLOOD_REPORT_I18N.BADGE_CANDIDATE[currentLang]}
                    {' '}{USER_FLOOD_REPORT_I18N.REMAINING_MINUTES[currentLang](getUserReportRemainingMinutes(userFloodReport))}
                  </span>
                  {userFloodReport.status === 'CORROBORATED' && (
                    <span className="ml-1 pl-1 border-l border-amber-500/40 text-emerald-400 font-semibold">
                      {USER_FLOOD_REPORT_I18N.CAMERA_VERIFIED[currentLang](Math.round((userFloodReport.confidence ?? 0.5) * 100))}
                    </span>
                  )}
                </span>
              )}

              {isActuallyAvailable && hasRealVerdict && (
                <>
                  <span
                    className="px-2 py-0.5 rounded border"
                    style={{ borderColor: severityColor, color: severityColor, backgroundColor: `${severityColor}20` }}
                    title={currentLang === 'vi' ? `Lưu thông giao thông: ${severityLabel}` : `Traffic flow: ${severityLabel}`}
                  >
                    {severityLabel}
                  </span>
                  {verdict?.stale && (
                    <span
                      className="px-2 py-0.5 rounded border border-zinc-600 bg-zinc-900 text-zinc-400 text-xs font-bold inline-flex items-center gap-1.5"
                      title={currentLang === 'vi' ? 'Dữ liệu phân tích đã cũ (>3 phút hoặc mất cập nhật)' : 'Analysis verdict is stale (>3 min or frame frozen)'}
                    >
                      <svg
                        className="w-3 h-3 shrink-0 text-zinc-400"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        aria-hidden="true"
                      >
                        <path d="M5 22h14" />
                        <path d="M5 2h14" />
                        <path d="M17 22v-4.172a2 2 0 0 0-.586-1.414L12 12l-4.414 4.414A2 2 0 0 0 7 17.828V22" />
                        <path d="M7 2v4.172a2 2 0 0 0 .586 1.414L12 12l4.414-4.414A2 2 0 0 0 17 6.172V2" />
                      </svg>
                      <span>{currentLang === 'vi' ? VERDICT_I18N.STALE_BADGE.vi : VERDICT_I18N.STALE_BADGE.en}</span>
                    </span>
                  )}
                  {verdict?.source === 'mock' && appEnv === 'dev' && (
                    <span
                      className="px-2 py-0.5 rounded border border-yellow-500/80 bg-yellow-500/10 text-yellow-400 text-xs font-bold tracking-wider"
                      title={currentLang === 'vi' ? 'Dữ liệu giả lập chạy trong môi trường dev' : 'Simulated verdict in dev mode'}
                    >
                      [{currentLang === 'vi' ? VERDICT_I18N.DEMO_BADGE.vi : VERDICT_I18N.DEMO_BADGE.en}]
                    </span>
                  )}
                  {!hazard && verdict?.flood_severity && verdict.flood_severity.toUpperCase().trim() !== 'UNKNOWN' && (
                    <>
                      {isDryRoadSeverity(verdict.flood_severity) && (
                        <span
                          className="px-2 py-0.5 rounded border border-emerald-600/70 bg-emerald-950/20 text-emerald-400 text-xs font-bold inline-flex items-center gap-1.5"
                          title={FLOOD_MODAL_I18N.DRY.title[currentLang]}
                        >
                          <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                            <circle cx="12" cy="12" r="4" />
                            <path d="M12 2v2" />
                            <path d="M12 20v2" />
                            <path d="m4.93 4.93 1.41 1.41" />
                            <path d="m17.66 17.66 1.41 1.41" />
                            <path d="M2 12h2" />
                            <path d="M20 12h2" />
                            <path d="m6.34 17.66-1.41 1.41" />
                            <path d="m19.07 4.93-1.41 1.41" />
                          </svg>
                          <span>{FLOOD_MODAL_I18N.DRY[currentLang]}</span>
                        </span>
                      )}
                      {isWetRoadSeverity(verdict.flood_severity) && (
                        <span
                          className="px-2 py-0.5 rounded border border-sky-500/80 bg-sky-950/30 text-sky-300 text-xs font-bold inline-flex items-center gap-1.5"
                          title={FLOOD_MODAL_I18N.WET.title[currentLang]}
                        >
                          <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                            <path d="M4 14.899A7 7 0 1 1 15.71 8h1.79a4.5 4.5 0 0 1 2.5 8.242" />
                            <path d="M16 14v6" />
                            <path d="M8 14v6" />
                            <path d="M12 16v6" />
                          </svg>
                          <span>{FLOOD_MODAL_I18N.WET[currentLang]}</span>
                        </span>
                      )}
                      {verdict.flood_severity.toUpperCase().trim() === 'FLOODED_SHALLOW' && (
                        <span
                          className="px-2 py-0.5 rounded border border-amber-500/80 bg-amber-950/60 text-amber-300 text-xs font-bold inline-flex items-center gap-1.5"
                          title={FLOOD_MODAL_I18N.FLOODED_SHALLOW.title[currentLang]}
                        >
                          <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                            <path d="M2 12c1.5 0 3-1 4.5-1s3 1 4.5 1 3-1 4.5-1 3 1 4.5 1 3-1 4.5-1" />
                            <path d="M2 18c1.5 0 3-1 4.5-1s3 1 4.5 1 3-1 4.5-1 3 1 4.5 1 3-1 4.5-1" />
                          </svg>
                          <span>{FLOOD_MODAL_I18N.FLOODED_SHALLOW[currentLang]}</span>
                        </span>
                      )}
                      {verdict.flood_severity.toUpperCase().trim() === 'FLOODED_DEEP' && (
                        <span
                          className="px-2 py-0.5 rounded border border-rose-500/80 bg-rose-950/60 text-rose-300 text-xs font-bold inline-flex items-center gap-1.5"
                          title={FLOOD_MODAL_I18N.FLOODED_DEEP.title[currentLang]}
                        >
                          <svg className="w-3.5 h-3.5 shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                            <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
                            <line x1="12" y1="9" x2="12" y2="13" />
                            <line x1="12" y1="17" x2="12.01" y2="17" />
                          </svg>
                          <span>{FLOOD_MODAL_I18N.FLOODED_DEEP[currentLang]}</span>
                        </span>
                      )}
                    </>
                  )}
                </>
              )}

              {isActuallyAvailable && !hasRealVerdict && analysisEnabled && (
                <span
                  className="px-2 py-0.5 rounded border border-zinc-700 bg-zinc-900/90 text-zinc-400 text-xs font-mono"
                  title={
                    currentLang === 'vi'
                      ? 'Camera hoạt động bình thường, đang chờ kết quả phân tích AI'
                      : 'Camera is online, awaiting AI traffic analysis'
                  }
                >
                  [{currentLang === 'vi' ? 'Chờ phân tích AI' : 'Awaiting AI analysis'}]
                </span>
              )}
            </div>

            {/* ROW 2: ACTION CONTROLS & VLM VERIFICATION (Issue #223 / S6-T3) */}
            {isActuallyAvailable && (
              <div className="flex flex-wrap gap-2 mt-2.5 items-center">
                {/* Tactical Monochromatic Action Button (No brackets, high contrast, SVG reticle) */}
                <button
                  type="button"
                  onClick={handleVerifyFlood}
                  disabled={isFloodVerifyDisabled({ isVerifying: isVerifyingFlood, cooldownRemaining })}
                  className={`min-h-[48px] px-3 py-1.5 rounded text-xs font-mono font-semibold tracking-wide inline-flex items-center gap-1.5 border transition-all select-none shadow-sm ${
                    isFloodVerifyDisabled({ isVerifying: isVerifyingFlood, cooldownRemaining })
                      ? 'bg-zinc-800 text-zinc-500 border-zinc-700 cursor-not-allowed opacity-70 shadow-none'
                      : 'bg-zinc-100 hover:bg-white text-zinc-950 border-zinc-200 hover:border-white active:scale-[0.98] cursor-pointer'
                  }`}
                  title={
                    cooldownRemaining > 0
                      ? (currentLang === 'vi'
                          ? `Vui lòng đợi ${cooldownRemaining}s trước khi xác minh lại`
                          : `Please wait ${cooldownRemaining}s before verifying again`)
                      : (currentLang === 'vi'
                          ? 'Xác minh tình trạng ngập nước thực địa qua mô hình VLM'
                          : 'Verify real-time flood status via VLM model')
                  }
                >
                  {/* Crisp SVG reticle / radar scan glyph ('⌖') */}
                  <svg
                    className={`w-3.5 h-3.5 shrink-0 ${isVerifyingFlood ? 'animate-spin' : ''}`}
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <circle cx="12" cy="12" r="7" />
                    <line x1="12" y1="1" x2="12" y2="5" />
                    <line x1="12" y1="19" x2="12" y2="23" />
                    <line x1="1" y1="12" x2="5" y2="12" />
                    <line x1="19" y1="12" x2="23" y2="12" />
                    <circle cx="12" cy="12" r="1.5" />
                  </svg>
                  <span>
                    {getFloodVerifyButtonText(
                      { isVerifying: isVerifyingFlood, cooldownRemaining },
                      currentLang
                    )}
                  </span>
                </button>

                {/* Secondary Tactile Action Button: Human-in-the-Loop Report Flood (Issue #248 / S7-T3) */}
                <button
                  type="button"
                  onClick={handleReportFlood}
                  disabled={isFloodReportDisabled({ isReporting: isReportingFlood, cooldownRemaining: reportCooldownRemaining })}
                  className={`min-h-[48px] px-3 py-1.5 rounded text-xs font-mono font-medium tracking-wide inline-flex items-center gap-1.5 border transition-all select-none shadow-sm ${
                    isFloodReportDisabled({ isReporting: isReportingFlood, cooldownRemaining: reportCooldownRemaining })
                      ? 'bg-zinc-900/60 text-zinc-600 border-zinc-800 cursor-not-allowed opacity-60 shadow-none'
                      : 'bg-zinc-900 hover:bg-zinc-800 text-zinc-300 hover:text-white border-zinc-700 hover:border-zinc-500 active:scale-[0.98] cursor-pointer'
                  }`}
                  title={
                    reportCooldownRemaining > 0
                      ? (currentLang === 'vi'
                          ? `Đã ghi nhận báo cáo. Vui lòng đợi ${reportCooldownRemaining}s trước khi gửi lại`
                          : `Report recorded. Please wait ${reportCooldownRemaining}s before reporting again`)
                      : (currentLang === 'vi'
                          ? 'Báo cáo thực địa ngập nước tại vị trí camera này'
                          : 'Report local street flooding at this camera location')
                  }
                >
                  <svg
                    className="w-3.5 h-3.5 shrink-0 text-zinc-400"
                    viewBox="0 0 24 24"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
                    <line x1="12" y1="9" x2="12" y2="13" />
                    <line x1="12" y1="17" x2="12.01" y2="17" />
                  </svg>
                  <span>
                    {getFloodReportButtonText(
                      { isReporting: isReportingFlood, cooldownRemaining: reportCooldownRemaining },
                      currentLang
                    )}
                  </span>
                </button>

                {/* PASSIVE REPORT FEEDBACK CHIP (Auto-dismisses in 3s, subtle monochromatic zinc) */}
                {floodReportFeedback && (
                  <span className="px-2 py-0.5 rounded border border-zinc-700 bg-zinc-900 text-zinc-300 text-xs font-mono select-none">
                    [{floodReportFeedback.text}]
                  </span>
                )}

                {/* ACTIVE CROWDSOURCED FLOOD REPORT STATUS (S8-T7) */}
                {userFloodReport && isUserReportActive(userFloodReport) && (
                  <span className="px-2 py-0.5 rounded border border-amber-500/80 bg-amber-950/60 text-amber-300 text-xs font-mono font-semibold select-none inline-flex items-center gap-1.5">
                    <span className={`w-1.5 h-1.5 rounded-full bg-amber-400 ${userFloodReport.escalated ? 'animate-ping' : ''}`} />
                    <span>
                      {userFloodReport.escalated
                        ? (currentLang === 'vi' ? USER_FLOOD_REPORT_I18N.BADGE_ESCALATED.vi : USER_FLOOD_REPORT_I18N.BADGE_ESCALATED.en)
                        : (currentLang === 'vi' ? USER_FLOOD_REPORT_I18N.BADGE_CANDIDATE.vi : USER_FLOOD_REPORT_I18N.BADGE_CANDIDATE.en)}
                      {' '}{USER_FLOOD_REPORT_I18N.REMAINING_MINUTES[currentLang](getUserReportRemainingMinutes(userFloodReport))}
                    </span>
                    {userFloodReport.status === 'CORROBORATED' && (
                      <span className="ml-1 pl-1 border-l border-amber-500/40 text-emerald-400 font-semibold">
                        {USER_FLOOD_REPORT_I18N.CAMERA_VERIFIED[currentLang](Math.round((userFloodReport.confidence ?? 0.5) * 100))}
                      </span>
                    )}
                  </span>
                )}

                {/* PASSIVE VLM VERDICT BADGE */}
                {floodVerifyResult && (
                  <span
                    className={`px-2 py-0.5 rounded border text-xs font-bold inline-flex items-center gap-1.5 ${
                      floodVerifyResult.flood_severity === 'DRY'
                        ? 'border-zinc-500/80 bg-zinc-900/60 text-zinc-200'
                        : floodVerifyResult.flood_severity === 'WET'
                        ? 'border-sky-500/80 bg-sky-950/60 text-sky-300'
                        : floodVerifyResult.flood_severity === 'FLOODED_SHALLOW'
                        ? 'border-amber-500/80 bg-amber-950/60 text-amber-300'
                        : floodVerifyResult.flood_severity === 'FLOODED_DEEP'
                        ? 'border-rose-500/80 bg-rose-950/60 text-rose-300'
                        : 'border-zinc-700 bg-zinc-900 text-zinc-400'
                    }`}
                    title={
                      floodVerifyResult.description
                        ? `${floodVerifyResult.description} (${(floodVerifyResult.confidence * 100).toFixed(0)}%)`
                        : undefined
                    }
                  >
                    <span>
                      [{currentLang === 'vi' ? FLOOD_VERIFY_I18N.BADGE_PREFIX.vi : FLOOD_VERIFY_I18N.BADGE_PREFIX.en}:{' '}
                      {FLOOD_VERIFY_I18N.SEVERITY[floodVerifyResult.flood_severity as keyof typeof FLOOD_VERIFY_I18N.SEVERITY]?.[currentLang] ||
                        floodVerifyResult.flood_severity}]
                    </span>
                    {floodVerifyResult.confidence > 0 && (
                      <span className="text-[10px] opacity-75 font-normal">
                        {(floodVerifyResult.confidence * 100).toFixed(0)}%
                      </span>
                    )}
                  </span>
                )}

                {/* PASSIVE ERROR BADGE (Auto-dismisses in 4s, subtle monochromatic zinc) */}
                {floodVerifyError && (
                  <span className="px-2 py-0.5 rounded border border-zinc-700 bg-zinc-900 text-zinc-400 text-xs font-mono select-none">
                    [{floodVerifyError}]
                  </span>
                )}
              </div>
            )}
            {floodVerifyResult?.description && (
              <div className="mt-1.5 text-xs text-zinc-400 font-mono italic">
                &ldquo;{floodVerifyResult.description}&rdquo;
              </div>
            )}

            {/* PHYSICAL HAZARD BLOCK (Issue #401, spec §6.2) — visible without
                scrolling, above the snapshot. Monochrome zinc, level in text + glyph
                + 3-segment meter, never colour alone. Replaces the legacy flood chip
                whenever a hazard resolves, so the two cannot contradict each other. */}
            {hazard && hazardLevel && hazardLabel && (
              <div
                role="status"
                aria-live="polite"
                data-hazard-level={hazardLevel}
                className={`mt-2 rounded-lg border px-3 py-2.5 select-none ${hazardStyle.container} ${
                  hazardIsStale ? 'opacity-60' : ''
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-start gap-2 min-w-0">
                    <svg
                      className="w-3.5 h-3.5 mt-0.5 shrink-0"
                      viewBox="0 0 24 24"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="2"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      aria-hidden="true"
                    >
                      {hazardLevel === 3 ? (
                        <>
                          <path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" />
                          <line x1="12" y1="9" x2="12" y2="13" />
                          <line x1="12" y1="17" x2="12.01" y2="17" />
                        </>
                      ) : (
                        <>
                          <path d="M2 12c1.5 0 3-1 4.5-1s3 1 4.5 1 3-1 4.5-1 3 1 4.5 1 3-1 4.5-1" />
                          {hazardLevel === 2 && (
                            <path d="M2 18c1.5 0 3-1 4.5-1s3 1 4.5 1 3-1 4.5-1 3 1 4.5 1 3-1 4.5-1" />
                          )}
                        </>
                      )}
                    </svg>
                    <div className="min-w-0">
                      <h3 className="text-sm font-bold leading-snug break-words">{hazardLabel}</h3>
                      {hazardAdvice && (
                        <p className="mt-0.5 text-xs leading-snug break-words">{hazardAdvice}</p>
                      )}
                      <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px]">
                        {hazardDepthText ? (
                          <>
                            <span className="font-semibold tabular-nums">{hazardDepthText}</span>
                            {hazardRefText && <span className="opacity-80">· {hazardRefText}</span>}
                            <span
                              role="img"
                              aria-label={HAZARD_I18N.METER_ARIA[currentLang](hazardDepthText)}
                              className="relative inline-block h-1.5 w-20 overflow-hidden rounded-sm border border-current"
                              title={hazardDepthText}
                            >
                              <span
                                className="absolute inset-y-0 left-0 bg-current"
                                style={{ width: `${hazardMeterPercent}%` }}
                              />
                            </span>
                          </>
                        ) : (
                          <span className="opacity-90">{HAZARD_I18N.DEPTH_UNMEASURED[currentLang]}</span>
                        )}
                        {hazardIsStale && (
                          <span className="rounded border border-current px-1 opacity-80">
                            {HAZARD_I18N.STALE[currentLang]}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>
                  <span className="sr-only">{HAZARD_I18N.LEVEL_ARIA[currentLang](hazardLevel)}</span>
                  <span className="flex shrink-0 items-center gap-1" aria-hidden="true">
                    {[1, 2, 3].map((segment) => (
                      <span
                        key={segment}
                        className={`h-1.5 w-5 rounded-sm ${
                          segment <= hazardLevel ? 'bg-current' : 'border border-current opacity-40'
                        }`}
                      />
                    ))}
                  </span>
                </div>
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={handleToggleLang}
            className="mt-0.5 flex min-h-[48px] min-w-[48px] shrink-0 items-center justify-center rounded border border-zinc-800 bg-zinc-900 px-3 font-mono text-xs font-semibold text-zinc-300 transition-colors hover:border-zinc-600 hover:text-white focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-zinc-100 cursor-pointer"
            aria-label={currentLang === 'vi' ? 'Chuyển sang tiếng Anh' : 'Switch to Vietnamese'}
            title={currentLang === 'vi' ? 'Chuyển sang tiếng Anh' : 'Switch to Vietnamese'}
            data-active-lang={currentLang}
          >
            {currentLang === 'vi' ? 'EN' : 'VI'}
          </button>
          <button
            onClick={onClose}
            className="flex min-w-[48px] min-h-[48px] items-center justify-center text-zinc-400 hover:text-white font-bold text-2xl px-2 transition-colors cursor-pointer select-none"
            aria-label={currentLang === 'vi' ? 'Đóng' : 'Close'}
          >
            ×
          </button>
        </div>

        {/* SCROLLABLE MODAL BODY (SNAPSHOT & FORECAST TIMELINE) */}
        <div className="overflow-y-auto flex-1 min-h-0">
          {/* IMAGE WRAPPER */}
          <div
            ref={imageContainerRef}
            onTouchStart={handleTouchStart}
            onTouchMove={handleTouchMove}
            onTouchEnd={handleTouchEnd}
            className={`relative w-full aspect-video bg-black flex items-center justify-center overflow-hidden ${
              zoomScale > 1 ? 'touch-none' : ''
            }`}
          >
          {/* Overlay Navigation Buttons (< and >) */}
          {(hasPrevCamera || hasNextCamera) && (
            <>
              {/* Previous camera button */}
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onPrevCamera?.();
                }}
                disabled={!hasPrevCamera}
                className={`absolute left-3 top-1/2 -translate-y-1/2 z-20 w-12 h-12 min-w-[48px] min-h-[48px] rounded-full bg-zinc-950/80 hover:bg-zinc-900 border border-zinc-700/80 text-white flex items-center justify-center shadow-2xl backdrop-blur-md transition-all active:scale-90 ${
                  !hasPrevCamera
                    ? 'opacity-20 pointer-events-none'
                    : 'opacity-85 hover:opacity-100 hover:border-zinc-400 cursor-pointer'
                }`}
                aria-label={currentLang === 'vi' ? 'Camera trước (Mũi tên trái)' : 'Previous camera (Left arrow)'}
                title={currentLang === 'vi' ? 'Camera trước (Mũi tên trái)' : 'Previous camera (Left arrow)'}
              >
                <svg className="w-5 h-5 sm:w-6 sm:h-6 text-white" fill="none" stroke="currentColor" strokeWidth="2.5" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M15 19l-7-7 7-7" />
                </svg>
              </button>

              {/* Next camera button */}
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  onNextCamera?.();
                }}
                disabled={!hasNextCamera}
                className={`absolute right-3 top-1/2 -translate-y-1/2 z-20 w-12 h-12 min-w-[48px] min-h-[48px] rounded-full bg-zinc-950/80 hover:bg-zinc-900 border border-zinc-700/80 text-white flex items-center justify-center shadow-2xl backdrop-blur-md transition-all active:scale-90 ${
                  !hasNextCamera
                    ? 'opacity-20 pointer-events-none'
                    : 'opacity-85 hover:opacity-100 hover:border-zinc-400 cursor-pointer'
                }`}
                aria-label={currentLang === 'vi' ? 'Camera kế tiếp (Mũi tên phải)' : 'Next camera (Right arrow)'}
                title={currentLang === 'vi' ? 'Camera kế tiếp (Mũi tên phải)' : 'Next camera (Right arrow)'}
              >
                <svg className="w-5 h-5 sm:w-6 sm:h-6 text-white" fill="none" stroke="currentColor" strokeWidth="2.5" viewBox="0 0 24 24" aria-hidden="true">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M9 5l7 7-7 7" />
                </svg>
              </button>
            </>
          )}
          {camera.isGhost ? (
            <div className="text-center p-6 space-y-2">
              <div className="text-amber-400 font-bold text-sm">
                {currentLang === 'vi' ? 'MẤT TÍN HIỆU CAMERA THỰC ĐỊA' : 'FIELD CAMERA SIGNAL LOST'}
              </div>
              <div className="text-zinc-500 text-xs max-w-md">
                {currentLang === 'vi'
                  ? 'Cổng thông tin trả về ảnh giữ chỗ (Image Not Available). Máy chủ đã tự động đánh dấu để tránh tải dữ liệu vô ích.'
                  : 'Upstream portal returned a placeholder image (Image Not Available). The server has marked this camera to avoid wasteful requests.'}
              </div>
            </div>
          ) : !camera.isOnline ? (
            <div className="text-center p-6 space-y-2">
              <div className="text-zinc-400 font-bold text-sm">
                {currentLang === 'vi' ? 'CAMERA ĐANG BẢO TRÌ HOẶC MẤT KẾT NỐI' : 'CAMERA MAINTENANCE OR OFFLINE'}
              </div>
              <div className="text-zinc-600 text-xs">
                {currentLang === 'vi'
                  ? 'Không thể kết nối đến camera tại vị trí này.'
                  : 'Cannot connect to the camera at this location.'}
              </div>
            </div>
          ) : imgError ? (
            <div className="text-center p-6 space-y-3">
              <div className="text-red-400 font-bold text-sm">
                {currentLang === 'vi' ? 'KHÔNG THỂ TẢI HÌNH ẢNH SNAPSHOT' : 'UNABLE TO LOAD SNAPSHOT IMAGE'}
              </div>
              <div className="text-zinc-500 text-xs max-w-md">
                {currentLang === 'vi'
                  ? 'Máy chủ proxy báo lỗi 502/503 hoặc mất kết nối tạm thời tới camera.'
                  : 'Proxy server reported 502/503 error or temporary connection timeout to camera.'}
              </div>
              <div>
                <button
                  onClick={handleRefresh}
                  className="px-3 py-1.5 bg-zinc-900 hover:bg-zinc-800 text-zinc-300 hover:text-white border border-zinc-700 hover:border-zinc-500 rounded text-xs font-mono transition-colors"
                >
                  {currentLang === 'vi' ? '↻ THỬ LẠI KẾT NỐI' : '↻ RETRY CONNECTION'}
                </button>
              </div>
            </div>
          ) : (
            (() => {
              const liveSrc = `${getApiUrl(API_ENDPOINTS.SNAPSHOT(camera.id))}?t=${fetchTimestamp}`;
              const baselineSrc = baselineSnapshot
                ? getApiUrl(
                    baselineSnapshot.raw_url ||
                      `${API_ENDPOINTS.ARCHIVER_RAW}?key=${encodeURIComponent(baselineSnapshot.key)}`
                  )
                : null;
              const transformStyle = {
                transform: `translate3d(${panOffset.x}px, ${panOffset.y}px, 0) scale(${zoomScale})`,
              };

              return (
                <>
                  {compareMode === 'baseline' && baselineSrc ? (
                    <img
                      src={baselineSrc}
                      onClick={handleToggleTapZoom}
                      style={transformStyle}
                      className="w-full h-full object-contain transition-transform duration-150 cursor-zoom-in select-none"
                      alt="Archived Baseline Snapshot"
                    />
                  ) : compareMode === 'split' && baselineSrc ? (
                    <div
                      className="relative w-full h-full overflow-hidden select-none"
                      style={transformStyle}
                    >
                      <img
                        key={fetchTimestamp}
                        src={liveSrc}
                        onClick={handleToggleTapZoom}
                        className="w-full h-full object-contain cursor-zoom-in"
                        alt="Live Snapshot"
                        onError={handleImageError}
                      />
                      <div
                        className="absolute inset-0 overflow-hidden pointer-events-none"
                        style={{ clipPath: `inset(0 ${100 - splitPercent}% 0 0)` }}
                      >
                        <img
                          src={baselineSrc}
                          className="w-full h-full object-contain"
                          alt="Archived Baseline Snapshot"
                        />
                      </div>
                      <div
                        className="absolute top-0 bottom-0 w-0.5 bg-cyan-400 pointer-events-none z-10"
                        style={{ left: `${splitPercent}%` }}
                        aria-hidden="true"
                      />
                    </div>
                  ) : (
                    <img
                      key={fetchTimestamp}
                      src={liveSrc}
                      onClick={handleToggleTapZoom}
                      style={transformStyle}
                      className="w-full h-full object-contain transition-transform duration-150 cursor-zoom-in select-none"
                      alt="Live Snapshot"
                      onError={handleImageError}
                    />
                  )}

                  {/* ZOOM CONTROLS OVERLAY (>=48px touch target) */}
                  <div className="absolute bottom-2.5 right-2.5 z-20 flex items-center gap-1.5">
                    {zoomScale > 1 && (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          handleResetZoom();
                        }}
                        aria-label={CAMERA_ZOOM_I18N.ZOOM_RESET[currentLang]}
                        className="min-h-[48px] min-w-[48px] px-3 rounded-lg bg-zinc-950/85 hover:bg-zinc-900 border border-zinc-700 text-xs font-mono text-zinc-200 cursor-pointer backdrop-blur-md"
                      >
                        {CAMERA_ZOOM_I18N.ZOOM_RESET[currentLang]}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleToggleTapZoom();
                      }}
                      aria-label={CAMERA_ZOOM_I18N.ZOOM_IN[currentLang]}
                      data-zoom-scale={zoomScale}
                      className="min-h-[48px] min-w-[48px] px-3 rounded-lg bg-zinc-950/85 hover:bg-zinc-900 border border-zinc-700 text-xs font-mono font-semibold text-cyan-300 cursor-pointer backdrop-blur-md"
                    >
                      {zoomScale}x
                    </button>
                  </div>
                </>
              );
            })()
          )}
        </div>

        {/* TIME-LAPSE COMPARE BAR (Issue #580) */}
        {isActuallyAvailable && (
          <div className="px-3 sm:px-4 py-2 bg-zinc-950 border-t border-zinc-850 flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={() => setCompareMode('live')}
                className={`min-h-[48px] min-w-[48px] px-3 rounded-lg border font-medium transition-colors cursor-pointer ${
                  compareMode === 'live'
                    ? 'bg-zinc-800 border-cyan-500 text-cyan-300'
                    : 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-zinc-200'
                }`}
              >
                {CAMERA_ZOOM_I18N.COMPARE_LIVE[currentLang]}
              </button>
              <button
                type="button"
                disabled={!baselineSnapshot}
                onClick={() => setCompareMode('baseline')}
                className={`min-h-[48px] min-w-[48px] px-3 rounded-lg border font-medium transition-colors ${
                  !baselineSnapshot
                    ? 'bg-zinc-900/50 border-zinc-800/60 text-zinc-600 cursor-not-allowed'
                    : compareMode === 'baseline'
                      ? 'bg-zinc-800 border-cyan-500 text-cyan-300 cursor-pointer'
                      : 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-zinc-200 cursor-pointer'
                }`}
              >
                {CAMERA_ZOOM_I18N.COMPARE_BASELINE[currentLang]}
              </button>
              <button
                type="button"
                disabled={!baselineSnapshot}
                onClick={() => setCompareMode('split')}
                className={`min-h-[48px] min-w-[48px] px-3 rounded-lg border font-medium transition-colors ${
                  !baselineSnapshot
                    ? 'bg-zinc-900/50 border-zinc-800/60 text-zinc-600 cursor-not-allowed'
                    : compareMode === 'split'
                      ? 'bg-zinc-800 border-cyan-500 text-cyan-300 cursor-pointer'
                      : 'bg-zinc-900 border-zinc-800 text-zinc-400 hover:text-zinc-200 cursor-pointer'
                }`}
              >
                {CAMERA_ZOOM_I18N.COMPARE_SPLIT[currentLang]}
              </button>
            </div>

            {compareMode === 'split' && baselineSnapshot ? (
              <div className="flex items-center gap-2 min-w-[140px] flex-1 max-w-xs">
                <input
                  type="range"
                  min={10}
                  max={90}
                  value={splitPercent}
                  onChange={e => setSplitPercent(Number(e.target.value))}
                  aria-label={CAMERA_ZOOM_I18N.SPLIT_SLIDER_LABEL[currentLang]}
                  className="w-full accent-cyan-400 cursor-pointer min-h-[44px]"
                />
              </div>
            ) : !baselineSnapshot ? (
              <span className="text-[11px] text-zinc-500">
                {CAMERA_ZOOM_I18N.BASELINE_UNAVAILABLE[currentLang]}
              </span>
            ) : null}
          </div>
        )}

        {/* SHORT-HORIZON FORECAST TIMELINE (S10-T6 / Issue #377 / ADR-012 §D5; gated by Issue #608 P0) */}
        {FEATURE_FLAGS.ENABLE_FORECAST && isActuallyAvailable && (
          <div className="p-3 sm:p-4 bg-zinc-950 border-t border-zinc-850">
            <ForecastTimeline
              cameraId={camera.id}
              lang={currentLang}
              isVisible={true}
            />
          </div>
        )}
      </div>

        {/* FOOTER */}
        <div className="px-4 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom,0px))] bg-zinc-900 border-t border-zinc-800 flex justify-between items-center text-xs">
          <div className="flex items-center gap-3 text-zinc-500">
            <span>
              {currentLang === 'vi' ? 'TỌA ĐỘ:' : 'COORDINATES:'} {camera.latitude?.toFixed(5)}, {camera.longitude?.toFixed(5)}
            </span>
            {isActuallyAvailable && (
              <span className="hidden sm:inline text-zinc-500">
                • {currentLang === 'vi' ? 'TỰ ĐỘNG LÀM MỚI:' : 'AUTO REFRESH:'} {15 - elapsedSeconds}s
              </span>
            )}
          </div>
          <button 
            type="button"
            onClick={onTogglePin}
            title={!isPinned && pinCapReached ? (currentLang === 'vi' ? 'Đã đạt giới hạn ghim (tối đa 12 camera)' : 'Pin limit reached (maximum 12 cameras)') : undefined}
            className={`min-h-[48px] min-w-[48px] px-4 py-2 border rounded transition font-mono font-semibold text-xs inline-flex items-center justify-center cursor-pointer select-none ${
              isPinned
                ? 'bg-zinc-200 text-black border-white hover:bg-white'
                : pinCapReached
                ? 'bg-amber-950/80 hover:bg-amber-900 border-amber-700 text-amber-200 cursor-not-allowed'
                : 'bg-zinc-800 hover:bg-zinc-700 border-zinc-600 text-white'
            }`}
          >
            {isPinned
              ? currentLang === 'vi'
                ? '[- BỎ GHIM]'
                : '[- UNPIN]'
              : pinCapReached
              ? currentLang === 'vi'
                ? '[12/12 ĐẦY]'
                : '[12/12 FULL]'
              : currentLang === 'vi'
              ? '[+ GHIM THEO DÕI]'
              : '[+ PIN TO DOCK]'}
          </button>
        </div>

      </div>
    </div>
  );
}
