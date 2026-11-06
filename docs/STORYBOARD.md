# Storyboard: LLM Datalake and Harness Evolution

This storyboard turns the Iyar->Elul arc into implementation scenes.
Each scene has objective, deliverables, and acceptance checks.

## Scene 1: Iyar (Stabilize Ingestion)

- Objective: stop losing signal; make raw capture consistent.
- Focus: Bronze zone (`pools/raw/`), append-only, source attribution.
- Deliverables:
  - Session import command writes JSONL with stable schema.
  - Every record includes `source`, `timestamp`, `run_id`, `genre`, `role`.
  - Dedup fingerprint for prompts + tool events.
- Acceptance checks:
  - >= 99% records parse as valid JSON.
  - No schema drift in required fields.
  - Duplicate rate reported per import batch.

## Scene 2: Sivan (Curate and Label)

- Objective: convert raw logs into usable training/eval substrate.
- Focus: Silver zone (`pools/curated/`), normalization, failure taxonomies.
- Deliverables:
  - Curator pipeline: parse, normalize, dedupe, label.
  - Failure labels: `network_error`, `tool_loop`, `plan_blocked`, `truncation`, `bad_fallback`.
  - Promptset and plan extraction from high-signal runs.
- Acceptance checks:
  - Curated corpus reproducibly generated from raw inputs.
  - Label coverage >= 95% for failed runs.
  - Curated-to-raw lineage preserved (`raw_ref`).

## Scene 3: Tammuz (Stress and Instrument)

- Objective: understand behavior under velocity/pressure.
- Focus: harness probe quality, retries, fallbacks, latency distributions.
- Deliverables:
  - Stress profiles (light, balanced, heavy).
  - Benchmark snapshots keyed by config hash.
  - Dashboard slices: success/failure churn by request velocity.
- Acceptance checks:
  - p50/p95/p99 published per profile.
  - Regression alert when failure rate rises by configured threshold.
  - Time-to-recovery captured for outage scenarios.

## Scene 4: Av (Golden Packs)

- Objective: package stable assets by project genre.
- Focus: Gold zone (`pools/golden/`), reusable promptsets/plans/policies.
- Deliverables:
  - Genre packs: `coding_assistant`, `web_app`, `ops_debug`, `research`, `data_pipeline`.
  - Golden plans with dependency graphs and gate thresholds.
  - Fallback policy templates per genre.
- Acceptance checks:
  - Each genre has baseline pass-rate and runway metrics.
  - Golden assets versioned and changelogged.
  - All golden packs can be dry-run validated with CLI.

## Scene 5: Elul (Account and Freeze)

- Objective: turn learning into stable monthly releases.
- Focus: archive hygiene, rollback safety, comparative analysis.
- Deliverables:
  - Monthly snapshot at `pools/archive/YYYY-MM/`.
  - Release manifest with config + model chain + key metrics.
  - "What improved / regressed / uncertain" report.
- Acceptance checks:
  - Snapshot reproducibility from manifest.
  - Previous month rollback tested.
  - Trendline across >= 3 months for churn and success rates.

## Data Zones

- Bronze: `pools/raw/` immutable source dumps.
- Silver: `pools/curated/` cleaned + labeled + lineage.
- Gold: `pools/golden/` benchmarked and release-quality assets.
- Archive: `pools/archive/YYYY-MM/` frozen monthly states.

## Core Metrics

- Reliability: success rate, failure rate, failure-type mix.
- Performance: p50/p95/p99 latency, timeout rate.
- Tooling: tool-call success, loop aborts, per-tool error rate.
- Planning: gate pass rate by phase, blocked phase count, dependency deadlocks.
- Runway: median consecutive successful turns before failure.
- Uncertainty funnel: ambiguity score trend from first turn to completion.

## Execution Rhythm

- Weekly:
  - Ingest + curate delta.
  - Run quick benchmark and update dashboard.
- Bi-weekly:
  - Tune config from latest evidence.
  - Re-score genre packs.
- Monthly:
  - Freeze archive snapshot.
  - Promote qualified Silver assets into Gold.

## Immediate Next Tickets

1. Add `harness doctor` preflight (connectivity, model-source health, fallback readiness).
2. Add `harness ingest` to write Bronze JSONL and fingerprints.
3. Add `harness curate` to produce Silver corpus with failure labels.
4. Add `harness benchmark --profile <name>` to produce comparable snapshots.
5. Add `harness release-month --month YYYY-MM` to freeze archive + manifest.
