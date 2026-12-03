/**
 * Playwright e2e spec: Mobile HUD layout deconfliction across iPhone SE (375x667) and iPhone 16 (393x852).
 * Verifies zero overlap between the top header row, lens bar, bottom FABs, and HourlyTimelineScrubber.
 * All assertions are in English per AGENTS.md Rule 1 (zero emoji).
 */
import { test, expect } from '@playwright/test';

const VIEWPORTS = [
  { name: 'iPhone SE', slug: 'iphone-se', width: 375, height: 667 },
  { name: 'iPhone 16', slug: 'iphone-16', width: 393, height: 852 },
];

const MOCK_HOURLY_FORECAST = {
  generated_at: '2026-11-29T19:21:00+07:00',
  advisory: {
    peak_tide_time_window: '19:00 - 21:00',
    peak_tide_level_m: 0.88,
    peak_tide_station: 'Phú An',
    peak_rain_time: '19:00',
    peak_rain_mm: 0.0,
    headline: { vi: 'Thủy triều ổn định, mặt đường khô ráo.', en: 'Tides stable, roads dry.' },
    guidance: { vi: 'Di chuyển bình thường.', en: 'Normal travel conditions.' },
  },
  timeline: [
    {
      hour_offset: 0,
      time: '2026-11-29T19:21:00+07:00',
      time_formatted: '19:21',
      rain_probability_percent: 17,
      rain_mm: 0.0,
      weather_desc: { vi: 'Ít mây', en: 'Partly cloudy' },
      tide_level_phu_an_m: 0.88,
      tide_level_nha_be_m: 0.85,
      tide_alert_level: 'NORMAL',
      tide_alert_label: { vi: 'Bình thường', en: 'Normal' },
      affected_roads: [],
      commuter_risk: 'CLEAR',
      commuter_risk_label: { vi: 'An toàn', en: 'Clear' },
    },
    {
      hour_offset: 1,
      time: '2026-11-29T20:21:00+07:00',
      time_formatted: '20:21',
      rain_probability_percent: 12,
      rain_mm: 0.0,
      weather_desc: { vi: 'Quang mây', en: 'Clear' },
      tide_level_phu_an_m: 0.65,
      tide_level_nha_be_m: 0.62,
      tide_alert_level: 'NORMAL',
      tide_alert_label: { vi: 'Bình thường', en: 'Normal' },
      affected_roads: [],
      commuter_risk: 'CLEAR',
      commuter_risk_label: { vi: 'An toàn', en: 'Clear' },
    },
  ],
};

for (const vp of VIEWPORTS) {
  test.describe(`Mobile HUD layout deconfliction on ${vp.name} (${vp.width}x${vp.height})`, () => {
    test.use({ viewport: { width: vp.width, height: vp.height } });

    test('no overlap between top header, lens controls, bottom FABs, and HourlyTimelineScrubber', async ({ page }) => {
      await page.addInitScript(() => {
        localStorage.setItem('warded_landing_seen_v1', Date.now().toString());
        Object.defineProperty(window, 'Notification', {
          writable: true,
          value: class MockNotification {
            static permission = 'default';
            static requestPermission = () => Promise.resolve('default');
          },
        });
        Object.defineProperty(window, 'PushManager', { writable: true, value: class MockPushManager {} });
        Object.defineProperty(navigator, 'serviceWorker', {
          writable: true,
          value: {
            ready: Promise.resolve({ pushManager: { getSubscription: () => Promise.resolve(null) } }),
            register: () => Promise.resolve({}),
            getRegistration: () => Promise.resolve(undefined),
          },
        });
      });

      await page.route('**/api/forecast/hourly*', async (route) => {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(MOCK_HOURLY_FORECAST),
        });
      });

      await page.goto('/');

      // Top mobile search trigger sits flush near top without persistent banner overlap
      const searchButtons = page.getByRole('button', {
        name: /Tìm camera theo đường, phường|Search cameras by street, ward/i,
      });
      const headerSearchBtn = searchButtons.last();
      await expect(headerSearchBtn).toBeVisible({ timeout: 8_000 });
      const headerSearchBox = await headerSearchBtn.boundingBox();
      expect(headerSearchBox).not.toBeNull();
      expect(headerSearchBox!.y).toBeLessThanOrEqual(24);
      expect(headerSearchBox!.width).toBeGreaterThanOrEqual(180);
      expect(headerSearchBox!.height).toBeGreaterThanOrEqual(48);

      // Map lens pill bar sits below Row 1 header without colliding with Row 1
      const radarLensBtn = page.getByRole('button', { name: /Radar/i }).first();
      await expect(radarLensBtn).toBeVisible({ timeout: 8_000 });
      const radarBox = await radarLensBtn.boundingBox();
      expect(radarBox).not.toBeNull();
      expect(radarBox!.y).toBeGreaterThanOrEqual(headerSearchBox!.y + headerSearchBox!.height - 1);

      // HourlyTimelineScrubber must be visible and bottom FABs must sit strictly above it
      const scrubber = page.getByRole('region', { name: /Hourly tide & rain timeline scrubber|Thanh trượt dự báo/i });
      await expect(scrubber).toBeVisible({ timeout: 8_000 });
      const scrubberBox = await scrubber.boundingBox();
      expect(scrubberBox).not.toBeNull();

      const legendBtn = page.getByRole('button', { name: /Map legend|Chú giải bản đồ/i }).first();
      const nearMeBtn = page.getByRole('button', { name: /Gần tôi|Near me|Vị trí của bạn/i }).first();
      const bottomSearchFab = searchButtons.first();

      for (const fab of [legendBtn, nearMeBtn, bottomSearchFab]) {
        await expect(fab).toBeVisible();
        const fabBox = await fab.boundingBox();
        expect(fabBox).not.toBeNull();
        expect(fabBox!.height).toBeGreaterThanOrEqual(48);
        expect(fabBox!.width).toBeGreaterThanOrEqual(48);
        expect(fabBox!.y + fabBox!.height).toBeLessThanOrEqual(scrubberBox!.y + 1);
      }

      // Also verify the whole layout fits horizontally within viewport width
      expect(scrubberBox!.width).toBeLessThanOrEqual(vp.width);
    });
  });
}

test.describe('Desktop HUD toolbar stability (1440x900)', () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test('toggling LAYERS legend popover does not shift toolbar buttons', async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('warded_landing_seen_v1', Date.now().toString());
    });
    await page.route('**/api/weather*', async (route) => {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ temperature_c: 27, precipitation_probability_percent: 17, weather_code: 1 }),
      });
    });
    await page.goto('/', { waitUntil: 'networkidle' });

    const legendBtn = page.getByRole('button', {
      name: /Toggle map layers & legend|Đóng\/mở lớp & chú giải bản đồ/i,
    });
    const routeBtn = page.getByRole('button', { name: /Lộ trình|My Commute Route|My Route/i }).first();
    await expect(legendBtn).toBeVisible({ timeout: 8_000 });
    await expect(routeBtn).toBeVisible();
    await page.waitForTimeout(200);

    const legendBefore = await legendBtn.boundingBox();
    const routeBefore = await routeBtn.boundingBox();
    expect(legendBefore).not.toBeNull();
    expect(routeBefore).not.toBeNull();

    await legendBtn.click();

    const legendAfter = await legendBtn.boundingBox();
    const routeAfter = await routeBtn.boundingBox();
    expect(legendAfter).not.toBeNull();
    expect(routeAfter).not.toBeNull();
    expect(Math.abs(legendAfter!.x - legendBefore!.x)).toBeLessThanOrEqual(1);
    expect(Math.abs(legendAfter!.y - legendBefore!.y)).toBeLessThanOrEqual(1);
    expect(Math.abs(routeAfter!.y - routeBefore!.y)).toBeLessThanOrEqual(1);
  });
});
