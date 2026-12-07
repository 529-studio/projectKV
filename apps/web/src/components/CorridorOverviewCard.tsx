'use client';

import { useState, useEffect } from 'react';
import type { CorridorRouteSummary } from '../types/corridor.ts';
import type { Camera } from '../hooks/useCameras.ts';
import { normalizeBotUsername } from '../utils/subscriptionUtils.ts';
import { getApiUrl, API_ENDPOINTS } from '../config/constants.ts';

interface CorridorOverviewCardProps {
  summary: CorridorRouteSummary | null;
  corridorCameras?: Camera[];
  onClose: () => void;
  onCameraClick?: (camera: Camera) => void;
  lang?: 'vi' | 'en';
  showPolyline?: boolean;
  onTogglePolyline?: () => void;
  onToggleNavigationAlerts?: () => void;
  showNavigationAlerts?: boolean;
}

export default function CorridorOverviewCard({
  summary,
  corridorCameras = [],
  onClose,
  onCameraClick,
  lang = 'vi',
  showPolyline = true,
  onTogglePolyline,
  onToggleNavigationAlerts,
  showNavigationAlerts = false,
}: CorridorOverviewCardProps) {
  const [isCollapsed, setIsCollapsed] = useState(true);
  const [failedThumbIds, setFailedThumbIds] = useState<Set<string>>(() => new Set());

  const roadKey = summary?.road_key || '';
  useEffect(() => {
    setFailedThumbIds(new Set());
  }, [roadKey]);

  if (!summary) return null;

  const estMinutes = Math.round(summary.estimated_seconds / 60);
  const freeFlowMinutes = Math.round(summary.free_flow_seconds / 60);
  const delayMinutes = Math.round(summary.delay_seconds / 60);

  const effectiveVerdict =
    summary.worst_flood_severity === 'FLOODED_DEEP'
      ? 'IMPASSABLE'
      : summary.worst_flood_severity === 'FLOODED_SHALLOW' ||
          summary.worst_severity === 'CONGESTED' ||
          summary.worst_severity === 'HEAVY'
        ? 'CAUTION'
        : summary.passability_verdict || (summary.verified_cameras > 0 ? 'PASSABLE' : 'UNKNOWN');

  const getVerdictBadge = () => {
    switch (effectiveVerdict) {
      case 'PASSABLE':
        return {
          label: lang === 'vi' ? 'THÔNG THOÁNG' : 'PASSABLE',
          bg: 'bg-emerald-950/80',
          border: 'border-emerald-600',
          text: 'text-emerald-300',
          indicator: 'bg-emerald-500',
        };
      case 'CAUTION':
        return {
          label: lang === 'vi' ? 'CẢNH BÁO DI CHUYỂN CHẬM' : 'CAUTION',
          bg: 'bg-amber-950/80',
          border: 'border-amber-600',
          text: 'text-amber-300',
          indicator: 'bg-amber-500',
        };
      case 'IMPASSABLE':
        return {
          label: lang === 'vi' ? 'NGẬP SÂU / KHÔNG NÊN ĐI' : 'IMPASSABLE',
          bg: 'bg-rose-950/80',
          border: 'border-rose-600',
          text: 'text-rose-300',
          indicator: 'bg-rose-500 animate-pulse',
        };
      case 'UNKNOWN':
      default:
        return {
          label: lang === 'vi' ? 'CHƯA XÁC ĐỊNH' : 'UNKNOWN',
          bg: 'bg-zinc-900',
          border: 'border-zinc-700',
          text: 'text-zinc-400',
          indicator: 'bg-zinc-500',
        };
    }
  };

  const badge = getVerdictBadge();

  // Telegram deep link construction
  const botUsername =
    normalizeBotUsername(process.env.NEXT_PUBLIC_TELEGRAM_BOT_USERNAME) || 'WardedBot';
  const telegramDeepLink = `https://t.me/${botUsername}?start=sub_corridor_${summary.road_key}`;

  // Take first 4-5 corridor cameras for checkpoint strip
  const checkpointCams = corridorCameras.slice(0, 5);

  return (
    <section
      aria-label={lang === 'vi' ? 'Tổng quan trục đường' : 'Corridor Overview'}
      className="relative pointer-events-auto w-full sm:w-[368px] max-h-[42vh] flex flex-col bg-zinc-950/90 backdrop-blur-md border border-zinc-800 rounded-lg shadow-2xl font-mono text-white transition-all duration-200"
    >
      {/* Header bar */}
      <div className="flex items-center justify-between px-3 py-1.5 border-b border-zinc-800/80 shrink-0">
        <div className="flex-1 min-w-0 pr-2">
          <div className="flex items-start gap-2">
            <span className={`w-2.5 h-2.5 rounded-full mt-1 ${badge.indicator} shrink-0`} />
            <h2 className="text-xs sm:text-sm font-bold text-zinc-100 line-clamp-2 leading-snug tracking-wide">
              {summary.display_name}
            </h2>
          </div>
          {!isCollapsed && (
            <p className="text-[11px] text-zinc-400 truncate mt-0.5">{summary.description}</p>
          )}
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {/* Expand / Collapse Details Toggle (>=48px touch target) */}
          <button
            type="button"
            onClick={() => setIsCollapsed(!isCollapsed)}
            className="min-w-[48px] min-h-[48px] px-2 flex items-center justify-center gap-1 text-[11px] text-zinc-400 hover:text-white transition-colors cursor-pointer"
            aria-label={
              isCollapsed
                ? lang === 'vi'
                  ? 'Mở rộng chi tiết trục đường'
                  : 'Expand corridor card'
                : lang === 'vi'
                ? 'Thu gọn chi tiết trục đường'
                : 'Collapse corridor card'
            }
          >
            <span className="hidden sm:inline">{isCollapsed ? (lang === 'vi' ? 'Chi tiết' : 'Details') : (lang === 'vi' ? 'Thu gọn' : 'Less')}</span>
            <svg
              className={`w-4 h-4 transition-transform duration-200 ${
                isCollapsed ? 'rotate-180' : ''
              }`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M19 9l-7 7-7-7"
              />
            </svg>
          </button>

          {/* Close button (>=48px touch target) */}
          <button
            type="button"
            onClick={onClose}
            className="min-w-[48px] min-h-[48px] flex items-center justify-center text-zinc-400 hover:text-white hover:bg-zinc-800/50 rounded transition-colors cursor-pointer"
            aria-label={lang === 'vi' ? 'Đóng tổng quan trục đường' : 'Close corridor overview'}
          >
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M6 18L18 6M6 6l12 12"
              />
            </svg>
          </button>
        </div>
      </div>

      {/* Compact 1-Line Summary Strip (always visible; minimal footprint over map) */}
      <div className="px-3 py-2 flex items-center justify-between gap-2 text-xs">
        <span className={`font-bold tracking-wide truncate ${badge.text}`}>
          {badge.label}
        </span>
        <div className="flex items-center gap-2 shrink-0 text-[11px] text-zinc-300">
          <span className="font-bold text-white">{estMinutes}m</span>
          {delayMinutes > 0 && (
            <span className="text-amber-400">+{delayMinutes}m</span>
          )}
          <span className="text-zinc-600">·</span>
          <span
            className={
              summary.worst_flood_severity === 'FLOODED_DEEP'
                ? 'font-bold text-rose-400'
                : summary.worst_flood_severity === 'FLOODED_SHALLOW'
                ? 'font-bold text-amber-400'
                : summary.worst_flood_severity === 'WET'
                ? 'text-zinc-300'
                : summary.worst_flood_severity === 'DRY'
                ? 'text-emerald-400'
                : 'text-zinc-400'
            }
          >
            {summary.worst_flood_severity === 'FLOODED_DEEP'
              ? lang === 'vi' ? 'Ngập sâu' : 'Deep flood'
              : summary.worst_flood_severity === 'FLOODED_SHALLOW'
              ? lang === 'vi' ? 'Ngập nông' : 'Shallow'
              : summary.worst_flood_severity === 'WET'
              ? lang === 'vi' ? 'Ướt' : 'Wet'
              : summary.worst_flood_severity === 'DRY'
              ? lang === 'vi' ? 'Khô ráo' : 'Dry'
              : lang === 'vi' ? 'Chưa rõ' : 'Unknown'}
          </span>
        </div>
      </div>

      {/* Expandable Detail Drawer (Actions, Sluice Gates, Checkpoint Strip & Telegram CTA) */}
      {!isCollapsed && (
        <div className="p-3 pt-2 border-t border-zinc-800/80 space-y-3 overflow-y-auto flex-1 min-h-0">
          {(onTogglePolyline || onToggleNavigationAlerts) && (
            <div className="flex items-center gap-2">
              {onTogglePolyline && (
                <button
                  type="button"
                  onClick={onTogglePolyline}
                  className={`flex-1 min-h-[40px] px-2.5 py-1.5 rounded border text-[11px] font-semibold flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
                    showPolyline
                      ? 'border-emerald-700/60 bg-emerald-950/30 text-emerald-300'
                      : 'border-zinc-700 bg-zinc-900 text-zinc-300'
                  }`}
                >
                  <span>{showPolyline ? (lang === 'vi' ? 'Ẩn tuyến trên map' : 'Hide route line') : (lang === 'vi' ? 'Hiện tuyến trên map' : 'Show route line')}</span>
                </button>
              )}
              {onToggleNavigationAlerts && (
                <button
                  type="button"
                  onClick={onToggleNavigationAlerts}
                  className={`flex-1 min-h-[40px] px-2.5 py-1.5 rounded border text-[11px] font-semibold flex items-center justify-center gap-1.5 transition-colors cursor-pointer ${
                    showNavigationAlerts
                      ? 'border-zinc-200 bg-zinc-100 text-zinc-950'
                      : 'border-zinc-700 bg-zinc-900 text-zinc-300 hover:border-zinc-500'
                  }`}
                >
                  <span>{lang === 'vi' ? 'Cảnh báo ngã tư' : 'Turn alerts'}</span>
                </button>
              )}
            </div>
          )}

          {/* Localized Tidal Sluice Gate Status Indicators (Issue #551 / S19-T3) */}
          {summary.tidal_gates && summary.tidal_gates.length > 0 && (
            <div className="space-y-1.5">
              <span className="text-[10px] uppercase tracking-wider font-semibold text-zinc-400 block">
                {lang === 'vi' ? 'Trạng thái cống ngăn triều' : 'Tidal Sluice Gate Status'}
              </span>
              <div className="space-y-1.5">
                {summary.tidal_gates.map(gate => {
                  const isClosed = gate.status === 'CLOSED_PUMPING';
                  const isMaint = gate.status === 'MAINTENANCE';
                  const badgeBorder = isClosed
                    ? 'border-zinc-600 bg-zinc-900'
                    : isMaint
                    ? 'border-amber-800/80 bg-amber-950/30'
                    : 'border-zinc-800 bg-zinc-900/70';
                  const textTone = isClosed
                    ? 'text-zinc-100'
                    : isMaint
                    ? 'text-amber-300'
                    : 'text-zinc-300';

                  return (
                    <div
                      key={gate.gate_id}
                      className={`p-2 rounded border ${badgeBorder} flex flex-col gap-1 text-[11px]`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-zinc-200 truncate">{gate.name}</span>
                        <span className={`font-mono text-[10px] font-bold uppercase shrink-0 ${textTone}`}>
                          {lang === 'vi' ? gate.status_text_vi : gate.status_text_en}
                        </span>
                      </div>
                      <div className="flex items-center justify-between text-[10px] font-mono text-zinc-400">
                        <span>
                          {lang === 'vi' ? 'Hạ lưu sông: ' : 'River: '}
                          <strong className="text-zinc-200">{gate.downstream_level_m.toFixed(2)}m</strong>
                        </span>
                        <span>
                          {lang === 'vi' ? 'Thượng lưu kênh: ' : 'Canal: '}
                          <strong className="text-zinc-200">{gate.upstream_level_m.toFixed(2)}m</strong>
                        </span>
                        {gate.pump_active && (
                          <span className="text-zinc-100 font-semibold">
                            {lang === 'vi' ? 'BƠM HOẠT ĐỘNG' : 'PUMP ON'}
                          </span>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {/* Key Metrics Grid */}
          <div className="grid grid-cols-2 gap-2 text-xs">
            {/* Travel Duration */}
            <div className="bg-zinc-900/80 p-2 rounded border border-zinc-800/60">
              <span className="text-[10px] text-zinc-400 block mb-0.5">
                {lang === 'vi' ? 'Thời gian di chuyển:' : 'Est. Travel Time:'}
              </span>
              <div className="flex items-baseline gap-1">
                <span className="text-base font-bold text-white">{estMinutes}m</span>
                <span className="text-[11px] text-zinc-500">({freeFlowMinutes}m std)</span>
              </div>
              {delayMinutes > 0 && (
                <span className="text-[10px] font-semibold text-amber-400 block mt-0.5">
                  +{delayMinutes} {lang === 'vi' ? 'phút chậm trễ' : 'min delay'}
                </span>
              )}
            </div>

            {/* Flood Severity (VLM / Crowd Verified) */}
            <div className="bg-zinc-900/80 p-2 rounded border border-zinc-800/60">
              <span className="text-[10px] text-zinc-400 block mb-0.5">
                {lang === 'vi' ? 'Trạng thái ngập:' : 'Flood Status:'}
              </span>
              <div className="flex items-baseline gap-1">
                {summary.worst_flood_severity === 'FLOODED_DEEP' ? (
                  <span className="text-sm font-bold text-rose-400">
                    {lang === 'vi' ? 'Ngập sâu' : 'Deep flood'}
                  </span>
                ) : summary.worst_flood_severity === 'FLOODED_SHALLOW' ? (
                  <span className="text-sm font-bold text-amber-400">
                    {lang === 'vi' ? 'Ngập nông' : 'Shallow flood'}
                  </span>
                ) : summary.worst_flood_severity === 'WET' ? (
                  <span className="text-sm font-semibold text-zinc-300">
                    {lang === 'vi' ? 'Đường ướt' : 'Wet road'}
                  </span>
                ) : summary.worst_flood_severity === 'DRY' ? (
                  <span className="text-sm font-semibold text-emerald-400">
                    {lang === 'vi' ? 'Khô ráo' : 'Dry'}
                  </span>
                ) : (
                  <span className="text-sm font-semibold text-zinc-400">
                    {lang === 'vi' ? 'Chưa xác định' : 'Unknown'}
                  </span>
                )}
              </div>
              <span className="text-[10px] text-zinc-500 block mt-0.5">
                {summary.length_km.toFixed(1)} km · {summary.coverage_pct.toFixed(0)}%{' '}
                {lang === 'vi' ? 'phủ sóng' : 'coverage'}
              </span>
            </div>
          </div>

          {/* Camera Checkpoint Strip */}
          {checkpointCams.length > 0 && (
            <div>
              <div className="flex items-center justify-between text-[11px] text-zinc-400 mb-1.5">
                <span>{lang === 'vi' ? 'Điểm quan sát camera:' : 'Corridor Checkpoints:'}</span>
                <span className="text-zinc-500 text-[10px]">
                  {summary.verified_cameras}/{summary.total_cameras} {lang === 'vi' ? 'xác thực' : 'verified'}
                </span>
              </div>
              <div className="flex gap-1.5 overflow-x-auto pb-1 scrollbar-thin">
                {checkpointCams.map((cam) => {
                  const snapshotUrl = getApiUrl(API_ENDPOINTS.SNAPSHOT(cam.id));
                  const thumbFailed = !cam.isOnline || failedThumbIds.has(cam.id);
                  return (
                    <button
                      key={cam.id}
                      type="button"
                      onClick={() => onCameraClick?.(cam)}
                      className="relative min-w-[82px] h-[54px] rounded border border-zinc-800 bg-zinc-900 overflow-hidden shrink-0 group focus:outline-none focus:ring-1 focus:ring-white cursor-pointer"
                      title={cam.displayName || cam.title}
                    >
                      {thumbFailed ? (
                        <div className="w-full h-full flex flex-col items-center justify-center bg-zinc-950/90 text-zinc-500 px-1">
                          <svg className="w-4 h-4 mb-0.5 text-zinc-600" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
                            <path d="M1 1l22 22" strokeLinecap="round" />
                            <path d="M16 16H3a2 2 0 01-2-2V7a2 2 0 012-2h3l2-2h6l2 2h3a2 2 0 012 2v7" strokeLinecap="round" strokeLinejoin="round" />
                          </svg>
                          <span className="text-[8px] font-mono uppercase tracking-wider text-zinc-500">
                            {lang === 'vi' ? 'Mất ảnh' : 'Offline'}
                          </span>
                        </div>
                      ) : (
                        <img
                          src={snapshotUrl}
                          alt={cam.displayName || cam.title || 'Camera checkpoint'}
                          className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                          loading="lazy"
                          onError={() =>
                            setFailedThumbIds(prev => {
                              const next = new Set(prev);
                              next.add(cam.id);
                              return next;
                            })
                          }
                        />
                      )}
                      <div className="absolute inset-x-0 bottom-0 bg-zinc-950/85 px-1 py-0.5 text-[9px] text-zinc-200 truncate">
                        {(cam.displayName || cam.title || '').split(' - ')[1] || 'Camera'}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Telegram Alert CTA Button (>=48px touch target) */}
          <a
            href={telegramDeepLink}
            target="_blank"
            rel="noopener noreferrer"
            className="w-full min-h-[48px] px-4 py-2.5 rounded bg-zinc-900 hover:bg-zinc-800 border border-zinc-700 hover:border-zinc-500 text-xs font-semibold text-zinc-200 hover:text-white flex items-center justify-center gap-2 transition-colors cursor-pointer"
          >
            <svg
              className="w-4 h-4 text-zinc-300 shrink-0"
              fill="currentColor"
              viewBox="0 0 24 24"
            >
              <path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm4.64 6.8c-.15 1.58-.8 5.42-1.13 7.19-.14.75-.42 1-.68 1.03-.58.05-1.02-.38-1.58-.75-.88-.58-1.38-.94-2.23-1.5-.99-.65-.35-1.01.22-1.59.15-.15 2.71-2.48 2.76-2.69a.2.2 0 00-.05-.18c-.06-.05-.14-.03-.21-.02-.09.02-1.49.95-4.22 2.79-.4.27-.76.41-1.08.4-.36-.01-1.04-.2-1.55-.37-.63-.2-1.12-.31-1.08-.66.02-.18.27-.36.74-.55 2.92-1.27 4.86-2.11 5.83-2.52 2.77-1.18 3.35-1.39 3.73-1.39.08 0 .27.02.39.12.1.08.13.19.14.27-.01.06.01.24 0 .37z" />
            </svg>
            <span>
              {lang === 'vi'
                ? 'Nhận cảnh báo trục đường qua Telegram'
                : 'Get corridor alerts via Telegram'}
            </span>
          </a>
        </div>
      )}
    </section>
  );
}
