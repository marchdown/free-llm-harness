from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class HttpResult:
    ok: bool
    status: int
    data: Dict
    error: Optional[str]
    retry_after: Optional[str]


def request_json(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Dict] = None,
    timeout: int = 60,
) -> HttpResult:
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "free-llm-harness/2.0",
    }
    if headers:
        req_headers.update(headers)

    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            raw = resp.read().decode("utf-8")
            parsed = json.loads(raw) if raw else {}
            retry_after = resp.headers.get("Retry-After")
            return HttpResult(ok=200 <= status < 300, status=status, data=parsed, error=None, retry_after=retry_after)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        parsed = {}
        try:
            parsed = json.loads(raw) if raw else {}
        except Exception:
            pass
        return HttpResult(
            ok=False,
            status=e.code,
            data=parsed,
            error=raw or str(e),
            retry_after=e.headers.get("Retry-After") if e.headers else None,
        )
    except Exception as e:
        return HttpResult(ok=False, status=0, data={}, error=str(e), retry_after=None)
