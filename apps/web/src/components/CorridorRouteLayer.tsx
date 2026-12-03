'use client';

import { useEffect, useRef } from 'react';
import L from 'leaflet';
import type { CorridorRouteResponse, CorridorCameraPointProperties } from '../types/corridor.ts';
import { escapeHtml, getSeverityLabel } from '../utils/trafficUtils';
import { FLOOD_I18N } from '../utils/floodUtils';

interface CorridorRouteLayerProps {
  map: L.Map | null;
  routeData: CorridorRouteResponse | null;
  onCameraClick?: (camId: string) => void;
  lang?: 'vi' | 'en';
  showPolyline?: boolean;
}

export default function CorridorRouteLayer({
  map,
  routeData,
  onCameraClick,
  lang = 'vi',
  showPolyline = true,
}: CorridorRouteLayerProps) {
  const layerGroupRef = useRef<L.LayerGroup | null>(null);
  const activeRoadKeyRef = useRef<string | null>(null);

  useEffect(() => {
    if (!map) return;

    // Create dedicated corridor pane with zIndex 560
    if (!map.getPane('corridorRoutePane')) {
      const pane = map.createPane('corridorRoutePane');
      pane.style.zIndex = '560';
    }

    if (!layerGroupRef.current) {
      layerGroupRef.current = L.layerGroup().addTo(map);
    }

    const layerGroup = layerGroupRef.current;
    layerGroup.clearLayers();

    if (!routeData || !routeData.geojson || !routeData.geojson.features) {
      activeRoadKeyRef.current = null;
      return;
    }

    const { summary, geojson } = routeData;
    const isNewCorridor = activeRoadKeyRef.current !== summary.road_key;
    activeRoadKeyRef.current = summary.road_key;

    let corridorPolyline: L.Polyline | null = null;
    let initialFitBounds: L.LatLngBounds | null = null;

    // 1. Render LineString corridor route (if polyline visibility is enabled)
    for (const feature of geojson.features) {
      if (feature.geometry.type === 'LineString') {
        const coords = (feature.geometry.coordinates as [number, number][]).map(
          ([lon, lat]) => [lat, lon] as [number, number]
        );

        if (coords.length < 2) continue;

        const color = summary.status_color || '#22c55e';

        // Core solid polyline
        const coreLine = L.polyline(coords, {
          pane: 'corridorRoutePane',
          color,
          weight: 6,
          opacity: 0.95,
          lineCap: 'round',
          lineJoin: 'round',
        });

        initialFitBounds = coreLine.getBounds();

        if (showPolyline) {
          // Outer glow polyline for high-contrast sunlight readability
          const glowLine = L.polyline(coords, {
            pane: 'corridorRoutePane',
            color,
            weight: 12,
            opacity: 0.35,
            lineCap: 'round',
            lineJoin: 'round',
          });

          const estMinutes = Math.round(summary.estimated_seconds / 60);
          const freeFlowMinutes = Math.round(summary.free_flow_seconds / 60);
          const delayMinutes = Math.round(summary.delay_seconds / 60);

          const tooltipContent = `
            <div class="font-mono text-xs text-white bg-zinc-950 p-2 rounded border border-zinc-800 shadow-xl min-w-[200px]">
              <div class="font-bold text-sm tracking-wide mb-1 text-zinc-100">${escapeHtml(summary.display_name || '')}</div>
              <div class="text-[11px] text-zinc-400 mb-1.5">${escapeHtml(summary.description || '')}</div>
              <div class="flex items-center justify-between text-[11px] mb-1">
                <span class="text-zinc-400">${lang === 'vi' ? 'Độ dài:' : 'Length:'}</span>
                <span class="font-semibold text-zinc-200">${summary.length_km.toFixed(1)} km</span>
              </div>
              <div class="flex items-center justify-between text-[11px] mb-1">
                <span class="text-zinc-400">${lang === 'vi' ? 'Dự kiến:' : 'Est. time:'}</span>
                <span class="font-semibold text-zinc-200">${estMinutes} ${lang === 'vi' ? 'phút' : 'min'} (${freeFlowMinutes}m std)</span>
              </div>
              ${
                delayMinutes > 0
                  ? `<div class="flex items-center justify-between text-[11px] mb-1 text-amber-400">
                      <span>${lang === 'vi' ? 'Chậm trễ:' : 'Delay:'}</span>
                      <span class="font-bold">+${delayMinutes} ${lang === 'vi' ? 'phút' : 'min'}</span>
                    </div>`
                  : ''
              }
            </div>
          `;

          coreLine.bindTooltip(tooltipContent, {
            sticky: true,
            direction: 'top',
            className: 'corridor-tooltip',
          });

          layerGroup.addLayer(glowLine);
          layerGroup.addLayer(coreLine);
          corridorPolyline = coreLine;
        }
      }
    }

    // 2. Render Checkpoint Camera Pins along Corridor
    for (const feature of geojson.features) {
      if (feature.geometry.type === 'Point') {
        const [lon, lat] = feature.geometry.coordinates as [number, number];
        const props = feature.properties as CorridorCameraPointProperties;
        const camId = props.camera_id;
        const markerColor = props['marker-color'] || '#3b82f6';
        const isFlooded =
          props.flood_severity === 'FLOODED_DEEP' || props.flood_severity === 'FLOODED_SHALLOW';

        // Interactive checkpoint circle marker
        const marker = L.circleMarker([lat, lon], {
          pane: 'corridorRoutePane',
          radius: isFlooded ? 9 : 7,
          fillColor: markerColor,
          color: '#ffffff',
          weight: 2,
          fillOpacity: 0.95,
        });

        if (camId && onCameraClick) {
          marker.on('click', () => {
            onCameraClick(camId);
          });
        }

        const trafficLabel = lang === 'vi' ? 'Giao thông' : 'Traffic';
        const trafficValue = getSeverityLabel(props.severity || 'UNKNOWN', lang);
        const floodLabel = lang === 'vi' ? 'Ngập' : 'Flood';
        const floodValue =
          props.flood_severity === 'FLOODED_DEEP'
            ? FLOOD_I18N.DEEP_WATER[lang]
            : FLOOD_I18N.SHALLOW_WATER[lang];

        const tooltipHtml = `
          <div class="font-mono text-xs text-white bg-zinc-950 p-2 rounded border border-zinc-800">
            <div class="font-semibold text-zinc-100 mb-0.5">${escapeHtml(props.name || camId || '')}</div>
            <div class="text-[11px] text-zinc-400">${escapeHtml(trafficLabel)}: ${escapeHtml(trafficValue)}</div>
            ${
              isFlooded
                ? `<div class="text-[11px] font-bold text-rose-400 mt-0.5">${escapeHtml(floodLabel)}: ${escapeHtml(floodValue)}</div>`
                : ''
            }
          </div>
        `;
        marker.bindTooltip(tooltipHtml, { direction: 'top' });

        layerGroup.addLayer(marker);
      }
    }

    // 3. Smoothly animate and fit viewport bounds on initial corridor selection
    if (isNewCorridor) {
      const bounds = initialFitBounds || (corridorPolyline ? corridorPolyline.getBounds() : null);
      if (bounds && bounds.isValid()) {
        map.fitBounds(bounds, {
          padding: [60, 60],
          maxZoom: 15,
          animate: true,
        });
      }
    }

    return () => {
      layerGroup.clearLayers();
    };
  }, [map, routeData, onCameraClick, lang, showPolyline]);

  return null;
}
