# NEEDS — free-llm-harness

## Goals
- Reliable, free-only LLM calls through OpenRouter: retries, tool loops, model fallback
  from live rankings, never falling through to a paid model.
- Managed edge relay (`harness edge serve`) shipped as a signed artifact
  (`edge-latest` GitHub release, built by `.github/workflows/build-edge-artifact.yml`).

## Blockers
- (none)

## Needs
- **Publish to GitHub:** run `scripts/publish-github.sh --push` from the main checkout (dry run without `--push`). It squashes GitLab main onto the public history (`55c3577`, separate root) as one fast-forward commit; rehearsed 2026-12-05 against a local bare repo.
- **Verify the release signature.** The Fulcio cert (valid until 2026-11-06T02:09Z) is short-lived by
  design; verification relies on the Rekor entry. `cosign` is not installed on this Mac, so
  the signature of the live artifact was not verified here (checksum was). Install cosign
  via Nix to close that.
- **No live control plane exists.** Docs point at `edge-control.example.com` and
  `REPLACE_ORG`; the edge has never served a real client. A decision on where the
  control plane lives is needed before the edge is more than an artifact.

## Notes
- Routines: `make check` (tests + stubbed edge e2e + artifact build) · `make test` ·
  `make verify-edge-local` · `./harness validate|plan dry-run|plan show` (offline-safe) ·
  `./harness run` (hits OpenRouter free models with a real key: not run by caretakers) ·
  `scripts/publish_edge_release.sh` (commits and pushes to main: do not run casually) ·
  `tools/edge_control_plane_mock.py` (local mock control plane).
- No light-load/trace driver yet: the edge suppresses per-request logs (`log_message`
  returns) and carries no request id. Open: a `drive` command against the mock control
  plane + stub upstream, ~1 req/3s, one structured line per request.
- No ARCHITECTURE.md yet; `docs/ARCHITECTURE_BRAINSTORM.md` is the nearest.
- Builtin fallbacks are checked by suffix (`:free`) or `openrouter/free`. Live ranking can
  include free models without the suffix (e.g. `stealth/tinsel-alpha`, pricing 0) and the
  runner does not filter the online chain by price. OPEN.

_updated: 2026-12-05 · session: caretaker subagent, branch care/2026-12-05_
