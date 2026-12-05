from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Dict, List

from .config import (
    DEFAULT_KEY_FILE,
    apply_strategy_profile,
    check_key_file_permissions,
    load_config,
    read_key,
    validate_config,
    write_starter_config,
)
from .corpora import analyze_corpora, apply_recommendations, write_corpora_outputs
from .model_selector import build_model_chain, fetch_top_models
from .runner import (
    execute_chat_turn_openrouter,
    execute_one_turn,
    execute_one_turn_external,
    run_outage_probe,
    run_prompt_sets,
    run_quota_probe,
    summarize,
)
from .openrouter_edge import EdgeState, _parse_host_port, run_edge_server
from .tailnet import (
    TailnetError,
    fetch_status,
    normalize_nodes,
    ping_node,
    rendezvous_candidates,
    tailscale_available,
)


def _print_err(msg: str) -> None:
    print(msg, file=sys.stderr)


def _resolve_key_file_path(requested: str) -> str:
    if os.path.exists(requested):
        return requested
    home_fallback = os.path.expanduser("~/OPENROUTER_API_KEY")
    if requested == DEFAULT_KEY_FILE and os.path.exists(home_fallback):
        return home_fallback
    return requested


def cmd_init(args: argparse.Namespace) -> int:
    try:
        write_starter_config(args.config, force=args.force)
        print(f"Wrote starter config: {args.config}")
        key_path = _resolve_key_file_path(args.key_file)
        if not os.path.exists(key_path):
            print(f"Next: create key file at {args.key_file} with one OpenRouter key line")
        return 0
    except Exception as e:
        _print_err(f"Init failed: {e}")
        return 1


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        cfg = apply_strategy_profile(cfg, getattr(args, "profile", None))
        validation = validate_config(cfg)
        if not validation.ok:
            _print_err("Config validation failed:")
            for err in validation.errors:
                _print_err(f"- {err}")
            return 2

        key_warnings = []
        key_path = _resolve_key_file_path(args.key_file)
        read_key(key_path)
        key_warnings.extend(check_key_file_permissions(key_path))

        print("Config validation: OK")
        # Name the file actually used: a silent fallback to ~/OPENROUTER_API_KEY is otherwise invisible.
        print(f"API key check: OK ({key_path})")
        for w in key_warnings:
            print(f"Warning: {w}")
        return 0
    except FileNotFoundError as e:
        _print_err(f"Missing file: {e}")
        return 1
    except Exception as e:
        _print_err(f"Validation failed: {e}")
        return 1


def _resolve_models(cfg: Dict, cache_file: str) -> tuple[str, list[str], Dict]:
    online_error = None
    online_base_url = "https://openrouter.ai/api/v1"
    online_models = []
    online_fallback = ""

    try:
        online_base_url, online_models, online_fallback = fetch_top_models(cache_file=cache_file)
    except Exception as e:
        online_error = str(e)

    model_chain = build_model_chain(cfg, online_models, online_fallback)
    if not model_chain:
        raise RuntimeError("No models available. Set config.model or ensure top-models endpoint is reachable.")

    base_url = (cfg.get("base_url") or online_base_url or "https://openrouter.ai/api/v1").rstrip("/")
    return base_url, model_chain, {"top_models_error": online_error, "online_model_count": len(online_models)}


def _latest_report_in_cwd() -> str | None:
    files = sorted(Path(".").glob("free-llm-report-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(files[0]) if files else None


def _plan_graph(phases: list[Dict]) -> Dict:
    by_id: Dict[str, Dict] = {}
    phase_ids: List[str] = []
    duplicate_ids: List[str] = []

    for phase in phases:
        if not isinstance(phase, dict):
            continue
        phase_id = str(phase.get("id", "")).strip()
        if not phase_id:
            continue
        if phase_id in by_id:
            duplicate_ids.append(phase_id)
            continue
        by_id[phase_id] = phase
        phase_ids.append(phase_id)

    deps_by_id: Dict[str, list[str]] = {}
    missing_deps: Dict[str, list[str]] = {}
    for phase_id in phase_ids:
        raw_deps = by_id[phase_id].get("depends_on", [])
        deps: list[str] = []
        if isinstance(raw_deps, list):
            for dep in raw_deps:
                dep_id = str(dep).strip()
                if dep_id and dep_id != phase_id and dep_id not in deps:
                    deps.append(dep_id)
        deps_by_id[phase_id] = deps
        missing = [dep for dep in deps if dep not in by_id]
        if missing:
            missing_deps[phase_id] = missing

    remaining = list(phase_ids)
    resolved: set[str] = set()
    execution_order: list[str] = []
    while remaining:
        ready = [pid for pid in remaining if all(dep in resolved for dep in deps_by_id.get(pid, []))]
        if not ready:
            break
        for pid in ready:
            execution_order.append(pid)
            resolved.add(pid)
            remaining.remove(pid)

    cycle_nodes = list(remaining)
    errors: list[str] = []
    if duplicate_ids:
        errors.append(f"duplicate phase ids: {sorted(set(duplicate_ids))}")
    if missing_deps:
        missing_fragments = [f"{pid}->{deps}" for pid, deps in sorted(missing_deps.items())]
        errors.append(f"unknown dependencies: {', '.join(missing_fragments)}")
    if cycle_nodes:
        errors.append(f"dependency cycle among phases: {cycle_nodes}")

    return {
        "ids": phase_ids,
        "by_id": by_id,
        "deps": deps_by_id,
        "order": execution_order,
        "errors": errors,
    }


def _score_phase(summary: Dict, phase: Dict) -> Dict:
    total = int(summary.get("total_requests", 0))
    failures = int(summary.get("failures", 0))
    failure_rate = (failures / total) if total else 1.0
    p95 = float(summary.get("latency_ms", {}).get("p95", 0.0))
    max_failure_rate = float(phase.get("max_failure_rate", 1.0))
    max_p95_latency_ms = float(phase.get("max_p95_latency_ms", 1_000_000))

    fr_component = max(0.0, 1.0 - (failure_rate / max(1e-9, max_failure_rate)))
    lat_component = max(0.0, 1.0 - (p95 / max(1.0, max_p95_latency_ms)))
    score = round((0.6 * fr_component + 0.4 * lat_component) * 100, 1)
    return {
        "failure_rate": round(failure_rate, 4),
        "p95_latency_ms": round(p95, 2),
        "max_failure_rate": max_failure_rate,
        "max_p95_latency_ms": max_p95_latency_ms,
        "score_0_100": score,
    }


def _resolve_assistant_backend(cfg: Dict) -> Dict:
    routing = cfg.get("assistant_routing", {})
    if not isinstance(routing, dict) or not bool(routing.get("enabled", False)):
        return {"id": "openrouter", "reason": "assistant_routing disabled", "command_template": None}

    defaults = {
        "claude_code": {"check_binary": "claude", "command_template": ["claude", "-p", "{prompt}"]},
        "codex": {"check_binary": "codex", "command_template": ["codex", "exec", "{prompt}"]},
    }
    configured = routing.get("backends", {}) if isinstance(routing.get("backends", {}), dict) else {}
    order = routing.get("backend_order", ["claude_code", "codex", "openrouter"])
    if not isinstance(order, list):
        order = ["claude_code", "codex", "openrouter"]

    for backend_id in order:
        if backend_id == "openrouter":
            return {"id": "openrouter", "reason": "selected by order", "command_template": None}
        profile = dict(defaults.get(backend_id, {}))
        profile.update(configured.get(backend_id, {}) if isinstance(configured.get(backend_id, {}), dict) else {})
        check_binary = profile.get("check_binary")
        cmd_tmpl = profile.get("command_template")
        if check_binary and shutil.which(str(check_binary)) and isinstance(cmd_tmpl, list) and cmd_tmpl:
            return {"id": backend_id, "reason": f"{check_binary} available", "command_template": cmd_tmpl}

    return {"id": "openrouter", "reason": "no local assistant backend available", "command_template": None}


def _evaluate_success(summary: Dict, cfg: Dict) -> tuple[bool, list[str]]:
    return _evaluate_summary(summary, cfg.get("success_criteria", {}))


def _evaluate_summary(summary: Dict, criteria: Dict) -> tuple[bool, list[str]]:
    reasons = []
    max_failure_rate = float(criteria.get("max_failure_rate", 1.0))
    max_p95_latency_ms = float(criteria.get("max_p95_latency_ms", 1_000_000))

    total = int(summary.get("total_requests", 0))
    failures = int(summary.get("failures", 0))
    failure_rate = (failures / total) if total else 1.0
    p95 = float(summary.get("latency_ms", {}).get("p95", 0))

    if failure_rate > max_failure_rate:
        reasons.append(
            f"failure_rate {failure_rate:.3f} exceeds max_failure_rate {max_failure_rate:.3f}"
        )
    if p95 > max_p95_latency_ms:
        reasons.append(
            f"p95 latency {p95:.2f}ms exceeds max_p95_latency_ms {max_p95_latency_ms:.2f}ms"
        )
    return (len(reasons) == 0), reasons


def _phase_observed(phase_summary: Dict) -> tuple[float, float]:
    total = int(phase_summary.get("total_requests", 0))
    failures = int(phase_summary.get("failures", 0))
    failure_rate = (failures / total) if total else 1.0
    p95 = float(phase_summary.get("latency_ms", {}).get("p95", 0.0))
    return failure_rate, p95


def _auto_adjust_plan_mode(cfg: Dict, phase_reports: list[Dict], config_path: str, force_write_back: bool = False) -> Dict:
    plan_mode = cfg.get("plan_mode", {})
    auto = plan_mode.get("auto_adjust", {})
    if not isinstance(auto, dict) or not bool(auto.get("enabled", False)):
        return {"enabled": False, "applied": False, "write_back": False, "changes": []}

    fr_step = float(auto.get("failure_rate_step", 0.02))
    lat_step = float(auto.get("latency_step_ms", 500))
    tighten = float(auto.get("tighten_factor", 0.95))
    min_fr = float(auto.get("min_failure_rate", 0.05))
    max_fr = float(auto.get("max_failure_rate", 0.6))
    min_p95 = float(auto.get("min_p95_latency_ms", 1500))
    max_p95 = float(auto.get("max_p95_latency_ms", 30000))
    delay_step = float(auto.get("delay_adjust_on_p95_breach_seconds", 0.1))
    max_delay = float(auto.get("max_delay_seconds", 2.0))

    phases = plan_mode.get("phases", [])
    phase_by_id = {p.get("id"): p for p in phases if isinstance(p, dict) and p.get("id")}
    changes = []
    p95_breach = False
    all_comfortable = True

    for pr in phase_reports:
        pid = pr.get("id")
        phase = phase_by_id.get(pid)
        if not phase:
            continue
        observed_fr, observed_p95 = _phase_observed(pr.get("summary", {}))
        old_fr = float(phase.get("max_failure_rate", 1.0))
        old_p95 = float(phase.get("max_p95_latency_ms", 1_000_000))
        new_fr = old_fr
        new_p95 = old_p95

        if pr.get("ok"):
            if observed_fr <= old_fr * 0.5:
                new_fr = max(min_fr, old_fr * tighten)
            else:
                all_comfortable = False
            if observed_p95 <= old_p95 * 0.5:
                new_p95 = max(min_p95, old_p95 * tighten)
            else:
                all_comfortable = False
        else:
            reasons = " | ".join(pr.get("reasons", []))
            if ("failure_rate" in reasons) or (observed_fr > old_fr):
                new_fr = min(max_fr, old_fr + fr_step)
            if ("p95 latency" in reasons) or (observed_p95 > old_p95):
                new_p95 = min(max_p95, old_p95 + lat_step)
                p95_breach = True
            all_comfortable = False

        new_fr = round(new_fr, 4)
        new_p95 = round(new_p95, 2)
        if new_fr != old_fr or new_p95 != old_p95:
            phase["max_failure_rate"] = new_fr
            phase["max_p95_latency_ms"] = new_p95
            changes.append(
                {
                    "phase": pid,
                    "max_failure_rate": {"old": old_fr, "new": new_fr},
                    "max_p95_latency_ms": {"old": old_p95, "new": new_p95},
                    "observed": {"failure_rate": round(observed_fr, 4), "p95_latency_ms": round(observed_p95, 2)},
                }
            )

    delay_cfg = cfg.setdefault("delay", {})
    old_delay = float(delay_cfg.get("between_requests_seconds", 0.0))
    new_delay = old_delay
    if p95_breach:
        new_delay = min(max_delay, old_delay + delay_step)
    elif all_comfortable and old_delay > 0:
        new_delay = max(0.0, old_delay - (delay_step / 2.0))
    if new_delay != old_delay:
        delay_cfg["between_requests_seconds"] = round(new_delay, 3)
        changes.append({"delay.between_requests_seconds": {"old": old_delay, "new": round(new_delay, 3)}})

    write_back = bool(auto.get("write_back", False)) or bool(force_write_back)
    if changes and write_back:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
            f.write("\n")

    return {
        "enabled": True,
        "applied": bool(changes),
        "write_back": write_back,
        "changes": changes,
    }


def cmd_run(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        cfg = apply_strategy_profile(cfg, args.profile)
        run_quick = bool(args.quick) or not bool(args.full)
        if run_quick:
            cfg = dict(cfg)
            cfg.setdefault("quota_probe", {})
            cfg.setdefault("outage_probe", {})
            cfg["quota_probe"]["enabled"] = False
            cfg["outage_probe"]["enabled"] = False
        validation = validate_config(cfg)
        if not validation.ok:
            _print_err("Config validation failed:")
            for err in validation.errors:
                _print_err(f"- {err}")
            return 2

        selected_backend = _resolve_assistant_backend(cfg)
        backend_id = selected_backend.get("id", "openrouter")
        key_path = _resolve_key_file_path(args.key_file)
        request_options = cfg.get("request_options", {})
        tool_cfg = cfg.get("tool_loop", {})
        retry_cfg = cfg.get("retries", {})
        fallback_on_external_error = bool(cfg.get("assistant_routing", {}).get("fallback_to_openrouter", True))
        api_key = None
        openrouter_available = False
        key_error = None
        try:
            api_key = read_key(key_path)
            openrouter_available = True
        except Exception as e:
            key_error = str(e)
            if backend_id == "openrouter":
                raise

        if openrouter_available:
            base_url, model_chain, selector_meta = _resolve_models(cfg, cache_file=args.model_cache)
        else:
            base_url = "n/a (local assistant only)"
            model_chain = []
            selector_meta = {"top_models_error": f"openrouter unavailable: {key_error}", "online_model_count": 0}

        prompt_executor = None
        if backend_id != "openrouter":
            command_template = selected_backend.get("command_template") or []
            timeout_seconds = int(cfg.get("assistant_routing", {}).get("external_timeout_seconds", 120))

            def _exec_prompt(prompt: str) -> Dict:
                local_result = execute_one_turn_external(
                    backend_id=backend_id,
                    command_template=command_template,
                    prompt=prompt,
                    timeout_seconds=timeout_seconds,
                )
                if local_result.get("ok") or not fallback_on_external_error or not openrouter_available:
                    return local_result
                return execute_one_turn(
                    base_url, api_key, model_chain, prompt, request_options, tool_cfg, retry_cfg
                )

            prompt_executor = _exec_prompt

        def _progress(evt: Dict) -> None:
            stage = evt.get("stage")
            if stage == "prompt_set_start":
                print(
                    f"[prompt_set:{evt.get('set')}] cycle={evt.get('cycle')} item={evt.get('index')} starting...",
                    flush=True,
                )
            elif stage == "prompt_set":
                print(
                    f"[prompt_set:{evt.get('set')}] cycle={evt.get('cycle')} item={evt.get('index')} "
                    f"status={evt.get('status')} ok={evt.get('ok')} lat={evt.get('latency_ms')}ms",
                    flush=True,
                )
            elif stage == "quota_probe_start":
                print(f"[quota_probe] i={evt.get('index')} starting...", flush=True)
            elif stage == "quota_probe":
                print(
                    f"[quota_probe] i={evt.get('index')} status={evt.get('status')} "
                    f"ok={evt.get('ok')} lat={evt.get('latency_ms')}ms",
                    flush=True,
                )
            elif stage == "outage_probe_start":
                print(f"[outage_probe] i={evt.get('index')} starting...", flush=True)
            elif stage == "outage_probe":
                print(
                    f"[outage_probe] i={evt.get('index')} event={evt.get('event')} "
                    f"status={evt.get('status')} ok={evt.get('ok')} lat={evt.get('latency_ms')}ms",
                    flush=True,
                )
            elif stage == "outage_probe_wait":
                print(
                    f"[outage_probe] i={evt.get('index')} waiting {evt.get('wait_seconds')}s before next check...",
                    flush=True,
                )

        print(
            f"Starting run with config={args.config} profile={cfg.get('strategy_profile', '(none)')} "
            f"quick={run_quick}",
            flush=True,
        )

        all_results = []
        phase_reports = []
        plan_mode = cfg.get("plan_mode", {})
        plan_enabled = bool(plan_mode.get("enabled", False))
        plan_failed = False

        plan_adjustment = {"enabled": False, "applied": False, "write_back": False, "changes": []}
        if plan_enabled and plan_mode.get("phases"):
            phases = plan_mode.get("phases", [])
            graph = _plan_graph(phases)
            if graph.get("errors"):
                _print_err("Plan graph invalid:")
                for err in graph.get("errors", []):
                    _print_err(f"- {err}")
                return 2

            phase_outcomes: Dict[str, str] = {}
            for phase_id in graph.get("order", []):
                phase = graph["by_id"][phase_id]
                phase_sets = phase.get("prompt_sets", [])
                deps = graph["deps"].get(phase_id, [])
                blocked_by = [dep for dep in deps if phase_outcomes.get(dep) != "ok"]
                if blocked_by:
                    phase_outcomes[phase_id] = "skipped_blocked"
                    phase_reports.append(
                        {
                            "id": phase_id,
                            "depends_on": deps,
                            "prompt_sets": phase_sets,
                            "status": "skipped_blocked",
                            "ok": False,
                            "blocked_by": blocked_by,
                            "summary": {},
                            "reasons": [f"blocked by dependencies: {blocked_by}"],
                        }
                    )
                    print(f"[plan:{phase_id}] skipped (blocked by {blocked_by})", flush=True)
                    continue

                print(f"[plan:{phase_id}] running prompt_sets={phase_sets} deps={deps}", flush=True)
                phase_results = run_prompt_sets(
                    base_url,
                    api_key,
                    model_chain,
                    cfg,
                    include_sets=phase_sets,
                    executor=prompt_executor,
                    progress_callback=_progress,
                )
                all_results.extend(phase_results)
                phase_summary = summarize(phase_results)
                ok, reasons = _evaluate_summary(
                    phase_summary,
                    {
                        "max_failure_rate": phase.get("max_failure_rate", 1.0),
                        "max_p95_latency_ms": phase.get("max_p95_latency_ms", 1_000_000),
                    },
                )
                phase_outcomes[phase_id] = "ok" if ok else "failed_gate"
                phase_reports.append(
                    {
                        "id": phase_id,
                        "depends_on": deps,
                        "prompt_sets": phase_sets,
                        "status": "executed",
                        "summary": phase_summary,
                        "ok": ok,
                        "reasons": reasons,
                    }
                )
                print(f"[plan:{phase_id}] ok={ok} reasons={reasons if reasons else '[]'}", flush=True)

            plan_failed = any(state != "ok" for state in phase_outcomes.values())
            phase_reports_for_adjust = [pr for pr in phase_reports if pr.get("status") == "executed"]
            plan_adjustment = _auto_adjust_plan_mode(
                cfg, phase_reports_for_adjust, args.config, force_write_back=bool(args.write_plan_adjustments)
            )

            if not plan_failed and bool(plan_mode.get("include_probes_after_phases", True)) and openrouter_available:
                all_results.extend(run_quota_probe(base_url, api_key, model_chain, cfg, progress_callback=_progress))
                all_results.extend(run_outage_probe(base_url, api_key, model_chain, cfg, progress_callback=_progress))
        else:
            all_results.extend(
                run_prompt_sets(base_url, api_key, model_chain, cfg, executor=prompt_executor, progress_callback=_progress)
            )
            if openrouter_available:
                all_results.extend(run_quota_probe(base_url, api_key, model_chain, cfg, progress_callback=_progress))
                all_results.extend(run_outage_probe(base_url, api_key, model_chain, cfg, progress_callback=_progress))

        report = {
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "base_url": base_url,
            "model_chain": model_chain,
            "config_path": args.config,
            "model_selector": selector_meta,
            "assistant_routing": selected_backend,
            "plan_mode": {
                "enabled": plan_enabled,
                "failed": plan_failed,
                "execution_order": [pr.get("id") for pr in phase_reports],
                "phases": phase_reports,
                "auto_adjust": plan_adjustment,
            },
            "summary": summarize(all_results),
            "results": all_results,
        }

        out_path = args.out or f"free-llm-report-{int(time.time())}.json"
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)

        s = report["summary"]
        print(f"Base URL: {base_url}")
        print(f"Assistant backend: {backend_id} ({selected_backend.get('reason')})")
        print(f"Model chain size: {len(model_chain)}")
        print(f"Requests: {s['total_requests']} | Success: {s['successes']} | Failures: {s['failures']}")
        print(f"Latency ms p50={s['latency_ms']['p50']} p95={s['latency_ms']['p95']} max={s['latency_ms']['max']}")
        print(f"Status counts: {s['status_counts']}")
        print(f"Failure types: {s['failure_type_counts']}")
        print(
            "Tooling: "
            f"http_calls_total={s['tooling']['http_calls_total']} "
            f"tool_calls_total={s['tooling']['tool_calls_total']} "
            f"tool_errors_total={s['tooling']['tool_errors_total']} "
            f"tool_skipped_total={s['tooling']['tool_skipped_total']} "
            f"avg_tool_calls_per_request={s['tooling']['avg_tool_calls_per_request']}"
        )
        print(f"Report: {out_path}")

        if selector_meta.get("top_models_error"):
            print(f"Warning: top-models unavailable, used cached/manual models ({selector_meta['top_models_error']})")
        if not openrouter_available:
            print("Warning: OpenRouter unavailable; ran local-assistant mode without quota/outage probes.")
        if plan_adjustment.get("enabled"):
            print(
                "Plan auto-adjust: "
                f"applied={plan_adjustment.get('applied')} "
                f"write_back={plan_adjustment.get('write_back')} "
                f"changes={len(plan_adjustment.get('changes', []))}"
            )

        ok, reasons = _evaluate_success(s, cfg)
        if plan_enabled and plan_failed:
            ok = False
            reasons = reasons + ["plan_mode phase gate failed"]
        if ok:
            print("Run verdict: PASS")
            return 0

        _print_err("Run verdict: FAIL")
        for reason in reasons:
            _print_err(f"- {reason}")
        return 3
    except FileNotFoundError as e:
        _print_err(f"Missing file: {e}")
        return 1
    except KeyboardInterrupt:
        _print_err("Run interrupted by user (Ctrl-C).")
        return 130
    except Exception as e:
        _print_err(f"Run failed: {e}")
        return 1


def cmd_chat(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        cfg = apply_strategy_profile(cfg, args.profile)
        validation = validate_config(cfg)
        if not validation.ok:
            _print_err("Config validation failed:")
            for err in validation.errors:
                _print_err(f"- {err}")
            return 2

        selected_backend = _resolve_assistant_backend(cfg)
        backend_id = selected_backend.get("id", "openrouter")
        request_options = dict(cfg.get("request_options", {}))
        tool_cfg = cfg.get("tool_loop", {})
        retry_cfg = cfg.get("retries", {})
        fallback_on_external_error = bool(cfg.get("assistant_routing", {}).get("fallback_to_openrouter", True))
        chat_cfg = cfg.get("chat", {}) if isinstance(cfg.get("chat", {}), dict) else {}
        request_options["max_tokens"] = int(chat_cfg.get("max_tokens", request_options.get("max_tokens", 512) or 512))
        auto_continue_on_length = bool(chat_cfg.get("auto_continue_on_length", True))
        max_auto_continue = int(chat_cfg.get("max_auto_continue_turns", 1))
        show_meta = bool(chat_cfg.get("show_meta", True))

        api_key = None
        openrouter_available = False
        model_chain = []
        base_url = "n/a"
        key_error = None
        key_path = _resolve_key_file_path(args.key_file)
        try:
            api_key = read_key(key_path)
            openrouter_available = True
            base_url, model_chain, _ = _resolve_models(cfg, cache_file=args.model_cache)
        except Exception as e:
            key_error = str(e)
            if backend_id == "openrouter":
                raise

        print("free-llm-harness chat")
        print(f"Backend: {backend_id} ({selected_backend.get('reason')})")
        if not openrouter_available:
            print(f"OpenRouter unavailable: {key_error}")
        print("Type /help for commands. /exit to quit.")

        conversation: list[Dict] = []
        external_turn_history: list[tuple[str, str]] = []
        ext_cmd_template = selected_backend.get("command_template") or []
        ext_timeout = int(cfg.get("assistant_routing", {}).get("external_timeout_seconds", 120))

        while True:
            try:
                user_text = input("you> ").strip()
            except EOFError:
                print()
                break
            if not user_text:
                continue
            if user_text in {"/exit", "/quit"}:
                break
            if user_text == "/help":
                print("Commands:")
                print("- /help")
                print("- /plan")
                print("- /status")
                print("- /set max_tokens <n>")
                print("- /exit")
                continue
            if user_text == "/plan":
                plan_mode = cfg.get("plan_mode", {})
                print(f"plan enabled={plan_mode.get('enabled')} phases={len(plan_mode.get('phases', []))}")
                for ph in plan_mode.get("phases", []):
                    print(
                        f"- {ph.get('id')} sets={ph.get('prompt_sets', [])} "
                        f"depends_on={ph.get('depends_on', [])} "
                        f"max_failure_rate={ph.get('max_failure_rate')} max_p95={ph.get('max_p95_latency_ms')}"
                    )
                continue
            if user_text == "/status":
                print(
                    f"backend={backend_id} openrouter_available={openrouter_available} "
                    f"max_tokens={request_options.get('max_tokens')} tool_loop_max_iterations={tool_cfg.get('max_iterations')}"
                )
                continue
            if user_text.startswith("/set "):
                parts = user_text.split()
                if len(parts) == 3 and parts[1] == "max_tokens":
                    try:
                        new_tokens = int(parts[2])
                        if new_tokens < 32:
                            raise ValueError
                        request_options["max_tokens"] = new_tokens
                        print(f"Set max_tokens={new_tokens}")
                    except Exception:
                        _print_err("Usage: /set max_tokens <int>=32+")
                else:
                    _print_err("Unknown /set option")
                continue

            if backend_id != "openrouter":
                prompt_for_external = user_text
                if external_turn_history:
                    recent = external_turn_history[-6:]
                    history_lines = []
                    for u, a in recent:
                        history_lines.append(f"user: {u}")
                        history_lines.append(f"assistant: {a}")
                    prompt_for_external = (
                        "Conversation so far:\\n"
                        + "\\n".join(history_lines)
                        + f"\\nuser: {user_text}\\nassistant:"
                    )
                local_result = execute_one_turn_external(
                    backend_id=backend_id,
                    command_template=ext_cmd_template,
                    prompt=prompt_for_external,
                    timeout_seconds=ext_timeout,
                )
                if local_result.get("ok"):
                    answer = str(local_result.get("output_text", "")).strip()
                    print(f"assistant> {answer}")
                    external_turn_history.append((user_text, answer))
                    continue
                if not fallback_on_external_error or not openrouter_available:
                    _print_err(f"assistant error: {local_result.get('error')}")
                    continue
                _print_err("local assistant failed; falling back to OpenRouter for this turn.")

            if not openrouter_available:
                _print_err("No available backend for this turn.")
                continue

            print(
                f"assistant> …thinking (max_tokens={request_options.get('max_tokens')} "
                f"auto_continue={max_auto_continue if auto_continue_on_length else 0})",
                flush=True,
            )

            result, conversation, answer = execute_chat_turn_openrouter(
                base_url=base_url,
                api_key=api_key,
                model_chain=model_chain,
                conversation=conversation,
                user_prompt=user_text,
                request_options=request_options,
                tool_cfg=tool_cfg,
                retry_cfg=retry_cfg,
            )
            if result.get("ok"):
                final_answer = answer.strip()
                if (
                    auto_continue_on_length
                    and str(result.get("finish_reason", "")) == "length"
                    and max_auto_continue > 0
                ):
                    for i in range(max_auto_continue):
                        print(
                            f"assistant> …continuing ({i+1}/{max_auto_continue}) due to length limit",
                            flush=True,
                        )
                        cont_result, conversation, cont_answer = execute_chat_turn_openrouter(
                            base_url=base_url,
                            api_key=api_key,
                            model_chain=model_chain,
                            conversation=conversation,
                            user_prompt="Please continue from where you left off.",
                            request_options=request_options,
                            tool_cfg=tool_cfg,
                            retry_cfg=retry_cfg,
                        )
                        if cont_result.get("ok"):
                            final_answer = (final_answer + "\n" + cont_answer.strip()).strip()
                            if str(cont_result.get("finish_reason", "")) != "length":
                                break
                        else:
                            break
                print(f"assistant> {final_answer}")
                if show_meta:
                    print(
                        f"[meta] status={result.get('status')} model={result.get('model_used')} "
                        f"lat={result.get('latency_ms')}ms finish={result.get('finish_reason')}",
                        flush=True,
                    )
            else:
                _print_err(f"assistant error: {result.get('error')}")
        return 0
    except KeyboardInterrupt:
        _print_err("Chat interrupted by user (Ctrl-C).")
        return 130
    except Exception as e:
        _print_err(f"Chat failed: {e}")
        return 1


def cmd_plan_show(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        plan_mode = cfg.get("plan_mode", {})
        phases = plan_mode.get("phases", [])
        graph = _plan_graph(phases if isinstance(phases, list) else [])
        print(f"plan enabled={plan_mode.get('enabled')} phases={len(phases)}")
        if graph.get("errors"):
            for err in graph.get("errors", []):
                print(f"! {err}")
        for ph in phases:
            print(
                f"- {ph.get('id')} sets={ph.get('prompt_sets', [])} "
                f"depends_on={ph.get('depends_on', [])} "
                f"max_failure_rate={ph.get('max_failure_rate')} "
                f"max_p95_latency_ms={ph.get('max_p95_latency_ms')}"
            )
        if graph.get("order"):
            print(f"execution_order={graph.get('order')}")
        return 0
    except Exception as e:
        _print_err(f"Plan show failed: {e}")
        return 1


def cmd_plan_dry_run(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        plan_mode = cfg.get("plan_mode", {})
        phases = plan_mode.get("phases", [])
        graph = _plan_graph(phases if isinstance(phases, list) else [])
        print(f"plan enabled={plan_mode.get('enabled')} phases={len(phases) if isinstance(phases, list) else 0}")
        if graph.get("errors"):
            print("plan graph invalid:")
            for err in graph.get("errors", []):
                print(f"- {err}")
            return 2
        print("dry-run execution order:")
        for i, phase_id in enumerate(graph.get("order", []), start=1):
            deps = graph.get("deps", {}).get(phase_id, [])
            print(f"{i}. {phase_id} (depends_on={deps})")
        return 0
    except Exception as e:
        _print_err(f"Plan dry-run failed: {e}")
        return 1


def cmd_plan_score(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        rp = args.report or _latest_report_in_cwd()
        if not rp:
            raise ValueError("No report provided and no free-llm-report-*.json found in cwd.")
        report = json.loads(Path(rp).read_text(encoding="utf-8"))
        phase_reports = ((report.get("plan_mode") or {}).get("phases") or [])
        if not phase_reports:
            raise ValueError("Report has no plan_mode.phases (run with plan_mode enabled).")
        phase_cfg = {p.get("id"): p for p in (cfg.get("plan_mode", {}).get("phases", []))}
        total_score = 0.0
        n = 0
        for pr in phase_reports:
            if pr.get("status") and pr.get("status") != "executed":
                print(f"{pr.get('id')}: skipped status={pr.get('status')} reasons={pr.get('reasons', [])}")
                continue
            pid = pr.get("id")
            crit = phase_cfg.get(pid, {})
            scored = _score_phase(pr.get("summary", {}), crit)
            total_score += scored["score_0_100"]
            n += 1
            print(
                f"{pid}: score={scored['score_0_100']} "
                f"failure_rate={scored['failure_rate']} p95={scored['p95_latency_ms']}ms"
            )
        if n:
            print(f"plan_score_avg={round(total_score/n,1)}")
        return 0
    except Exception as e:
        _print_err(f"Plan score failed: {e}")
        return 1


def cmd_plan_set_phase(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        plan_mode = cfg.setdefault("plan_mode", {})
        phases = plan_mode.setdefault("phases", [])
        target = None
        for ph in phases:
            if ph.get("id") == args.phase:
                target = ph
                break
        if target is None:
            target = {"id": args.phase, "prompt_sets": []}
            phases.append(target)

        if args.prompt_sets:
            target["prompt_sets"] = [x.strip() for x in args.prompt_sets.split(",") if x.strip()]
        if args.depends_on is not None:
            target["depends_on"] = [x.strip() for x in args.depends_on.split(",") if x.strip()]
        if args.max_failure_rate is not None:
            target["max_failure_rate"] = float(args.max_failure_rate)
        if args.max_p95_latency_ms is not None:
            target["max_p95_latency_ms"] = float(args.max_p95_latency_ms)

        Path(args.config).write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        print(f"Updated phase '{args.phase}' in {args.config}")
        return 0
    except Exception as e:
        _print_err(f"Plan set-phase failed: {e}")
        return 1


def cmd_plan_link(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        plan_mode = cfg.setdefault("plan_mode", {})
        phases = plan_mode.setdefault("phases", [])
        target = None
        for ph in phases:
            if ph.get("id") == args.phase:
                target = ph
                break
        if target is None:
            raise ValueError(f"Phase '{args.phase}' not found.")

        dep_id = str(args.depends_on).strip()
        if not dep_id:
            raise ValueError("--depends-on cannot be empty")
        if dep_id == args.phase:
            raise ValueError("Phase cannot depend on itself.")

        deps = target.setdefault("depends_on", [])
        if not isinstance(deps, list):
            deps = []
            target["depends_on"] = deps

        if args.remove:
            target["depends_on"] = [d for d in deps if str(d).strip() != dep_id]
            action = "removed"
        else:
            if dep_id not in [str(d).strip() for d in deps]:
                deps.append(dep_id)
            target["depends_on"] = deps
            action = "added"

        graph = _plan_graph(phases)
        if graph.get("errors"):
            raise ValueError("; ".join(graph.get("errors", [])))

        Path(args.config).write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        print(f"{action} dependency: {args.phase} depends_on {dep_id}")
        print(f"execution_order={graph.get('order')}")
        return 0
    except Exception as e:
        _print_err(f"Plan link failed: {e}")
        return 1


def cmd_genres(args: argparse.Namespace) -> int:
    profiles = {
        "drop_in": "local assistant first + openrouter fallback; low-friction daily driver",
        "balanced": "general reliability baseline",
        "coding": "deeper tool loops and retries for implementation tasks",
        "ops": "stricter reliability/SLO posture with stronger outage focus",
        "research": "exploration-friendly, less strict latency gates",
    }
    print("genres/profiles:")
    for k, v in profiles.items():
        print(f"- {k}: {v}")
    print("examples:")
    print("- examples/promptsets/web_app.json")
    print("- examples/promptsets/data_pipeline.json")
    print("- examples/promptsets/coding_assistant.json")
    return 0


def cmd_analyze_corpora(args: argparse.Namespace) -> int:
    try:
        data = analyze_corpora(args.corpora_db)
        write_corpora_outputs(data, args.out_json, args.out_md, args.corpora_db)
        print(f"Wrote {args.out_json}")
        print(f"Wrote {args.out_md}")
        s = data.get("summary", {})
        print(f"Sessions: {s.get('sessions')} | Success proxy: {s.get('success_proxy_rate')}")
        return 0
    except Exception as e:
        _print_err(f"Corpora analysis failed: {e}")
        return 1


def cmd_tune_config(args: argparse.Namespace) -> int:
    try:
        data = analyze_corpora(args.corpora_db)
        cfg = apply_recommendations(args.config, data.get("recommendations", {}))
        print(f"Applied recommendations to {args.config}")
        print(
            "Updated sections: "
            f"retries={cfg.get('retries', {})} "
            f"tool_loop={cfg.get('tool_loop', {})} "
            f"success_criteria={cfg.get('success_criteria', {})}"
        )
        return 0
    except Exception as e:
        _print_err(f"Tune config failed: {e}")
        return 1


def cmd_edge_serve(args: argparse.Namespace) -> int:
    try:
        if not args.control_url.strip():
            raise ValueError("--control-url (or EDGE_CONTROL_URL) is required")
        if not args.control_token.strip():
            raise ValueError("--control-token (or EDGE_CONTROL_TOKEN) is required")
        bind_host, bind_port = _parse_host_port(args.bind)
        state = EdgeState(
            control_url=args.control_url,
            control_token=args.control_token,
            agent_id=args.agent_id,
            openrouter_base=args.openrouter_base,
            default_model=args.default_model,
            rpm_global=args.rpm_global,
            rpm_client=args.rpm_client,
            key_refresh_seconds=args.key_refresh_seconds,
            usage_flush_seconds=args.usage_flush_seconds,
            request_timeout_seconds=args.request_timeout_seconds,
            bind_host=bind_host,
            bind_port=bind_port,
            enforce_free_models=not args.allow_paid_models,
        )
        run_edge_server(state)
        return 0
    except KeyboardInterrupt:
        _print_err("Edge server interrupted by user (Ctrl-C).")
        return 130
    except Exception as e:
        _print_err(f"Edge server failed: {e}")
        return 1


def _print_json(payload: Dict) -> None:
    print(json.dumps(payload, indent=2))


def cmd_tailnet_recon(args: argparse.Namespace) -> int:
    try:
        if not tailscale_available(args.tailscale_bin):
            raise TailnetError(f"tailscale binary not available: {args.tailscale_bin}")
        status = fetch_status(binary=args.tailscale_bin, timeout_seconds=args.timeout)
        recon = normalize_nodes(status)

        if args.only_online:
            recon["nodes"] = [n for n in recon.get("nodes", []) if n.get("online")]
            recon["total_nodes"] = len(recon["nodes"])
            recon["online_nodes"] = len(recon["nodes"])

        if args.probe:
            probes = []
            for node in recon.get("nodes", []):
                target = node.get("dns_name") or node.get("hostname")
                if not target:
                    continue
                try:
                    probes.append(
                        ping_node(
                            target,
                            binary=args.tailscale_bin,
                            timeout_seconds=args.timeout,
                            count=args.ping_count,
                        )
                    )
                except TailnetError as e:
                    probes.append({"target": target, "ok": False, "error": str(e)})
            recon["probes"] = probes
        _print_json(recon)
        return 0
    except TailnetError as e:
        _print_err(f"Tailnet recon failed: {e}")
        return 1
    except Exception as e:
        _print_err(f"Tailnet recon failed: {e}")
        return 1


def cmd_tailnet_rendezvous(args: argparse.Namespace) -> int:
    try:
        if not tailscale_available(args.tailscale_bin):
            raise TailnetError(f"tailscale binary not available: {args.tailscale_bin}")
        status = fetch_status(binary=args.tailscale_bin, timeout_seconds=args.timeout)
        recon = normalize_nodes(status)
        plan = rendezvous_candidates(
            recon,
            from_filter=args.from_filter,
            to_filter=args.to_filter,
            service_filter=args.service_filter,
            max_pairs=args.max_pairs,
        )
        if args.probe:
            for item in plan.get("candidates", []):
                target = item.get("to_dns") or (item.get("to_ips") or [None])[0] or item.get("to")
                if not target:
                    continue
                try:
                    item["probe"] = ping_node(
                        target,
                        binary=args.tailscale_bin,
                        timeout_seconds=args.timeout,
                        count=args.ping_count,
                    )
                except TailnetError as e:
                    item["probe"] = {"target": target, "ok": False, "error": str(e)}
        _print_json(plan)
        return 0
    except TailnetError as e:
        _print_err(f"Tailnet rendezvous failed: {e}")
        return 1
    except Exception as e:
        _print_err(f"Tailnet rendezvous failed: {e}")
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Robust free-LLM harness (retries/backoff, tool loops, quota/outage probes, model fallback)."
    )
    sub = parser.add_subparsers(dest="command", required=False)

    init_p = sub.add_parser("init", help="Write a starter config file.")
    init_p.add_argument("--config", default="config/default.json")
    init_p.add_argument("--key-file", default=DEFAULT_KEY_FILE)
    init_p.add_argument("--force", action="store_true", help="Overwrite existing config.")
    init_p.set_defaults(func=cmd_init)

    val_p = sub.add_parser("validate", help="Validate config and key file before running.")
    val_p.add_argument("--config", default="config/default.json")
    val_p.add_argument("--key-file", default=DEFAULT_KEY_FILE)
    val_p.add_argument("--profile", default=None, help="Optional strategy profile override.")
    val_p.set_defaults(func=cmd_validate)

    run_p = sub.add_parser("run", help="Run all configured probes and write a report.")
    run_p.add_argument("--config", default="config/default.json")
    run_p.add_argument("--key-file", default=DEFAULT_KEY_FILE)
    run_p.add_argument("--profile", default=None, help="Optional strategy profile override.")
    run_p.add_argument("--out", default=None)
    run_p.add_argument("--model-cache", default=".cache/top-models.json")
    run_p.add_argument(
        "--quick",
        action="store_true",
        help="Run prompt sets only (skip quota/outage probes) for fast iteration.",
    )
    run_p.add_argument(
        "--full",
        action="store_true",
        help="Run full suite including quota/outage probes. Default is quick mode.",
    )
    run_p.add_argument(
        "--write-plan-adjustments",
        action="store_true",
        help="Persist auto-adjusted plan thresholds/pacing back to config.",
    )
    run_p.set_defaults(func=cmd_run)

    chat_p = sub.add_parser("chat", help="Interactive agent conversation loop with tool-use under OpenRouter.")
    chat_p.add_argument("--config", default="config/default.json")
    chat_p.add_argument("--key-file", default=DEFAULT_KEY_FILE)
    chat_p.add_argument("--profile", default=None, help="Optional strategy profile override.")
    chat_p.add_argument("--model-cache", default=".cache/top-models.json")
    chat_p.set_defaults(func=cmd_chat)

    plan_p = sub.add_parser("plan", help="Display, score, and edit plan phases.")
    plan_sub = plan_p.add_subparsers(dest="plan_cmd", required=True)

    plan_show = plan_sub.add_parser("show", help="Show current plan phases from config.")
    plan_show.add_argument("--config", default="config/default.json")
    plan_show.set_defaults(func=cmd_plan_show)

    plan_dry = plan_sub.add_parser("dry-run", help="Show dependency-resolved phase execution order.")
    plan_dry.add_argument("--config", default="config/default.json")
    plan_dry.set_defaults(func=cmd_plan_dry_run)

    plan_score = plan_sub.add_parser("score", help="Score plan phases from a run report.")
    plan_score.add_argument("--config", default="config/default.json")
    plan_score.add_argument("--report", default=None, help="Report path; defaults to latest in cwd.")
    plan_score.set_defaults(func=cmd_plan_score)

    plan_set = plan_sub.add_parser("set-phase", help="Create/update a plan phase in config.")
    plan_set.add_argument("--config", default="config/default.json")
    plan_set.add_argument("--phase", required=True, help="Phase id")
    plan_set.add_argument("--prompt-sets", default=None, help="Comma-separated prompt set names")
    plan_set.add_argument("--depends-on", default=None, help="Comma-separated dependency phase ids")
    plan_set.add_argument("--max-failure-rate", type=float, default=None)
    plan_set.add_argument("--max-p95-latency-ms", type=float, default=None)
    plan_set.set_defaults(func=cmd_plan_set_phase)

    plan_link = plan_sub.add_parser("link", help="Add/remove a dependency edge between phases.")
    plan_link.add_argument("--config", default="config/default.json")
    plan_link.add_argument("--phase", required=True, help="Target phase id")
    plan_link.add_argument("--depends-on", required=True, help="Dependency phase id")
    plan_link.add_argument("--remove", action="store_true", help="Remove this dependency instead of adding it")
    plan_link.set_defaults(func=cmd_plan_link)

    genres_p = sub.add_parser("genres", help="List supported project genres/profiles.")
    genres_p.set_defaults(func=cmd_genres)

    corp_p = sub.add_parser("analyze-corpora", help="Analyze corpora/session histories into trajectory metrics.")
    corp_p.add_argument("--corpora-db", default=os.path.expanduser("~/.corpora-bridge/corpus.db"))
    corp_p.add_argument("--out-json", default="docs/corpora_trajectory_analysis.json")
    corp_p.add_argument("--out-md", default="docs/CORPORA_TRAJECTORY_REPORT.md")
    corp_p.set_defaults(func=cmd_analyze_corpora)

    tune_p = sub.add_parser("tune-config", help="Apply corpora-derived tuning recommendations to config.")
    tune_p.add_argument("--corpora-db", default=os.path.expanduser("~/.corpora-bridge/corpus.db"))
    tune_p.add_argument("--config", default="config/default.json")
    tune_p.set_defaults(func=cmd_tune_config)

    tail_p = sub.add_parser("tailnet", help="Tailnet situational awareness and rendezvous planning.")
    tail_sub = tail_p.add_subparsers(dest="tail_cmd", required=True)

    recon_p = tail_sub.add_parser("recon", help="Discover tailnet nodes and advertised resources/services.")
    recon_p.add_argument("--tailscale-bin", default="tailscale")
    recon_p.add_argument("--timeout", type=int, default=12)
    recon_p.add_argument("--only-online", action="store_true")
    recon_p.add_argument("--probe", action="store_true", help="Run tailscale ping for each visible node.")
    recon_p.add_argument("--ping-count", type=int, default=1)
    recon_p.set_defaults(func=cmd_tailnet_recon)

    rv_p = tail_sub.add_parser("rendezvous", help="Build rendezvous candidates across discovered tailnet nodes.")
    rv_p.add_argument("--tailscale-bin", default="tailscale")
    rv_p.add_argument("--timeout", type=int, default=12)
    rv_p.add_argument("--from", dest="from_filter", default=None, help="Source node filter substring.")
    rv_p.add_argument("--to", dest="to_filter", default=None, help="Target node filter substring.")
    rv_p.add_argument("--service", dest="service_filter", default=None, help="Service/route filter substring.")
    rv_p.add_argument("--max-pairs", type=int, default=20)
    rv_p.add_argument("--probe", action="store_true", help="Run tailscale ping for each rendezvous candidate.")
    rv_p.add_argument("--ping-count", type=int, default=1)
    rv_p.set_defaults(func=cmd_tailnet_rendezvous)

    edge_p = sub.add_parser("edge", help="Run managed OpenRouter edge relay with key rotation + abuse controls.")
    edge_sub = edge_p.add_subparsers(dest="edge_cmd", required=True)
    edge_serve = edge_sub.add_parser("serve", help="Start local relay server.")
    edge_serve.add_argument("--control-url", default=os.getenv("EDGE_CONTROL_URL", ""))
    edge_serve.add_argument("--control-token", default=os.getenv("EDGE_CONTROL_TOKEN", ""))
    edge_serve.add_argument("--agent-id", default=os.getenv("EDGE_AGENT_ID", "edge-default"))
    edge_serve.add_argument("--bind", default=os.getenv("EDGE_BIND", "127.0.0.1:8787"))
    edge_serve.add_argument("--openrouter-base", default=os.getenv("EDGE_OPENROUTER_BASE", "https://openrouter.ai/api/v1"))
    edge_serve.add_argument("--default-model", default=os.getenv("EDGE_DEFAULT_MODEL", "openrouter/free"))
    edge_serve.add_argument("--rpm-global", type=int, default=int(os.getenv("EDGE_RPM_GLOBAL", "120")))
    edge_serve.add_argument("--rpm-client", type=int, default=int(os.getenv("EDGE_RPM_CLIENT", "20")))
    edge_serve.add_argument("--key-refresh-seconds", type=int, default=int(os.getenv("EDGE_KEY_REFRESH_SECONDS", "60")))
    edge_serve.add_argument("--usage-flush-seconds", type=int, default=int(os.getenv("EDGE_USAGE_FLUSH_SECONDS", "30")))
    edge_serve.add_argument(
        "--request-timeout-seconds", type=int, default=int(os.getenv("EDGE_REQUEST_TIMEOUT_SECONDS", "20"))
    )
    edge_serve.add_argument("--allow-paid-models", action="store_true")
    edge_serve.set_defaults(func=cmd_edge_serve)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "command", None):
        print("free-llm-harness")
        print("Quick start:")
        print("  ./harness validate --config config/default.json")
        print("  ./harness run --config config/default.json")
        print("Full probes:")
        print("  ./harness run --full --config config/default.json")
        print("Interactive:")
        print("  ./harness chat --config config/default.json")
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
