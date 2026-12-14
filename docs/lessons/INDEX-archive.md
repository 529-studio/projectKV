# Lessons Index - Archive (first 60 rows)

Rows 1-61 of [INDEX.md](INDEX.md) (ordinal 54 was never assigned), moved out of the
always-loaded index to stay inside the context budget in AGENTS.md Rule 11. These
guardrails are still binding; they are on-demand because the mechanisms they describe
are older. Read this file when a task touches the area named in a row.

|#|Lesson|Mandatory guardrail|File|
|---|---|---|---|
|1|Passing Unit Tests is Never Sufficient|Simulate client workflows end-to-end.|[L01](L01-passing-unit-tests-is-never-sufficient-upstream-waf-header.md)|
|2|Sequence Inversion Risk|Document inversions; sequence tasks strictly.|[L02](L02-sequence-inversion-risk-invisible-downstream-divergence.md)|
|3|Completion Claims|Verify against live endpoints before completion claims.|[L03](L03-completion-claims-vs-production-reality-gap.md)|
|4|Tooling & Environment Discrepancies|Support standalone binaries and containerized runtimes.|[L04](L04-tooling-environment-discrepancies-on-host-platforms.md)|
|5|Zero-Emoji Standard|Zero emoji in UI and backend logs; monochromatic SVGs.|[L05](L05-zero-emoji-standard-telemetry-stream-corruption.md)|
|6|Single-Threaded HTTP vs Concurrent Go|Concurrent requests from Go workers require thread safety.|[L06](L06-single-threaded-http-servers-vs-concurrent-go-dispatchers.md)|
|7|Upstream Timestamp Mismatch & Mock Blind Spots|Normalize time series before joining; cut mock blind spots.|[L07](L07-upstream-timestamp-resolution-mismatch-mock-contract-blind.md)|
|8|GitHub Actions Billing & Duplicate Jobs|Fold steps into existing jobs; cut separate job overhead.|[L08](L08-github-actions-billing-ceiling-rounding-duplicate.md)|
|9|Competing Sources of Truth & Silent Drift|Never hardcode state that can be derived.|[L09](L09-competing-sources-of-truth-silent-drift-ghost-camera.md)|
|10|CD Pipeline Configuration|Avoid ad-hoc Portainer edits.|[L10](L10-cd-pipeline-configuration-overwrite-environment-propagation.md)|
|11|Scheduled Pipelines|Separate scheduled pipelines and proxy caches.|[L11](L11-decoupled-scheduled-pipelines-vs-on-demand-proxy-caches.md)|
|12|ML Model Classes|Business scoring formulas must mirror model classes.|[L12](L12-machine-learning-model-classes-vs-domain-business-formulas.md)|
|13|Ground-Truth Baselines|Isolate cameras with predictable, extreme baselines.|[L13](L13-ground-truth-smoke-test-baselines-vs-anecdotal-spot-checking.md)|
|14|Active Labeling|Never fabricate labels or substitute mock frames.|[L14](L14-active-labeling-effort-vs-passive-environmental-data.md)|
|15|Empirical Auditing|Safety-critical evaluation requires authentic positives.|[L15](L15-empirical-ground-truth-auditing-cold-start-capacity.md)|
|16|Heterogeneous Distributed Microservices|Distribute microservices by hardware affinity.|[L16](L16-heterogeneous-distributed-microservices-multi-endpoint.md)|
|17|CCTV Viewport Limits|Calibrate visual saturation floors from geometry.|[L17](L17-instantaneous-cctv-camera-viewport-physical-limits-vs.md)|
|18|High-Frequency Telemetry|Retain self-hosted OpenVINO for local inference.|[L18](L18-high-frequency-edge-telemetry-vs-cloud-vlm-economics-the.md)|
|19|Unit-Test Trap|Parameter calibration must be empirical.|[L19](L19-the-unit-test-verification-trap-the-parameter-calibration.md)|
|20|VPN SPOF|Local neural compute incurs $0 API cost; fails gracefully.|[L20](L20-vpn-spof-graceful-degradation-decoupling-cloud-daily.md)|
|21|S3-Compatible Cloudflare R2 Integration|Set UsePathStyle = true in AWS SDK Go v2 for R2.|[L21](L21-s3-compatible-cloudflare-r2-integration-path-style-routing.md)|
|22|Plaintext Credential Exposure Prevention|Zero secret fallbacks; load dynamically or fail fast.|[L22](L22-plaintext-credential-exposure-prevention-benchmark.md)|
|23|YOLO Activation Summation|Raw output tensors require NMS.|[L23](L23-yolo-anchor-activation-summation-vs-object-counts-missing.md)|
|24|Decoupled Multimodal Hybrid Architecture|Retain local inference; guard cloud VLMs with quotas.|[L24](L24-decoupled-multimodal-hybrid-architecture-quota-guarded-dual.md)|
|25|CI Linter Schema Flakiness|Set verify: false in golangci-lint-action.|[L25](L25-ci-linter-schema-validation-flakiness-toolchain-version.md)|
|26|GitHub Issue Auto-Closing Semantics|PR description must start with Close #<number>.|[L26](L26-github-issue-auto-closing-keyword-semantics-vs-descriptive.md)|
|27|Centralized Collaborative Team Labeling|Dual-driver List(ctx, prefix) for local/cloud storage.|[L27](L27-centralized-collaborative-team-labeling-over-local.md)|
|28|Zero Unauthenticated Dev Endpoints|Dev endpoints require dev token auth.|[L28](L28-zero-unauthenticated-dev-endpoints-fail-closed-developer.md)|
|29|Perception Fixes|Standard NMS with letterbox preprocessing.|[L29](L29-perception-layer-fixes-vs-scoring-hacks-empirical.md)|
|30|Capacity Floors|Enrich camera catalog with corridor capacity.|[L30](L30-uniform-capacity-floors-vs-physical-corridor-geometry.md)|
|31|Environmental Triggers|Rain triggers archive flood frames.|[L31](L31-active-environmental-opportunism-continuous-cloud-label.md)|
|32|Affordance Collision|Brackets reserved for badges; click cooldowns.|[L32](L32-affordance-collision-client-side-rate-limit-cooldown-in.md)|
|33|Secret Sanitizer|SecretSanitizer() wraps responses; hysteresis.|[L33](L33-defense-in-depth-secret-sanitization-hysteresis-filtering.md)|
|34|Sound Solutions|Never anchor effort to shortcuts.|[L34](L34-architectural-psychological-priority-sound-solutions.md)|
|35|Holistic Repository Docs Maintenance|Audit and sync all affected docs across repo.|[L35](L35-holistic-repository-knowledge-maintenance-vs-isolated.md)|
|36|Notification Modulith|internal/notify has zero sibling imports; 30m debounce.|[L36](L36-leaf-modulith-notification-infrastructure-30-minute-sliding.md)|
|37|Labeling Paradigms|Distinguish eval from train sets; no frame diff.|[L37](L37-data-labeling-paradigms-why-frame-diff-fails-in-outdoor.md)|
|38|Arterial Saturation|Stale metrics degrade to Unknown, never Clear.|[L38](L38-trust-safety-for-arterial-saturation-status-degradation.md)|
|39|Heuristic Ground-Truth|Never generate ground-truth with heuristic rules.|[L39](L39-heuristic-ground-truth-pollution-vs-empirical-directional.md)|
|40|Harvester|Edge runtime telemetry with rain cooldowns.|[L40](L40-autonomous-zero-vlm-harvester-architecture-dual-trigger.md)|
|41|Airborne Radar|Calibrate radar reflectivity to mm/h; fix alpha.|[L41](L41-airborne-radar-reflectivity-dbz-vs-ground-surface.md)|
|42|Map Coordinate|Toolbars occupy dedicated row to avoid collision.|[L42](L42-map-overlay-coordinate-zoning-hierarchical-collision.md)|
|43|Tile Server|Zoom 7 bounds tile grid; avoid blank fallbacks.|[L43](L43-upstream-tile-server-zoom-ceiling-silent-200-ok-placeholder.md)|
|44|Spatial Aggregator|Sync in-memory aggregator with store TTL.|[L44](L44-in-memory-spatial-aggregator-ttl-synchronization-multi-lens.md)|
|45|Crowdsourced Ground-Truth|internal/feedback zero sibling imports; salted IP.|[L45](L45-crowdsourced-ground-truth-ingestion-ip-hashed-privacy-and.md)|
|46|Standalone Harvesting CLI|auto_harvest.py builds Draft-07 manifests.|[L46](L46-standalone-automated-data-harvesting-offline-evaluation.md)|
|47|Web Labeler Active Learning|LabelFilterStatus in /labeler approval workflow.|[L47](L47-web-labeler-active-learning-flywheel-provenance-badging-and.md)|
|48|Zero-VLM OpenVINO Segmentation|Validate FP16 models within 30s hotset budget.|[L48](L48-zero-vlm-self-hosted-flood-segmentation-openvino-model.md)|
|49|Object Enumeration|ListDirectories uses S3 delimiters.|[L49](L49-unbounded-object-enumeration-vs-s3-delimiter-hierarchy.md)|
|50|Waterway|Whitelist roads, filter waterway nodes.|[L50](L50-waterway-bridge-footing-sensor-hygiene-exclusion-of-non.md)|
|51|Partition|Thread-safe labelCache with 60s TTL.|[L51](L51-partition-object-scalability-client-pacing-in-active.md)|
|52|Go Select|Labeled loop break ensures clean termination.|[L52](L52-go-select-break-concurrency-fallacy-heuristic-ground-truth.md)|
|53|Active Learning|FilterSnapshots sources from local storage and R2.|[L53](L53-active-learning-queue-desync-dual-storage-frame-routing-in.md)|
|56|Off-Box Guardrails|Host guard enforces AVX2 for training.|[L56](L56-off-box-training-guardrails-yolov8-segmentation-dataset.md)|
|55|Crowdsource Feedback Modulith|Feedback has zero sibling imports.|[L55](L55-the-crowdsource-feedback-black-hole-decoupled-leaf-modulith.md)|
|57|Bot Token Leak Defense|SanitizeBytes scrubs token before logging.|[L57](L57-telegram-bot-token-leak-vectors-word-boundary-regex.md)|
|58|Parity Alert Single-Source|Exported pure function notify.BuildFloodAlert.|[L58](L58-parity-verification-illusion-single-source-alert-generation.md)|
|59|Docs Link Rot Prevention|Moved docs proven byte-identical before reference rewrite.|[L59](L59-documentation-cross-reference-rot-links-to-never-merged-files.md)|
|60|Read Tiering & Budget|Always-loaded <=36KB, <=16KB/file (INDEX 20KB); on-demand <=25KB.|[L60](L60-read-frequency-is-the-cost-multiplier-documentation-tiering.md)|
|61|One Decision, One File ADR|Do not append successor decisions; use separate ADR files.|[L61](L61-one-decision-one-file-adr-register-that-embeds-its-successors.md)|
