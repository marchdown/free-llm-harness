#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ -f "$ROOT/deploy/edge/edge.env" ]]; then
  # shellcheck disable=SC1091
  source "$ROOT/deploy/edge/edge.env"
fi

exec "$ROOT/harness" edge serve "$@"
