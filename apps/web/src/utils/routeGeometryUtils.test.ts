import { describe, test } from 'node:test';
import assert from 'node:assert/strict';
import {
  SEGMENT_COLORS,
  buildColoredRouteSegments,
  computeBearingDegrees,
  getRouteMidpoint,
  parseEndpointsFromDescription,
  sampleDirectionalChevrons,
  type LatLngTuple,
} from './routeGeometryUtils.ts';

describe('routeGeometryUtils — Path-Finding Segment & Waypoint Utilities', () => {
  const sampleRoute: LatLngTuple[] = [
    [10.770, 106.700],
    [10.780, 106.695],
    [10.790, 106.690],
    [10.800, 106.685],
  ];

  test('buildColoredRouteSegments partitions route by checkpoint verdicts without uniform wash', () => {
    const segments = buildColoredRouteSegments(sampleRoute, [
      { lat: 10.771, lng: 106.6995, severity: 'CLEAR', flood_severity: 'DRY', stale: false },
      { lat: 10.785, lng: 106.6925, severity: 'CONGESTED', flood_severity: 'DRY', stale: false },
      { lat: 10.799, lng: 106.6855, severity: 'MODERATE', flood_severity: 'DRY', stale: false },
    ]);

    assert.ok(segments.length >= 2, 'Expected multiple colored route segments');
    assert.equal(segments[0].color, SEGMENT_COLORS.CLEAR);
    assert.ok(
      segments.some((s) => s.color === SEGMENT_COLORS.DANGER),
      'Expected congested stretch to render danger color'
    );
  });

  test('buildColoredRouteSegments renders default green when checkpoints are missing or stale', () => {
    const emptySegments = buildColoredRouteSegments(sampleRoute, []);
    assert.equal(emptySegments.length, 1);
    assert.equal(emptySegments[0].color, SEGMENT_COLORS.UNKNOWN);

    const staleSegments = buildColoredRouteSegments(sampleRoute, [
      { lat: 10.775, lng: 106.697, severity: 'CLEAR', stale: true },
      { lat: 10.795, lng: 106.687, severity: 'CONGESTED', stale: true },
    ]);
    assert.equal(staleSegments.length, 1);
    assert.equal(staleSegments[0].color, SEGMENT_COLORS.UNKNOWN);
  });

  test('computeBearingDegrees produces accurate compass azimuths', () => {
    const north = computeBearingDegrees([10.77, 106.70], [10.78, 106.70]);
    const east = computeBearingDegrees([10.77, 106.70], [10.77, 106.71]);
    assert.ok(north < 1 || north > 359, `Expected ~0 deg North, got ${north}`);
    assert.ok(Math.abs(east - 90) < 1, `Expected ~90 deg East, got ${east}`);
  });

  test('sampleDirectionalChevrons spaces chevrons safely away from route endpoints', () => {
    const chevrons = sampleDirectionalChevrons(sampleRoute, 750);
    assert.ok(chevrons.length >= 2, `Expected >=2 chevrons on ~3.7km route, got ${chevrons.length}`);
    for (const ch of chevrons) {
      assert.ok(ch.bearingDeg >= 0 && ch.bearingDeg < 360);
    }
  });

  test('getRouteMidpoint interpolates balanced coordinate along polyline', () => {
    const mid = getRouteMidpoint(sampleRoute);
    assert.ok(mid !== null);
    assert.ok(Math.abs(mid[0] - 10.785) < 0.002);
    assert.ok(Math.abs(mid[1] - 106.6925) < 0.002);
  });

  test('parseEndpointsFromDescription extracts first and last landmarks cleanly', () => {
    const parsed = parseEndpointsFromDescription('Ngã 7 Lý Thái Tổ - Hàng Xanh - Cầu Sài Gòn');
    assert.equal(parsed.startLabel, 'Ngã 7 Lý Thái Tổ');
    assert.equal(parsed.endLabel, 'Cầu Sài Gòn');
  });
});
