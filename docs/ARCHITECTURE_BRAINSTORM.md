# Architecture Brainstorm: Meaningful Elaboration Paths

## A) Control-plane maturity
- Add explicit run state machine (`INIT -> VALIDATED -> EXECUTING -> VERIFIED -> DONE`).
- Persist checkpoints after each probe to support resume.
- Add deterministic run IDs to correlate logs, reports, and dashboards.

## B) Scheduler + velocity shaping
- Introduce adaptive pacing controller:
  - target failure-rate band (e.g. 1-5%)
  - increase/decrease request velocity automatically
- Add per-model concurrency caps to reduce avoidable churn.

## C) Tool-loop safety/efficiency
- Add a loop governor with:
  - per-tool token/time budget
  - recursion depth limit
  - repeated-call suppression (already added)
- Add tool-quality scoring (`useful`, `noop`, `error`) for optimization.

## D) Model strategy
- Keep online ranking from top-models as candidate source.
- Add local quality memory from prior runs (weighted by recency):
  - success rate
  - p95 latency
  - 429 frequency
- Select model order by blended score, not static list.

## E) Evaluation stack
- Add promptset-specific assertions and scorecards.
- Export longitudinal metrics to compare runs over time.
- Include churn/headway control charts with threshold alerts.

## F) Genre packs
- Ship per-genre config packs (web, data, infra, research, support).
- Each pack includes promptsets + success criteria + default pacing.

## Immediate next experiments
1. Adaptive velocity controller using observed 429/latency.
2. Model-order blending from online rank + local history.
3. Promptset assertion engine for semantic pass/fail per genre.
