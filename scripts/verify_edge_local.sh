#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "[1/6] Python compile checks"
PYTHONPYCACHEPREFIX=/tmp/pythoncache python3 -m py_compile src/free_llm_harness/*.py tools/edge_control_plane_mock.py

echo "[2/6] Shell syntax checks"
bash -n installer/install_openrouter_edge.sh
bash -n deploy/edge/run-edge.sh
bash -n scripts/publish_edge_release.sh

echo "[3/6] CLI surface checks"
PYTHONPATH=src python3 -m free_llm_harness.cli edge serve --help >/dev/null
PYTHONPATH=src python3 -m free_llm_harness.cli tailnet recon --help >/dev/null
PYTHONPATH=src python3 -m free_llm_harness.cli tailnet rendezvous --help >/dev/null

echo "[4/6] Build local artifact"
rm -rf dist/openrouter-edge
mkdir -p dist/openrouter-edge
cp -R src dist/openrouter-edge/
cp harness dist/openrouter-edge/
cp -R deploy/edge dist/openrouter-edge/deploy-edge
cp installer/install_openrouter_edge.sh dist/openrouter-edge/
tar -czf dist/openrouter-edge.tar.gz -C dist openrouter-edge
(cd dist && shasum -a 256 openrouter-edge.tar.gz > openrouter-edge.tar.gz.sha256)

echo "[5/6] Artifact presence checks"
test -s dist/openrouter-edge.tar.gz
test -s dist/openrouter-edge.tar.gz.sha256

echo "[6/6] Verify checksum file format"
(cd dist && shasum -a 256 -c openrouter-edge.tar.gz.sha256 >/dev/null)

echo "verify-edge-local: PASS"
