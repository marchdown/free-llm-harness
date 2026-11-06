# Measured Baseline (from current harness reports)

Date: April 26, 2026
Source: local reports under `free-llm-report-*.json` in the repo root (gitignored)

Aggregated sample (n=88 requests):
- `prompt_set/smoke`: n=4, success_rate=1.00, p95_latency=2836.7ms, avg_tool_calls=0.50
- `quota_probe`: n=60, success_rate=1.00, p95_latency=5457.3ms, avg_tool_calls=0.00
- `outage_probe`: n=24, success_rate=0.833, p95_latency=6357.3ms, avg_tool_calls=0.00

Interpretation:
- Velocity stress is stable until outage-window conditions.
- Tool calls currently underrepresented in benchmark volume.
- For architecture iteration, add dedicated high-volume `tool_use` promptsets.

Next measurement targets:
- churn/headway by velocity decile
- tool error rate under repeated identical calls
- fallback model switch frequency under synthetic 429/503 periods
