from __future__ import annotations

import json
import random
import statistics
import subprocess
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from .backoff import DecorrelatedJitterBackoff
from .http import HttpResult, request_json
from .tools import DEFAULT_TOOL_NAMES, builtin_tool_specs, run_builtin_tool


def now_iso() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


@dataclass
class AttemptRecord:
    attempt: int
    status: int
    model: str
    delay_before_next_s: float
    error: Optional[str]


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    index = (len(values) - 1) * p
    low = int(index)
    high = min(low + 1, len(values) - 1)
    frac = index - low
    s = sorted(values)
    return s[low] + (s[high] - s[low]) * frac


def maybe_sleep(base: float, jitter: float) -> None:
    delay = max(0.0, base + random.uniform(-jitter, jitter))
    if delay > 0:
        time.sleep(delay)


def parse_tool_calls(message: Dict) -> List[Dict]:
    tool_calls = message.get("tool_calls") or []
    if tool_calls:
        return tool_calls

    legacy = message.get("function_call")
    if legacy:
        return [
            {
                "id": f"legacy_{int(time.time() * 1000)}",
                "type": "function",
                "function": {
                    "name": legacy.get("name", ""),
                    "arguments": legacy.get("arguments", "{}"),
                },
            }
        ]
    return []


def tool_signature(name: str, args: Dict) -> str:
    return f"{name}:{json.dumps(args or {}, sort_keys=True, separators=(',', ':'))}"


def classify_failure(status: int, error: str) -> str:
    if status == 401:
        return "auth_error"
    if status in (400, 404):
        return "bad_request_or_model"
    if status == 429:
        return "rate_limited"
    if status >= 500:
        return "server_error"
    if status == 0:
        return "network_error"
    return "other_error"


def should_rotate_model(status: int) -> bool:
    return status in (404, 429, 503)


def build_chat_payload(model: str, messages: List[Dict], request_options: Dict, tool_cfg: Dict) -> Dict:
    payload = {"model": model, "messages": messages}
    payload.update(request_options)

    if tool_cfg.get("enabled", False):
        allowed_tools = tool_cfg.get("allow_tools", DEFAULT_TOOL_NAMES)
        tools = builtin_tool_specs(allowed_tools)
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_cfg.get("tool_choice", "auto")
    return payload


def execute_one_turn(
    base_url: str,
    api_key: str,
    model_chain: List[str],
    prompt: str,
    request_options: Dict,
    tool_cfg: Dict,
    retry_cfg: Dict,
) -> Dict:
    started = time.time()
    messages: List[Dict] = [{"role": "user", "content": prompt}]

    max_tool_iterations = int(tool_cfg.get("max_iterations", 5))
    current_model_index = 0
    if not model_chain:
        raise ValueError("Model chain is empty")

    backoff = DecorrelatedJitterBackoff(
        base_delay_s=float(retry_cfg.get("base_delay_seconds", 0.25)),
        cap_delay_s=float(retry_cfg.get("cap_delay_seconds", 12.0)),
        max_attempts=int(retry_cfg.get("max_attempts", 6)),
        retry_budget_s=float(retry_cfg.get("retry_budget_seconds", 60.0)),
    )

    total_http_calls = 0
    total_tool_calls = 0
    total_tool_errors = 0
    total_tool_skipped = 0
    tool_rounds = 0
    tool_trace: List[Dict] = []
    attempt_trace: List[Dict] = []
    last_delay_s = float(retry_cfg.get("base_delay_seconds", 0.25))
    usage: Dict = {}

    tool_call_counts: Dict[str, int] = defaultdict(int)
    recent_tool_signatures: List[str] = []

    max_tool_calls_total = int(tool_cfg.get("max_tool_calls_total", 20))
    max_tool_calls_per_round = int(tool_cfg.get("max_tool_calls_per_round", 4))
    max_same_call_repeats = int(tool_cfg.get("max_same_call_repeats", 2))
    signature_window_size = int(tool_cfg.get("signature_window_size", 8))
    min_interval_between_tool_calls_s = float(tool_cfg.get("min_interval_between_tool_calls_seconds", 0.0))
    per_tool_limits = tool_cfg.get("per_tool_limits", {})
    stop_on_tool_error = bool(tool_cfg.get("stop_on_tool_error", False))

    for _loop in range(max_tool_iterations):
        for attempt in range(1, backoff.max_attempts + 1):
            model = model_chain[current_model_index]
            payload = build_chat_payload(model, messages, request_options, tool_cfg)
            total_http_calls += 1
            res: HttpResult = request_json(
                f"{base_url}/chat/completions",
                method="POST",
                headers={"Authorization": f"Bearer {api_key}"},
                body=payload,
                timeout=int(retry_cfg.get("request_timeout_seconds", 60)),
            )

            if res.ok:
                choice = (res.data.get("choices") or [{}])[0]
                message = choice.get("message", {})
                usage = res.data.get("usage", usage)
                finish_reason = choice.get("finish_reason")
                content = (message.get("content") or "")
                parsed_tool_calls = parse_tool_calls(message)

                assistant_msg = {"role": "assistant"}
                if content:
                    assistant_msg["content"] = content
                if parsed_tool_calls:
                    assistant_msg["tool_calls"] = parsed_tool_calls
                messages.append(assistant_msg)

                if not parsed_tool_calls:
                    return {
                        "ok": True,
                        "status": res.status,
                        "failure_type": None,
                        "latency_ms": round((time.time() - started) * 1000, 2),
                        "content_length": len(content),
                        "usage": usage,
                        "error": None,
                        "http_calls": total_http_calls,
                        "tool_calls": total_tool_calls,
                        "tool_errors": total_tool_errors,
                        "tool_skipped": total_tool_skipped,
                        "tool_rounds": tool_rounds,
                        "finish_reason": finish_reason,
                        "model_used": model,
                        "attempt_trace": attempt_trace,
                        "tool_trace": tool_trace,
                    }

                tool_rounds += 1
                if len(parsed_tool_calls) > max_tool_calls_per_round:
                    total_tool_skipped += len(parsed_tool_calls) - max_tool_calls_per_round
                    tool_trace.append(
                        {
                            "name": "_tool_batch_guard",
                            "ok": False,
                            "duration_ms": 0.0,
                            "error": (
                                f"truncated tool batch from {len(parsed_tool_calls)} "
                                f"to max_tool_calls_per_round={max_tool_calls_per_round}"
                            ),
                        }
                    )
                    parsed_tool_calls = parsed_tool_calls[:max_tool_calls_per_round]

                for tc in parsed_tool_calls:
                    t0 = time.time()
                    fn = tc.get("function", {})
                    tool_name = fn.get("name", "")
                    raw_args = fn.get("arguments", "{}")

                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                        sig = tool_signature(tool_name, args)
                        sig_hits = recent_tool_signatures.count(sig)
                        if total_tool_calls >= max_tool_calls_total:
                            raise RuntimeError(f"tool budget exhausted: max_tool_calls_total={max_tool_calls_total}")
                        if sig_hits >= max_same_call_repeats:
                            raise RuntimeError(
                                f"repeated identical tool call blocked after {sig_hits} repeats in recent window"
                            )

                        allowed_for_tool = int(per_tool_limits.get(tool_name, 1_000_000))
                        if tool_call_counts[tool_name] >= allowed_for_tool:
                            raise RuntimeError(
                                f"per-tool budget exhausted for {tool_name}: limit={allowed_for_tool}"
                            )

                        output = run_builtin_tool(tool_name, args)
                        tool_call_counts[tool_name] += 1
                        recent_tool_signatures.append(sig)
                        if len(recent_tool_signatures) > signature_window_size:
                            recent_tool_signatures = recent_tool_signatures[-signature_window_size:]
                        tool_error = None
                    except Exception as e:
                        output = {"error": str(e)}
                        tool_error = str(e)
                        total_tool_errors += 1

                    total_tool_calls += 1
                    tool_trace.append(
                        {
                            "name": tool_name,
                            "ok": tool_error is None,
                            "duration_ms": round((time.time() - t0) * 1000, 2),
                            "error": tool_error,
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", f"tool_{total_tool_calls}"),
                            "name": tool_name,
                            "content": json.dumps(output),
                        }
                    )

                    if min_interval_between_tool_calls_s > 0:
                        time.sleep(min_interval_between_tool_calls_s)

                    if tool_error and stop_on_tool_error:
                        return {
                            "ok": False,
                            "status": 0,
                            "failure_type": "tool_error_stop",
                            "latency_ms": round((time.time() - started) * 1000, 2),
                            "content_length": 0,
                            "usage": usage,
                            "error": tool_error,
                            "http_calls": total_http_calls,
                            "tool_calls": total_tool_calls,
                            "tool_errors": total_tool_errors,
                            "tool_skipped": total_tool_skipped,
                            "tool_rounds": tool_rounds,
                            "finish_reason": None,
                            "model_used": model,
                            "attempt_trace": attempt_trace,
                            "tool_trace": tool_trace,
                        }

                break

            failure_type = classify_failure(res.status, res.error or "")
            is_network_error = res.status == 0
            rotate = should_rotate_model(res.status) and current_model_index < len(model_chain) - 1

            if rotate:
                current_model_index += 1

            delay_s = 0.0
            can_retry = backoff.should_retry(attempt, res.status, is_network_error)
            if can_retry:
                delay_s = backoff.compute_delay_s(last_delay_s, res.retry_after)
                last_delay_s = delay_s

            attempt_trace.append(
                AttemptRecord(
                    attempt=attempt,
                    status=res.status,
                    model=model,
                    delay_before_next_s=round(delay_s, 3),
                    error=(res.error or "")[:600],
                ).__dict__
            )

            if not can_retry:
                return {
                    "ok": False,
                    "status": res.status,
                    "failure_type": failure_type,
                    "latency_ms": round((time.time() - started) * 1000, 2),
                    "content_length": 0,
                    "usage": usage,
                    "error": res.error,
                    "http_calls": total_http_calls,
                    "tool_calls": total_tool_calls,
                    "tool_errors": total_tool_errors,
                    "tool_skipped": total_tool_skipped,
                    "tool_rounds": tool_rounds,
                    "finish_reason": None,
                    "model_used": model,
                    "attempt_trace": attempt_trace,
                    "tool_trace": tool_trace,
                }

            if not backoff.sleep(delay_s, started):
                return {
                    "ok": False,
                    "status": res.status,
                    "failure_type": "retry_budget_exceeded",
                    "latency_ms": round((time.time() - started) * 1000, 2),
                    "content_length": 0,
                    "usage": usage,
                    "error": "Retry budget exceeded before next retry",
                    "http_calls": total_http_calls,
                    "tool_calls": total_tool_calls,
                    "tool_errors": total_tool_errors,
                    "tool_skipped": total_tool_skipped,
                    "tool_rounds": tool_rounds,
                    "finish_reason": None,
                    "model_used": model,
                    "attempt_trace": attempt_trace,
                    "tool_trace": tool_trace,
                }
        else:
            return {
                "ok": False,
                "status": 0,
                "failure_type": "max_attempts_exhausted",
                "latency_ms": round((time.time() - started) * 1000, 2),
                "content_length": 0,
                "usage": usage,
                "error": "Max retry attempts exhausted",
                "http_calls": total_http_calls,
                "tool_calls": total_tool_calls,
                "tool_errors": total_tool_errors,
                "tool_skipped": total_tool_skipped,
                "tool_rounds": tool_rounds,
                "finish_reason": None,
                "model_used": model_chain[current_model_index],
                "attempt_trace": attempt_trace,
                "tool_trace": tool_trace,
            }

    return {
        "ok": False,
        "status": 0,
        "failure_type": "tool_loop_exceeded",
        "latency_ms": round((time.time() - started) * 1000, 2),
        "content_length": 0,
        "usage": usage,
        "error": f"Exceeded tool_loop.max_iterations={max_tool_iterations}",
        "http_calls": total_http_calls,
        "tool_calls": total_tool_calls,
        "tool_errors": total_tool_errors,
        "tool_skipped": total_tool_skipped,
        "tool_rounds": tool_rounds,
        "finish_reason": None,
        "model_used": model_chain[current_model_index],
        "attempt_trace": attempt_trace,
        "tool_trace": tool_trace,
    }


def execute_chat_turn_openrouter(
    base_url: str,
    api_key: str,
    model_chain: List[str],
    conversation: List[Dict],
    user_prompt: str,
    request_options: Dict,
    tool_cfg: Dict,
    retry_cfg: Dict,
) -> tuple[Dict, List[Dict], str]:
    started = time.time()
    messages: List[Dict] = list(conversation) + [{"role": "user", "content": user_prompt}]

    max_tool_iterations = int(tool_cfg.get("max_iterations", 5))
    current_model_index = 0
    if not model_chain:
        raise ValueError("Model chain is empty")

    backoff = DecorrelatedJitterBackoff(
        base_delay_s=float(retry_cfg.get("base_delay_seconds", 0.25)),
        cap_delay_s=float(retry_cfg.get("cap_delay_seconds", 12.0)),
        max_attempts=int(retry_cfg.get("max_attempts", 6)),
        retry_budget_s=float(retry_cfg.get("retry_budget_seconds", 60.0)),
    )

    total_http_calls = 0
    total_tool_calls = 0
    total_tool_errors = 0
    total_tool_skipped = 0
    tool_rounds = 0
    tool_trace: List[Dict] = []
    attempt_trace: List[Dict] = []
    last_delay_s = float(retry_cfg.get("base_delay_seconds", 0.25))
    usage: Dict = {}

    tool_call_counts: Dict[str, int] = defaultdict(int)
    recent_tool_signatures: List[str] = []
    last_assistant_text = ""

    max_tool_calls_total = int(tool_cfg.get("max_tool_calls_total", 20))
    max_tool_calls_per_round = int(tool_cfg.get("max_tool_calls_per_round", 4))
    max_same_call_repeats = int(tool_cfg.get("max_same_call_repeats", 2))
    signature_window_size = int(tool_cfg.get("signature_window_size", 8))
    min_interval_between_tool_calls_s = float(tool_cfg.get("min_interval_between_tool_calls_seconds", 0.0))
    per_tool_limits = tool_cfg.get("per_tool_limits", {})
    stop_on_tool_error = bool(tool_cfg.get("stop_on_tool_error", False))

    for _loop in range(max_tool_iterations):
        for attempt in range(1, backoff.max_attempts + 1):
            model = model_chain[current_model_index]
            payload = build_chat_payload(model, messages, request_options, tool_cfg)
            total_http_calls += 1
            res: HttpResult = request_json(
                f"{base_url}/chat/completions",
                method="POST",
                headers={"Authorization": f"Bearer {api_key}"},
                body=payload,
                timeout=int(retry_cfg.get("request_timeout_seconds", 60)),
            )

            if res.ok:
                choice = (res.data.get("choices") or [{}])[0]
                message = choice.get("message", {})
                usage = res.data.get("usage", usage)
                finish_reason = choice.get("finish_reason")
                content = (message.get("content") or "")
                parsed_tool_calls = parse_tool_calls(message)
                last_assistant_text = content or last_assistant_text

                assistant_msg = {"role": "assistant"}
                if content:
                    assistant_msg["content"] = content
                if parsed_tool_calls:
                    assistant_msg["tool_calls"] = parsed_tool_calls
                messages.append(assistant_msg)

                if not parsed_tool_calls:
                    return (
                        {
                            "ok": True,
                            "status": res.status,
                            "failure_type": None,
                            "latency_ms": round((time.time() - started) * 1000, 2),
                            "content_length": len(content),
                            "usage": usage,
                            "error": None,
                            "http_calls": total_http_calls,
                            "tool_calls": total_tool_calls,
                            "tool_errors": total_tool_errors,
                            "tool_skipped": total_tool_skipped,
                            "tool_rounds": tool_rounds,
                            "finish_reason": finish_reason,
                            "model_used": model,
                            "attempt_trace": attempt_trace,
                            "tool_trace": tool_trace,
                        },
                        messages,
                        content,
                    )

                tool_rounds += 1
                if len(parsed_tool_calls) > max_tool_calls_per_round:
                    total_tool_skipped += len(parsed_tool_calls) - max_tool_calls_per_round
                    parsed_tool_calls = parsed_tool_calls[:max_tool_calls_per_round]

                for tc in parsed_tool_calls:
                    t0 = time.time()
                    fn = tc.get("function", {})
                    tool_name = fn.get("name", "")
                    raw_args = fn.get("arguments", "{}")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                        sig = tool_signature(tool_name, args)
                        sig_hits = recent_tool_signatures.count(sig)
                        if total_tool_calls >= max_tool_calls_total:
                            raise RuntimeError(f"tool budget exhausted: max_tool_calls_total={max_tool_calls_total}")
                        if sig_hits >= max_same_call_repeats:
                            raise RuntimeError("repeated identical tool call blocked in chat")
                        allowed_for_tool = int(per_tool_limits.get(tool_name, 1_000_000))
                        if tool_call_counts[tool_name] >= allowed_for_tool:
                            raise RuntimeError(f"per-tool budget exhausted for {tool_name}: limit={allowed_for_tool}")

                        output = run_builtin_tool(tool_name, args)
                        tool_call_counts[tool_name] += 1
                        recent_tool_signatures.append(sig)
                        if len(recent_tool_signatures) > signature_window_size:
                            recent_tool_signatures = recent_tool_signatures[-signature_window_size:]
                        tool_error = None
                    except Exception as e:
                        output = {"error": str(e)}
                        tool_error = str(e)
                        total_tool_errors += 1

                    total_tool_calls += 1
                    tool_trace.append(
                        {
                            "name": tool_name,
                            "ok": tool_error is None,
                            "duration_ms": round((time.time() - t0) * 1000, 2),
                            "error": tool_error,
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", f"tool_{total_tool_calls}"),
                            "name": tool_name,
                            "content": json.dumps(output),
                        }
                    )
                    if min_interval_between_tool_calls_s > 0:
                        time.sleep(min_interval_between_tool_calls_s)
                    if tool_error and stop_on_tool_error:
                        return (
                            {
                                "ok": False,
                                "status": 0,
                                "failure_type": "tool_error_stop",
                                "latency_ms": round((time.time() - started) * 1000, 2),
                                "content_length": 0,
                                "usage": usage,
                                "error": tool_error,
                                "http_calls": total_http_calls,
                                "tool_calls": total_tool_calls,
                                "tool_errors": total_tool_errors,
                                "tool_skipped": total_tool_skipped,
                                "tool_rounds": tool_rounds,
                                "finish_reason": None,
                                "model_used": model,
                                "attempt_trace": attempt_trace,
                                "tool_trace": tool_trace,
                            },
                            messages,
                            "",
                        )

                break

            failure_type = classify_failure(res.status, res.error or "")
            is_network_error = res.status == 0
            rotate = should_rotate_model(res.status) and current_model_index < len(model_chain) - 1
            if rotate:
                current_model_index += 1

            delay_s = 0.0
            can_retry = backoff.should_retry(attempt, res.status, is_network_error)
            if can_retry:
                delay_s = backoff.compute_delay_s(last_delay_s, res.retry_after)
                last_delay_s = delay_s
            attempt_trace.append(
                AttemptRecord(
                    attempt=attempt,
                    status=res.status,
                    model=model,
                    delay_before_next_s=round(delay_s, 3),
                    error=(res.error or "")[:600],
                ).__dict__
            )
            if not can_retry:
                return (
                    {
                        "ok": False,
                        "status": res.status,
                        "failure_type": failure_type,
                        "latency_ms": round((time.time() - started) * 1000, 2),
                        "content_length": 0,
                        "usage": usage,
                        "error": res.error,
                        "http_calls": total_http_calls,
                        "tool_calls": total_tool_calls,
                        "tool_errors": total_tool_errors,
                        "tool_skipped": total_tool_skipped,
                        "tool_rounds": tool_rounds,
                        "finish_reason": None,
                        "model_used": model,
                        "attempt_trace": attempt_trace,
                        "tool_trace": tool_trace,
                    },
                    messages,
                    "",
                )
            if not backoff.sleep(delay_s, started):
                return (
                    {
                        "ok": False,
                        "status": res.status,
                        "failure_type": "retry_budget_exceeded",
                        "latency_ms": round((time.time() - started) * 1000, 2),
                        "content_length": 0,
                        "usage": usage,
                        "error": "Retry budget exceeded before next retry",
                        "http_calls": total_http_calls,
                        "tool_calls": total_tool_calls,
                        "tool_errors": total_tool_errors,
                        "tool_skipped": total_tool_skipped,
                        "tool_rounds": tool_rounds,
                        "finish_reason": None,
                        "model_used": model,
                        "attempt_trace": attempt_trace,
                        "tool_trace": tool_trace,
                    },
                    messages,
                    "",
                )

    return (
        {
            "ok": False,
            "status": 0,
            "failure_type": "tool_loop_exceeded",
            "latency_ms": round((time.time() - started) * 1000, 2),
            "content_length": 0,
            "usage": usage,
            "error": f"Exceeded tool_loop.max_iterations={max_tool_iterations}",
            "http_calls": total_http_calls,
            "tool_calls": total_tool_calls,
            "tool_errors": total_tool_errors,
            "tool_skipped": total_tool_skipped,
            "tool_rounds": tool_rounds,
            "finish_reason": None,
            "model_used": model_chain[current_model_index],
            "attempt_trace": attempt_trace,
            "tool_trace": tool_trace,
        },
        messages,
        "",
    )


def execute_one_turn_external(
    backend_id: str,
    command_template: List[str],
    prompt: str,
    timeout_seconds: int = 120,
) -> Dict:
    started = time.time()
    cmd = list(command_template or [])
    if not cmd:
        return {
            "ok": False,
            "status": 0,
            "failure_type": "external_backend_invalid",
            "latency_ms": 0.0,
            "content_length": 0,
            "usage": {},
            "error": "Empty external command template",
            "http_calls": 0,
            "tool_calls": 0,
            "tool_errors": 0,
            "tool_skipped": 0,
            "tool_rounds": 0,
            "finish_reason": None,
            "model_used": backend_id,
            "attempt_trace": [],
            "tool_trace": [],
        }

    replaced = False
    final_cmd = []
    for part in cmd:
        if "{prompt}" in part:
            final_cmd.append(part.replace("{prompt}", prompt))
            replaced = True
        else:
            final_cmd.append(part)
    if not replaced:
        final_cmd.append(prompt)

    try:
        proc = subprocess.run(
            final_cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        ok = proc.returncode == 0
        return {
            "ok": ok,
            "status": 200 if ok else 500,
            "failure_type": None if ok else "external_backend_error",
            "latency_ms": round((time.time() - started) * 1000, 2),
            "content_length": len(out),
            "output_text": out,
            "usage": {},
            "error": None if ok else (err or f"External backend exited with code {proc.returncode}"),
            "http_calls": 0,
            "tool_calls": 0,
            "tool_errors": 0,
            "tool_skipped": 0,
            "tool_rounds": 0,
            "finish_reason": "external_process",
            "model_used": backend_id,
            "attempt_trace": [],
            "tool_trace": [],
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "status": 0,
            "failure_type": "external_backend_timeout",
            "latency_ms": round((time.time() - started) * 1000, 2),
            "content_length": 0,
            "output_text": "",
            "usage": {},
            "error": f"External backend timed out after {timeout_seconds}s",
            "http_calls": 0,
            "tool_calls": 0,
            "tool_errors": 0,
            "tool_skipped": 0,
            "tool_rounds": 0,
            "finish_reason": None,
            "model_used": backend_id,
            "attempt_trace": [],
            "tool_trace": [],
        }
    except Exception as e:
        return {
            "ok": False,
            "status": 0,
            "failure_type": "external_backend_exception",
            "latency_ms": round((time.time() - started) * 1000, 2),
            "content_length": 0,
            "output_text": "",
            "usage": {},
            "error": str(e),
            "http_calls": 0,
            "tool_calls": 0,
            "tool_errors": 0,
            "tool_skipped": 0,
            "tool_rounds": 0,
            "finish_reason": None,
            "model_used": backend_id,
            "attempt_trace": [],
            "tool_trace": [],
        }


def run_prompt_sets(
    base_url: str,
    api_key: str,
    model_chain: List[str],
    cfg: Dict,
    include_sets: Optional[List[str]] = None,
    executor: Optional[Callable[[str], Dict]] = None,
    progress_callback: Optional[Callable[[Dict], None]] = None,
) -> List[Dict]:
    runs: List[Dict] = []
    delay = float(cfg.get("delay", {}).get("between_requests_seconds", 0))
    jitter = float(cfg.get("delay", {}).get("jitter_seconds", 0))
    request_options = cfg.get("request_options", {})
    tool_cfg = cfg.get("tool_loop", {})
    retry_cfg = cfg.get("retries", {})
    include = set(include_sets or [])
    model_selection = cfg.get("model_selection", {})
    model_strategy = str(model_selection.get("strategy", "sticky"))
    model_penalties: Dict[str, int] = defaultdict(int)
    rr_counter = 0

    for prompt_set in cfg.get("prompt_sets", []):
        set_name = prompt_set.get("name", "unnamed")
        if include and set_name not in include:
            continue
        repeat = int(prompt_set.get("repeat", 1))
        per_set_delay = float(prompt_set.get("delay_seconds", delay))
        prompts = prompt_set.get("prompts", [])
        for cycle in range(repeat):
            for idx, prompt in enumerate(prompts):
                if progress_callback:
                    progress_callback(
                        {
                            "stage": "prompt_set_start",
                            "set": set_name,
                            "cycle": cycle + 1,
                            "index": idx + 1,
                        }
                    )
                if executor is not None:
                    result = executor(prompt)
                else:
                    ordered_chain = list(model_chain)
                    if model_strategy == "round_robin" and ordered_chain:
                        offset = rr_counter % len(ordered_chain)
                        ordered_chain = ordered_chain[offset:] + ordered_chain[:offset]
                        rr_counter += 1
                    elif model_strategy == "adaptive_fail_penalty":
                        ordered_chain = sorted(ordered_chain, key=lambda m: model_penalties.get(m, 0))
                    result = execute_one_turn(
                        base_url, api_key, ordered_chain, prompt, request_options, tool_cfg, retry_cfg
                    )
                    model_used = str(result.get("model_used", ""))
                    if model_used:
                        if result.get("ok"):
                            model_penalties[model_used] = max(0, model_penalties.get(model_used, 0) - 1)
                        else:
                            model_penalties[model_used] = model_penalties.get(model_used, 0) + 1
                runs.append(
                    {
                        "kind": "prompt_set",
                        "set": set_name,
                        "cycle": cycle + 1,
                        "index": idx + 1,
                        "prompt": prompt,
                        "timestamp": now_iso(),
                        **result,
                    }
                )
                if progress_callback:
                    progress_callback(
                        {
                            "stage": "prompt_set",
                            "set": set_name,
                            "cycle": cycle + 1,
                            "index": idx + 1,
                            "ok": bool(result.get("ok")),
                            "status": int(result.get("status", 0)),
                            "latency_ms": float(result.get("latency_ms", 0.0)),
                        }
                    )
                maybe_sleep(per_set_delay, jitter)
    return runs


def run_quota_probe(
    base_url: str,
    api_key: str,
    model_chain: List[str],
    cfg: Dict,
    progress_callback: Optional[Callable[[Dict], None]] = None,
) -> List[Dict]:
    probe = cfg.get("quota_probe", {})
    if not probe.get("enabled", True):
        return []

    request_options = cfg.get("request_options", {})
    tool_cfg = cfg.get("tool_loop", {})
    retry_cfg = cfg.get("retries", {})
    max_requests = int(probe.get("max_requests", 50))
    burst_delay = float(probe.get("burst_delay_seconds", 0))
    stop_on = {int(x) for x in probe.get("stop_on_status", [429])}
    prompt = probe.get("prompt", "quota probe")

    runs: List[Dict] = []
    for n in range(1, max_requests + 1):
        if progress_callback:
            progress_callback({"stage": "quota_probe_start", "index": n})
        result = execute_one_turn(base_url, api_key, model_chain, prompt, request_options, tool_cfg, retry_cfg)
        runs.append({"kind": "quota_probe", "index": n, "timestamp": now_iso(), **result})
        if progress_callback:
            progress_callback(
                {
                    "stage": "quota_probe",
                    "index": n,
                    "ok": bool(result.get("ok")),
                    "status": int(result.get("status", 0)),
                    "latency_ms": float(result.get("latency_ms", 0.0)),
                }
            )
        if result.get("status") in stop_on:
            break
        maybe_sleep(burst_delay, 0)
    return runs


def run_outage_probe(
    base_url: str,
    api_key: str,
    model_chain: List[str],
    cfg: Dict,
    progress_callback: Optional[Callable[[Dict], None]] = None,
) -> List[Dict]:
    probe = cfg.get("outage_probe", {})
    if not probe.get("enabled", True):
        return []

    request_options = cfg.get("request_options", {})
    tool_cfg = cfg.get("tool_loop", {})
    retry_cfg = cfg.get("retries", {})

    checks = int(probe.get("checks", 20))
    interval = float(probe.get("interval_seconds", 5))
    fail_threshold = int(probe.get("failure_streak_for_outage", 3))
    prompt = probe.get("prompt", "health check")

    runs: List[Dict] = []
    failure_streak = 0
    outage_open = False

    for i in range(1, checks + 1):
        if progress_callback:
            progress_callback({"stage": "outage_probe_start", "index": i})
        result = execute_one_turn(base_url, api_key, model_chain, prompt, request_options, tool_cfg, retry_cfg)
        if result.get("ok"):
            failure_streak = 0
            outage_event = "recovered" if outage_open else "healthy"
            outage_open = False
        else:
            failure_streak += 1
            if failure_streak >= fail_threshold and not outage_open:
                outage_open = True
                outage_event = "outage_start"
            elif outage_open:
                outage_event = "outage_ongoing"
            else:
                outage_event = "degraded"

        runs.append(
            {
                "kind": "outage_probe",
                "index": i,
                "timestamp": now_iso(),
                "failure_streak": failure_streak,
                "outage_event": outage_event,
                **result,
            }
        )
        if progress_callback:
            progress_callback(
                {
                    "stage": "outage_probe",
                    "index": i,
                    "event": outage_event,
                    "ok": bool(result.get("ok")),
                    "status": int(result.get("status", 0)),
                    "latency_ms": float(result.get("latency_ms", 0.0)),
                }
            )
        if i < checks:
            if progress_callback and interval > 0:
                progress_callback({"stage": "outage_probe_wait", "index": i, "wait_seconds": interval})
            maybe_sleep(interval, 0)

    return runs


def summarize(results: List[Dict]) -> Dict:
    latencies = [float(r.get("latency_ms", 0.0)) for r in results]
    status_counts: Dict[str, int] = {}
    failure_type_counts: Dict[str, int] = {}

    for r in results:
        code = str(r.get("status", 0))
        status_counts[code] = status_counts.get(code, 0) + 1
        ft = r.get("failure_type")
        if ft:
            failure_type_counts[str(ft)] = failure_type_counts.get(str(ft), 0) + 1

    total_http_calls = sum(int(r.get("http_calls", 0)) for r in results)
    total_tool_calls = sum(int(r.get("tool_calls", 0)) for r in results)
    total_tool_errors = sum(int(r.get("tool_errors", 0)) for r in results)
    total_tool_skipped = sum(int(r.get("tool_skipped", 0)) for r in results)
    total_tool_rounds = sum(int(r.get("tool_rounds", 0)) for r in results)

    return {
        "total_requests": len(results),
        "successes": sum(1 for r in results if r.get("ok")),
        "failures": sum(1 for r in results if not r.get("ok")),
        "status_counts": status_counts,
        "failure_type_counts": failure_type_counts,
        "latency_ms": {
            "min": round(min(latencies), 2) if latencies else 0.0,
            "max": round(max(latencies), 2) if latencies else 0.0,
            "mean": round(statistics.mean(latencies), 2) if latencies else 0.0,
            "p50": round(percentile(latencies, 0.5), 2) if latencies else 0.0,
            "p95": round(percentile(latencies, 0.95), 2) if latencies else 0.0,
        },
        "tooling": {
            "http_calls_total": total_http_calls,
            "tool_calls_total": total_tool_calls,
            "tool_errors_total": total_tool_errors,
            "tool_skipped_total": total_tool_skipped,
            "tool_rounds_total": total_tool_rounds,
            "avg_http_calls_per_request": round(total_http_calls / len(results), 2) if results else 0.0,
            "avg_tool_calls_per_request": round(total_tool_calls / len(results), 2) if results else 0.0,
        },
    }
