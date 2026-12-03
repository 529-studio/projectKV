# 608 P3 — Slim web: remove congestion forecast, flood depth meters, and vehicle profiles

## Context

Following P1 (`#612`, `/predict` v2 severity-only engine) and P2 (`#613`, Go backend
cleanup deleting `/api/v1/cameras/:id/forecast`, `/api/roads/:road_key/history`,
and all physical `flood_depth_cm` / `flood_hazard_level` / `pcu_total` /
`saturation_index` / `?vehicle=` fields), the web app still contained the retired
components, DTO fields, polling hooks, and P0 `FEATURE_FLAGS` workarounds.

Meanwhile, Open-Meteo weather and Phu An / Nha Be tidal timeline components
(`useHourlyForecast`, `HourlyTimelineScrubber`, `/api/forecast/hourly`) and
VLM/crowd `flood_severity` (`DRY`, `WET`, `FLOODED_SHALLOW`, `FLOODED_DEEP`)
remain canonical and were intentionally preserved.

## Decision

P3 permanently deletes the deprecated web surfaces and aligns client types,
routing passability, and tooltips with the Go backend contract:

- **Deleted 18 obsolete files** covering congestion `ForecastTimeline`,
  monocular depth/hazard meters (`HazardDepthChip`, `hazardUtils`, `hazardDisplay`),
  corridor depth spark-ribbons (`CorridorTrends`, `useCorridorHistory`,
  `corridorHistory`), and vehicle clearance profiles (`VehicleProfileSelector`,
  `types/vehicle`, `vehicleHazardUtils`).
- **Removed P0 build-time feature flags** (`FEATURE_FLAGS`,
  `NEXT_PUBLIC_ENABLE_FORECAST`, `NEXT_PUBLIC_ENABLE_FLOOD_DEPTH_HAZARD`) from
  `config/constants.ts`, `utils/trafficUtils.ts`, `CameraModal.tsx`,
  `CorridorRouteLayer.tsx`, `app/page.tsx`, and `apps/web/Dockerfile`.
- **Canonical severity-only passability & UI**:
  - `commuteRouteUtils.ts` and `navigationAlertUtils.ts` evaluate passability purely
    from `flood_severity` (`FLOODED_DEEP` => `IMPASSABLE`, `FLOODED_SHALLOW` =>
    `CAUTION`) and traffic `severity` (`HEAVY` / `CONGESTED` => `CAUTION`).
  - `MapComponent.tsx` derives cluster badge tiers directly from
    `flood_severity`; `PinnedDock.tsx` and `PhuongTreeFilter.tsx` render concise
    severity badges from `FLOOD_I18N` when active flooding/wetness is observed.
  - `hotsetUtils.ts` renders tooltips and marker colors from canonical traffic
    `severity` without `pcu_total` or `saturation_index`.
- **Map-first UI declutter & interaction fixes**:
  - `PhuongTreeFilter.tsx` auto-switches to the `corridors` tab when selecting a
    corridor pill without an active ward filter and smoothly scrolls the expanded
    corridor row into view inside the sidebar container (`scrollIntoView`), plus
    collapses the sidebar toggleable (`«` / `»`) and hides the dry citywide banner.
  - `MapComponent.tsx`, `CorridorRouteLayer.tsx`, and `HexOverlay.tsx` guard
    `fitBounds` with a logical `filterKey` transition ref and `isMapDraggingRef`
    (`dragstart` / `dragend`), remove duplicate `fitBounds` calls and `mousedown`
    `preventDefault()`, and ignore clicks after drags (`> 6px`) so SSE camera
    updates never snap the user's panned viewport back onto the selected corridor.
  - Decluttered `page.tsx`, `CorridorOverviewCard.tsx`, `HourlyTimelineScrubber.tsx`,
    `PinnedDock.tsx`, `MapLegend.tsx`, and `TrafficSyncBanner.tsx`: moved Web Push
    opt-in, camera counts, and secondary dock presets into popovers/drawers,
    defaulted corridor overview & hourly scrubber cards to collapsed summaries,
    auto-dismissed `TrafficSyncBanner` once verdicts load, moved Zoom controls to
    `topright`, and set tablet (`< 1024px`) sidebar to start collapsed.

## Verification

- `apps/web`: `npx tsc --noEmit`, `npm test` (89 suites, 437 tests),
  `npx eslint --no-cache src`, and `npm run build` static export passed cleanly
  after the final edit.
- Live E2E check against `services/go-server` (`:3000`) + Next dev/static UI
  (`:3001`) in Playwright across **Desktop (`1440x900`)**, **Tablet (`768x1024`)**,
  and **Mobile (`390x844`)**: confirmed 200 OK across `/api/cameras`,
  `/api/corridors/commute-eval` (without `?vehicle=`), `/api/roads/*/route`,
  `/api/forecast/hourly`, zero requests to deleted `/forecast` or `/history`
  endpoints, zero JS console/CORS errors, zero horizontal overflow, clean
  non-overlapping top/bottom HUD layout across all 3 viewports, sidebar corridor
  auto-scroll, and uninterrupted sustained hold-drag map panning without snap-back.
