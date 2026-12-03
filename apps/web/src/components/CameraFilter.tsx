'use client';
import React from 'react';
import { CAMERA_FILTER_I18N } from '../utils/cameraFilterUtils';

interface CameraFilterProps {
  hideOfflineCameras: boolean;
  onToggleHideOffline: () => void;
  visibleCount: number;
  totalCount: number;
  lang?: 'vi' | 'en';
}

export default function CameraFilter({
  hideOfflineCameras,
  onToggleHideOffline,
  visibleCount,
  totalCount,
  lang = 'vi',
}: CameraFilterProps) {
  const counterText = CAMERA_FILTER_I18N.COUNTER[lang](visibleCount, totalCount);
  const buttonText = hideOfflineCameras
    ? CAMERA_FILTER_I18N.SHOW_OFFLINE_BTN[lang]
    : CAMERA_FILTER_I18N.HIDE_OFFLINE_BTN[lang];
  const tooltipText = CAMERA_FILTER_I18N.TOOLTIP[lang](hideOfflineCameras);

  return (
    <div className="flex flex-col gap-1.5 w-full pointer-events-auto">
      {/* Camera Counter Badge */}
      <div
        className="w-full bg-zinc-900/90 border border-zinc-800 text-zinc-300 px-3 py-2 rounded-lg font-mono text-xs select-none flex items-center gap-2 transition-all"
        role="status"
        aria-live="polite"
      >
        <span
          className={`w-1.5 h-1.5 rounded-full shrink-0 ${
            hideOfflineCameras ? 'bg-emerald-400' : 'bg-zinc-500'
          }`}
        />
        <span className="font-semibold text-zinc-200 text-[11px] sm:text-xs truncate">
          {counterText}
        </span>
      </div>

      {/* Offline Filter Toggle Button */}
      <button
        type="button"
        onClick={onToggleHideOffline}
        title={tooltipText}
        aria-label={buttonText}
        aria-pressed={hideOfflineCameras}
        className={`w-full px-3 py-2 rounded-lg font-mono text-[11px] sm:text-xs font-semibold border transition-all cursor-pointer flex items-center justify-between gap-2 active:scale-[0.99] select-none ${
          hideOfflineCameras
            ? 'bg-emerald-950/50 border-emerald-700/70 text-emerald-200 hover:bg-emerald-950/70'
            : 'bg-zinc-900/90 border-zinc-700 text-zinc-200 hover:bg-zinc-800 hover:border-zinc-500 hover:text-white'
        }`}
      >
        <span className="leading-snug text-left">{buttonText}</span>
        <span
          className={`text-[10px] font-bold uppercase tracking-wider px-1.5 py-0.5 rounded shrink-0 ${
            hideOfflineCameras
              ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/40'
              : 'bg-zinc-800 text-zinc-400 border border-zinc-700'
          }`}
        >
          {hideOfflineCameras ? (lang === 'vi' ? 'Đang ẩn' : 'Hidden') : (lang === 'vi' ? 'Hiện hết' : 'All')}
        </span>
      </button>
    </div>
  );
}
