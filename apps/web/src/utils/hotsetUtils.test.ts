import { test, describe } from 'node:test';
import assert from 'node:assert';
import {
  SATURATION_COLORS,
  getSeverityColor,
  isHotsetCongestedSeverity,
  isHotsetStatusValid,
  getHotsetMarkerStyle,
  buildHotsetTooltipSection,
  parseHotsetStatusMap,
  fetchHotsetStatus,
  type HotsetCameraStatus,
  type HotsetStatusResponse,
} from './hotsetUtils.ts';
import { HOTSET_LEGEND_I18N, API_ENDPOINTS } from '../config/constants.ts';

describe('Hot Set Severity Utilities (Issue #251 / Issue #608 P3)', () => {
  test('SATURATION_COLORS matches exact design specifications', () => {
    assert.strictEqual(SATURATION_COLORS.CLEAR, '#10b981');
    assert.strictEqual(SATURATION_COLORS.MODERATE, '#f59e0b');
    assert.strictEqual(SATURATION_COLORS.CONGESTED, '#ef4444');
  });

  test('API_ENDPOINTS contains HOTSET_STATUS', () => {
    assert.strictEqual(API_ENDPOINTS.HOTSET_STATUS, '/api/v1/cameras/hotset/status');
  });

  test('HOTSET_LEGEND_I18N provides exact bilingual strings without emojis', () => {
    assert.strictEqual(HOTSET_LEGEND_I18N.CLEAR.vi, 'Thông thoáng');
    assert.strictEqual(HOTSET_LEGEND_I18N.MODERATE.vi, 'Đông xe');
    assert.strictEqual(HOTSET_LEGEND_I18N.CONGESTED.vi, 'Ùn ứ');

    assert.strictEqual(HOTSET_LEGEND_I18N.CLEAR.en, 'Clear');
    assert.strictEqual(HOTSET_LEGEND_I18N.MODERATE.en, 'Moderate');
    assert.strictEqual(HOTSET_LEGEND_I18N.CONGESTED.en, 'Congested');
  });

  test('getSeverityColor maps traffic severity accurately', () => {
    assert.strictEqual(getSeverityColor('CLEAR'), '#10b981');
    assert.strictEqual(getSeverityColor('MODERATE'), '#f59e0b');
    assert.strictEqual(getSeverityColor('HEAVY'), '#ef4444');
    assert.strictEqual(getSeverityColor('CONGESTED'), '#ef4444');
    assert.strictEqual(getSeverityColor('UNKNOWN'), '#ffffff');
  });

  test('isHotsetCongestedSeverity identifies heavy and congested severity', () => {
    assert.strictEqual(isHotsetCongestedSeverity('CLEAR'), false);
    assert.strictEqual(isHotsetCongestedSeverity('MODERATE'), false);
    assert.strictEqual(isHotsetCongestedSeverity('HEAVY'), true);
    assert.strictEqual(isHotsetCongestedSeverity('CONGESTED'), true);
  });

  test('isHotsetStatusValid requires fresh, non-empty, non-UNKNOWN severity', () => {
    assert.strictEqual(isHotsetStatusValid(null), false);
    assert.strictEqual(isHotsetStatusValid(undefined), false);

    assert.strictEqual(isHotsetStatusValid({
      camera_id: 'cam-1',
      severity: 'CLEAR',
      confidence: 0.9,
      source: 'onnx',
      observed_at: new Date().toISOString(),
      stale: true,
    }), false);

    assert.strictEqual(isHotsetStatusValid({
      camera_id: 'cam-2',
      severity: 'UNKNOWN',
      confidence: 0.0,
      source: 'fallback',
      observed_at: new Date().toISOString(),
      stale: false,
    }), false);

    assert.strictEqual(isHotsetStatusValid({
      camera_id: 'cam-3',
      severity: '',
      confidence: 0.0,
      source: 'fallback',
      observed_at: new Date().toISOString(),
      stale: false,
    }), false);

    assert.strictEqual(isHotsetStatusValid({
      camera_id: 'cam-4',
      severity: 'CLEAR',
      confidence: 0.95,
      source: 'onnx',
      observed_at: new Date().toISOString(),
      stale: false,
    }), true);
  });

  test('getHotsetMarkerStyle handles non-hotset, fresh, stale, and unknown statuses', () => {
    const nonHotOnline = getHotsetMarkerStyle(null, true);
    assert.strictEqual(nonHotOnline.isHotset, false);
    assert.strictEqual(nonHotOnline.fillColor, '#ffffff');
    assert.strictEqual(nonHotOnline.isCongested, false);
    assert.strictEqual(nonHotOnline.isStale, false);

    const nonHotOffline = getHotsetMarkerStyle(null, false);
    assert.strictEqual(nonHotOffline.fillColor, '#52525b');

    const clearCam: HotsetCameraStatus = {
      camera_id: 'cam-1',
      severity: 'CLEAR',
      confidence: 0.95,
      source: 'onnx',
      observed_at: new Date().toISOString(),
      stale: false,
    };
    const clearStyle = getHotsetMarkerStyle(clearCam, true);
    assert.strictEqual(clearStyle.isHotset, true);
    assert.strictEqual(clearStyle.fillColor, '#10b981');
    assert.strictEqual(clearStyle.isCongested, false);
    assert.strictEqual(clearStyle.isStale, false);

    const congestedCam: HotsetCameraStatus = {
      camera_id: 'cam-2',
      severity: 'CONGESTED',
      confidence: 0.98,
      source: 'onnx',
      observed_at: new Date().toISOString(),
      stale: false,
    };
    const congestedStyle = getHotsetMarkerStyle(congestedCam, true);
    assert.strictEqual(congestedStyle.isHotset, true);
    assert.strictEqual(congestedStyle.fillColor, '#ef4444');
    assert.strictEqual(congestedStyle.isCongested, true);
    assert.strictEqual(congestedStyle.isStale, false);

    const staleCam: HotsetCameraStatus = {
      ...congestedCam,
      stale: true,
    };
    const staleStyle = getHotsetMarkerStyle(staleCam, true);
    assert.strictEqual(staleStyle.isHotset, true);
    assert.strictEqual(staleStyle.isStale, true);
    assert.strictEqual(staleStyle.fillColor, '#ffffff');
    assert.strictEqual(staleStyle.isCongested, false);

    const staleOfflineStyle = getHotsetMarkerStyle(staleCam, false);
    assert.strictEqual(staleOfflineStyle.fillColor, '#52525b');

    const unknownCam: HotsetCameraStatus = {
      camera_id: 'cam-3',
      severity: 'UNKNOWN',
      confidence: 0.0,
      source: 'fallback',
      observed_at: new Date().toISOString(),
      stale: false,
    };
    const unknownStyle = getHotsetMarkerStyle(unknownCam, true);
    assert.strictEqual(unknownStyle.isHotset, true);
    assert.strictEqual(unknownStyle.fillColor, '#ffffff');
    assert.strictEqual(unknownStyle.isCongested, false);
  });

  test('buildHotsetTooltipSection formats severity without emojis, and omits for UNKNOWN', () => {
    const cam: HotsetCameraStatus = {
      camera_id: 'cam-1',
      severity: 'CONGESTED',
      confidence: 0.98,
      source: 'onnx',
      observed_at: new Date().toISOString(),
      stale: false,
    };

    const viTooltip = buildHotsetTooltipSection(cam, 'vi');
    assert.match(viTooltip, /Giao thông:.*Ùn tắc/);
    assert.doesNotMatch(viTooltip, /[\u{1F300}-\u{1FAFF}]/u);

    const enTooltip = buildHotsetTooltipSection(cam, 'en');
    assert.match(enTooltip, /Traffic:.*Congested/);

    const unknownCam: HotsetCameraStatus = {
      camera_id: 'cam-2',
      severity: 'UNKNOWN',
      confidence: 0.0,
      source: 'fallback',
      observed_at: new Date().toISOString(),
      stale: false,
    };
    assert.strictEqual(buildHotsetTooltipSection(unknownCam, 'vi'), '');
    assert.strictEqual(buildHotsetTooltipSection(unknownCam, 'en'), '');
  });

  test('parseHotsetStatusMap converts raw API response into camera_id Map', () => {
    const raw: HotsetStatusResponse = {
      total: 2,
      updated_at: '2026-10-16T15:00:00Z',
      cameras: [
        {
          camera_id: 'cam-1',
          severity: 'CLEAR',
          confidence: 0.9,
          source: 'onnx',
          observed_at: '2026-10-16T15:00:00Z',
          stale: false,
        },
        {
          camera_id: 'cam-2',
          severity: 'CONGESTED',
          confidence: 0.99,
          source: 'onnx',
          observed_at: '2026-10-16T15:00:00Z',
          stale: false,
        },
      ],
    };

    const map = parseHotsetStatusMap(raw);
    assert.strictEqual(map.size, 2);
    assert.strictEqual(map.get('cam-1')?.severity, 'CLEAR');
    assert.strictEqual(map.get('cam-2')?.severity, 'CONGESTED');

    assert.strictEqual(parseHotsetStatusMap(null).size, 0);
    assert.strictEqual(parseHotsetStatusMap(undefined).size, 0);
  });

  test('fetchHotsetStatus fetches, parses, and handles errors gracefully', async () => {
    const mockData = {
      total: 2,
      updated_at: '2026-10-16T15:30:00Z',
      cameras: [
        {
          camera_id: 'cam-arterial-1',
          severity: 'MODERATE',
          confidence: 0.95,
          source: 'onnx',
          observed_at: '2026-10-16T15:30:00Z',
          stale: false,
        },
        {
          camera_id: 'cam-arterial-2',
          severity: 'CONGESTED',
          confidence: 0.99,
          source: 'onnx',
          observed_at: '2026-10-16T15:30:00Z',
          stale: false,
        },
      ],
    };

    const mockFetch = (async () => ({
      ok: true,
      status: 200,
      json: async () => mockData,
    })) as unknown as typeof fetch;

    const successRes = await fetchHotsetStatus('/api/v1/cameras/hotset/status', mockFetch);
    assert.strictEqual(successRes.total, 2);
    assert.strictEqual(successRes.hotsetStatus.size, 2);
    assert.strictEqual(successRes.hotsetStatus.get('cam-arterial-2')?.severity, 'CONGESTED');

    const errFetch = (async () => ({
      ok: false,
      status: 503,
      json: async () => ({}),
    })) as unknown as typeof fetch;

    const errRes = await fetchHotsetStatus('/api/v1/cameras/hotset/status', errFetch);
    assert.strictEqual(errRes.total, 0);
    assert.strictEqual(errRes.error, 'HTTP error 503');

    const throwFetch = (async () => {
      throw new Error('Connection refused');
    }) as unknown as typeof fetch;

    const throwRes = await fetchHotsetStatus('/api/v1/cameras/hotset/status', throwFetch);
    assert.strictEqual(throwRes.total, 0);
    assert.strictEqual(throwRes.error, 'Connection refused');

    const abortFetch = (async () => {
      const err = new Error('The user aborted a request.');
      err.name = 'AbortError';
      throw err;
    }) as unknown as typeof fetch;

    const abortRes = await fetchHotsetStatus('/api/v1/cameras/hotset/status', abortFetch);
    assert.strictEqual(abortRes.error, null);
  });
});
