#!/usr/bin/env bash
set -euo pipefail

if ! command -v git >/dev/null 2>&1; then
  echo "git is required" >&2
  exit 1
fi

BRANCH="${1:-main}"

git add .github/workflows/build-edge-artifact.yml \
  installer/install_openrouter_edge.sh \
  src/free_llm_harness/openrouter_edge.py \
  src/free_llm_harness/tailnet.py \
  src/free_llm_harness/cli.py \
  deploy/edge/run-edge.sh \
  deploy/edge/edge.env.example \
  docs/OPENROUTER_EDGE.md \
  README.md \
  tests/test_tailnet.py \
  tools/edge_control_plane_mock.py

git commit -m "edge relay: signed release artifacts + verified installer + tailnet recon/rendezvous" || true
git push origin "$BRANCH"

echo "Pushed to $BRANCH."
echo "GitHub Actions will run build-edge-artifact and publish edge-latest assets."
