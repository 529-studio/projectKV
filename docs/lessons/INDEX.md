# Lessons Index

One row per engineering lesson. The full text lives in the linked file; this index
is the only part an agent should read by default. Rows 1-61 are archived in
[INDEX-archive.md](INDEX-archive.md); read that file when a task touches the older
ingest, crawler or roadmap guardrails it records.

|#|Lesson|Mandatory guardrail|File|
|---|---|---|---|
|62|Offline SAM Pre-Labeling Parity|Host guard enforces AVX2; decouple local from R2 snapshot.|[L62](L62-offline-sam-prelabeling-provenance-and-dual-layer-storage-parity.md)|
|63|VLM Array Unmarshal|cvclient falls back to []verdictJSON, extracts arr[0].|[L63](L63-vlm-structured-output-variance-and-array-unmarshal-resilience.md)|
|64|First Segmentation OpenVINO|water_puddle IoU must beat null baseline.|[L64](L64-first-segmentation-cycle-openvino-fp16-and-map-gating.md)|
|65|Roadway Region Sidecars|roadway_regions.json sidecar per split.|[L65](L65-directional-roadway-polygons-sidecar-and-per-direction-ground-truth.md)|
|66|Self-Referential Test Trap|Extract decisions into pure functions.|[L66](L66-self-referential-tests-and-silent-fallbacks-hide-the-live-path.md)|
|67|Upsert-Only State Limitations|Append-only history with idempotent keys, UTC.|[L67](L67-upsert-only-state-tables-cannot-feed-time-series-models.md)|
|68|Chronological Split Boundary Leak|Purge training samples crossing cutoff.|[L68](L68-chronological-split-horizon-boundary-leakage.md)|
|69|Hardcoded Fixture Shortcuts|Dynamic artifact loader; fail-closed guards.|[L69](L69-hardcoded-prototype-fixtures-and-the-cost-of-shortcuts.md)|
|70|Semantic Taxonomy Drift|Reconcile zone/ward taxonomy.|[L70](L70-canonical-zone-and-ward-subscription-taxonomy.md)|
|71|Directional Ingestion & Pinning|Polygon assignment in cv-engine.|[L71](L71-directional-runtime-ingestion-and-worst-direction-pinning.md)|
|72|Schema Assertions|Assert migration readiness at boot.|[L72](L72-fail-fast-schema-assertions-and-nonblocking-batch-retention.md)|
|73|As-Of Weather Feature Store|Append-only weather; as-of join with 30m cutoff.|[L73](L73-asof-weather-feature-store-and-ablation-gating.md)|
|74|Frontend Forecast Gating|Fail-closed checks (ok/stale), 95% CI band.|[L74](L74-frontend-forecast-contract-gating-and-uncertainty-visualization.md)|
|75|Segmentation Dataset Group Split|Group split by camera/date; IoU >= 0.612, mAP >= 0.496.|[L75](L75-segmentation-dataset-v2-group-splitting-and-retraining-gates.md)|
|76|Inference Worker Co-Tenancy|Recompute cgroup invariants; cron gate exits 1; clamp anchors.|[L76](L76-inference-worker-cotenancy-and-adaptive-loadshedding.md)|
|77|Evidence Gate & Synthetic Ban|No synthetic fixtures; authentic timestamps; entropy >= 3.0.|[L77](L77-evidence-integrity-gate-and-synthetic-prohibition.md)|
|78|Unattended Soak Replay Ingestion|24/7 harvester; 11,905 real-frame replay; process soak.|[L78](L78-unattended-soak-and-proof-archive-ingestion.md)|
|79|Roadway Registry Scale-Out|59-camera dual Hot Set; IoU < 0.05; capacity sum 1.0.|[L79](L79-directional-roadway-registry-scaleout.md)|
|80|Automated Refit & Promotion|Stdlib Ridge; chronological gate; atomic promotion.|[L80](L80-automated-forecast-refit-and-live-deployment.md)|
|81|Temporal Baseline Ratchet|No clock-dependent baselines; SUPERSEDED lifecycle.|[L81](L81-temporal-baseline-ratchet-and-approval-gate-concurrency.md)|
|82|Authentic Artifact Protection|Real export only; refuse untrained heads; test resolutions.|[L82](L82-authentic-model-artifacts-and-untrained-head-guard.md)|
|83|Native Protection & CI Gates|Verify native controls; migrate checks before delete.|[L83](L83-native-github-protection-and-ci-gate-consolidation.md)|
|84|Forecast Refit Daemon Locking|fcntl.flock daemon locking; state quarantine; row gating.|[L84](L84-forecast-refit-daemon-and-singleflight-locking.md)|
|85|Commuter Geolocation Bands|250m bands; clock-free comparator; zero coordinate leak.|[L85](L85-commuter-geolocation-banded-sorting.md)|
|86|RFC3339Nano Timestamp Precision|Fixed 9-digit layout; microsecond truncation; UTC invariants.|[L86](L86-rfc3339nano-9digit-timestamps-microsecond-truncation.md)|
|87|JWT & CORS Whitelist|Verify RS256 & aud via JWKS; whitelist CORS.|[L87](L87-cryptographic-jwt-verification-and-cors-origin-whitelisting.md)|
|88|Proxy OOM Bounds & Gzip Order|Cap upstream reads via io.LimitReader; order gzip outer.|[L88](L88-proxy-oom-bounds-and-compression-middleware-ordering.md)|
|89|Unified SSE, Canvas & Memory Bounds|Single EventSource; ref mirror breaks loop; preferCanvas.|[L89](L89-unified-sse-stream-provider-canvas-rendering-and-visibility-throttling.md)|
|90|Physical Depth Monotonic Drops|Avoidance is hazard; physical cm depth; latch drops; no fake levels.|[L90](L90-physical-depth-hazard-classification.md)|
|91|Staging Proxy Tunnel Alignment|Bind proxy to tunnel HTTP entrypoint; avoid phantom certresolvers.|[L91](L91-staging-reverse-proxy-entrypoint-and-tunnel-alignment.md)|
|92|Issue-Keyed Lesson Files|Name files after issue; fail-closed webhook without secret.|[402](402-telegram-bot-and-web-subscription.md)|
|93|Real Provenance Verification|Exact timestamp & hash join; purge dead labels; retrain gate.|[411](411-dataset-v3-provenance-and-avx2-evidence.md)|
|94|SSE Sanitizer Body Buffering Bypass|Streaming content bypasses body buffer; explicit Flusher check.|[420](420-sse-streaming-sanitizer-buffering.md)|
|95|Decompose Monolithic Composition|Factor main.go into adapters, jobs, routes; test go run.|[425](425-decompose-monolithic-cmd-server-main.md)|
|96|Moore Boundary Tracing|Pixel/backtrack state; 8-connected merge; restores SAM yield.|[438](438-moore-boundary-tracing-jacobs-criterion.md)|
|97|Dead Camera Error Isolation|Isolate 404/5xx feeds from breaker; export 24h metrics.|[441](441-feed-error-breaker-isolation-and-health-observability.md)|
|98|Litestream R2 Restore Drill|Backups are hypotheses until drill restores SQLite DB.|[442](442-litestream-r2-replication-and-restore-drill.md)|
|99|Map Clustering Severity Bubble-Up|Clusters bubble up deepest hazard; fallback tiles avoid blanks.|[443](443-commuter-map-clustering-and-hazard-depth.md)|
|100|Forecast Weather Parity Gating|Mirror Go feature store in Python; require skill gating.|[444](444-forecast-weather-parity-and-skill-gating.md)|
|101|Cluster Deconfliction|Repel overlapping clusters; separate toolbar row.|[452](452-map-cluster-collision-and-toolbar-deconfliction.md)|
|102|Adaptive Clustering & Smart Lens|Zoom-adaptive clustering; smart lens defaults; cut clutter.|[454](454-adaptive-macro-clustering-and-smart-lens.md)|
|103|SVG Geometry Origin & Hit Targets|Anchor SVG transform origins; expand transparent hit targets.|[456](456-svg-forecast-dot-transform-origin-and-hit-targets.md)|
|104|Leaflet Zoom Lifecycle Split|Rebuild clusters on zoomend; leap +2 on macro click.|[460](460-macro-cluster-zoomend-reactive-trigger.md)|
|105|Lore Verifiable Ontology Setup|Ingest commits into Lore ontology; configure MCP.|[463](463-lore-verifiable-memory-setup-opencode-agy.md)|
|106|Doppler Radar Virga Gating|Keep >=30 dBZ convective cores; label THÔNG THOÁNG.|[465](465-radar-virga-suppression-and-traffic-label.md)|
|107|Arterial Corridor GeoJSON Routing|Aggregate congestion along arteries; GeoJSON; cache.|[475](475-arterial-corridor-hazard-and-route-geojson.md)|
|108|Route Polylines & Cards|Route polylines; Leaflet deconfliction; bilingual cards.|[476](476-commuter-route-polyline-and-card.md)|
|109|Mobile Dvh & Safe Targets|100dvh avoids shift; >=48px targets; drawer snap.|[477](477-mobile-ergonomics-and-safe-area.md)|
|110|Telegram Corridor Hazard Alerts|Corridor subscriptions; 15m debounce; health alerts.|[478](478-telegram-corridor-hazard-alerts.md)|
|111|Adaptive CV Load Shedding|Shed stale frames (>60s) with 429; 320px downscale; soak.|[479](479-cv-engine-load-shedding-soak.md)|
|112|Automated DR Restore Webhook|Weekly 03:00 UTC cron; universal webhook alerts; 4xx fast-fail.|[480](480-automated-restore-drill-webhook.md)|
|113|Resilient Address Search Sanitizer|Strip house/alley numbers; match street catalog.|[484](484-resilient-address-search-sanitizer.md)|
|114|Overlay Stacks Shared Flow|Overlays need shared flow for space; no magic offsets.|[494](494-corridor-card-overlay-stack.md)|
|115|Vehicle Clearance Hazard|Dynamic thresholding from vehicle clearance; adapt to clearance.|[510](510-vehicle-clearance-profiles-and-dynamic-hazard.md)|
|116|Hourly Tidal Tide & Rain Scrubber|7-constituent tide model + rain; normal flow scrubber.|[511](511-hourly-tidal-and-convective-rain-timeline.md)|
|117|My-Route Personal Glance|3s eval; local-first; automated detour guidance.|[512](512-my-route-journey-glance-and-avoidance.md)|
|118|Rapid Submersion Labeler|Hotkeys 1-5 replace polygons; 20-120x faster.|[513](513-high-speed-submersion-labeler-and-calibration.md)|
|119|Mobile Kiosk Safe Area|>=48px touch targets; safe-area-inset on HUD.|[514](514-mobile-kiosk-touch-targets-and-safe-area.md)|
|120|Polyline Projection & Navigation Hazards|Turn-by-turn alerts along corridor polylines; clearance adaptive.|[523](523-turn-by-turn-navigation-alerts.md)|
|121|Pure Go VAPID & Dead Push|Stdlib VAPID + ECE; prune 410/404 endpoints.|[525](525-web-push-vapid-notifications.md)|
|122|Flood Depth Trends & Tidal Correlation|Corridor aggregation; harmonic tide correlation; bound query hours.|[526](526-corridor-flood-trends.md)|
|123|Crowd Report Corroboration|300m spatial clustering; Bayesian sensor fusion.|[527](527-crowd-report-verification.md)|
|124|INT8 Quantization & FP32 Heads|Static PTQ; keep detection heads FP32; no drift.|[528](528-int8-onnx-quantization.md)|
|125|OpenMetrics Leaf Collectors|Standard /metrics endpoint; acyclic leaf collectors.|[529](529-prometheus-metrics-endpoint.md)|
|126|Prod CORS & Trusted Proxies|Ban wildcard/loopback CORS in prod; SetTrustedProxies.|[530](530-cors-and-trusted-proxies.md)|
|127|Dead Camera Culling Floor|Prune >14d dead feeds; >=50% corridor coverage floor.|[531](531-daily-camera-sync-and-culling.md)|
|128|Healthz vs Readyz Split|/healthz process vs /readyz deps; avoid cascades.|[533](533-healthz-liveness-readiness-split.md)|
|129|CUDA Run Serialization|Mutex guards ONNX CUDA init and concurrent runs.|[535](535-cv-engine-cuda-concurrent-run-serialization.md)|
|130|Transition Push Bypass|StateTracker bypasses debounce on escalation; silent recovery.|[549](549-trigger-webpush-state-transitions.md)|
|131|Push Drawer & Clearance|Local kv prefs; z-[980] drawer; >=48px targets; zero emoji.|[550](550-web-push-preferences-and-route-drawer.md)|
|132|Tidal Sluice Indicators|Map >=1.40m tide to CLOSED_PUMPING; corridor card badges.|[551](551-corridor-tidal-gate-indicators.md)|
|133|Daily Camera Sync CI|02:00 UTC workflow runs tests first; opens PR via env.|[552](552-automated-camera-catalog-sync-workflow.md)|
|134|CPU Edge INT8 Deploy|cv-edge drops CUDA; check >=1MB & entropy>=3.0 preflight.|[553](553-secondary-edge-int8-deployment.md)|
|135|Grafana PromQL Parity|Grafana v10 locked Asia/Ho_Chi_Minh; assert metric names.|[554](554-grafana-prometheus-dashboards.md)|
|136|60-Cam Burst Backlog|CVServer request_queue_size=128; gate P95<=200ms, <1% err.|[555](555-int8-cv-60-camera-stress-benchmark.md)|
|137|SQLite WAL Failover Drill|Isolated VACUUM INTO drill verifies row parity & integrity.|[556](556-automated-sqlite-failover-drill.md)|
|138|Mobile Push Playwright Export|Static `output: 'export'` needs `npx serve out`; inject Notification permission via addInitScript.|[569](569-s20-mobile-push-playwright.md)|
|139|Lore Ontology Predicate Drift|Ontology-only changes need `lore doctor`; ingest reports success regardless.|[573](573-lore-ontology-28-predicates.md)|
|140|Multi-Point Detour Ranking|Add `detours[]` without breaking `detour`; rank server-side.|[578](578-multi-point-detour-ranking.md)|
|141|Multi-Segment Commute|Optional `waypoint`, hard cap 3 segments, keep 1-hop edge tests.|[579](579-multi-segment-commute-builder.md)|
|142|Mobile Zoom Gesture Isolation|`touch-none` only while zoomed; archive lookup never blocks the gesture.|[580](580-camera-zoom-timelapse.md)|
|143|Release Evidence Contract|A registered metric is not a live one; no monitoring stack on the measured host.|[581](581-s20-release-evidence-soak.md)|
|144|GPU Image Portability|A CUDA image cannot serve a Celeron host; pin ORT CPU and slim deps.|[587](587-cv-engine-cpu-slim-migration.md)|
|145|ORT Threads & 503 Semantics|ORT threads 1/1 by default; split `no_model` from `queue_timeout`.|[591](591-cv-pipeline-efficiency.md)|
|146|Luma-Diff Pre-Filter|Gate frames on cheap luma diff before inference; blackout and ROI first.|[593](593-cv-luma-diff-prefilter-adaptive-cadence.md)|
|147|Fallback Profile Gating|Gate optional services with `profiles:`; a plain stack update must not start them.|[596](596-warded-model-fallback-profile.md)|
|148|Feed Breaker & Stale Fallback|Per-camera breakers, bounded stale verdicts, no retry storms.|[601](601-harvester-camera-feed-breaker-and-stale-fallback.md)|
|149|Perception Honesty Guard|Untrained gates and empty detections render UNKNOWN, never a guessed class.|[608](608-p0-perception-honesty-guard.md)|
|150|Slim Engine Contract|One runtime, `/predict` v2; delete speculative outputs, do not flag them.|[608](608-p1-slim-engine.md)|
|151|Severity-Only Backend|Backend persists exactly what the engine measured; no derived depth.|[608](608-p2-slim-backend.md)|
|152|Slim Web Surfaces|Delete deprecated UI and align client types with the Go contract.|[608](608-p3-slim-web.md)|
|153|Teacher Pre-Labels|COCO teacher pre-labels can run a pipeline but never sign its gate.|[608](608-p4-teacher-prelabels-and-honest-gate.md)|
|154|Gate Provenance|Derive provenance from data; never stamp it; missing provenance fails.|[608](608-p5-gate-provenance-and-doc-truth.md)|
|155|Orphaned Toolchain Removal|Remove producer, ops surface and CI step together; never skip a dead test.|[617](617-forecast-toolchain-orphan.md)|
|156|Catalog Field Ownership|Two scheduled writers on one generated file is a bug; assert ownership.|[635](635-camera-catalog-single-owner-liveness.md)|
