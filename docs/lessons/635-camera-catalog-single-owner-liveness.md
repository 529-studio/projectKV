# Lesson 635: One Owner per Catalog Field — Liveness vs Culling

## Navigation Aid & Quick Reference
- **Domain**: Municipal camera catalog automation, GitHub Actions write ownership, generated-data merge conflicts.
- **Relevant Issues**: PR #635 (conflict resolution), Issue #531 / S18-T8 (culling toolchain), Issue #552 / S19-T4 (daily catalog sync).
- **Key Files**:
  - `tools/eval/cull_dead_cameras.py` (culling; owns `cullState` only)
  - `tools/crawler/sync_catalog_from_audit.js` (probe resync; owns `status` / `isOnline`)
  - `.github/workflows/camera-catalog-sync.yml`, `.github/workflows/camera-health-audit.yml`
  - `services/go-server/internal/camera/catalog.go` (documents catalog as the liveness source of truth)
- **Core Rule**: Exactly one automated writer per catalog field. `status` / `isOnline` → probe pipeline. `cullState` → culling tool. Neither writes the other's field, and the sync workflow asserts it after every run.

---

## 1. Symptom

`cameras_enriched.json` PRs from both daily automations conflicted essentially every day. Fifteen catalog PRs merged in eight days (#615–#634), with the two bots alternating: `resync camera catalog from health audit` and `automated daily camera synchronization and dead feed culling`.

PR #635 was `CONFLICTING` on exactly three records, all the same shape:

```
<<<<<<< dev (PR #634, health audit)
    "status": "UP",
    "isOnline": true,
=======
    "status": "stale_culled",
    "isOnline": false,
>>>>>>> PR #635 (culling)
```

## 2. Root Cause — Two Writers, Opposite Truth

Both workflows wrote the same two fields on the same 19k-line generated JSON:

| Workflow | Cron (UTC) | Wrote | Evidence |
|---|---|---|---|
| `camera-health-audit.yml` | 01:00 | `status` ∈ {`UP`, `NOT_IMAGE`}, `isOnline` | live upstream probe today |
| `camera-catalog-sync.yml` | 02:00 | `status: stale_culled`, `isOnline: false` | 14-day harvest blackout |

Contributing defects, each individually sufficient:

1. **Contradictory semantics.** A probe that succeeds today says "alive now"; a cull says "blacked out for 14 days". Both claimed the same field, so a clean rebase would still re-open the same fight the next morning.
2. **Stale bases.** Both jobs checked out `dev` (`fetch-depth: 1`), committed, and opened a PR without ever rebasing onto current `dev` or calling `gh pr update-branch`. Whichever merged second was stale by construction.
3. **No mutual exclusion.** Separate `concurrency` groups (`camera-health-audit` vs `camera-catalog-sync`) do not serialize against each other, so the 01:00 and 02:00 runs overlapped freely.
4. **Ordinary line-level merge.** The field values sat on adjacent, identically-shaped lines inside the same JSON record, so git could only emit `CONFLICT`.

`services/go-server/internal/camera/catalog.go` already declared the probe pipeline the source of truth for liveness, so the ambiguity was purely a tooling defect, not an architectural one.

## 3. Fix

- **`camera-health-audit` is the sole owner of `status` / `isOnline`.** It is the only actor that observes upstream reality, so it is the only writer.
- **`cull_dead_cameras.py` writes `cullState: "culled"`** and nothing else. It still reads `status` / `isOnline` as culling evidence (that is legitimate: reads are not ownership), and it clears the marker as soon as a camera stops qualifying, so `cullState` cannot go stale.
- **`camera-catalog-sync.yml` gained an enforced invariant step**: after the cull run it diffs `status` / `isOnline` against `HEAD:cameras_enriched.json` and fails the job if any value moved.
- **Unit tests** pin the contract: liveness never mutates in either mode, dry-run writes no marker, recovered cameras lose the marker.

## 4. Transferable Guardrails

- Two scheduled writers on one generated file is a bug even when both are correct in isolation; the *domain predicate* decides ownership, not the schedule.
- Encode ownership as an executable assertion in the producing pipeline, not as prose in a PR body — prose is what produced the conflict.
- Prefer a distinct field over overloading a status enum. A second consumer of `cullState` can then be added without re-litigating liveness.
- Before adding a field to a generated catalog, name the single writer and the single reader. If the writer count is greater than one, stop.

## 5. Verification

- `python3 -m unittest tools/eval/test_cull_dead_cameras.py` — ownership, dry-run, marker-recovery, corridor floor.
- Regenerated `cameras_enriched.json`: zero diffs on `status` / `isOnline`, only `cullState` additions, so the branch rebases cleanly onto `dev`.
