'use client';
import { useState, useEffect } from 'react';
import { motion, AnimatePresence } from 'framer-motion';

export interface TrafficSyncBannerProps {
  analysisEnabled: boolean;
  verdictsCount: number;
  lang?: 'vi' | 'en';
}

export default function TrafficSyncBanner({
  analysisEnabled,
  verdictsCount,
  lang = 'vi',
}: TrafficSyncBannerProps) {
  // Hide as soon as live AI verdicts are populated to avoid covering top map controls.
  const [dismissed, setDismissed] = useState(verdictsCount > 0);

  useEffect(() => {
    if (verdictsCount > 0 && !dismissed) {
      setDismissed(true);
    }
  }, [verdictsCount, dismissed]);

  if (!analysisEnabled || dismissed) {
    return null;
  }

  return (
    <div className="fixed top-[106px] md:top-[64px] left-1/2 -translate-x-1/2 z-[850] pointer-events-none w-auto max-w-[calc(100vw-24px)] sm:max-w-sm">
      <AnimatePresence>
        <motion.div
          initial={{ opacity: 0, y: -8, scale: 0.96 }}
          animate={{ opacity: 1, y: 0, scale: 1 }}
          exit={{ opacity: 0, y: -8, scale: 0.96 }}
          transition={{ duration: 0.2, ease: 'easeOut' }}
          className="pointer-events-auto flex items-center gap-2 px-3 py-1.5 rounded-full bg-zinc-950/90 border border-zinc-800 text-zinc-300 font-mono text-[11px] shadow-xl backdrop-blur-md select-none"
          role="status"
          aria-live="polite"
        >
          <span className="flex h-2 w-2 relative shrink-0">
            <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-amber-400 opacity-75" />
            <span className="relative inline-flex rounded-full h-2 w-2 bg-amber-400" />
          </span>

          <span className="text-zinc-200 font-medium truncate">
            {lang === 'vi'
              ? 'Đang kết nối dữ liệu AI...'
              : 'Connecting AI analysis...'}
          </span>

          <button
            type="button"
            onClick={() => setDismissed(true)}
            className="text-zinc-500 hover:text-white transition-colors p-0.5 rounded focus:outline-none shrink-0"
            aria-label={lang === 'vi' ? 'Đóng thông báo' : 'Dismiss notice'}
            title={lang === 'vi' ? 'Đóng thông báo' : 'Dismiss notice'}
          >
            <span className="text-xs font-bold leading-none block">✕</span>
          </button>
        </motion.div>
      </AnimatePresence>
    </div>
  );
}
