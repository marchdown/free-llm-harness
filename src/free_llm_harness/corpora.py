from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List

GENRE_KEYWORDS = {
    "coding": ["fix", "test", "bug", "refactor", "compile", "repo", "code", "patch", "ci"],
    "ops": ["deploy", "pipeline", "k8s", "infra", "outage", "latency", "throughput", "quota", "retry"],
    "product": ["roadmap", "feature", "user", "ux", "onboarding", "docs", "requirements"],
    "research": ["analyze", "compare", "evaluate", "hypothesis", "benchmark", "measure"],
    "architecture": ["architecture", "design", "system", "model", "tradeoff", "topology"],
}

SUCCESS_MARKERS = re.compile(r"\b(done|fixed|resolved|pass(?:ed)?|working|implemented|verified|success|report)\b", re.I)
UNCERTAINTY_MARKERS = re.compile(
    r"\b(maybe|might|unclear|unsure|probably|likely|possibly|seems|i think|not sure|unknown|blocked|can't|cannot|failed|error)\b",
    re.I,
)

PROMPTSET_PATTERNS = {
    "build_fix": re.compile(r"\b(fix|bug|failing|error|ci)\b", re.I),
    "architecture": re.compile(r"\b(architecture|design|tradeoff|weakness|strength)\b", re.I),
    "ops_reliability": re.compile(r"\b(retry|quota|outage|latency|throughput|pipeline)\b", re.I),
    "docs_planning": re.compile(r"\b(doc|onboard|guide|plan|roadmap)\b", re.I),
    "frontend_ux": re.compile(r"\b(ui|ux|layout|design system|visual)\b", re.I),
}


def _utc_iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _tokenize(text: str) -> List[str]:
    return re.findall(r"[a-zA-Z][a-zA-Z0-9_\-]*", (text or "").lower())


def _classify_genre(text: str) -> str:
    toks = _tokenize(text)
    scores = {}
    for genre, kws in GENRE_KEYWORDS.items():
        scores[genre] = sum(1 for t in toks for kw in kws if kw in t)
    best = max(scores, key=scores.get)
    return best if scores[best] > 0 else "general"


def _classify_promptset(text: str) -> str:
    for name, pat in PROMPTSET_PATTERNS.items():
        if pat.search(text or ""):
            return name
    return "general"


def analyze_corpora(db_path: str) -> Dict:
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    cur.execute("SELECT source, session_id, timestamp, text, project FROM entries ORDER BY timestamp ASC")
    rows = cur.fetchall()
    con.close()

    user = [r for r in rows if r[0] == "claude-code"]
    asst = [r for r in rows if r[0] == "claude-code-assistant"]

    by_u = defaultdict(list)
    by_a = defaultdict(list)
    for r in user:
        by_u[r[1]].append(r)
    for r in asst:
        by_a[r[1]].append(r)

    session_stats = []
    runway = []
    funnels = []
    genre_counts = Counter()
    pset_counts = Counter()
    successes = 0

    for sid, us in by_u.items():
        us = sorted(us, key=lambda x: x[2])
        aa = sorted(by_a.get(sid, []), key=lambda x: x[2])
        if not us:
            continue

        genres = Counter(_classify_genre(u[3]) for u in us)
        psets = Counter(_classify_promptset(u[3]) for u in us)
        genre_counts.update(genres)
        pset_counts.update(psets)

        start = us[0][2]
        end = max(us[-1][2], aa[-1][2] if aa else us[-1][2])
        dur_min = max(1e-9, (end - start) / 60.0)
        velocity = len(us) / dur_min

        first_success_turn = None
        for idx, u in enumerate(us, start=1):
            tail = [a for a in aa if a[2] >= u[2]][:3]
            if any(SUCCESS_MARKERS.search(a[3] or "") for a in tail):
                first_success_turn = idx
                break

        if first_success_turn is not None:
            successes += 1
            runway.append(first_success_turn)

        q_unc = [0, 0, 0, 0]
        q_tot = [0, 0, 0, 0]
        for a in aa:
            prog = (a[2] - start) / max(1, (end - start))
            q = min(3, max(0, int(prog * 4)))
            q_tot[q] += 1
            if UNCERTAINTY_MARKERS.search(a[3] or ""):
                q_unc[q] += 1
        q_ratio = [round((q_unc[i] / q_tot[i]), 4) if q_tot[i] else 0.0 for i in range(4)]
        funnels.append(q_ratio)

        session_stats.append(
            {
                "session_id": sid,
                "project": us[0][4],
                "start": _utc_iso(start),
                "end": _utc_iso(end),
                "user_turns": len(us),
                "assistant_turns": len(aa),
                "duration_minutes": round(dur_min, 2),
                "velocity_user_turns_per_min": round(velocity, 3),
                "genre": genres.most_common(1)[0][0] if genres else "general",
                "promptset": psets.most_common(1)[0][0] if psets else "general",
                "runway_user_turns": first_success_turn,
                "success_proxy": first_success_turn is not None,
                "uncertainty_funnel_q1_q4": q_ratio,
            }
        )

    vstats = defaultdict(lambda: {"n": 0, "success": 0})
    for s in session_stats:
        v = s["velocity_user_turns_per_min"]
        lo = math.floor(v / 0.2) * 0.2
        b = f"{lo:.1f}-{lo + 0.2:.1f}"
        vstats[b]["n"] += 1
        vstats[b]["success"] += 1 if s["success_proxy"] else 0

    velocity_success = [
        {"bucket": b, "n": d["n"], "success_rate": round(d["success"] / d["n"], 4) if d["n"] else 0.0}
        for b, d in sorted(vstats.items(), key=lambda kv: float(kv[0].split("-")[0]))
    ]

    agg_funnel = [0.0, 0.0, 0.0, 0.0]
    if funnels:
        for q in range(4):
            agg_funnel[q] = round(sum(f[q] for f in funnels) / len(funnels), 4)

    summary = {
        "sessions": len(session_stats),
        "success_proxy_rate": round(successes / len(session_stats), 4) if session_stats else 0.0,
        "median_runway_user_turns": sorted(runway)[len(runway) // 2] if runway else None,
        "genre_distribution": dict(genre_counts.most_common()),
        "promptset_distribution": dict(pset_counts.most_common()),
        "velocity_success": velocity_success,
        "uncertainty_funnel_quartiles": agg_funnel,
    }

    recs = {
        "tool_loop": {
            "max_iterations": 6 if summary["median_runway_user_turns"] and summary["median_runway_user_turns"] > 4 else 5,
            "max_tool_calls_total": 24,
            "max_tool_calls_per_round": 4,
            "max_same_call_repeats": 2,
            "signature_window_size": 10,
            "stop_on_tool_error": False,
        },
        "retries": {
            "max_attempts": 7,
            "base_delay_seconds": 0.25,
            "cap_delay_seconds": 14.0,
            "retry_budget_seconds": 75.0,
        },
        "success_criteria": {
            "max_failure_rate": 0.2,
            "max_p95_latency_ms": 11000,
        },
    }

    return {"summary": summary, "sessions": session_stats, "recommendations": recs}


def write_corpora_outputs(data: Dict, out_json: str, out_md: str, db_path: str) -> None:
    Path(out_json).write_text(json.dumps(data, indent=2), encoding="utf-8")
    s = data["summary"]
    md = f"""# Corpora Trajectory Report

Generated from: `{db_path}`

## Summary
- Sessions analyzed: **{s['sessions']}**
- Success proxy rate: **{s['success_proxy_rate']:.2%}**
- Median runway length (user turns to first success marker): **{s['median_runway_user_turns']}**
- Aggregate uncertainty funnel (Q1→Q4): **{s['uncertainty_funnel_quartiles']}**

## Genre Distribution
{chr(10).join(f"- {k}: {v}" for k,v in s['genre_distribution'].items())}

## Promptset Distribution
{chr(10).join(f"- {k}: {v}" for k,v in s['promptset_distribution'].items())}

## Velocity vs Success Proxy
{chr(10).join(f"- {r['bucket']} turns/min: n={r['n']}, success={r['success_rate']:.2%}" for r in s['velocity_success'])}

## Recommendations
```json
{json.dumps(data['recommendations'], indent=2)}
```
"""
    Path(out_md).write_text(md, encoding="utf-8")


def apply_recommendations(config_path: str, recs: Dict) -> Dict:
    p = Path(config_path)
    cfg = json.loads(p.read_text(encoding="utf-8"))
    for section in ("tool_loop", "retries", "success_criteria"):
        cfg.setdefault(section, {})
        for k, v in recs.get(section, {}).items():
            cfg[section][k] = v
    p.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return cfg
