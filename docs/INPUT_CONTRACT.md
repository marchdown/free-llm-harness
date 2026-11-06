# Input Contract for Tool-Using Assistant

## 1) `promptsets` (what to run)
Use promptsets as scenario bundles. Each promptset should map to one user intent or workload type.

Required fields per promptset:
- `name` (stable slug, lowercase with `_`)
- `repeat` (integer >= 1)
- `prompts` (non-empty list)

Recommended fields:
- `delay_seconds` (override global delay)
- `tags` (e.g. `"tooling"`, `"latency"`, `"churn"`)
- `expected` object:
  - `requires_tool_call` (bool)
  - `max_latency_ms` (integer)
  - `must_contain` (list of strings)

Design rule: each promptset should test one dominant risk only.

## 2) Plan structure (how to execute)
Your tool should consume a predictable plan object:

```json
{
  "goal": "string",
  "constraints": ["string"],
  "phases": [
    {
      "id": "discover",
      "success_criteria": ["string"],
      "tasks": [
        {"id": "t1", "action": "search|run|patch|verify", "owner": "assistant", "depends_on": []}
      ]
    }
  ],
  "stop_conditions": ["string"],
  "artifacts": ["report.json", "dashboard.html"]
}
```

Minimum execution policy:
- never run write operations before `discover` phase exits
- fail fast on violated `stop_conditions`
- emit explicit `phase_status` in logs

## 3) `AGENTS.md` (how specialists behave)
Use `AGENTS.md` to define scoped personas and ownership boundaries.

Recommended sections:
- `Roles`
- `File ownership`
- `Decision rules`
- `Escalation triggers`
- `Quality gates`

Hard requirement: each role must include what it must NOT do.

## 4) Output schema (for measurement)
Every run should emit:
- per-request: `timestamp`, `promptset`, `status`, `ok`, `latency_ms`, `model_used`, `tool_calls`, `failure_type`
- per-run summary: `success_rate`, `failure_rate`, `p95_latency`, `churn_per_100`, `velocity_bucket_metrics`

Without these fields, churn/headway analysis is weak.
