import { escapeHtml, getSeverityLabel } from './trafficUtils.ts';

export interface HotsetCameraStatus {
  camera_id: string;
  severity: string;
  confidence: number;
  source: string;
  observed_at: string;
  stale: boolean;
}

export interface HotsetStatusResponse {
  total: number;
  updated_at: string;
  cameras: HotsetCameraStatus[];
}

/**
 * Arterial Hot Set Traffic Severity Colors (Issue #251 / Issue #608 P3)
 */
export const SATURATION_COLORS = Object.freeze({
  CLEAR: '#10b981',
  MODERATE: '#f59e0b',
  CONGESTED: '#ef4444',
});

export const DEFAULT_MARKER_COLORS = Object.freeze({
  ONLINE: '#ffffff',
  OFFLINE: '#52525b',
});

/**
 * Maps canonical traffic severity to marker design color.
 */
export function getSeverityColor(severity: string): string {
  const sev = (severity || '').toUpperCase();
  if (sev === 'CLEAR') return SATURATION_COLORS.CLEAR;
  if (sev === 'MODERATE') return SATURATION_COLORS.MODERATE;
  if (sev === 'HEAVY' || sev === 'CONGESTED') return SATURATION_COLORS.CONGESTED;
  return DEFAULT_MARKER_COLORS.ONLINE;
}

/**
 * Checks whether severity indicates heavy or congested arterial traffic.
 */
export function isHotsetCongestedSeverity(severity: string): boolean {
  const sev = (severity || '').toUpperCase();
  return sev === 'HEAVY' || sev === 'CONGESTED';
}

/**
 * Validates whether a Hot Set camera status has fresh, non-UNKNOWN traffic analysis.
 */
export function isHotsetStatusValid(status?: HotsetCameraStatus | null): boolean {
  if (!status) return false;
  if (status.stale) return false;
  if (!status.severity) return false;
  const sev = status.severity.toUpperCase();
  if (sev === 'UNKNOWN' || sev === '') return false;
  return true;
}

export interface HotsetMarkerStyle {
  isHotset: boolean;
  fillColor: string;
  isCongested: boolean;
  isStale: boolean;
}

/**
 * Resolves marker style for a camera given optional Hot Set status and online state.
 */
export function getHotsetMarkerStyle(
  status?: HotsetCameraStatus | null,
  isOnline: boolean = true
): HotsetMarkerStyle {
  if (!status) {
    return {
      isHotset: false,
      fillColor: isOnline ? DEFAULT_MARKER_COLORS.ONLINE : DEFAULT_MARKER_COLORS.OFFLINE,
      isCongested: false,
      isStale: false,
    };
  }

  const isStale = Boolean(status.stale);
  const isValid = isHotsetStatusValid(status);

  // Trust & safety: Only fresh, valid, non-UNKNOWN verdicts qualify for arterial coloring.
  // Stale or unanalyzed (UNKNOWN) cameras gracefully fall back to neutral online/offline marker colors.
  const fillColor = isValid
    ? getSeverityColor(status.severity)
    : (isOnline ? DEFAULT_MARKER_COLORS.ONLINE : DEFAULT_MARKER_COLORS.OFFLINE);

  // Stale or unknown markers suppress pulsing animation for trust & safety
  const isCongested = isValid && isHotsetCongestedSeverity(status.severity);

  return {
    isHotset: true,
    fillColor,
    isCongested,
    isStale,
  };
}

/**
 * Formats Hot Set traffic severity for map tooltips without emojis.
 * Omits stats when camera has UNKNOWN / unanalyzed severity.
 */
export function buildHotsetTooltipSection(
  status: HotsetCameraStatus,
  lang: 'vi' | 'en' = 'vi'
): string {
  const isUnknown = !status.severity || status.severity.toUpperCase() === 'UNKNOWN';
  if (status.stale || isUnknown) {
    return '';
  }

  const label = escapeHtml(getSeverityLabel(status.severity, lang));
  if (lang === 'vi') {
    return `<br><span style="color:#e4e4e7; font-family:monospace; font-size:10px;">Giao thông: <b>${label}</b></span>`;
  }
  return `<br><span style="color:#e4e4e7; font-family:monospace; font-size:10px;">Traffic: <b>${label}</b></span>`;
}

/**
 * Converts raw HotsetStatusResponse into a Map keyed by camera_id.
 */
export function parseHotsetStatusMap(
  data?: HotsetStatusResponse | null
): Map<string, HotsetCameraStatus> {
  const map = new Map<string, HotsetCameraStatus>();
  if (!data || !Array.isArray(data.cameras)) {
    return map;
  }

  data.cameras.forEach((cam) => {
    if (cam && cam.camera_id) {
      map.set(cam.camera_id, cam);
    }
  });

  return map;
}

/**
 * Pure fetcher function for hotset status endpoint.
 * Isolated from React state for testing and headless execution.
 */
export async function fetchHotsetStatus(
  url: string,
  customFetch: typeof fetch = fetch,
  signal?: AbortSignal
): Promise<{
  hotsetStatus: Map<string, HotsetCameraStatus>;
  total: number;
  updatedAt: string | null;
  error: string | null;
}> {
  try {
    const res = await customFetch(url, {
      signal,
    });

    if (!res.ok) {
      return {
        hotsetStatus: new Map(),
        total: 0,
        updatedAt: null,
        error: `HTTP error ${res.status}`,
      };
    }

    const data: HotsetStatusResponse = await res.json();
    const map = parseHotsetStatusMap(data);

    return {
      hotsetStatus: map,
      total: data?.total ?? map.size,
      updatedAt: data?.updated_at ?? null,
      error: null,
    };
  } catch (err: unknown) {
    if (err instanceof Error && err.name === 'AbortError') {
      return {
        hotsetStatus: new Map(),
        total: 0,
        updatedAt: null,
        error: null,
      };
    }
    const message = err instanceof Error ? err.message : 'Unknown error';
    return {
      hotsetStatus: new Map(),
      total: 0,
      updatedAt: null,
      error: message,
    };
  }
}
