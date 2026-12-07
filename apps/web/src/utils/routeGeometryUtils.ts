/**
 * Pure geometry and traffic/flood segmentation helpers for path-finding route lines.
 * Zero Leaflet DOM imports so node --test executes deterministically in isolation.
 */

export type LatLngTuple = [number, number];

export interface RouteCheckpointSignal {
  lat: number;
  lng: number;
  severity?: string;
  flood_severity?: string;
  stale?: boolean;
}

export interface ColoredRouteSegment {
  coords: LatLngTuple[];
  color: string;
  statusRank: number;
}

export interface DirectionalChevron {
  lat: number;
  lng: number;
  bearingDeg: number;
}

export const SEGMENT_COLORS = Object.freeze({
  DANGER: '#ef4444',   // CONGESTED / FLOODED_DEEP
  CAUTION: '#eab308',  // HEAVY / MODERATE / FLOODED_SHALLOW
  CLEAR: '#22c55e',    // CLEAR
  UNKNOWN: '#52525b',  // Unverified / offline gap on dark monochrome tiles
});

const EARTH_RADIUS_M = 6_371_000;

export function haversineMeters(a: LatLngTuple, b: LatLngTuple): number {
  const phi1 = (a[0] * Math.PI) / 180;
  const phi2 = (b[0] * Math.PI) / 180;
  const dPhi = ((b[0] - a[0]) * Math.PI) / 180;
  const dLambda = ((b[1] - a[1]) * Math.PI) / 180;
  const sinHalfPhi = Math.sin(dPhi / 2);
  const sinHalfLambda = Math.sin(dLambda / 2);
  const h =
    sinHalfPhi * sinHalfPhi +
    Math.cos(phi1) * Math.cos(phi2) * sinHalfLambda * sinHalfLambda;
  return 2 * EARTH_RADIUS_M * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function computeBearingDegrees(from: LatLngTuple, to: LatLngTuple): number {
  const lat1 = (from[0] * Math.PI) / 180;
  const lat2 = (to[0] * Math.PI) / 180;
  const dLon = ((to[1] - from[1]) * Math.PI) / 180;
  const y = Math.sin(dLon) * Math.cos(lat2);
  const x =
    Math.cos(lat1) * Math.sin(lat2) -
    Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLon);
  const deg = (Math.atan2(y, x) * 180) / Math.PI;
  return (deg + 360) % 360;
}

function classifySignal(signal: RouteCheckpointSignal): { rank: number; color: string } {
  if (signal.stale) {
    return { rank: 0, color: SEGMENT_COLORS.UNKNOWN };
  }
  const flood = (signal.flood_severity || '').toUpperCase().trim();
  const traffic = (signal.severity || '').toUpperCase().trim();

  if (flood === 'FLOODED_DEEP' || traffic === 'CONGESTED') {
    return { rank: 3, color: SEGMENT_COLORS.DANGER };
  }
  if (
    flood === 'FLOODED_SHALLOW' ||
    traffic === 'HEAVY' ||
    traffic === 'MODERATE'
  ) {
    return { rank: 2, color: SEGMENT_COLORS.CAUTION };
  }
  if (traffic === 'CLEAR') {
    return { rank: 1, color: SEGMENT_COLORS.CLEAR };
  }
  return { rank: 0, color: SEGMENT_COLORS.UNKNOWN };
}

interface ProjectedPoint {
  fractionIndex: number;
  point: LatLngTuple;
  distMeters: number;
  rank: number;
  color: string;
}

function buildCumulativeDistances(coords: LatLngTuple[]): number[] {
  const cum: number[] = [0];
  for (let i = 1; i < coords.length; i++) {
    cum.push(cum[i - 1] + haversineMeters(coords[i - 1], coords[i]));
  }
  return cum;
}

function projectPointOntoPolyline(
  target: LatLngTuple,
  coords: LatLngTuple[],
  cumDist: number[]
): { fractionIndex: number; point: LatLngTuple; distMeters: number; perpMeters: number } {
  let bestFraction = 0;
  let bestPoint: LatLngTuple = coords[0];
  let bestDistMeters = 0;
  let bestPerpMeters = Number.POSITIVE_INFINITY;

  for (let i = 0; i < coords.length - 1; i++) {
    const a = coords[i];
    const b = coords[i + 1];
    const cosLat = Math.cos((((a[0] + b[0]) * 0.5) * Math.PI) / 180);
    const dx = (b[1] - a[1]) * cosLat;
    const dy = b[0] - a[0];
    const lenSq = dx * dx + dy * dy;

    let t = 0;
    if (lenSq > 0) {
      const px = (target[1] - a[1]) * cosLat;
      const py = target[0] - a[0];
      t = Math.max(0, Math.min(1, (px * dx + py * dy) / lenSq));
    }

    const proj: LatLngTuple = [
      a[0] + t * (b[0] - a[0]),
      a[1] + t * (b[1] - a[1]),
    ];
    const perp = haversineMeters(target, proj);
    if (perp < bestPerpMeters) {
      bestPerpMeters = perp;
      bestFraction = i + t;
      bestPoint = proj;
      const segLen = cumDist[i + 1] - cumDist[i];
      bestDistMeters = cumDist[i] + t * segLen;
    }
  }

  return {
    fractionIndex: bestFraction,
    point: bestPoint,
    distMeters: bestDistMeters,
    perpMeters: bestPerpMeters,
  };
}

function slicePolylineBetween(
  coords: LatLngTuple[],
  startFrac: number,
  startPoint: LatLngTuple,
  endFrac: number,
  endPoint: LatLngTuple
): LatLngTuple[] {
  const slice: LatLngTuple[] = [startPoint];
  const firstVertex = Math.floor(startFrac) + 1;
  const lastVertex = Math.ceil(endFrac) - 1;

  for (let v = firstVertex; v <= lastVertex; v++) {
    if (v > 0 && v < coords.length) {
      const prev = slice[slice.length - 1];
      if (haversineMeters(prev, coords[v]) > 1) {
        slice.push(coords[v]);
      }
    }
  }

  const last = slice[slice.length - 1];
  if (haversineMeters(last, endPoint) > 1) {
    slice.push(endPoint);
  }
  return slice;
}

/**
 * Splits a route polyline into continuous colored segments matching checkpoint camera telemetry.
 */
export function buildColoredRouteSegments(
  coords: LatLngTuple[],
  checkpoints: RouteCheckpointSignal[],
  fallbackColor: string = SEGMENT_COLORS.UNKNOWN
): ColoredRouteSegment[] {
  if (coords.length < 2) return [];

  const cumDist = buildCumulativeDistances(coords);
  const totalDist = cumDist[cumDist.length - 1];
  if (totalDist <= 0) return [];

  const projected: ProjectedPoint[] = checkpoints
    .map((cp) => {
      const cls = classifySignal(cp);
      const proj = projectPointOntoPolyline([cp.lat, cp.lng], coords, cumDist);
      return {
        fractionIndex: proj.fractionIndex,
        point: proj.point,
        distMeters: proj.distMeters,
        rank: cls.rank,
        color: cls.color,
      };
    })
    .sort((a, b) => a.distMeters - b.distMeters);

  // De-duplicate checkpoints projecting to nearly identical spots (< 40m apart), preserving worse hazard
  const nodes: ProjectedPoint[] = [];
  for (const p of projected) {
    const prev = nodes[nodes.length - 1];
    if (prev && Math.abs(p.distMeters - prev.distMeters) < 40) {
      if (p.rank > prev.rank) {
        nodes[nodes.length - 1] = p;
      }
    } else {
      nodes.push(p);
    }
  }

  if (nodes.length === 0) {
    return [{ coords, color: fallbackColor, statusRank: 0 }];
  }

  const rawSegments: ColoredRouteSegment[] = [];

  // 1. Leading stretch (start -> first camera projection)
  if (nodes[0].distMeters > 15) {
    const leadCoords = slicePolylineBetween(
      coords,
      0,
      coords[0],
      nodes[0].fractionIndex,
      nodes[0].point
    );
    if (leadCoords.length >= 2) {
      rawSegments.push({
        coords: leadCoords,
        color: nodes[0].color,
        statusRank: nodes[0].rank,
      });
    }
  }

  // 2. Intermediate stretches between adjacent camera projections
  for (let i = 0; i < nodes.length - 1; i++) {
    const left = nodes[i];
    const right = nodes[i + 1];
    const segCoords = slicePolylineBetween(
      coords,
      left.fractionIndex,
      left.point,
      right.fractionIndex,
      right.point
    );
    if (segCoords.length < 2) continue;

    // Prioritize higher hazard severity if either side is observed congested/flooded;
    // avoid false green over >900m completely unverified stretches.
    let chosenRank = left.rank;
    let chosenColor = left.color;
    const spanMeters = right.distMeters - left.distMeters;
    if (right.rank > left.rank) {
      chosenRank = right.rank;
      chosenColor = right.color;
    } else if (left.rank === 0 && right.rank === 0) {
      chosenRank = 0;
      chosenColor = SEGMENT_COLORS.UNKNOWN;
    } else if ((left.rank === 0 || right.rank === 0) && spanMeters > 900 && Math.max(left.rank, right.rank) <= 1) {
      chosenRank = 0;
      chosenColor = SEGMENT_COLORS.UNKNOWN;
    }

    rawSegments.push({
      coords: segCoords,
      color: chosenColor,
      statusRank: chosenRank,
    });
  }

  // 3. Trailing stretch (last camera projection -> route end)
  const tailNode = nodes[nodes.length - 1];
  if (totalDist - tailNode.distMeters > 15) {
    const tailCoords = slicePolylineBetween(
      coords,
      tailNode.fractionIndex,
      tailNode.point,
      coords.length - 1,
      coords[coords.length - 1]
    );
    if (tailCoords.length >= 2) {
      rawSegments.push({
        coords: tailCoords,
        color: tailNode.color,
        statusRank: tailNode.rank,
      });
    }
  }

  if (rawSegments.length === 0) {
    return [{ coords, color: nodes[0].color || fallbackColor, statusRank: nodes[0].rank }];
  }

  // Merge adjacent segments that share the same color for clean polyline rendering
  const merged: ColoredRouteSegment[] = [];
  for (const seg of rawSegments) {
    const prev = merged[merged.length - 1];
    if (prev && prev.color === seg.color) {
      prev.coords = [...prev.coords, ...seg.coords.slice(1)];
    } else {
      merged.push({ ...seg, coords: [...seg.coords] });
    }
  }
  return merged;
}

/**
 * Samples evenly spaced directional chevron positions along a route, skipping endpoint zones.
 */
export function sampleDirectionalChevrons(
  coords: LatLngTuple[],
  spacingMeters = 800
): DirectionalChevron[] {
  if (coords.length < 2 || spacingMeters <= 0) return [];

  const cumDist = buildCumulativeDistances(coords);
  const totalDist = cumDist[cumDist.length - 1];
  const minMargin = Math.min(250, totalDist * 0.15);

  if (totalDist < minMargin * 2 + 120) return [];

  const chevrons: DirectionalChevron[] = [];
  let nextTarget = Math.max(minMargin, spacingMeters * 0.5);

  for (let i = 0; i < coords.length - 1 && nextTarget <= totalDist - minMargin; i++) {
    const d0 = cumDist[i];
    const d1 = cumDist[i + 1];
    const segLen = d1 - d0;
    if (segLen <= 0) continue;

    while (nextTarget <= d1 && nextTarget <= totalDist - minMargin) {
      const t = (nextTarget - d0) / segLen;
      const lat = coords[i][0] + t * (coords[i + 1][0] - coords[i][0]);
      const lng = coords[i][1] + t * (coords[i + 1][1] - coords[i][1]);
      const bearingDeg = computeBearingDegrees(coords[i], coords[i + 1]);
      chevrons.push({ lat, lng, bearingDeg });
      nextTarget += spacingMeters;
    }
  }

  return chevrons;
}

/**
 * Computes the balanced arc-length midpoint of a route polyline.
 */
export function getRouteMidpoint(coords: LatLngTuple[]): LatLngTuple | null {
  if (coords.length === 0) return null;
  if (coords.length === 1) return coords[0];

  const cumDist = buildCumulativeDistances(coords);
  const totalDist = cumDist[cumDist.length - 1];
  if (totalDist <= 0) return coords[Math.floor(coords.length / 2)];

  const half = totalDist * 0.5;
  for (let i = 0; i < coords.length - 1; i++) {
    if (cumDist[i + 1] >= half) {
      const segLen = cumDist[i + 1] - cumDist[i];
      const t = segLen > 0 ? (half - cumDist[i]) / segLen : 0;
      return [
        coords[i][0] + t * (coords[i + 1][0] - coords[i][0]),
        coords[i][1] + t * (coords[i + 1][1] - coords[i][1]),
      ];
    }
  }
  return coords[coords.length - 1];
}

/**
 * Parses concise start and end waypoint labels from descriptions like "Quận 1 - Sân bay Tân Sơn Nhất".
 */
export function parseEndpointsFromDescription(description?: string): {
  startLabel: string;
  endLabel: string;
} {
  if (!description || !description.trim()) {
    return { startLabel: 'A', endLabel: 'B' };
  }
  const parts = description
    .split(/\s+-\s+/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length >= 2) {
    return {
      startLabel: parts[0],
      endLabel: parts[parts.length - 1],
    };
  }
  return {
    startLabel: parts[0] || 'A',
    endLabel: 'B',
  };
}
