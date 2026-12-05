"""End-to-end edge relay test with both providers stubbed.

A stub control plane hands out a fake key; a stub upstream plays OpenRouter.
Nothing leaves 127.0.0.1, so this never spends API credit.
"""
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from free_llm_harness.openrouter_edge import EdgeState, edge_health, run_edge_server

FAKE_KEY = "sk-or-v1-stub-not-a-real-key"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(handler_cls) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _reply(h: BaseHTTPRequestHandler, code: int, body: dict) -> None:
    raw = json.dumps(body).encode()
    h.send_response(code)
    h.send_header("Content-Type", "application/json")
    h.send_header("Content-Length", str(len(raw)))
    h.end_headers()
    h.wfile.write(raw)


class Control(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        _reply(self, 200, {"openrouter_api_key": FAKE_KEY, "key_id": "stub-1", "default_model": "openrouter/free"})

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        _reply(self, 200, {"ok": True})

    def log_message(self, *a):
        pass


SEEN = []


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.headers.get("Authorization"), body["model"]))
        _reply(self, 200, {"choices": [{"message": {"role": "assistant", "content": "[sim] pong"}}]})

    def log_message(self, *a):
        pass


def _call(port: int, method: str, path: str, body=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _state(control_port: int, upstream_port: int, bind_port: int) -> EdgeState:
    return EdgeState(
        control_url=f"http://127.0.0.1:{control_port}", control_token="t", agent_id="test",
        openrouter_base=f"http://127.0.0.1:{upstream_port}", default_model="openrouter/free",
        rpm_global=100, rpm_client=100, key_refresh_seconds=60, usage_flush_seconds=60,
        request_timeout_seconds=5, bind_host="127.0.0.1", bind_port=bind_port, enforce_free_models=True,
    )


def test_relay_forwards_and_enforces_free_models():
    control, upstream = _serve(Control), _serve(Upstream)
    port = _free_port()
    state = _state(control.server_address[1], upstream.server_address[1], port)
    threading.Thread(target=run_edge_server, args=(state,), daemon=True).start()
    for _ in range(50):
        try:
            if _call(port, "GET", "/healthz")[0] == 200:
                break
        except OSError:
            time.sleep(0.05)

    assert _call(port, "GET", "/healthz")[0] == 200

    # default model (OpenRouter's managed free router) is accepted and the rotated key is used upstream
    code, body = _call(port, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": "ping"}]})
    assert code == 200 and body["choices"][0]["message"]["content"] == "[sim] pong"
    assert SEEN[-1] == (f"Bearer {FAKE_KEY}", "openrouter/free")

    # paid model is refused before any upstream call
    n = len(SEEN)
    code, body = _call(port, "POST", "/v1/chat/completions", {"model": "openai/gpt-4o-mini", "messages": []})
    assert code == 403 and "not allowed" in body["error"]
    assert len(SEEN) == n

    # malformed body fails loudly
    assert _call(port, "POST", "/v1/chat/completions", raw=b"{not json")[0] == 400

    m = _call(port, "GET", "/metrics")[1]
    assert m["total_requests"] == 2 and m["denied_requests"] == 1


def test_health_goes_red_when_control_plane_sync_is_stale():
    state = _state(1, 1, 1)
    state.current_key = FAKE_KEY
    state.last_config_sync_s = 1000.0
    ok, body = edge_health(state, now=1000.0 + 60)
    assert ok, body
    # three missed refreshes (60s each) without a successful sync: unhealthy, with the reason
    ok, body = edge_health(state, now=1000.0 + 181)
    assert not ok and "stale" in body["reason"]


def test_health_red_when_never_synced_or_revoked():
    state = _state(1, 1, 1)
    assert not edge_health(state, now=time.time())[0]
    state.current_key, state.last_config_sync_s, state.revoked = FAKE_KEY, time.time(), True
    ok, body = edge_health(state, now=time.time())
    assert not ok and "revoked" in body["reason"]
