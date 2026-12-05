# JOURNAL — free-llm-harness

## 2026-12-05 — caretaker pass (branch `care/2026-12-05`)

Before: `pytest` 5 passed (CI uses system python; `.venv` has no pytest);
`verify-edge-local` PASS; `validate` "OK" (silently via `~/OPENROUTER_API_KEY`);
`plan dry-run` OK. Live: `edge-latest` release (2026-11-06) downloaded from outside,
`shasum -c` OK, its `src/` identical to local main, Sigstore cert SAN is this repo's
`build-edge-artifact.yml@refs/heads/main`; signature not verified (no cosign). So live is
not behind main; no deploy done. OpenRouter `/models` and the ranking API both 200.

Found: the runner's last-resort fallback included paid `openai/gpt-4o-mini`; the edge
default model and two builtin ids are retired on OpenRouter; edge `/healthz` stayed 200
forever after control-plane loss; `openrouter/free` was refused by the free-only gate.

Fixed (3 commits): stale-sync health with reason, free-only fallbacks, a stubbed
end-to-end edge test (mutation-checked), `make check`, loud key path in `validate`.
After: `make check` 9 passed + verify-edge-local PASS. Not run: `./harness run` (needs a
real key against OpenRouter; skipped to spend nothing). Highest level: built + tested
locally on the branch; not CI'd, not deployed.
