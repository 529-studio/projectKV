'use client';

import { useEffect, useRef } from 'react';
import L from 'leaflet';
import type { CorridorRouteResponse, CorridorCameraPointProperties } from '../types/corridor.ts';
import { escapeHtml, type TrafficVerdict } from '../utils/trafficUtils';
import {
  SEGMENT_COLORS,
  buildColoredRouteSegments,
  getRouteMidpoint,
  parseEndpointsFromDescription,
  sampleDirectionalChevrons,
  type LatLngTuple,
  type RouteCheckpointSignal,
} from '../utils/routeGeometryUtils';

interface CorridorRouteLayerProps {
  map: L.Map | null;
  routeData: CorridorRouteResponse | null;
  multiPrimaryRoutes?: CorridorRouteResponse[];
  alternateRoutes?: CorridorRouteResponse[];
  verdicts?: Map<string, TrafficVerdict>;
  floodVerdicts?: Map<string, TrafficVerdict>;
  onRouteSelect?: () => void;
  onCameraClick?: (camId: string) => void;
  lang?: 'vi' | 'en';
  showPolyline?: boolean;
}

function getZoomStrokeWeights(zoom: number): { casing: number; core: number } {
  if (zoom <= 11) return { casing: 7, core: 3.5 };
  if (zoom <= 13) return { casing: 9, core: 4.5 };
  return { casing: 11, core: 5.5 };
}

function extractLineCoords(route: CorridorRouteResponse): LatLngTuple[] {
  const line = route.geojson?.features?.find((f) => f.geometry?.type === 'LineString');
  if (!line || line.geometry.type !== 'LineString') return [];
  return (line.geometry.coordinates as [number, number][]).map(
    ([lon, lat]) => [lat, lon] as LatLngTuple
  );
}

function extractCheckpoints(
  route: CorridorRouteResponse,
  verdicts?: Map<string, TrafficVerdict>,
  floodVerdicts?: Map<string, TrafficVerdict>
): RouteCheckpointSignal[] {
  const features = route.geojson?.features || [];
  const signals: RouteCheckpointSignal[] = [];

  for (const feature of features) {
    if (feature.geometry?.type !== 'Point') continue;
    const [lon, lat] = feature.geometry.coordinates as [number, number];
    const props = (feature.properties || {}) as CorridorCameraPointProperties;
    const camId = props.camera_id;
    const liveTraffic = camId ? verdicts?.get(camId) : undefined;
    const liveFlood = camId ? floodVerdicts?.get(camId) : undefined;

    signals.push({
      lat,
      lng: lon,
      severity: liveTraffic?.severity || props.severity,
      flood_severity: liveFlood?.flood_severity || props.flood_severity,
      stale:
        liveTraffic || liveFlood
          ? false
          : props.stale,
    });
  }

  return signals;
}

function buildRouteTooltipHtml(route: CorridorRouteResponse, lang: 'vi' | 'en', isAlternate = false): string {
  const { summary } = route;
  const estMinutes = Math.round(summary.estimated_seconds / 60);
  const freeFlowMinutes = Math.round(summary.free_flow_seconds / 60);
  const delayMinutes = Math.round(summary.delay_seconds / 60);
  const tag = isAlternate
    ? `<div class="text-[10px] uppercase tracking-wider text-zinc-400 mb-0.5">${
        lang === 'vi' ? 'Lộ trình thay thế gợi ý' : 'Suggested alternate detour'
      }</div>`
    : '';

  return `
    <div class="font-mono text-xs text-white bg-zinc-950 p-2 rounded border border-zinc-800 shadow-xl min-w-[200px]">
      ${tag}
      <div class="font-bold text-sm tracking-wide mb-0.5 text-zinc-100">${escapeHtml(summary.display_name || '')}</div>
      <div class="text-[11px] text-zinc-400 mb-1.5">${escapeHtml(summary.description || '')}</div>
      <div class="flex items-center justify-between text-[11px] mb-1">
        <span class="text-zinc-400">${lang === 'vi' ? 'Độ dài:' : 'Length:'}</span>
        <span class="font-semibold text-zinc-200">${summary.length_km.toFixed(1)} km</span>
      </div>
      <div class="flex items-center justify-between text-[11px]">
        <span class="text-zinc-400">${lang === 'vi' ? 'Dự kiến:' : 'Est. time:'}</span>
        <span class="font-semibold text-zinc-200">${estMinutes} ${lang === 'vi' ? 'phút' : 'min'} (${freeFlowMinutes}m std)</span>
      </div>
      ${
        delayMinutes > 0
          ? `<div class="flex items-center justify-between text-[11px] mt-1 text-amber-400">
              <span>${lang === 'vi' ? 'Chậm trễ:' : 'Delay:'}</span>
              <span class="font-bold">+${delayMinutes} ${lang === 'vi' ? 'phút' : 'min'}</span>
            </div>`
          : ''
      }
    </div>
  `;
}

export default function CorridorRouteLayer({
  map,
  routeData,
  multiPrimaryRoutes,
  alternateRoutes,
  verdicts,
  floodVerdicts,
  onRouteSelect,
  lang = 'vi',
  showPolyline = true,
}: CorridorRouteLayerProps) {
  const routeLayerRef = useRef<L.LayerGroup | null>(null);
  const waypointLayerRef = useRef<L.LayerGroup | null>(null);
  const detailLayerRef = useRef<L.LayerGroup | null>(null);

  useEffect(() => {
    if (!map) return;

    if (!map.getPane('corridorRoutePane')) {
      const routePane = map.createPane('corridorRoutePane');
      routePane.style.zIndex = '555';
    }
    if (!map.getPane('corridorWaypointsPane')) {
      const waypointPane = map.createPane('corridorWaypointsPane');
      waypointPane.style.zIndex = '615';
    }

    if (!routeLayerRef.current) {
      routeLayerRef.current = L.layerGroup().addTo(map);
    }
    if (!waypointLayerRef.current) {
      waypointLayerRef.current = L.layerGroup().addTo(map);
    }
    if (!detailLayerRef.current) {
      detailLayerRef.current = L.layerGroup().addTo(map);
    }

    const routeGroup = routeLayerRef.current;
    const waypointGroup = waypointLayerRef.current;
    const detailGroup = detailLayerRef.current;

    routeGroup.clearLayers();
    waypointGroup.clearLayers();
    detailGroup.clearLayers();

    if (!showPolyline) {
      return;
    }

    const primaryList: CorridorRouteResponse[] = routeData
      ? [routeData]
      : (multiPrimaryRoutes || []);
    const altList: CorridorRouteResponse[] = alternateRoutes || [];

    if (primaryList.length === 0 && altList.length === 0) {
      return;
    }

    const activeCasingLines: L.Polyline[] = [];
    const activeCoreLines: L.Polyline[] = [];
    const initialWeights = getZoomStrokeWeights(map.getZoom());

    // 1. Render Suggested Alternate / Detour Paths Underneath Active Route (Dashed Cased Style)
    for (const altRoute of altList) {
      const coords = extractLineCoords(altRoute);
      if (coords.length < 2) continue;

      const altCasing = L.polyline(coords, {
        pane: 'corridorRoutePane',
        color: '#050506',
        weight: Math.max(6, initialWeights.casing - 2),
        opacity: 0.85,
        lineCap: 'round',
        lineJoin: 'round',
      });
      const altCore = L.polyline(coords, {
        pane: 'corridorRoutePane',
        color: '#a1a1aa',
        weight: Math.max(3, initialWeights.core - 1),
        opacity: 0.9,
        dashArray: '6 8',
        lineCap: 'round',
        lineJoin: 'round',
      });

      altCore.bindTooltip(buildRouteTooltipHtml(altRoute, lang, true), {
        sticky: true,
        direction: 'top',
        className: 'corridor-tooltip',
      });

      routeGroup.addLayer(altCasing);
      routeGroup.addLayer(altCore);

      const altMid = getRouteMidpoint(coords);
      if (altMid) {
        const altEstMin = Math.round(altRoute.summary.estimated_seconds / 60);
        const altLabel =
          lang === 'vi'
            ? `Né ngập · ${altEstMin}p`
            : `Detour · ${altEstMin}m`;
        const altPill = L.marker(altMid, {
          pane: 'corridorWaypointsPane',
          interactive: false,
          icon: L.divIcon({
            className: 'warded-route-eta-pill',
            html: `<div class="pointer-events-none px-2 py-0.5 rounded-full bg-zinc-900/95 border border-dashed border-zinc-500 text-zinc-200 font-mono text-[10px] font-medium whitespace-nowrap shadow-md">${escapeHtml(
              altLabel
            )}</div>`,
            iconSize: [0, 0],
            iconAnchor: [40, 12],
          }),
        });
        waypointGroup.addLayer(altPill);
      }
    }

    const allChevrons: { lat: number; lng: number; bearingDeg: number }[] = [];

    // 2. Render Primary Path(s) with Casing, Per-Segment Health Colors, A/B Anchors, Chevrons, and ETA Pill
    for (let routeIdx = 0; routeIdx < primaryList.length; routeIdx++) {
      const activeRoute = primaryList[routeIdx];
      const coords = extractLineCoords(activeRoute);
      if (coords.length < 2) continue;

      const { summary } = activeRoute;
      const checkpoints = extractCheckpoints(activeRoute, verdicts, floodVerdicts);
      const fallbackColor =
        summary.status_color && summary.status_color !== '#71717a'
          ? summary.status_color
          : SEGMENT_COLORS.CLEAR;
      const segments = buildColoredRouteSegments(coords, checkpoints, fallbackColor);
      const tooltipHtml = buildRouteTooltipHtml(activeRoute, lang, false);

      // Matte black outer casing separating route cleanly from monochrome map labels
      const casingLine = L.polyline(coords, {
        pane: 'corridorRoutePane',
        color: '#050506',
        weight: initialWeights.casing,
        opacity: 0.92,
        lineCap: 'round',
        lineJoin: 'round',
      });
      activeCasingLines.push(casingLine);
      routeGroup.addLayer(casingLine);

      // Segmented real-time traffic/flood core polylines
      for (const seg of segments) {
        const segLine = L.polyline(seg.coords, {
          pane: 'corridorRoutePane',
          color: seg.color,
          weight: initialWeights.core,
          opacity: 0.96,
          lineCap: 'round',
          lineJoin: 'round',
        });
        segLine.bindTooltip(tooltipHtml, {
          sticky: true,
          direction: 'top',
          className: 'corridor-tooltip',
        });
        if (onRouteSelect) {
          segLine.on('click', () => onRouteSelect());
        }
        activeCoreLines.push(segLine);
        routeGroup.addLayer(segLine);
      }

      // Origin (A) & Destination (B) endpoint anchors
      const { startLabel, endLabel } = parseEndpointsFromDescription(summary.description);
      const isSingleCorridorMode = primaryList.length === 1;
      const startCoords = coords[0];
      const endCoords = coords[coords.length - 1];

      if (isSingleCorridorMode || routeIdx === 0) {
        const startMarker = L.marker(startCoords, {
          pane: 'corridorWaypointsPane',
          icon: L.divIcon({
            className: 'warded-route-endpoint',
            html: `<div class="flex items-center justify-center w-6 h-6 rounded-full bg-zinc-950 border-2 border-zinc-100 text-zinc-100 font-mono text-[10px] font-bold shadow-md select-none">A</div>`,
            iconSize: [24, 24],
            iconAnchor: [12, 12],
          }),
        });
        startMarker.bindTooltip(
          `<span class="font-mono text-[11px]">${escapeHtml(
            lang === 'vi' ? 'Điểm đầu' : 'Origin'
          )}: <b>${escapeHtml(startLabel)}</b></span>`,
          { direction: 'top', offset: [0, -10] }
        );
        waypointGroup.addLayer(startMarker);
      }

      if (isSingleCorridorMode || routeIdx === primaryList.length - 1) {
        const endMarker = L.marker(endCoords, {
          pane: 'corridorWaypointsPane',
          icon: L.divIcon({
            className: 'warded-route-endpoint',
            html: `<div class="flex items-center justify-center w-6 h-6 rounded-[4px] bg-zinc-100 border-2 border-zinc-950 text-zinc-950 font-mono text-[10px] font-bold shadow-md select-none">B</div>`,
            iconSize: [24, 24],
            iconAnchor: [12, 12],
          }),
        });
        endMarker.bindTooltip(
          `<span class="font-mono text-[11px]">${escapeHtml(
            lang === 'vi' ? 'Điểm cuối' : 'Destination'
          )}: <b>${escapeHtml(endLabel)}</b></span>`,
          { direction: 'top', offset: [0, -10] }
        );
        waypointGroup.addLayer(endMarker);
      }

      // Floating ETA Pill anchored near midpoint (single-corridor mode)
      if (isSingleCorridorMode) {
        const mid = getRouteMidpoint(coords);
        if (mid) {
          const estMin = Math.round(summary.estimated_seconds / 60);
          const delayMin = Math.round(summary.delay_seconds / 60);
          const floodText =
            summary.worst_flood_severity === 'FLOODED_DEEP'
              ? lang === 'vi'
                ? 'Ngập sâu'
                : 'Deep flood'
              : summary.worst_flood_severity === 'FLOODED_SHALLOW'
                ? lang === 'vi'
                  ? 'Ngập nông'
                  : 'Shallow'
                : summary.worst_flood_severity === 'WET'
                  ? lang === 'vi'
                    ? 'Đường ướt'
                    : 'Wet'
                  : lang === 'vi'
                    ? 'Khô ráo'
                    : 'Dry';
          const statusDotColor = summary.status_color || '#71717a';
          const delayBadge =
            delayMin > 0
              ? `<span class="text-amber-400 font-bold">(+${delayMin}${lang === 'vi' ? 'p' : 'm'})</span>`
              : '';

          const etaMarker = L.marker(mid, {
            pane: 'corridorWaypointsPane',
            icon: L.divIcon({
              className: 'warded-route-eta-pill',
              html: `<button type="button" class="pointer-events-auto cursor-pointer inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-zinc-950/95 border border-zinc-600 hover:border-zinc-200 text-zinc-100 font-mono text-[11px] font-semibold whitespace-nowrap shadow-xl transition-colors"><span class="w-2 h-2 rounded-full shrink-0" style="background-color:${escapeHtml(
                statusDotColor
              )}"></span><span>${estMin}${lang === 'vi' ? 'p' : 'm'}</span>${delayBadge}<span class="text-zinc-400 font-normal">· ${escapeHtml(
                floodText
              )}</span></button>`,
              iconSize: [0, 0],
              iconAnchor: [58, 28],
            }),
          });
          if (onRouteSelect) {
            etaMarker.on('click', () => onRouteSelect());
          }
          waypointGroup.addLayer(etaMarker);
        }
      }

      allChevrons.push(...sampleDirectionalChevrons(coords, 850));
    }

    // Zoom-aware directional chevrons & dynamic stroke width scaling across all active legs
    const syncZoomDetails = () => {
      const curZoom = map.getZoom();
      const weights = getZoomStrokeWeights(curZoom);
      for (const line of activeCasingLines) line.setStyle({ weight: weights.casing });
      for (const line of activeCoreLines) line.setStyle({ weight: weights.core });

      detailGroup.clearLayers();
      if (curZoom >= 13) {
        for (const ch of allChevrons) {
          const arrow = L.marker([ch.lat, ch.lng], {
            pane: 'corridorWaypointsPane',
            interactive: false,
            icon: L.divIcon({
              className: 'warded-route-chevron',
              html: `<div style="transform:rotate(${ch.bearingDeg.toFixed(
                1
              )}deg)" class="w-4 h-4 flex items-center justify-center pointer-events-none"><svg class="w-3 h-3 text-zinc-950 drop-shadow-[0_0_2px_rgba(255,255,255,0.7)]" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 2l5 10-5-2.5L3 12 8 2z"/></svg></div>`,
              iconSize: [16, 16],
              iconAnchor: [8, 8],
            }),
          });
          detailGroup.addLayer(arrow);
        }
      }
    };

    syncZoomDetails();
    map.on('zoomend', syncZoomDetails);

    return () => {
      map.off('zoomend', syncZoomDetails);
      routeGroup.clearLayers();
      waypointGroup.clearLayers();
      detailGroup.clearLayers();
    };
  }, [
    map,
    routeData,
    multiPrimaryRoutes,
    alternateRoutes,
    verdicts,
    floodVerdicts,
    onRouteSelect,
    lang,
    showPolyline,
  ]);

  return null;
}
