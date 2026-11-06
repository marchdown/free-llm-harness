from __future__ import annotations

import json
import os
import stat
import copy
from dataclasses import dataclass
from typing import Any, Dict, List


DEFAULT_KEY_FILE = "OPENROUTER_API_KEY"
VALID_STRATEGY_PROFILES = {"drop_in", "balanced", "coding", "ops", "research"}

STRATEGY_PROFILES: Dict[str, Dict[str, Any]] = {
    "drop_in": {
        "assistant_routing": {
            "enabled": True,
            "backend_order": ["claude_code", "codex", "openrouter"],
            "fallback_to_openrouter": True,
            "external_timeout_seconds": 150,
        },
        "model_selection": {"strategy": "adaptive_fail_penalty"},
        "plan_mode": {"enabled": True, "include_probes_after_phases": False},
    },
    "balanced": {
        "assistant_routing": {"enabled": False},
        "model_selection": {"strategy": "adaptive_fail_penalty"},
        "retries": {"max_attempts": 7, "retry_budget_seconds": 75.0},
        "success_criteria": {"max_failure_rate": 0.2, "max_p95_latency_ms": 11000},
    },
    "coding": {
        "tool_loop": {"max_iterations": 7, "max_tool_calls_total": 28},
        "retries": {"max_attempts": 8, "retry_budget_seconds": 90.0},
        "success_criteria": {"max_failure_rate": 0.15, "max_p95_latency_ms": 12000},
        "plan_mode": {"enabled": True, "include_probes_after_phases": True},
    },
    "ops": {
        "tool_loop": {"max_iterations": 5, "max_tool_calls_total": 18},
        "retries": {"max_attempts": 9, "base_delay_seconds": 0.3, "cap_delay_seconds": 16.0, "retry_budget_seconds": 120.0},
        "success_criteria": {"max_failure_rate": 0.1, "max_p95_latency_ms": 9000},
        "plan_mode": {"enabled": True, "include_probes_after_phases": True},
        "quota_probe": {"enabled": True, "max_requests": 40},
        "outage_probe": {"enabled": True, "checks": 20},
    },
    "research": {
        "tool_loop": {"max_iterations": 6, "max_tool_calls_total": 24},
        "retries": {"max_attempts": 6, "retry_budget_seconds": 70.0},
        "success_criteria": {"max_failure_rate": 0.25, "max_p95_latency_ms": 15000},
        "plan_mode": {"enabled": True, "include_probes_after_phases": False},
    },
}


@dataclass
class ConfigValidation:
    ok: bool
    errors: List[str]


def read_key(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        key = f.read().strip()
    if not key:
        raise ValueError(f"API key file is empty: {path}")
    if not key.startswith("sk-or-"):
        raise ValueError("API key does not look like an OpenRouter key (expected prefix 'sk-or-').")
    return key


def check_key_file_permissions(path: str) -> List[str]:
    warnings: List[str] = []
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if mode & 0o077:
            warnings.append(f"Key file is too permissive ({oct(mode)}). Run: chmod 600 {path}")
    except Exception:
        pass
    return warnings


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def apply_strategy_profile(cfg: Dict[str, Any], profile_name: str | None) -> Dict[str, Any]:
    name = (profile_name or cfg.get("strategy_profile") or "").strip()
    if not name:
        return cfg
    if name not in VALID_STRATEGY_PROFILES:
        raise ValueError(
            f"Unknown strategy_profile '{name}'. Valid: {sorted(VALID_STRATEGY_PROFILES)}"
        )
    merged = _deep_merge(cfg, STRATEGY_PROFILES[name])
    merged["strategy_profile"] = name
    return merged


def validate_config(cfg: Dict[str, Any]) -> ConfigValidation:
    errors: List[str] = []

    if not isinstance(cfg.get("prompt_sets", []), list):
        errors.append("'prompt_sets' must be a list")
    for i, pset in enumerate(cfg.get("prompt_sets", []), start=1):
        if not isinstance(pset.get("prompts", []), list) or not pset.get("prompts"):
            errors.append(f"prompt_sets[{i}] must include non-empty 'prompts' list")
        if int(pset.get("repeat", 1)) < 1:
            errors.append(f"prompt_sets[{i}].repeat must be >= 1")

    delay = cfg.get("delay", {})
    if float(delay.get("between_requests_seconds", 0)) < 0:
        errors.append("delay.between_requests_seconds must be >= 0")
    if float(delay.get("jitter_seconds", 0)) < 0:
        errors.append("delay.jitter_seconds must be >= 0")

    chat = cfg.get("chat", {})
    if chat and not isinstance(chat, dict):
        errors.append("chat must be an object/dict")
    elif isinstance(chat, dict):
        if int(chat.get("max_tokens", 768)) < 32:
            errors.append("chat.max_tokens must be >= 32")
        if int(chat.get("max_auto_continue_turns", 2)) < 0:
            errors.append("chat.max_auto_continue_turns must be >= 0")

    strategy_profile = cfg.get("strategy_profile", "")
    if strategy_profile and str(strategy_profile) not in VALID_STRATEGY_PROFILES:
        errors.append(
            f"strategy_profile must be one of: {sorted(VALID_STRATEGY_PROFILES)}"
        )

    model_selection = cfg.get("model_selection", {})
    if model_selection and not isinstance(model_selection, dict):
        errors.append("model_selection must be an object/dict")
    elif isinstance(model_selection, dict):
        strategy = str(model_selection.get("strategy", "sticky"))
        if strategy not in {"sticky", "round_robin", "adaptive_fail_penalty"}:
            errors.append("model_selection.strategy must be one of: sticky, round_robin, adaptive_fail_penalty")

    assistant_routing = cfg.get("assistant_routing", {})
    if assistant_routing and not isinstance(assistant_routing, dict):
        errors.append("assistant_routing must be an object/dict")
    elif isinstance(assistant_routing, dict):
        order = assistant_routing.get("backend_order", [])
        if order and not isinstance(order, list):
            errors.append("assistant_routing.backend_order must be a list")

    retries = cfg.get("retries", {})
    if int(retries.get("max_attempts", 5)) < 1:
        errors.append("retries.max_attempts must be >= 1")
    if float(retries.get("base_delay_seconds", 0.25)) <= 0:
        errors.append("retries.base_delay_seconds must be > 0")
    if float(retries.get("cap_delay_seconds", 15.0)) <= 0:
        errors.append("retries.cap_delay_seconds must be > 0")

    tool_loop = cfg.get("tool_loop", {})
    if int(tool_loop.get("max_iterations", 5)) < 1:
        errors.append("tool_loop.max_iterations must be >= 1")
    if int(tool_loop.get("max_tool_calls_total", 20)) < 1:
        errors.append("tool_loop.max_tool_calls_total must be >= 1")
    if int(tool_loop.get("max_tool_calls_per_round", 4)) < 1:
        errors.append("tool_loop.max_tool_calls_per_round must be >= 1")
    if int(tool_loop.get("max_same_call_repeats", 2)) < 1:
        errors.append("tool_loop.max_same_call_repeats must be >= 1")
    if int(tool_loop.get("signature_window_size", 8)) < 1:
        errors.append("tool_loop.signature_window_size must be >= 1")
    if float(tool_loop.get("min_interval_between_tool_calls_seconds", 0.0)) < 0:
        errors.append("tool_loop.min_interval_between_tool_calls_seconds must be >= 0")
    per_tool_limits = tool_loop.get("per_tool_limits", {})
    if per_tool_limits and not isinstance(per_tool_limits, dict):
        errors.append("tool_loop.per_tool_limits must be an object/dict")
    elif isinstance(per_tool_limits, dict):
        for tool_name, limit in per_tool_limits.items():
            if int(limit) < 1:
                errors.append(f"tool_loop.per_tool_limits.{tool_name} must be >= 1")

    criteria = cfg.get("success_criteria", {})
    max_failure_rate = float(criteria.get("max_failure_rate", 1.0))
    max_p95_latency_ms = float(criteria.get("max_p95_latency_ms", 1_000_000))
    if max_failure_rate < 0 or max_failure_rate > 1:
        errors.append("success_criteria.max_failure_rate must be between 0 and 1")
    if max_p95_latency_ms <= 0:
        errors.append("success_criteria.max_p95_latency_ms must be > 0")

    plan_mode = cfg.get("plan_mode", {})
    if not isinstance(plan_mode, dict):
        errors.append("plan_mode must be an object/dict")
    else:
        phases = plan_mode.get("phases", [])
        if phases and not isinstance(phases, list):
            errors.append("plan_mode.phases must be a list")
        if isinstance(phases, list):
            phase_ids: list[str] = []
            for i, phase in enumerate(phases, start=1):
                if not isinstance(phase, dict):
                    errors.append(f"plan_mode.phases[{i}] must be an object")
                    continue
                pid = str(phase.get("id", "")).strip()
                if not pid:
                    errors.append(f"plan_mode.phases[{i}].id is required")
                else:
                    phase_ids.append(pid)
                psets = phase.get("prompt_sets", [])
                if not isinstance(psets, list) or not psets:
                    errors.append(f"plan_mode.phases[{i}].prompt_sets must be a non-empty list")
                deps = phase.get("depends_on", [])
                if deps and not isinstance(deps, list):
                    errors.append(f"plan_mode.phases[{i}].depends_on must be a list")
                elif isinstance(deps, list):
                    for d in deps:
                        dep = str(d).strip()
                        if not dep:
                            errors.append(f"plan_mode.phases[{i}].depends_on entries must be non-empty strings")
                        elif dep == pid:
                            errors.append(f"plan_mode.phases[{i}].depends_on cannot reference its own id")
                if "max_failure_rate" in phase:
                    mfr = float(phase.get("max_failure_rate", 1.0))
                    if mfr < 0 or mfr > 1:
                        errors.append(f"plan_mode.phases[{i}].max_failure_rate must be between 0 and 1")
                if "max_p95_latency_ms" in phase:
                    mp95 = float(phase.get("max_p95_latency_ms", 1))
                    if mp95 <= 0:
                        errors.append(f"plan_mode.phases[{i}].max_p95_latency_ms must be > 0")
            if len(phase_ids) != len(set(phase_ids)):
                errors.append("plan_mode.phases contains duplicate ids")
            phase_id_set = set(phase_ids)
            for i, phase in enumerate(phases, start=1):
                if not isinstance(phase, dict):
                    continue
                for d in phase.get("depends_on", []) if isinstance(phase.get("depends_on", []), list) else []:
                    dep = str(d).strip()
                    if dep and dep not in phase_id_set:
                        errors.append(
                            f"plan_mode.phases[{i}].depends_on contains unknown phase id '{dep}'"
                        )
        auto_adjust = plan_mode.get("auto_adjust", {})
        if auto_adjust and not isinstance(auto_adjust, dict):
            errors.append("plan_mode.auto_adjust must be an object/dict")
        elif isinstance(auto_adjust, dict) and auto_adjust:
            if float(auto_adjust.get("failure_rate_step", 0.02)) <= 0:
                errors.append("plan_mode.auto_adjust.failure_rate_step must be > 0")
            if float(auto_adjust.get("latency_step_ms", 500)) <= 0:
                errors.append("plan_mode.auto_adjust.latency_step_ms must be > 0")
            if float(auto_adjust.get("tighten_factor", 0.95)) <= 0 or float(auto_adjust.get("tighten_factor", 0.95)) >= 1:
                errors.append("plan_mode.auto_adjust.tighten_factor must be between 0 and 1")

    return ConfigValidation(ok=not errors, errors=errors)


def write_starter_config(path: str, force: bool = False) -> None:
    if os.path.exists(path) and not force:
        raise FileExistsError(f"Refusing to overwrite existing config: {path}")

    starter = {
        "strategy_profile": "balanced",
        "model": "",
        "fallback_models": [],
        "base_url": "",
        "model_selection": {
            "strategy": "adaptive_fail_penalty"
        },
        "assistant_routing": {
            "enabled": False,
            "backend_order": ["claude_code", "codex", "openrouter"],
            "fallback_to_openrouter": True,
            "external_timeout_seconds": 120,
            "backends": {}
        },
        "chat": {
            "max_tokens": 768,
            "auto_continue_on_length": True,
            "max_auto_continue_turns": 2,
            "show_meta": True
        },
        "request_options": {"temperature": 0, "max_tokens": 128},
        "retries": {
            "max_attempts": 6,
            "base_delay_seconds": 0.25,
            "cap_delay_seconds": 12.0,
            "retry_budget_seconds": 60.0,
            "request_timeout_seconds": 60
        },
        "tool_loop": {
            "enabled": True,
            "max_iterations": 5,
            "max_tool_calls_total": 20,
            "max_tool_calls_per_round": 4,
            "max_same_call_repeats": 2,
            "signature_window_size": 8,
            "min_interval_between_tool_calls_seconds": 0.0,
            "stop_on_tool_error": False,
            "tool_choice": "auto",
            "allow_tools": ["get_time", "math_eval", "sleep", "random_int", "uuid4"],
            "per_tool_limits": {"sleep": 2}
        },
        "success_criteria": {
            "max_failure_rate": 0.25,
            "max_p95_latency_ms": 10000
        },
        "plan_mode": {
            "enabled": False,
            "include_probes_after_phases": True,
            "auto_adjust": {
                "enabled": False,
                "write_back": False,
                "failure_rate_step": 0.02,
                "latency_step_ms": 500,
                "tighten_factor": 0.95,
                "min_failure_rate": 0.05,
                "max_failure_rate": 0.6,
                "min_p95_latency_ms": 1500,
                "max_p95_latency_ms": 30000,
                "delay_adjust_on_p95_breach_seconds": 0.1,
                "max_delay_seconds": 2.0
            },
            "phases": [
                {
                    "id": "smoke",
                    "prompt_sets": ["smoke"],
                    "depends_on": [],
                    "max_failure_rate": 0.2,
                    "max_p95_latency_ms": 8000
                }
            ]
        },
        "delay": {"between_requests_seconds": 0.5, "jitter_seconds": 0.1},
        "prompt_sets": [
            {
                "name": "smoke",
                "repeat": 1,
                "prompts": [
                    "Return OK only.",
                    "Use math_eval to compute (37*19)+5 and return just the number.",
                ],
            }
        ],
        "quota_probe": {
            "enabled": True,
            "max_requests": 30,
            "burst_delay_seconds": 0.05,
            "stop_on_status": [429, 402, 403],
            "prompt": "Quota probe; answer with one token.",
        },
        "outage_probe": {
            "enabled": True,
            "checks": 12,
            "interval_seconds": 5,
            "failure_streak_for_outage": 3,
            "prompt": "Health check: respond with up.",
        },
    }

    with open(path, "w", encoding="utf-8") as f:
        json.dump(starter, f, indent=2)
