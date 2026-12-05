from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from typing import Any, Dict, List, Optional, Tuple


def _now_s() -> float:
    return time.time()


def _iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _request_json(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
) -> Tuple[int, Dict[str, Any], str]:
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "free-llm-harness-edge/0.1",
    }
    if headers:
        req_headers.update(headers)
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            raw = resp.read().decode("utf-8")
            payload = json.loads(raw) if raw else {}
            return status, payload, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except Exception:
            payload = {}
        return int(e.code), payload, raw
    except Exception as e:
        return 0, {}, str(e)


class SlidingWindowLimiter:
    def __init__(self, max_hits: int, window_seconds: int):
        self.max_hits = max(1, int(max_hits))
        self.window_seconds = max(1, int(window_seconds))
        self._events: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = _now_s()
        with self._lock:
            existing = self._events.get(key, [])
            cutoff = now - self.window_seconds
            kept = [t for t in existing if t >= cutoff]
            if len(kept) >= self.max_hits:
                self._events[key] = kept
                return False
            kept.append(now)
            self._events[key] = kept
            return True


@dataclass
class EdgeState:
    control_url: str
    control_token: str
    agent_id: str
    openrouter_base: str
    default_model: str
    rpm_global: int
    rpm_client: int
    key_refresh_seconds: int
    usage_flush_seconds: int
    request_timeout_seconds: int
    bind_host: str
    bind_port: int
    enforce_free_models: bool
    current_key: str = ""
    key_id: str = ""
    key_expires_at: str = ""
    allowed_models: List[str] = field(default_factory=list)
    denied_clients: List[str] = field(default_factory=list)
    revoked: bool = False
    last_config_sync: str = ""
    last_config_sync_s: float = 0.0
    total_requests: int = 0
    denied_requests: int = 0
    upstream_failures: int = 0
    recent_usage: List[Dict[str, Any]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def client_hash(self, client_id: str) -> str:
        return hashlib.sha256(client_id.encode("utf-8")).hexdigest()[:24]


def _parse_host_port(bind: str) -> Tuple[str, int]:
    host, port = bind.rsplit(":", 1)
    return host.strip(), int(port.strip())


def _derive_client_id(headers: Dict[str, str], ip: str) -> str:
    explicit = headers.get("x-client-id", "").strip()
    if explicit:
        return explicit[:120]
    ua = headers.get("user-agent", "")[:160]
    return f"ip:{ip}|ua:{ua}"


def _is_private_ip(ip: str) -> bool:
    try:
        return ip_address(ip).is_private
    except Exception:
        return False


# OpenRouter's managed free router: free, but its id carries no ":free" suffix.
FREE_ROUTER_MODEL = "openrouter/free"


def _model_allowed(state: EdgeState, model: str) -> bool:
    if state.allowed_models and model not in state.allowed_models:
        return False
    if state.enforce_free_models and ":free" not in model and model != FREE_ROUTER_MODEL:
        return False
    return True


def edge_health(state: EdgeState, now: float) -> Tuple[bool, Dict[str, Any]]:
    """Healthy only with a key, not revoked, and a control-plane sync within three refresh periods.

    Without the staleness bound a relay whose control plane died keeps answering 200 on
    an old key forever, so revocations and rotations would silently stop reaching it.
    """
    with state.lock:
        stale_after = 3 * max(10, state.key_refresh_seconds)
        age = None if not state.last_config_sync_s else round(now - state.last_config_sync_s, 1)
        if not state.current_key:
            reason = "no key from control plane"
        elif state.revoked:
            reason = "revoked by control plane"
        elif age is None or age > stale_after:
            reason = f"control-plane config stale (age={age}s > {stale_after}s)"
        else:
            reason = "ok"
        body = {
            "ok": reason == "ok",
            "reason": reason,
            "agent_id": state.agent_id,
            "key_id": state.key_id,
            "key_expires_at": state.key_expires_at,
            "last_config_sync": state.last_config_sync,
            "config_age_s": age,
        }
    return body["ok"], body


def fetch_control_config(state: EdgeState) -> Tuple[bool, str]:
    url = f"{state.control_url.rstrip('/')}/v1/edge/config"
    status, payload, raw = _request_json(
        url,
        method="GET",
        headers={"Authorization": f"Bearer {state.control_token}", "X-Agent-Id": state.agent_id},
        timeout=state.request_timeout_seconds,
    )
    if status < 200 or status >= 300:
        return False, f"config fetch failed status={status} raw={raw[:280]}"
    with state.lock:
        state.current_key = str(payload.get("openrouter_api_key", state.current_key or "")).strip()
        state.key_id = str(payload.get("key_id", state.key_id or "")).strip()
        state.key_expires_at = str(payload.get("key_expires_at", state.key_expires_at or "")).strip()
        state.default_model = str(payload.get("default_model", state.default_model)).strip()
        am = payload.get("allowed_models")
        if isinstance(am, list):
            state.allowed_models = [str(x).strip() for x in am if str(x).strip()]
        dc = payload.get("denied_clients")
        if isinstance(dc, list):
            state.denied_clients = [str(x).strip() for x in dc if str(x).strip()]
        state.revoked = bool(payload.get("revoked", False))
        state.rpm_global = int(payload.get("rpm_global", state.rpm_global))
        state.rpm_client = int(payload.get("rpm_client", state.rpm_client))
        state.last_config_sync = _iso_now()
        if state.current_key:
            state.last_config_sync_s = _now_s()
    if not state.current_key:
        return False, "control response missing openrouter_api_key"
    return True, "ok"


def post_usage_beacon(state: EdgeState) -> Tuple[bool, str]:
    with state.lock:
        usage = list(state.recent_usage)
        state.recent_usage = []
        payload = {
            "agent_id": state.agent_id,
            "at": _iso_now(),
            "key_id": state.key_id,
            "totals": {
                "requests": state.total_requests,
                "denied_requests": state.denied_requests,
                "upstream_failures": state.upstream_failures,
            },
            "recent": usage,
        }
    url = f"{state.control_url.rstrip('/')}/v1/edge/usage"
    status, _, raw = _request_json(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {state.control_token}", "X-Agent-Id": state.agent_id},
        body=payload,
        timeout=state.request_timeout_seconds,
    )
    if status < 200 or status >= 300:
        return False, f"usage beacon failed status={status} raw={raw[:220]}"
    return True, "ok"


def forward_openrouter(state: EdgeState, payload: Dict[str, Any]) -> Tuple[int, Dict[str, Any], str]:
    with state.lock:
        api_key = state.current_key
    model = str(payload.get("model") or "").strip()
    if not model:
        model = state.default_model
        payload["model"] = model

    url = f"{state.openrouter_base.rstrip('/')}/chat/completions"
    return _request_json(
        url,
        method="POST",
        headers={"Authorization": f"Bearer {api_key}"},
        body=payload,
        timeout=state.request_timeout_seconds,
    )


def run_background_loops(state: EdgeState, global_limiter: SlidingWindowLimiter, per_client_limiter: SlidingWindowLimiter) -> None:
    def _sync_loop() -> None:
        while True:
            ok, msg = fetch_control_config(state)
            if not ok:
                print(f"[edge] config sync warning: {msg}", flush=True)
            time.sleep(max(10, state.key_refresh_seconds))

    def _usage_loop() -> None:
        while True:
            time.sleep(max(5, state.usage_flush_seconds))
            ok, msg = post_usage_beacon(state)
            if not ok:
                print(f"[edge] usage beacon warning: {msg}", flush=True)
            with state.lock:
                global_limiter.max_hits = max(1, int(state.rpm_global))
                per_client_limiter.max_hits = max(1, int(state.rpm_client))

    threading.Thread(target=_sync_loop, daemon=True).start()
    threading.Thread(target=_usage_loop, daemon=True).start()


def run_edge_server(state: EdgeState) -> None:
    global_limiter = SlidingWindowLimiter(max_hits=state.rpm_global, window_seconds=60)
    per_client_limiter = SlidingWindowLimiter(max_hits=state.rpm_client, window_seconds=60)
    run_background_loops(state, global_limiter, per_client_limiter)

    class Handler(BaseHTTPRequestHandler):
        server_version = "OpenRouterEdge/0.1"

        def _json(self, code: int, data: Dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _client_ip(self) -> str:
            xff = self.headers.get("x-forwarded-for", "").split(",")[0].strip()
            if xff:
                return xff
            host, *_ = self.client_address
            return host

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/healthz":
                healthy, body = edge_health(state, _now_s())
                self._json(200 if healthy else 503, body)
                return
            if self.path == "/metrics":
                with state.lock:
                    body = {
                        "agent_id": state.agent_id,
                        "total_requests": state.total_requests,
                        "denied_requests": state.denied_requests,
                        "upstream_failures": state.upstream_failures,
                        "last_config_sync": state.last_config_sync,
                    }
                self._json(200, body)
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/v1/chat/completions":
                self._json(404, {"error": "not found"})
                return

            ip = self._client_ip()
            if state.bind_host not in {"127.0.0.1", "localhost"} and not _is_private_ip(ip):
                self._json(403, {"error": "public source IP blocked"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except Exception:
                length = 0
            if length <= 0 or length > 2_000_000:
                self._json(400, {"error": "invalid content length"})
                return
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
            except Exception:
                self._json(400, {"error": "invalid JSON body"})
                return
            if not isinstance(payload, dict):
                self._json(400, {"error": "expected JSON object"})
                return

            client_id = _derive_client_id({k.lower(): v for k, v in self.headers.items()}, ip)
            client_hash = state.client_hash(client_id)
            with state.lock:
                state.total_requests += 1
                if state.revoked:
                    state.denied_requests += 1
                    self._json(403, {"error": "agent revoked by control plane"})
                    return
                if client_hash in state.denied_clients:
                    state.denied_requests += 1
                    self._json(403, {"error": "client blocked"})
                    return

            if not global_limiter.allow("global"):
                with state.lock:
                    state.denied_requests += 1
                self._json(429, {"error": "global rate limit exceeded"})
                return
            if not per_client_limiter.allow(client_hash):
                with state.lock:
                    state.denied_requests += 1
                self._json(429, {"error": "client rate limit exceeded"})
                return

            model = str(payload.get("model") or state.default_model).strip()
            payload["model"] = model
            if not _model_allowed(state, model):
                with state.lock:
                    state.denied_requests += 1
                self._json(403, {"error": f"model not allowed: {model}"})
                return

            started = _now_s()
            status, resp, raw_resp = forward_openrouter(state, payload)
            latency_ms = round((_now_s() - started) * 1000, 2)
            ok = 200 <= status < 300
            with state.lock:
                if not ok:
                    state.upstream_failures += 1
                state.recent_usage.append(
                    {
                        "at": _iso_now(),
                        "client_hash": client_hash,
                        "model": model,
                        "ok": ok,
                        "status": status,
                        "latency_ms": latency_ms,
                    }
                )
                if len(state.recent_usage) > 2000:
                    state.recent_usage = state.recent_usage[-2000:]

            if ok:
                self._json(status, resp)
                return
            self._json(status or 502, {"error": "upstream error", "details": resp or raw_resp[:300]})

        def log_message(self, format: str, *args: Any) -> None:
            return

    ok, msg = fetch_control_config(state)
    if not ok:
        raise RuntimeError(f"bootstrap failed: {msg}")
    httpd = ThreadingHTTPServer((state.bind_host, state.bind_port), Handler)
    print(
        f"[edge] listening on {state.bind_host}:{state.bind_port} "
        f"default_model={state.default_model} enforce_free={state.enforce_free_models}",
        flush=True,
    )
    httpd.serve_forever()

