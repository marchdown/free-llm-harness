# OpenRouter Managed Edge Relay

This relay lets you distribute a `curl | bash` installer while keeping OpenRouter keys under your control.

## One-line install

```bash
curl -fsSL https://raw.githubusercontent.com/REPLACE_ORG/free-llm-harness/main/installer/install_openrouter_edge.sh \
| bash -s -- \
  --artifact-url https://github.com/REPLACE_ORG/free-llm-harness/releases/download/edge-latest/openrouter-edge.tar.gz \
  --checksum-url https://github.com/REPLACE_ORG/free-llm-harness/releases/download/edge-latest/openrouter-edge.tar.gz.sha256 \
  --sig-url https://github.com/REPLACE_ORG/free-llm-harness/releases/download/edge-latest/openrouter-edge.tar.gz.sig \
  --cert-url https://github.com/REPLACE_ORG/free-llm-harness/releases/download/edge-latest/openrouter-edge.tar.gz.pem \
  --control-url https://edge-control.example.com \
  --control-token <bootstrap-token> \
  --agent-id edge-001
```

Then run:

```bash
~/.openrouter-edge/start-edge.sh
```

Local endpoint:

- `POST http://127.0.0.1:8787/v1/chat/completions`
- `GET http://127.0.0.1:8787/healthz` (503 with a `reason` when there is no key, the agent is revoked, or the last successful control-plane sync is older than 3 refresh periods)
- `GET http://127.0.0.1:8787/metrics`

## Required control-plane endpoints (your domain)

### 1) `GET /v1/edge/config`

Headers:

- `Authorization: Bearer <EDGE_CONTROL_TOKEN>`
- `X-Agent-Id: <agent-id>`

Response example:

```json
{
  "openrouter_api_key": "sk-or-v1-...",
  "key_id": "key-2026-04-28-a",
  "key_expires_at": "2026-04-28T15:00:00Z",
  "default_model": "openrouter/free",
  "allowed_models": ["openrouter/free"],
  "denied_clients": ["sha256-prefix-from-usage"],
  "rpm_global": 120,
  "rpm_client": 20,
  "revoked": false
}
```

### 2) `POST /v1/edge/usage`

Receives batched usage from agents for abuse detection and emergency blocks.

## Abuse-curbing behavior in relay

- Free-model only by default (`:free` enforced)
- Per-client RPM limit + global RPM limit
- Denylist support (`denied_clients`)
- Revocation kill-switch (`revoked=true`)
- Key rotation pull every `EDGE_KEY_REFRESH_SECONDS`

## OpenRouter usage tracking

Use a management key on your backend and query OpenRouter key usage endpoints, then update your control response aggressively:

- `GET https://openrouter.ai/api/v1/key`
- `GET https://openrouter.ai/api/v1/keys`
- `GET https://openrouter.ai/api/v1/credits`

Based on anomalies, rotate the key, update `denied_clients`, or set `revoked=true`.

## Artifact integrity (required path)

The installer now expects:

- `--artifact-url` for `openrouter-edge.tar.gz`
- `--checksum-url` for `openrouter-edge.tar.gz.sha256`
- `--sig-url` for `openrouter-edge.tar.gz.sig`
- `--cert-url` for `openrouter-edge.tar.gz.pem`

It verifies SHA-256 and `cosign verify-blob` before extracting.
Insecure source mode is opt-in only (`--allow-insecure-source`).

By default, installer enforces:

- OIDC issuer: `https://token.actions.githubusercontent.com`
- certificate identity regex matching this workflow path:
  `^https://github.com/<ORG>/<REPO>/\.github/workflows/build-edge-artifact\.yml@.*$`

## Stable release URLs

Workflow `.github/workflows/build-edge-artifact.yml` now publishes assets to tag `edge-latest` on each run.
Use these stable URLs:

- `https://github.com/<ORG>/<REPO>/releases/download/edge-latest/openrouter-edge.tar.gz`
- `https://github.com/<ORG>/<REPO>/releases/download/edge-latest/openrouter-edge.tar.gz.sha256`
- `https://github.com/<ORG>/<REPO>/releases/download/edge-latest/openrouter-edge.tar.gz.sig`
- `https://github.com/<ORG>/<REPO>/releases/download/edge-latest/openrouter-edge.tar.gz.pem`

## Local end-to-end test (included mock control-plane)

1) Start control-plane mock:

```bash
python3 tools/edge_control_plane_mock.py --bind 127.0.0.1:8089
```

2) Set an initial real OpenRouter key in mock state:

```bash
curl -sS http://127.0.0.1:8089/admin/rotate \
  -H 'Content-Type: application/json' \
  -d '{"openrouter_api_key":"sk-or-v1-REPLACE_ME","expected_token":"dev-token","key_id":"k1"}'
```

3) Run edge relay:

```bash
./harness edge serve \
  --control-url http://127.0.0.1:8089 \
  --control-token dev-token \
  --agent-id edge-local
```

4) Query local relay:

```bash
curl -sS http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"openrouter/free","messages":[{"role":"user","content":"reply with ok"}]}'
```
