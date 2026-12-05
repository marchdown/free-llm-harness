#!/usr/bin/env zsh
set -euo pipefail

cd "$(dirname "$0")/.."
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e . >/dev/null 2>&1 || echo "warning: pip install -e . failed; ./harness still runs from src/ via PYTHONPATH" >&2
./harness init --config config/default.json || true
if [[ ! -f OPENROUTER_API_KEY ]]; then
  echo "Create OPENROUTER_API_KEY with your key, then run: ./harness validate --config config/default.json --key-file OPENROUTER_API_KEY"
  echo "Then run: ./harness run --config config/default.json --key-file OPENROUTER_API_KEY"
fi
