from __future__ import annotations

import json
import os
import time
from typing import Dict, List, Tuple

from .http import request_json

TOP_MODELS_URL = "https://shir-man.com/api/free-llm/top-models"
# Last resort when config, live ranking and cache all yield nothing. Free only: this
# harness must never fall through to a paid model. OpenRouter's managed free router
# survives individual free models being retired (checked 2026-12-05, pricing 0/0).
DEFAULT_OPENROUTER_FALLBACK_MODELS = [
    "openrouter/free",
]


def _dedupe_keep_order(values: List[str]) -> List[str]:
    seen = set()
    out: List[str] = []
    for v in values:
        if not v or v in seen:
            continue
        seen.add(v)
        out.append(v)
    return out


def fetch_top_models(cache_file: str, max_age_seconds: int = 300) -> Tuple[str, List[str], str]:
    stale_cached: Tuple[str, List[str], str] | None = None
    if cache_file and os.path.exists(cache_file):
        age = time.time() - os.path.getmtime(cache_file)
        with open(cache_file, "r", encoding="utf-8") as f:
            cached = json.load(f)
        cached_tuple = (
            cached.get("base_url", "https://openrouter.ai/api/v1"),
            cached.get("models", []),
            cached.get("fallback", ""),
        )
        if age <= max_age_seconds:
            return cached_tuple
        stale_cached = cached_tuple

    res = request_json(TOP_MODELS_URL, timeout=25)
    if not res.ok:
        if stale_cached is not None:
            return stale_cached
        raise RuntimeError(f"Failed to fetch top models: status={res.status} error={res.error}")

    base_url = (res.data.get("baseUrl") or "https://openrouter.ai/api/v1").rstrip("/")
    models = [m.get("id", "") for m in (res.data.get("models") or []) if isinstance(m, dict)]
    fallback = (res.data.get("fallback") or {}).get("id", "")

    if cache_file:
        os.makedirs(os.path.dirname(cache_file), exist_ok=True)
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump({"base_url": base_url, "models": models, "fallback": fallback}, f, indent=2)

    return base_url, models, fallback


def build_model_chain(config: Dict, online_models: List[str], online_fallback: str) -> List[str]:
    configured_primary = config.get("model", "")
    configured_fallbacks = config.get("fallback_models", [])
    if not isinstance(configured_fallbacks, list):
        configured_fallbacks = []

    chain = [configured_primary] + configured_fallbacks + online_models + [online_fallback]
    clean = _dedupe_keep_order([str(x).strip() for x in chain])
    if clean:
        return clean
    return list(DEFAULT_OPENROUTER_FALLBACK_MODELS)
