# free-llm-harness

Robust reliability harness for free LLM routing via OpenRouter, with:
- sophisticated retries using decorrelated jitter + `Retry-After`
- tool-use loops (function calling)
- quota and outage probes
- model fallback chain built from online rankings at `https://shir-man.com/api/free-llm/top-models`
  with stale-cache and built-in model fallback when online ranking is unavailable

## Quick Start

1. From repo root, bootstrap:
```bash
cd free-llm-harness
scripts/bootstrap.sh
```

2. Initialize config and key file:
```bash
./harness init --config config/default.json
printf '%s\n' 'sk-or-v1-REPLACE_ME' > OPENROUTER_API_KEY
chmod 600 OPENROUTER_API_KEY
```

3. Validate setup (hard fail on invalid config/key):
```bash
./harness validate --config config/default.json --key-file OPENROUTER_API_KEY
```

4. Run:
```bash
./harness run --config config/default.json --key-file OPENROUTER_API_KEY
```
Default `run` is quick mode (no quota/outage probes). Use `--full` for full probe suite.

Fast run (skip quota/outage probes):
```bash
./harness run --quick --config config/default.json
```

## Check it's green

```bash
make check
```
Runs the unit tests, a stubbed end-to-end edge-relay test (local stub control plane and
stub upstream; no network, no API credit), and the edge artifact build + checksum check.

## Why this is hard to run incorrectly

- `validate` catches schema errors before execution.
- Key format check enforces OpenRouter-like key prefix (`sk-or-`).
- Key permissions warning if world/group-readable.
- `init` refuses to overwrite config unless `--force`.
- Model chain is auto-built from online ranked models plus configured fallbacks.
- If ranking API is down, harness falls back to cached ranking, then built-in safe defaults.
- Retry loop uses bounded attempts and retry budget (prevents infinite retries).

## Commands

- `./harness init`
- `./harness validate`
- `./harness run`
- `./harness chat`
- `./harness plan show`
- `./harness plan dry-run`
- `./harness plan score --report <report.json>`
- `./harness plan set-phase --phase <id> --prompt-sets <a,b> --depends-on <x,y>`
- `./harness plan link --phase <id> --depends-on <other>`
- `./harness analyze-corpora`
- `./harness tune-config`
- `./harness tailnet recon`
- `./harness tailnet rendezvous`
- `./harness edge serve`
- Optional package command after install: `free-llm-harness ...`

## Config highlights

- `retries.max_attempts`
- `retries.base_delay_seconds`
- `retries.cap_delay_seconds`
- `retries.retry_budget_seconds`
- `tool_loop.max_iterations`
- `tool_loop.max_tool_calls_total`
- `tool_loop.max_tool_calls_per_round`
- `tool_loop.max_same_call_repeats`
- `tool_loop.per_tool_limits`
- `fallback_models`
- `success_criteria.max_failure_rate`
- `success_criteria.max_p95_latency_ms`
- `plan_mode.enabled`
- `plan_mode.phases[].prompt_sets`
- `plan_mode.phases[].depends_on`
- `plan_mode.phases[].max_failure_rate`
- `plan_mode.phases[].max_p95_latency_ms`
- `plan_mode.auto_adjust.enabled`
- `assistant_routing.enabled`
- `assistant_routing.backend_order`
- `model_selection.strategy`

See `config/default.json`.

## Reports

Run writes `free-llm-report-<timestamp>.json` with:
- overall summary
- status/failure distributions
- per-request attempt trace
- tool traces

## Design Docs and Examples

- Input contract: `docs/INPUT_CONTRACT.md`
- Promptset guidelines: `docs/PROMPTSET_GUIDELINES.md`
- Measured baseline: `docs/MEASURED_BASELINE.md`
- Architecture brainstorm: `docs/ARCHITECTURE_BRAINSTORM.md`
- AGENTS template: `examples/agents/AGENTS.md`
- Genre promptsets: `examples/promptsets/*.json`

## Visualize a Run

Generate at-a-glance dashboard from report JSON:
```bash
python3 scripts/visualize_report.py --report free-llm-report-1777227012.json
```

## Corpora Loop

Analyze trajectories/runway/funnels from corpora session history:
```bash
./harness analyze-corpora
```

Apply corpora-derived tuning into config:
```bash
./harness tune-config --config config/default.json
```

## Local Assistant Breakout + Fallback

Enable local assistant routing first, with OpenRouter fallback:
```json
{
  "assistant_routing": {
    "enabled": true,
    "backend_order": ["claude_code", "codex", "openrouter"],
    "fallback_to_openrouter": true
  },
  "model_selection": {
    "strategy": "adaptive_fail_penalty"
  }
}
```

Strategies: `sticky`, `round_robin`, `adaptive_fail_penalty`.

## Tailnet Situational Awareness

Discover nodes plus advertised services/routes from your joined tailnet:
```bash
./harness tailnet recon --probe
```

Build rendezvous candidates (source-to-target pairing), filtered by service:
```bash
./harness tailnet rendezvous --service ssh --probe
```

## Managed OpenRouter Edge

Run a local relay that gets rotating OpenRouter keys from your domain control-plane:
```bash
./harness edge serve \
  --control-url https://edge-control.example.com \
  --control-token <bootstrap-token> \
  --agent-id edge-001
```

One-line installer flow is documented in `docs/OPENROUTER_EDGE.md`.
Installer defaults to verified artifact mode (SHA-256 checksum required).
Installer also verifies Sigstore `cosign` signature provenance.

## Plan Dominoes

Define dependencies with `plan_mode.phases[].depends_on` and run:
```bash
./harness plan dry-run --config config/default.json
./harness run --config config/default.json
```

Behavior:
- A phase runs only after its dependencies succeed.
- If a phase fails its gate, dependent phases are skipped as blocked.
- Independent phases can still run.

## License

MIT, see `LICENSE`.
