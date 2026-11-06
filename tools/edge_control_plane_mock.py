#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict


def load_state(path: Path) -> Dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    state = {
        "openrouter_api_key": "",
        "key_id": "bootstrap",
        "key_expires_at": "",
        "default_model": "meta-llama/llama-3.3-8b-instruct:free",
        "allowed_models": ["meta-llama/llama-3.3-8b-instruct:free"],
        "denied_clients": [],
        "rpm_global": 120,
        "rpm_client": 20,
        "revoked": False,
        "expected_token": "dev-token",
    }
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return state


def save_state(path: Path, state: Dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1:8089")
    ap.add_argument("--state", default="/tmp/edge-control-state.json")
    args = ap.parse_args()

    host, port = args.bind.rsplit(":", 1)
    state_path = Path(args.state)
    state = load_state(state_path)
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        def _json(self, code: int, data: Dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth_ok(self) -> bool:
            auth = self.headers.get("Authorization", "")
            token = auth.replace("Bearer ", "").strip()
            with lock:
                expected = state.get("expected_token", "")
            return token == expected

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/v1/edge/config":
                if not self._auth_ok():
                    self._json(401, {"error": "unauthorized"})
                    return
                with lock:
                    payload = dict(state)
                payload.pop("expected_token", None)
                self._json(200, payload)
                return
            if self.path == "/healthz":
                self._json(200, {"ok": True, "at": time.time()})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path == "/v1/edge/usage":
                if not self._auth_ok():
                    self._json(401, {"error": "unauthorized"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                try:
                    body = json.loads(raw)
                except Exception:
                    body = {"raw": raw}
                print("[usage]", json.dumps(body)[:700], flush=True)
                self._json(200, {"ok": True})
                return
            if self.path == "/admin/rotate":
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8", errors="replace") if length > 0 else "{}"
                body = json.loads(raw)
                with lock:
                    for k in [
                        "openrouter_api_key",
                        "key_id",
                        "key_expires_at",
                        "default_model",
                        "allowed_models",
                        "denied_clients",
                        "rpm_global",
                        "rpm_client",
                        "revoked",
                        "expected_token",
                    ]:
                        if k in body:
                            state[k] = body[k]
                    save_state(state_path, state)
                self._json(200, {"ok": True})
                return
            self._json(404, {"error": "not found"})

        def log_message(self, format: str, *args: Any) -> None:
            return

    httpd = ThreadingHTTPServer((host, int(port)), H)
    print(f"control-plane mock listening on {args.bind}, state={state_path}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    raise SystemExit(main())
