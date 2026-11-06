#!/usr/bin/env bash
set -euo pipefail

ARTIFACT_URL="${ARTIFACT_URL:-}"
CHECKSUM_URL="${CHECKSUM_URL:-}"
SIG_URL="${SIG_URL:-}"
CERT_URL="${CERT_URL:-}"
COSIGN_IDENTITY_REGEX="${COSIGN_IDENTITY_REGEX:-}"
COSIGN_OIDC_ISSUER="${COSIGN_OIDC_ISSUER:-https://token.actions.githubusercontent.com}"
REF="${REF:-main}"
INSTALL_DIR="${INSTALL_DIR:-$HOME/.openrouter-edge}"
EDGE_CONTROL_URL="${EDGE_CONTROL_URL:-}"
EDGE_CONTROL_TOKEN="${EDGE_CONTROL_TOKEN:-}"
EDGE_AGENT_ID="${EDGE_AGENT_ID:-edge-$(hostname)-$(date +%s)}"
ALLOW_INSECURE_SOURCE="${ALLOW_INSECURE_SOURCE:-0}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --artifact-url) ARTIFACT_URL="$2"; shift 2 ;;
    --checksum-url) CHECKSUM_URL="$2"; shift 2 ;;
    --sig-url) SIG_URL="$2"; shift 2 ;;
    --cert-url) CERT_URL="$2"; shift 2 ;;
    --cosign-identity-regex) COSIGN_IDENTITY_REGEX="$2"; shift 2 ;;
    --cosign-oidc-issuer) COSIGN_OIDC_ISSUER="$2"; shift 2 ;;
    --ref) REF="$2"; shift 2 ;;
    --install-dir) INSTALL_DIR="$2"; shift 2 ;;
    --control-url) EDGE_CONTROL_URL="$2"; shift 2 ;;
    --control-token) EDGE_CONTROL_TOKEN="$2"; shift 2 ;;
    --agent-id) EDGE_AGENT_ID="$2"; shift 2 ;;
    --allow-insecure-source) ALLOW_INSECURE_SOURCE=1; shift 1 ;;
    *) echo "Unknown arg: $1" >&2; exit 1 ;;
  esac
done

if [[ -z "$EDGE_CONTROL_URL" || -z "$EDGE_CONTROL_TOKEN" ]]; then
  echo "EDGE_CONTROL_URL and EDGE_CONTROL_TOKEN are required" >&2
  exit 1
fi

if ! command -v curl >/dev/null 2>&1; then
  echo "curl is required" >&2
  exit 1
fi
if ! command -v tar >/dev/null 2>&1; then
  echo "tar is required" >&2
  exit 1
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required" >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

if [[ -n "$ARTIFACT_URL" ]]; then
  curl -fsSL "$ARTIFACT_URL" -o "$TMP_DIR/openrouter-edge.tar.gz"
  if [[ "$ALLOW_INSECURE_SOURCE" != "1" ]]; then
    if [[ -z "$CHECKSUM_URL" || -z "$SIG_URL" || -z "$CERT_URL" ]]; then
      echo "verified mode requires --checksum-url, --sig-url, and --cert-url" >&2
      echo "or explicitly set --allow-insecure-source to bypass verification" >&2
      exit 1
    fi

    curl -fsSL "$CHECKSUM_URL" -o "$TMP_DIR/openrouter-edge.tar.gz.sha256"
    (cd "$TMP_DIR" && shasum -a 256 -c openrouter-edge.tar.gz.sha256)

    if ! command -v cosign >/dev/null 2>&1; then
      echo "cosign is required for signature verification" >&2
      exit 1
    fi
    curl -fsSL "$SIG_URL" -o "$TMP_DIR/openrouter-edge.tar.gz.sig"
    curl -fsSL "$CERT_URL" -o "$TMP_DIR/openrouter-edge.tar.gz.pem"

    # If identity regex not provided, attempt a safe default for this repo from artifact URL.
    if [[ -z "$COSIGN_IDENTITY_REGEX" ]]; then
      if [[ "$ARTIFACT_URL" =~ github.com/([^/]+)/([^/]+)/ ]]; then
        ORG="${BASH_REMATCH[1]}"
        REPO="${BASH_REMATCH[2]}"
        COSIGN_IDENTITY_REGEX="^https://github.com/${ORG}/${REPO}/\\.github/workflows/build-edge-artifact\\.yml@.*$"
      else
        echo "--cosign-identity-regex is required for non-GitHub artifact URLs" >&2
        exit 1
      fi
    fi

    cosign verify-blob \
      --signature "$TMP_DIR/openrouter-edge.tar.gz.sig" \
      --certificate "$TMP_DIR/openrouter-edge.tar.gz.pem" \
      --certificate-identity-regexp "$COSIGN_IDENTITY_REGEX" \
      --certificate-oidc-issuer "$COSIGN_OIDC_ISSUER" \
      "$TMP_DIR/openrouter-edge.tar.gz"
  fi

  rm -rf "$INSTALL_DIR/repo"
  mkdir -p "$INSTALL_DIR/repo"
  tar -xzf "$TMP_DIR/openrouter-edge.tar.gz" -C "$TMP_DIR"
  cp -R "$TMP_DIR/openrouter-edge"/* "$INSTALL_DIR/repo/"
else
  if [[ "$ALLOW_INSECURE_SOURCE" != "1" ]]; then
    echo "artifact mode required by default. pass --artifact-url, --checksum-url, --sig-url, --cert-url" >&2
    echo "or explicitly set --allow-insecure-source to use git checkout mode" >&2
    exit 1
  fi
  REPO_URL="${REPO_URL:-https://github.com/REPLACE_ORG/free-llm-harness.git}"
  if ! command -v git >/dev/null 2>&1; then
    echo "git is required for insecure source mode" >&2
    exit 1
  fi
  if [[ -d "$INSTALL_DIR/repo/.git" ]]; then
    git -C "$INSTALL_DIR/repo" fetch --depth=1 origin "$REF"
    git -C "$INSTALL_DIR/repo" checkout -f FETCH_HEAD
  else
    rm -rf "$INSTALL_DIR/repo"
    git clone --depth=1 --branch "$REF" "$REPO_URL" "$INSTALL_DIR/repo"
  fi
fi

cat > "$INSTALL_DIR/edge.env" <<ENV
EDGE_CONTROL_URL=$EDGE_CONTROL_URL
EDGE_CONTROL_TOKEN=$EDGE_CONTROL_TOKEN
EDGE_AGENT_ID=$EDGE_AGENT_ID
EDGE_BIND=127.0.0.1:8787
EDGE_OPENROUTER_BASE=https://openrouter.ai/api/v1
EDGE_DEFAULT_MODEL=meta-llama/llama-3.3-8b-instruct:free
EDGE_RPM_GLOBAL=120
EDGE_RPM_CLIENT=20
EDGE_KEY_REFRESH_SECONDS=60
EDGE_USAGE_FLUSH_SECONDS=30
EDGE_REQUEST_TIMEOUT_SECONDS=20
ENV
chmod 600 "$INSTALL_DIR/edge.env"

cat > "$INSTALL_DIR/start-edge.sh" <<'LAUNCH'
#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/repo" && pwd)"
# shellcheck disable=SC1091
source "$(cd "$(dirname "$0")" && pwd)/edge.env"
exec "$ROOT/harness" edge serve
LAUNCH
chmod +x "$INSTALL_DIR/start-edge.sh"

cat > "$INSTALL_DIR/edge.service" <<SERVICE
[Unit]
Description=OpenRouter Managed Edge Relay
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$INSTALL_DIR/repo
ExecStart=$INSTALL_DIR/start-edge.sh
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
SERVICE

echo "Installed to $INSTALL_DIR"
echo "Start now: $INSTALL_DIR/start-edge.sh"
echo "Optional systemd: sudo cp $INSTALL_DIR/edge.service /etc/systemd/system/openrouter-edge.service && sudo systemctl daemon-reload && sudo systemctl enable --now openrouter-edge"
