'use client';

import { useState, useEffect, useRef, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { Camera } from '../hooks/useCameras';
import {
  API_ENDPOINTS,
  getApiUrl,
  PINNED_DOCK_I18N,
  PINNED_DOCK_CAP,
} from '../config/constants';
import {
  getDockSeverity,
  getDockSeverityLabel,
  getDockSeverityVisual,
} from '../utils/pinnedDock';
import { FLOOD_I18N } from '../utils/floodUtils';
import type { TrafficVerdict } from '../utils/trafficUtils';

export type DockSizePreset = 'S' | 'M' | 'L';
export type DockViewMode = 'strip' | 'grid';

export interface PinnedDockProps {
  pinnedCameras: Camera[];
  onUnpin: (id: string) => void;
  onClear: () => void;
  onReorder: (newOrder: string[]) => void;
  onCameraClick?: (cam: Camera) => void;
  lang?: 'vi' | 'en';
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  verdicts?: Map<string, any>;
  /** VLM / crowd flood observation per camera. */
  floodVerdicts?: Map<string, TrafficVerdict>;
  pinNotice?: string | null;
  appEnv?: string;
}

interface TileMeta {
  mountedAt: number;
  lastLoadedAt: number;
}

export default function PinnedDock({
  pinnedCameras,
  onUnpin,
  onClear,
  onReorder,
  onCameraClick,
  lang = 'vi',
  verdicts,
  floodVerdicts,
  pinNotice,
  appEnv,
}: PinnedDockProps) {
  // Mobile drawer state
  const [isMobileExpanded, setIsMobileExpanded] = useState(false);
  // Desktop dock collapsed state
  const [isDesktopCollapsed, setIsDesktopCollapsed] = useState(false);
  const [showDockMenu, setShowDockMenu] = useState(false);

  // Size preset & view mode (persisted in localStorage)
  const [sizePreset, setSizePreset] = useState<DockSizePreset>('S');
  const [viewMode, setViewMode] = useState<DockViewMode>('strip');

  // Drag-to-reorder state via Pointer Events
  const [draggedId, setDraggedId] = useState<string | null>(null);
  const [dragOverId, setDragOverId] = useState<string | null>(null);

  // Controlled snapshot image refresh timestamp (15s cadence, matching backend proxy cache TTL)
  const [snapshotRefreshTime, setSnapshotRefreshTime] = useState<number>(Date.now());
  // Age tracker (ticks every 5 seconds for elapsed time display only)
  const [now, setNow] = useState<number>(Date.now());
  const tilesMetaRef = useRef<Map<string, TileMeta>>(new Map());

  // Horizontal scroll track refs
  const desktopTrackRef = useRef<HTMLDivElement>(null);
  const mobileTrackRef = useRef<HTMLDivElement>(null);

  // Drag-to-scroll & reorder state refs
  const pointerStartPos = useRef<{ x: number; y: number }>({ x: 0, y: 0 });
  const startScrollLeft = useRef(0);
  const isDraggingScrollRef = useRef(false);
  const isReorderingRef = useRef(false);
  const hasMovedRef = useRef(false);
  const draggedCamIdRef = useRef<string | null>(null);
  const lastClientX = useRef(0);
  const lastTime = useRef(0);
  const velocity = useRef(0);
  const momentumAnimId = useRef<number | null>(null);
  const longPressTimer = useRef<NodeJS.Timeout | null>(null);
  const capturedElementRef = useRef<HTMLElement | null>(null);

  // Clean up timers and animations on unmount
  useEffect(() => {
    return () => {
      if (momentumAnimId.current) cancelAnimationFrame(momentumAnimId.current);
      if (longPressTimer.current) clearTimeout(longPressTimer.current);
    };
  }, []);

  // Initialize preferences from localStorage
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const savedSize = localStorage.getItem('warded_dock_size') as DockSizePreset | null;
    if (savedSize && (savedSize === 'S' || savedSize === 'M' || savedSize === 'L')) {
      setSizePreset(savedSize);
    }
    const savedView = localStorage.getItem('warded_dock_view') as DockViewMode | null;
    if (savedView && (savedView === 'strip' || savedView === 'grid')) {
      setViewMode(savedView);
    }
  }, []);

  // Timer to refresh snapshot image URLs every 15s (prevents cache busting on re-render)
  useEffect(() => {
    const timer = setInterval(() => {
      setSnapshotRefreshTime(Date.now());
    }, 15000);
    return () => clearInterval(timer);
  }, []);

  // Timer to tick elapsed time for image age display
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
    }, 5000);
    return () => clearInterval(timer);
  }, []);

  // Update size preset and persist
  const handleSizeChange = useCallback((newSize: DockSizePreset) => {
    setSizePreset(newSize);
    if (typeof window !== 'undefined') {
      localStorage.setItem('warded_dock_size', newSize);
    }
  }, []);

  // Update view mode and persist
  const handleViewModeChange = useCallback((newMode: DockViewMode) => {
    setViewMode(newMode);
    if (typeof window !== 'undefined') {
      localStorage.setItem('warded_dock_view', newMode);
    }
  }, []);

  // Move camera left or right (Touch & Button fallback + Keyboard support)
  const handleMove = useCallback(
    (index: number, direction: 'left' | 'right') => {
      const targetIndex = direction === 'left' ? index - 1 : index + 1;
      if (targetIndex < 0 || targetIndex >= pinnedCameras.length) return;

      const currentIds = pinnedCameras.map(c => c.id);
      const newIds = [...currentIds];
      const [moved] = newIds.splice(index, 1);
      newIds.splice(targetIndex, 0, moved);
      onReorder(newIds);
    },
    [pinnedCameras, onReorder]
  );

  // Stop momentum animation
  const stopMomentum = useCallback(() => {
    if (momentumAnimId.current) {
      cancelAnimationFrame(momentumAnimId.current);
      momentumAnimId.current = null;
    }
  }, []);

  // Handle vertical wheel scroll on horizontal track
  const handleTrackWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (viewMode === 'grid') return;
    if (e.deltaY !== 0 && e.deltaX === 0) {
      const track = desktopTrackRef.current;
      if (track) {
        track.scrollLeft += e.deltaY;
      }
    }
  };

  // Drag-to-scroll on empty track background (desktop only; mobile uses native touch scrolling)
  const handleTrackPointerDown = (e: React.PointerEvent<HTMLDivElement>, isMobile: boolean) => {
    if (isMobile) return; // Allow native smooth touch momentum on mobile devices
    if (e.button !== 0) return;
    if (e.target !== e.currentTarget) return; // Only if clicked directly on empty track space
    stopMomentum();
    const track = isMobile ? mobileTrackRef.current : desktopTrackRef.current;
    if (!track) return;
    pointerStartPos.current = { x: e.clientX, y: e.clientY };
    startScrollLeft.current = track.scrollLeft;
    isDraggingScrollRef.current = true;
    hasMovedRef.current = false;
    lastClientX.current = e.clientX;
    lastTime.current = performance.now();
    velocity.current = 0;
    try {
      e.currentTarget.setPointerCapture(e.pointerId);
      capturedElementRef.current = e.currentTarget;
    } catch {
      // fallback
    }
  };

  const handleTrackPointerMove = (e: React.PointerEvent<HTMLDivElement>, isMobile: boolean) => {
    if (isDraggingScrollRef.current && viewMode === 'strip') {
      const activeTrack = isMobile ? mobileTrackRef.current : desktopTrackRef.current;
      if (!activeTrack) return;
      const dx = e.clientX - pointerStartPos.current.x;
      if (Math.abs(dx) > 4) {
        hasMovedRef.current = true;
      }
      const now = performance.now();
      const dt = now - lastTime.current;
      if (dt > 0) {
        velocity.current = (e.clientX - lastClientX.current) / dt;
      }
      lastClientX.current = e.clientX;
      lastTime.current = now;
      activeTrack.scrollLeft = startScrollLeft.current - dx;
    }
  };

  const handleTrackPointerUp = (e: React.PointerEvent<HTMLDivElement>, isMobile: boolean) => {
    if (isDraggingScrollRef.current) {
      if (capturedElementRef.current) {
        try {
          capturedElementRef.current.releasePointerCapture(e.pointerId);
        } catch {
          // fallback
        }
        capturedElementRef.current = null;
      }
      const activeTrack = isMobile ? mobileTrackRef.current : desktopTrackRef.current;
      if (viewMode === 'strip' && activeTrack && Math.abs(velocity.current) > 0.15) {
        let currentVel = velocity.current * 14;
        const step = () => {
          if (Math.abs(currentVel) > 0.5 && activeTrack) {
            activeTrack.scrollLeft -= currentVel;
            currentVel *= 0.92;
            momentumAnimId.current = requestAnimationFrame(step);
          }
        };
        momentumAnimId.current = requestAnimationFrame(step);
      }
      isDraggingScrollRef.current = false;
      hasMovedRef.current = false;
    }
  };

  // Pointer event handlers on camera tiles (supports drag-to-scroll & reorder)
  const handlePointerDown = (e: React.PointerEvent, camId: string, isMobile: boolean) => {
    if (e.button !== 0) return; // left click / primary touch only
    stopMomentum();
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }

    const activeTrack = isMobile ? mobileTrackRef.current : desktopTrackRef.current;
    pointerStartPos.current = { x: e.clientX, y: e.clientY };
    startScrollLeft.current = activeTrack ? activeTrack.scrollLeft : 0;
    draggedCamIdRef.current = camId;
    isDraggingScrollRef.current = false;
    isReorderingRef.current = false;
    hasMovedRef.current = false;
    lastClientX.current = e.clientX;
    lastTime.current = performance.now();
    velocity.current = 0;

    // In strip mode, start long-press timer for reordering
    if (viewMode === 'strip') {
      longPressTimer.current = setTimeout(() => {
        if (!hasMovedRef.current && draggedCamIdRef.current) {
          isReorderingRef.current = true;
          setDraggedId(draggedCamIdRef.current);
        }
      }, 280);
    }
  };

  const handlePointerMove = (e: React.PointerEvent, isMobile: boolean) => {
    if (!draggedCamIdRef.current) return;
    const dx = e.clientX - pointerStartPos.current.x;
    const dy = e.clientY - pointerStartPos.current.y;

    if (!hasMovedRef.current && (Math.abs(dx) > 4 || Math.abs(dy) > 4)) {
      hasMovedRef.current = true;
      if (longPressTimer.current) {
        clearTimeout(longPressTimer.current);
        longPressTimer.current = null;
      }

      if (viewMode === 'grid') {
        isReorderingRef.current = true;
        setDraggedId(draggedCamIdRef.current);
      } else if (!isReorderingRef.current) {
        isDraggingScrollRef.current = true;
      }

      try {
        (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
        capturedElementRef.current = e.currentTarget as HTMLElement;
      } catch {
        // fallback
      }
    }

    const activeTrack = isMobile ? mobileTrackRef.current : desktopTrackRef.current;

    // 1. Drag-to-scroll in strip mode
    if (isDraggingScrollRef.current && viewMode === 'strip' && activeTrack) {
      const now = performance.now();
      const dt = now - lastTime.current;
      if (dt > 0) {
        velocity.current = (e.clientX - lastClientX.current) / dt;
      }
      lastClientX.current = e.clientX;
      lastTime.current = now;

      activeTrack.scrollLeft = startScrollLeft.current - dx;
    }

    // 2. Drag-to-reorder
    if (isReorderingRef.current) {
      const elem = document.elementFromPoint(e.clientX, e.clientY);
      const tile = elem?.closest('[data-camera-id]');
      if (tile) {
        const targetId = tile.getAttribute('data-camera-id');
        if (targetId && targetId !== draggedCamIdRef.current) {
          setDragOverId(targetId);
        }
      }

      // Auto-scroll near edges in strip mode
      if (viewMode === 'strip' && activeTrack) {
        const rect = activeTrack.getBoundingClientRect();
        const edgeThreshold = 60;
        if (e.clientX < rect.left + edgeThreshold) {
          activeTrack.scrollLeft -= 8;
        } else if (e.clientX > rect.right - edgeThreshold) {
          activeTrack.scrollLeft += 8;
        }
      }
    }
  };

  const handlePointerUp = (e: React.PointerEvent, cam: Camera, isMobile: boolean) => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }

    if (capturedElementRef.current) {
      try {
        capturedElementRef.current.releasePointerCapture(e.pointerId);
      } catch {
        // fallback
      }
      capturedElementRef.current = null;
    }

    const activeTrack = isMobile ? mobileTrackRef.current : desktopTrackRef.current;

    if (isDraggingScrollRef.current && viewMode === 'strip' && activeTrack) {
      e.stopPropagation();
      e.preventDefault();

      // Smooth momentum glide
      if (Math.abs(velocity.current) > 0.15) {
        let currentVel = velocity.current * 14;
        const step = () => {
          if (Math.abs(currentVel) > 0.5 && activeTrack) {
            activeTrack.scrollLeft -= currentVel;
            currentVel *= 0.92;
            momentumAnimId.current = requestAnimationFrame(step);
          }
        };
        momentumAnimId.current = requestAnimationFrame(step);
      }
    } else if (isReorderingRef.current && draggedCamIdRef.current) {
      e.stopPropagation();
      e.preventDefault();

      if (dragOverId && dragOverId !== draggedCamIdRef.current) {
        const currentIds = pinnedCameras.map(c => c.id);
        const fromIndex = currentIds.indexOf(draggedCamIdRef.current);
        const toIndex = currentIds.indexOf(dragOverId);
        if (fromIndex !== -1 && toIndex !== -1) {
          const newIds = [...currentIds];
          const [moved] = newIds.splice(fromIndex, 1);
          newIds.splice(toIndex, 0, moved);
          onReorder(newIds);
        }
      }
    } else if (!hasMovedRef.current) {
      // Normal click without movement
      if (onCameraClick) {
        onCameraClick(cam);
        setIsMobileExpanded(false);
      }
    }

    draggedCamIdRef.current = null;
    isDraggingScrollRef.current = false;
    isReorderingRef.current = false;
    setDraggedId(null);
    setDragOverId(null);
    hasMovedRef.current = false;
  };

  const handlePointerCancel = () => {
    if (longPressTimer.current) {
      clearTimeout(longPressTimer.current);
      longPressTimer.current = null;
    }
    stopMomentum();
    draggedCamIdRef.current = null;
    isDraggingScrollRef.current = false;
    isReorderingRef.current = false;
    setDraggedId(null);
    setDragOverId(null);
    hasMovedRef.current = false;
  };

  // Keyboard navigation for reordering and selection
  const handleKeyDown = (e: React.KeyboardEvent, index: number, cam: Camera) => {
    if (e.key === 'ArrowLeft') {
      e.preventDefault();
      handleMove(index, 'left');
    } else if (e.key === 'ArrowRight') {
      e.preventDefault();
      handleMove(index, 'right');
    } else if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      if (onCameraClick) {
        onCameraClick(cam);
        setIsMobileExpanded(false);
      }
    }
  };

  const handleUnpin = (e: React.MouseEvent, camId: string) => {
    e.stopPropagation();
    onUnpin(camId);
  };

  // Collapse dock when empty
  if (pinnedCameras.length === 0) return null;

  // Format image age
  const formatImageAge = (camId: string): string => {
    const meta = tilesMetaRef.current.get(camId);
    if (!meta) {
      tilesMetaRef.current.set(camId, { mountedAt: Date.now(), lastLoadedAt: Date.now() });
      return PINNED_DOCK_I18N.JUST_NOW[lang];
    }
    const elapsedSec = Math.floor((now - meta.lastLoadedAt) / 1000);
    if (elapsedSec < 10) {
      return PINNED_DOCK_I18N.JUST_NOW[lang];
    }
    return PINNED_DOCK_I18N.SECONDS_AGO[lang](elapsedSec);
  };

  // Dimensions based on size preset
  const getPresetStyles = (size: DockSizePreset, isGrid: boolean) => {
    switch (size) {
      case 'S':
        return {
          trackHeight: 'h-[105px]',
          tileClass: isGrid
            ? 'h-[105px] w-full'
            : 'h-full min-w-[135px] max-w-[145px] shrink-0',
          titleSize: 'text-[9px]',
          badgeSize: 'text-[8px]',
        };
      case 'L':
        return {
          trackHeight: 'h-[175px]',
          tileClass: isGrid
            ? 'h-[175px] w-full'
            : 'h-full min-w-[230px] max-w-[250px] shrink-0',
          titleSize: 'text-[11px]',
          badgeSize: 'text-[9.5px]',
        };
      case 'M':
      default:
        return {
          trackHeight: 'h-[135px]',
          tileClass: isGrid
            ? 'h-[135px] w-full'
            : 'h-full min-w-[180px] max-w-[195px] shrink-0',
          titleSize: 'text-[10px]',
          badgeSize: 'text-[9px]',
        };
    }
  };

  const presetStyle = getPresetStyles(sizePreset, viewMode === 'grid');
  const isCapReached = pinnedCameras.length >= PINNED_DOCK_CAP;

  // Render individual camera card
  const renderTile = (cam: Camera, index: number, isMobile: boolean = false) => {
    const isDragging = draggedId === cam.id;
    const isDragOver = dragOverId === cam.id;
    const verdict = verdicts?.get(cam.id);
    const isStale = verdict?.stale || false;
    const isOnline = cam.isOnline && !cam.isGhost && cam.status !== 'DOWN';
    const dockSeverity = getDockSeverity(verdict, appEnv);
    const severityLabel = getDockSeverityLabel(dockSeverity, lang);
    const severityVisual = getDockSeverityVisual(dockSeverity);
    // VLM / crowd flood severity for this pinned camera tile.
    const floodVerdict = floodVerdicts?.get(cam.id);

    return (
      <div
        key={cam.id}
        data-camera-id={cam.id}
        tabIndex={0}
        onKeyDown={(e) => handleKeyDown(e, index, cam)}
        onPointerDown={(e) => handlePointerDown(e, cam.id, isMobile)}
        onPointerMove={(e) => handlePointerMove(e, isMobile)}
        onPointerUp={(e) => handlePointerUp(e, cam, isMobile)}
        onPointerCancel={handlePointerCancel}
        onClick={() => {
          if (!hasMovedRef.current && !isDraggingScrollRef.current && !isReorderingRef.current && onCameraClick) {
            onCameraClick(cam);
            setIsMobileExpanded(false);
          }
        }}
        role="button"
        aria-label={`${cam.displayName || cam.title}. ${PINNED_DOCK_I18N.DRAG_TO_REORDER[lang]}`}
        className={`relative ${presetStyle.tileClass} bg-black border rounded-sm select-none ${
          viewMode === 'strip' ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer'
        } overflow-hidden transition-all outline-none focus:ring-1 focus:ring-zinc-400 group ${
          isDragging
            ? 'opacity-40 border-white scale-[0.98] z-20 shadow-2xl'
            : isDragOver
            ? 'border-dashed border-zinc-200 bg-zinc-900/80 scale-[1.02] z-10'
            : 'border-zinc-800 hover:border-zinc-500'
        }`}
      >
        {/* Camera snapshot image */}
        <img
          src={`${getApiUrl(API_ENDPOINTS.SNAPSHOT(cam.id))}?t=${snapshotRefreshTime}`}
          onLoad={() => {
            const existing = tilesMetaRef.current.get(cam.id) || {
              mountedAt: Date.now(),
              lastLoadedAt: Date.now(),
            };
            tilesMetaRef.current.set(cam.id, { ...existing, lastLoadedAt: Date.now() });
          }}
          className="w-full h-full object-cover rounded-sm opacity-85 group-hover:opacity-100 transition-opacity pointer-events-none"
          alt={cam.title || 'Traffic camera snapshot'}
          loading="lazy"
        />

        {/* Top Badges Bar: Status dot + Age + Severity badge */}
        <div className="absolute top-1 left-1 right-7 flex items-center justify-between pointer-events-none gap-1">
          {/* Online / Stale / Offline dot */}
          <div className="flex items-center gap-1 bg-black/85 border border-zinc-700/80 px-1 py-0.5 rounded-sm backdrop-blur-sm shrink-0">
            <span
              className={`inline-block w-1.5 h-1.5 rounded-full ${
                !isOnline
                  ? 'bg-red-500'
                  : isStale
                  ? 'bg-amber-400'
                  : 'bg-emerald-500'
              }`}
            />
            <span className={`${presetStyle.badgeSize} font-mono text-zinc-300 uppercase leading-none whitespace-nowrap`}>
              {!isOnline
                ? PINNED_DOCK_I18N.OFFLINE[lang]
                : isStale
                ? PINNED_DOCK_I18N.STALE[lang]
                : formatImageAge(cam.id)}
            </span>
          </div>

          {/* Severity Badge: live severity indicator when fresh & verified; falls back to S5 placeholder */}
          <div
            className={`bg-black/90 border ${severityVisual.borderClass} px-1 py-0.5 rounded-sm font-mono leading-none tracking-tight flex items-center gap-1 shrink-0`}
            title={severityLabel}
          >
            {dockSeverity ? (
              <>
                {severityVisual.isPulsing ? (
                  <span className="relative flex h-1.5 w-1.5 shrink-0">
                    <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-red-400 opacity-75" />
                    <span className={`relative inline-flex rounded-full h-1.5 w-1.5 ${severityVisual.dotClass}`} />
                  </span>
                ) : (
                  <span className={`inline-block w-1.5 h-1.5 rounded-full ${severityVisual.dotClass} shrink-0`} />
                )}
                <span className={`${presetStyle.badgeSize} ${severityVisual.textClass} whitespace-nowrap`}>
                  {severityLabel}
                </span>
              </>
            ) : (
              <span className={`${presetStyle.badgeSize} text-zinc-400 whitespace-nowrap`}>
                — {PINNED_DOCK_I18N.NO_ANALYSIS[lang]}
              </span>
            )}
          </div>
        </div>

        {/* Bottom Title Bar */}
        <div className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/95 via-black/80 to-transparent p-1.5 pointer-events-none">
          {floodVerdict?.flood_severity && !floodVerdict.stale && ['FLOODED_DEEP', 'FLOODED_SHALLOW', 'WET'].includes(floodVerdict.flood_severity.toUpperCase()) && (
            <div className="mb-1 flex items-center">
              <span className={`inline-block max-w-full truncate rounded border px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-wider ${
                floodVerdict.flood_severity.toUpperCase() === 'FLOODED_DEEP'
                  ? 'border-red-500/40 bg-red-950/80 text-red-300'
                  : floodVerdict.flood_severity.toUpperCase() === 'FLOODED_SHALLOW'
                    ? 'border-amber-500/40 bg-amber-950/80 text-amber-300'
                    : 'border-zinc-700 bg-zinc-900/90 text-zinc-300'
              }`}>
                {floodVerdict.flood_severity.toUpperCase() === 'FLOODED_DEEP'
                  ? FLOOD_I18N.DEEP_WATER[lang]
                  : floodVerdict.flood_severity.toUpperCase() === 'FLOODED_SHALLOW'
                    ? FLOOD_I18N.SHALLOW_WATER[lang]
                    : FLOOD_I18N.WET_ROAD[lang]}
              </span>
            </div>
          )}
          <div
            className={`font-mono text-white truncate font-medium ${presetStyle.titleSize}`}
            title={cam.displayName || cam.title}
          >
            {cam.displayName || cam.title}
          </div>
        </div>

        {/* Action Controls Overlay (Unpin button & Reorder Left/Right buttons) */}
        <div className="absolute inset-0 pointer-events-none">
          {/* Unpin (Top-Right). The button is a true 48 px touch target; the visual
              glyph stays a 20 px chip so it does not cover the snapshot. */}
          <button
            type="button"
            onClick={(e) => handleUnpin(e, cam.id)}
            onPointerDown={(e) => e.stopPropagation()}
            onPointerUp={(e) => e.stopPropagation()}
            className="pointer-events-auto group/unpin absolute top-0 right-0 flex h-12 w-12 min-h-[48px] min-w-[48px] items-start justify-end border-0 bg-transparent p-1 cursor-pointer z-10"
            title={PINNED_DOCK_I18N.UNPIN[lang]}
            aria-label={`${PINNED_DOCK_I18N.UNPIN[lang]}: ${cam.displayName || cam.title}`}
          >
            <span className="flex h-5 w-5 items-center justify-center rounded-sm border border-zinc-700 bg-zinc-900/90 text-xs text-zinc-300 transition-colors group-hover/unpin:border-red-500 group-hover/unpin:bg-red-600 group-hover/unpin:text-white">
              ×
            </span>
          </button>

          {/* Adjacent Camera Navigation Buttons (◀ ▶) — 48 px hit areas. */}
          <div
            className={`pointer-events-auto absolute bottom-0 right-0 flex items-center z-10 transition-opacity ${
              isMobile ? 'opacity-90' : 'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100'
            }`}
          >
            {index > 0 && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  if (onCameraClick) {
                    onCameraClick(pinnedCameras[index - 1]);
                  }
                }}
                onPointerDown={(e) => e.stopPropagation()}
                onPointerUp={(e) => e.stopPropagation()}
                className="flex h-12 w-12 min-h-[48px] min-w-[48px] items-end justify-end border-0 bg-transparent p-1 cursor-pointer"
                title={lang === 'vi' ? 'Xem camera trước' : 'View previous camera'}
                aria-label={`${lang === 'vi' ? 'Xem camera trước' : 'View previous camera'}: ${pinnedCameras[index - 1].displayName || pinnedCameras[index - 1].title}`}
              >
                <span className="flex h-5 w-5 items-center justify-center rounded-sm border border-zinc-700 bg-zinc-950/90 text-[10px] text-zinc-300 transition-colors hover:bg-zinc-800 hover:text-white">
                  ◀
                </span>
              </button>
            )}
            {index < pinnedCameras.length - 1 && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  if (onCameraClick) {
                    onCameraClick(pinnedCameras[index + 1]);
                  }
                }}
                onPointerDown={(e) => e.stopPropagation()}
                onPointerUp={(e) => e.stopPropagation()}
                className="flex h-12 w-12 min-h-[48px] min-w-[48px] items-end justify-end border-0 bg-transparent p-1 cursor-pointer"
                title={lang === 'vi' ? 'Xem camera sau' : 'View next camera'}
                aria-label={`${lang === 'vi' ? 'Xem camera sau' : 'View next camera'}: ${pinnedCameras[index + 1].displayName || pinnedCameras[index + 1].title}`}
              >
                <span className="flex h-5 w-5 items-center justify-center rounded-sm border border-zinc-700 bg-zinc-950/90 text-[10px] text-zinc-300 transition-colors hover:bg-zinc-800 hover:text-white">
                  ▶
                </span>
              </button>
            )}
          </div>
        </div>
      </div>
    );
  };

  return (
    <>
      {/* =======================================================
          DESKTOP VIEW (md+): Horizontal strip or Full-width Grid
         ======================================================= */}
      <div className="hidden md:block w-full pointer-events-auto z-[800] bg-zinc-950/95 border-t border-zinc-800 shadow-2xl backdrop-blur-md transition-all">
        {/* Notice Banner (Pin Cap Feedback) */}
        {pinNotice && (
          <div className="px-3 py-1 bg-amber-950/90 border-b border-amber-800 text-amber-200 text-xs font-mono flex items-center justify-between">
            <span className="flex items-center gap-1.5">
              <svg className="w-3.5 h-3.5 text-amber-400 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
              </svg>
              <span>{pinNotice}</span>
            </span>
          </div>
        )}

        {/* Header Toolbar */}
        <div className="flex items-center justify-between px-3 py-1.5 bg-zinc-900 border-b border-zinc-800 font-mono text-xs select-none">
          {/* Left: Title + Camera Count / Cap */}
          <div className="flex items-center gap-2">
            <span className="font-bold text-white tracking-wide flex items-center gap-1.5">
              <svg className="w-3.5 h-3.5 text-zinc-300 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M16 4v4l2 3v2h-6v6l-1 1-1-1v-6H4V11l2-3V4a1 1 0 011-1h8a1 1 0 011 1z" />
              </svg>
              <span>{PINNED_DOCK_I18N.TITLE[lang]}</span>
            </span>

            {/* Pin Count & Cap badge */}
            <span
              title={PINNED_DOCK_I18N.PIN_COUNT_TOOLTIP[lang](pinnedCameras.length, PINNED_DOCK_CAP)}
              className={`px-2 py-0.5 rounded border text-[11px] font-semibold ${
                isCapReached
                  ? 'bg-amber-950/90 border-amber-600 text-amber-300'
                  : 'bg-zinc-950 border-zinc-700 text-zinc-300'
              }`}
            >
              {PINNED_DOCK_I18N.PIN_COUNT_BADGE[lang](pinnedCameras.length, PINNED_DOCK_CAP)}
            </span>

            {isCapReached && (
              <span className="text-[10px] text-amber-400 font-semibold uppercase">
                {PINNED_DOCK_I18N.PIN_LIMIT_BADGE[lang]}
              </span>
            )}
          </div>

          {/* Right: Compact Layout Settings Menu + Collapse Toggle */}
          <div className="relative flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => setShowDockMenu((prev) => !prev)}
              className="min-h-[36px] min-w-[36px] px-2.5 py-1 rounded bg-zinc-950 border border-zinc-700 hover:border-zinc-500 text-zinc-300 hover:text-white transition cursor-pointer text-[11px]"
              aria-expanded={showDockMenu}
              aria-label={lang === 'vi' ? 'Tuỳ chọn hiển thị dock' : 'Dock layout options'}
              title={lang === 'vi' ? 'Kích thước & Bố cục' : 'Size & Layout'}
            >
              ⋯ {sizePreset}
            </button>

            {showDockMenu && (
              <div className="absolute right-0 bottom-full mb-1.5 z-[860] w-52 bg-zinc-950/95 border border-zinc-700 rounded-lg shadow-2xl backdrop-blur-md p-2 flex flex-col gap-2 text-xs">
                <div className="flex items-center justify-between gap-1">
                  <span className="text-[10px] text-zinc-400 uppercase">{lang === 'vi' ? 'Cỡ ô' : 'Size'}</span>
                  <div className="flex items-center bg-zinc-900 border border-zinc-800 rounded p-0.5 text-[10.5px]">
                    {(['S', 'M', 'L'] as DockSizePreset[]).map((size) => (
                      <button
                        key={size}
                        type="button"
                        onClick={() => handleSizeChange(size)}
                        className={`min-h-[32px] min-w-[32px] px-1.5 rounded-sm transition cursor-pointer font-bold ${
                          sizePreset === size
                            ? 'bg-zinc-700 text-white'
                            : 'text-zinc-400 hover:text-zinc-200'
                        }`}
                        title={`${PINNED_DOCK_I18N.SIZE_PRESETS[size][lang]}`}
                        aria-label={`Size preset: ${size}`}
                      >
                        {size}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="flex items-center justify-between gap-1">
                  <span className="text-[10px] text-zinc-400 uppercase">{lang === 'vi' ? 'Dạng' : 'View'}</span>
                  <div className="flex items-center bg-zinc-900 border border-zinc-800 rounded p-0.5 text-[10.5px]">
                    <button
                      type="button"
                      onClick={() => handleViewModeChange('strip')}
                      className={`min-h-[32px] px-2 rounded-sm transition cursor-pointer ${
                        viewMode === 'strip' ? 'bg-zinc-700 text-white' : 'text-zinc-400 hover:text-zinc-200'
                      }`}
                    >
                      {PINNED_DOCK_I18N.VIEW_MODE.STRIP[lang]}
                    </button>
                    <button
                      type="button"
                      onClick={() => handleViewModeChange('grid')}
                      className={`min-h-[32px] px-2 rounded-sm transition cursor-pointer ${
                        viewMode === 'grid' ? 'bg-zinc-700 text-white' : 'text-zinc-400 hover:text-zinc-200'
                      }`}
                    >
                      {PINNED_DOCK_I18N.VIEW_MODE.GRID[lang]}
                    </button>
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => {
                    setShowDockMenu(false);
                    onClear();
                  }}
                  className="w-full min-h-[36px] px-2 bg-zinc-900 border border-zinc-700 hover:border-red-500 text-zinc-300 hover:text-red-400 rounded transition cursor-pointer text-[11px]"
                >
                  {PINNED_DOCK_I18N.CLEAR_ALL[lang]}
                </button>
              </div>
            )}

            {/* Collapse / Expand Toggle */}
            <button
              type="button"
              onClick={() => setIsDesktopCollapsed((prev) => !prev)}
              className="min-h-[36px] min-w-[36px] px-2 py-0.5 text-zinc-400 hover:text-white transition cursor-pointer text-xs"
              title={
                isDesktopCollapsed
                  ? PINNED_DOCK_I18N.EXPAND[lang]
                  : PINNED_DOCK_I18N.COLLAPSE[lang]
              }
              aria-label={
                isDesktopCollapsed
                  ? PINNED_DOCK_I18N.EXPAND[lang]
                  : PINNED_DOCK_I18N.COLLAPSE[lang]
              }
            >
              {isDesktopCollapsed ? '▴' : '▾'}
            </button>
          </div>
        </div>

        {/* Content Area: Horizontal Scroll Track or Responsive Multi-Column Grid */}
        {!isDesktopCollapsed && (
          <div
            ref={desktopTrackRef}
            onWheel={handleTrackWheel}
            onPointerDown={(e) => handleTrackPointerDown(e, false)}
            onPointerMove={(e) => handleTrackPointerMove(e, false)}
            onPointerUp={(e) => handleTrackPointerUp(e, false)}
            onPointerCancel={handlePointerCancel}
            className={
              viewMode === 'grid'
                ? 'grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-6 gap-2 p-2 max-h-[45vh] overflow-y-auto select-none'
                : `flex gap-2 p-2 overflow-x-auto ${presetStyle.trackHeight} items-center select-none cursor-grab active:cursor-grabbing`
            }
          >
            {pinnedCameras.map((cam, idx) => renderTile(cam, idx, false))}
          </div>
        )}
      </div>

      {/* =======================================================
          MOBILE VIEW (<md): Floating Collapsed Pill + Slide-up Drawer
         ======================================================= */}
      <div className="md:hidden w-full pointer-events-none">
        {/* 1. Collapsed Floating Pill (shown when not expanded) */}
        {!isMobileExpanded && (
          <motion.div
            initial={{ opacity: 0, y: 10, scale: 0.95 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 10, scale: 0.95 }}
            className="w-fit mx-auto mb-[calc(0.875rem+env(safe-area-inset-bottom,0px))] z-[820] pointer-events-auto select-none"
          >
            <button
              type="button"
              onClick={() => setIsMobileExpanded(true)}
              className={`min-h-[48px] min-w-[48px] px-3.5 py-1.5 rounded-full bg-zinc-950/95 border text-zinc-200 font-mono text-xs font-semibold shadow-2xl backdrop-blur-md flex items-center gap-1.5 cursor-pointer active:scale-95 transition-all whitespace-nowrap ${
                isCapReached ? 'border-amber-600' : 'border-zinc-700 hover:border-zinc-500'
              }`}
              aria-label={PINNED_DOCK_I18N.COLLAPSED_PILL[lang](pinnedCameras.length)}
            >
              <svg className="w-3.5 h-3.5 text-zinc-300 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M16 4v4l2 3v2h-6v6l-1 1-1-1v-6H4V11l2-3V4a1 1 0 011-1h8a1 1 0 011 1z" />
              </svg>
              <span>{PINNED_DOCK_I18N.COLLAPSED_PILL[lang](pinnedCameras.length)}</span>
              <span
                title={PINNED_DOCK_I18N.PIN_COUNT_TOOLTIP[lang](pinnedCameras.length, PINNED_DOCK_CAP)}
                className="text-[10px] text-zinc-400"
              >
                {PINNED_DOCK_I18N.PIN_COUNT_BADGE_COMPACT[lang](pinnedCameras.length, PINNED_DOCK_CAP)}
              </span>
              <span className="text-zinc-400 text-xs">▴</span>
            </button>
          </motion.div>
        )}

        {/* 2. Expanded Bottom Sheet Drawer */}
        <AnimatePresence>
          {isMobileExpanded && (
            <>
              {/* Backdrop */}
              <motion.div
                key="pinned-backdrop-mobile"
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.2 }}
                className="fixed inset-0 z-[840] bg-black/60 md:hidden pointer-events-auto"
                onClick={() => setIsMobileExpanded(false)}
              />

              {/* Drawer Sheet */}
              <motion.div
                key="pinned-sheet-mobile"
                initial={{ y: '100%' }}
                animate={{ y: 0 }}
                exit={{ y: '100%' }}
                transition={{ duration: 0.26, ease: 'easeOut' }}
                className="fixed bottom-0 left-0 right-0 z-[850] bg-zinc-950 border-t border-zinc-700 rounded-t-xl shadow-2xl flex flex-col md:hidden pointer-events-auto pb-[calc(1rem+env(safe-area-inset-bottom,0px))] max-h-[60vh]"
              >
                {/* Drag handle */}
                <div className="pt-2 pb-1 flex justify-center shrink-0">
                  <div className="w-10 h-1 rounded-full bg-zinc-600" />
                </div>

                {/* Mobile Header Toolbar */}
                <div className="flex flex-col gap-1.5 px-3 py-1.5 border-b border-zinc-800 shrink-0 font-mono text-xs">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-1.5">
                      <span className="font-bold text-white tracking-wide">
                        {PINNED_DOCK_I18N.TITLE[lang]}
                      </span>
                      <span
                        title={PINNED_DOCK_I18N.PIN_COUNT_TOOLTIP[lang](pinnedCameras.length, PINNED_DOCK_CAP)}
                        className={`px-1.5 py-0.5 rounded border text-[10px] ${
                          isCapReached
                            ? 'bg-amber-950/90 border-amber-600 text-amber-300'
                            : 'bg-zinc-900 border-zinc-700 text-zinc-300'
                        }`}
                      >
                        {PINNED_DOCK_I18N.PIN_COUNT_BADGE_COMPACT[lang](pinnedCameras.length, PINNED_DOCK_CAP)}
                      </span>
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={onClear}
                        className="min-h-[48px] min-w-[48px] px-3 py-0.5 bg-zinc-900 border border-zinc-700 hover:border-zinc-400 text-zinc-400 hover:text-white rounded text-[10.5px] transition cursor-pointer"
                      >
                        {PINNED_DOCK_I18N.CLEAR_ALL[lang]}
                      </button>
                      <button
                        type="button"
                        onClick={() => setIsMobileExpanded(false)}
                        className="min-h-[48px] min-w-[48px] justify-center text-zinc-400 hover:text-white font-bold text-base leading-none p-1 transition-colors flex items-center gap-1 cursor-pointer"
                        aria-label={PINNED_DOCK_I18N.COLLAPSE[lang]}
                      >
                        <span className="text-[11px] font-normal text-zinc-400 mr-0.5">
                          {PINNED_DOCK_I18N.COLLAPSE[lang]}
                        </span>
                        ▾
                      </button>
                    </div>
                  </div>

                  {/* Size Preset & View Controls on Mobile */}
                  <div className="flex items-center justify-between pt-1">
                    <div className="flex items-center bg-zinc-900 border border-zinc-800 rounded p-0.5 text-[10px]">
                      {(['S', 'M', 'L'] as DockSizePreset[]).map((size) => (
                        <button
                          key={size}
                          type="button"
                          onClick={() => handleSizeChange(size)}
                          className={`min-h-[48px] min-w-[48px] px-2 py-0.5 rounded-sm transition cursor-pointer font-bold ${
                            sizePreset === size
                              ? 'bg-zinc-800 text-white'
                              : 'text-zinc-400 hover:text-zinc-200'
                          }`}
                        >
                          {size}
                        </button>
                      ))}
                    </div>

                    <div className="flex items-center bg-zinc-900 border border-zinc-800 rounded p-0.5 text-[10px]">
                      <button
                        type="button"
                        onClick={() => handleViewModeChange('strip')}
                        className={`min-h-[48px] min-w-[48px] px-3 py-0.5 rounded-sm transition cursor-pointer ${
                          viewMode === 'strip' ? 'bg-zinc-800 text-white' : 'text-zinc-400'
                        }`}
                      >
                        {PINNED_DOCK_I18N.VIEW_MODE.STRIP[lang]}
                      </button>
                      <button
                        type="button"
                        onClick={() => handleViewModeChange('grid')}
                        className={`min-h-[48px] min-w-[48px] px-3 py-0.5 rounded-sm transition cursor-pointer ${
                          viewMode === 'grid' ? 'bg-zinc-800 text-white' : 'text-zinc-400'
                        }`}
                      >
                        {PINNED_DOCK_I18N.VIEW_MODE.GRID[lang]}
                      </button>
                    </div>
                  </div>
                </div>

                {/* Mobile Content Track */}
                <div
                  ref={mobileTrackRef}
                  onPointerDown={(e) => handleTrackPointerDown(e, true)}
                  onPointerMove={(e) => handleTrackPointerMove(e, true)}
                  onPointerUp={(e) => handleTrackPointerUp(e, true)}
                  onPointerCancel={handlePointerCancel}
                  className={
                    viewMode === 'grid'
                      ? 'grid grid-cols-2 gap-2 p-3 overflow-y-auto max-h-[45vh]'
                      : `flex gap-2.5 p-3 overflow-x-auto ${presetStyle.trackHeight} items-center select-none`
                  }
                >
                  {pinnedCameras.map((cam, idx) => renderTile(cam, idx, true))}
                </div>
              </motion.div>
            </>
          )}
        </AnimatePresence>
      </div>
    </>
  );
}
