#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def parse_ts(ts: str) -> datetime:
    ts = ts.replace("Z", "+00:00")
    dt = datetime.fromisoformat(ts)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def pct(n: float) -> str:
    return f"{n * 100:.1f}%"


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate HTML dashboard for free-llm-harness JSON report.")
    ap.add_argument("--report", required=True, help="Path to report JSON")
    ap.add_argument("--out", default=None, help="Output HTML path (default: <report>.html)")
    ap.add_argument("--bin-seconds", type=int, default=30, help="Time bin for velocity charts")
    ap.add_argument("--velocity-bucket-rpm", type=int, default=5, help="Bucket size for RPM grouping")
    args = ap.parse_args()

    report_path = Path(args.report)
    out_path = Path(args.out) if args.out else report_path.with_suffix(".html")

    with report_path.open("r", encoding="utf-8") as f:
        report = json.load(f)

    results = report.get("results", [])
    if not results:
        raise SystemExit("No results in report")

    rows = []
    for i, r in enumerate(results, start=1):
        try:
            t = parse_ts(r.get("timestamp", report.get("started_at")))
        except Exception:
            continue
        rows.append(
            {
                "i": i,
                "t": t,
                "ok": bool(r.get("ok")),
                "status": int(r.get("status", 0)),
                "lat_ms": float(r.get("latency_ms", 0.0)),
                "model": str(r.get("model_used", "")),
                "kind": str(r.get("kind", "")),
                "tool_calls": int(r.get("tool_calls", 0)),
                "tool_errors": int(r.get("tool_errors", 0)),
            }
        )

    rows.sort(key=lambda x: x["t"])
    if not rows:
        raise SystemExit("No parseable rows")

    total = len(rows)
    successes = sum(1 for r in rows if r["ok"])
    failures = total - successes
    success_rate = successes / total

    t0 = rows[0]["t"]
    t1 = rows[-1]["t"]
    duration_s = max(1.0, (t1 - t0).total_seconds())
    avg_rpm = total * 60.0 / duration_s

    latencies = sorted(r["lat_ms"] for r in rows)

    def q(values, qv):
        if not values:
            return 0.0
        idx = (len(values) - 1) * qv
        lo = int(math.floor(idx))
        hi = int(math.ceil(idx))
        if lo == hi:
            return values[lo]
        a = values[lo]
        b = values[hi]
        return a + (b - a) * (idx - lo)

    p95 = q(latencies, 0.95)

    # Headway
    headways = []
    for i in range(1, total):
        headways.append((rows[i]["t"] - rows[i - 1]["t"]).total_seconds())

    headway_p50 = q(sorted(headways), 0.5) if headways else 0.0
    headway_p95 = q(sorted(headways), 0.95) if headways else 0.0

    # Churn: model changes between consecutive rows
    model_switches = 0
    for i in range(1, total):
        if rows[i]["model"] != rows[i - 1]["model"]:
            model_switches += 1
    churn_per_100 = (model_switches / max(1, total - 1)) * 100.0

    # Velocity bins
    bin_s = max(1, int(args.bin_seconds))
    bins = defaultdict(lambda: {"ok": 0, "fail": 0})
    for r in rows:
        bi = int((r["t"] - t0).total_seconds() // bin_s)
        if r["ok"]:
            bins[bi]["ok"] += 1
        else:
            bins[bi]["fail"] += 1

    max_bin = max(bins.keys())
    timeline = []
    for bi in range(max_bin + 1):
        b = bins[bi]
        cnt = b["ok"] + b["fail"]
        rpm = cnt * 60.0 / bin_s
        fail_rate = (b["fail"] / cnt) if cnt else 0.0
        timeline.append(
            {
                "bin": bi,
                "ok": b["ok"],
                "fail": b["fail"],
                "count": cnt,
                "rpm": round(rpm, 2),
                "fail_rate": round(fail_rate, 4),
            }
        )

    # Failure rate by velocity bucket
    vsize = max(1, int(args.velocity_bucket_rpm))
    v_buckets = defaultdict(lambda: {"ok": 0, "fail": 0})
    for t in timeline:
        bucket = int(t["rpm"] // vsize) * vsize
        v_buckets[bucket]["ok"] += t["ok"]
        v_buckets[bucket]["fail"] += t["fail"]

    velocity = []
    for b in sorted(v_buckets.keys()):
        ok = v_buckets[b]["ok"]
        fail = v_buckets[b]["fail"]
        tot = ok + fail
        velocity.append(
            {
                "bucket": f"{b}-{b + vsize - 1}",
                "ok": ok,
                "fail": fail,
                "fail_rate": round((fail / tot) if tot else 0.0, 4),
                "total": tot,
            }
        )

    data = {
        "meta": {
            "report": str(report_path),
            "base_url": report.get("base_url", ""),
            "model_chain_size": len(report.get("model_chain", [])),
            "bin_seconds": bin_s,
            "velocity_bucket_rpm": vsize,
        },
        "kpi": {
            "total": total,
            "successes": successes,
            "failures": failures,
            "success_rate": round(success_rate, 4),
            "avg_rpm": round(avg_rpm, 2),
            "p95_latency_ms": round(p95, 2),
            "model_switches": model_switches,
            "churn_per_100": round(churn_per_100, 2),
            "headway_p50_s": round(headway_p50, 2),
            "headway_p95_s": round(headway_p95, 2),
        },
        "timeline": timeline,
        "velocity": velocity,
        "headway": [round(h, 3) for h in headways],
    }

    html = f"""<!doctype html>
<html>
<head>
<meta charset='utf-8'>
<meta name='viewport' content='width=device-width,initial-scale=1'>
<title>Free LLM Harness Dashboard</title>
<style>
:root {{ --bg:#f6f8fb; --card:#ffffff; --text:#10243a; --muted:#4d647a; --ok:#1e9b62; --fail:#c83a3a; --accent:#2f6dd6; --line:#d9e2ec; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; font-family: ui-sans-serif, -apple-system, Segoe UI, sans-serif; background:linear-gradient(120deg,#f6f8fb,#eaf1f8); color:var(--text); }}
.container {{ max-width:1200px; margin:0 auto; padding:24px; }}
.grid {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px; box-shadow:0 2px 10px rgba(16,36,58,.05); }}
.k {{ font-size:12px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; }}
.v {{ font-size:24px; font-weight:700; margin-top:6px; }}
.row {{ display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-top:12px; }}
svg {{ width:100%; height:280px; display:block; background:#fff; border:1px solid var(--line); border-radius:12px; }}
h1 {{ margin:0 0 10px 0; font-size:24px; }}
small {{ color:var(--muted); }}
.table {{ width:100%; border-collapse:collapse; margin-top:8px; font-size:13px; }}
.table th,.table td {{ border-bottom:1px solid var(--line); padding:6px; text-align:left; }}
@media (max-width:1000px) {{ .grid{{grid-template-columns:1fr 1fr;}} .row{{grid-template-columns:1fr;}} }}
</style>
</head>
<body>
<div class='container'>
  <h1>Harness Dashboard</h1>
  <small>{report_path.name} • base {report.get('base_url','')} • model chain {len(report.get('model_chain',[]))}</small>
  <div class='grid'>
    <div class='card'><div class='k'>Success Rate</div><div class='v'>{pct(success_rate)}</div></div>
    <div class='card'><div class='k'>Avg Velocity</div><div class='v'>{avg_rpm:.2f} rpm</div></div>
    <div class='card'><div class='k'>P95 Latency</div><div class='v'>{p95:.0f} ms</div></div>
    <div class='card'><div class='k'>Model Churn</div><div class='v'>{churn_per_100:.1f}/100</div></div>
    <div class='card'><div class='k'>Total</div><div class='v'>{total}</div></div>
    <div class='card'><div class='k'>Failures</div><div class='v'>{failures}</div></div>
    <div class='card'><div class='k'>Headway p50</div><div class='v'>{headway_p50:.2f}s</div></div>
    <div class='card'><div class='k'>Headway p95</div><div class='v'>{headway_p95:.2f}s</div></div>
  </div>

  <div class='row'>
    <div class='card'>
      <div class='k'>Success/Failure Over Time (bin={bin_s}s)</div>
      <svg id='timeline'></svg>
    </div>
    <div class='card'>
      <div class='k'>Failure Rate vs Velocity Bucket (rpm)</div>
      <svg id='velocity'></svg>
    </div>
  </div>

  <div class='row'>
    <div class='card'>
      <div class='k'>Headway Sequence</div>
      <svg id='headway'></svg>
    </div>
    <div class='card'>
      <div class='k'>Velocity Buckets Table</div>
      <table class='table' id='veltable'><thead><tr><th>Bucket</th><th>Total</th><th>Fail</th><th>Fail Rate</th></tr></thead><tbody></tbody></table>
    </div>
  </div>
</div>
<script>
const DATA = {json.dumps(data)};

function drawAxes(svg, w, h, m) {{
  const ns='http://www.w3.org/2000/svg';
  const ax=document.createElementNS(ns,'line'); ax.setAttribute('x1',m.l); ax.setAttribute('y1',h-m.b); ax.setAttribute('x2',w-m.r); ax.setAttribute('y2',h-m.b); ax.setAttribute('stroke','#9eb0c2'); svg.appendChild(ax);
  const ay=document.createElementNS(ns,'line'); ay.setAttribute('x1',m.l); ay.setAttribute('y1',m.t); ay.setAttribute('x2',m.l); ay.setAttribute('y2',h-m.b); ay.setAttribute('stroke','#9eb0c2'); svg.appendChild(ay);
}}

function barChartStacked(svgId, arr, yMax) {{
  const svg=document.getElementById(svgId); const ns='http://www.w3.org/2000/svg';
  const w=svg.clientWidth||560,h=svg.clientHeight||280; const m={{l:38,r:12,t:10,b:28}}; drawAxes(svg,w,h,m);
  const n=Math.max(1,arr.length); const pw=(w-m.l-m.r)/n;
  arr.forEach((d,i)=>{{
    const x=m.l+i*pw+1; const bw=Math.max(1,pw-2);
    const okh=((d.ok||0)/yMax)*(h-m.t-m.b); const fh=((d.fail||0)/yMax)*(h-m.t-m.b);
    const rok=document.createElementNS(ns,'rect'); rok.setAttribute('x',x); rok.setAttribute('y',h-m.b-okh); rok.setAttribute('width',bw); rok.setAttribute('height',okh); rok.setAttribute('fill','#1e9b62'); svg.appendChild(rok);
    const rf=document.createElementNS(ns,'rect'); rf.setAttribute('x',x); rf.setAttribute('y',h-m.b-okh-fh); rf.setAttribute('width',bw); rf.setAttribute('height',fh); rf.setAttribute('fill','#c83a3a'); svg.appendChild(rf);
  }});
}}

function barChartSingle(svgId, arr, key, yMax, color) {{
  const svg=document.getElementById(svgId); const ns='http://www.w3.org/2000/svg';
  const w=svg.clientWidth||560,h=svg.clientHeight||280; const m={{l:38,r:12,t:10,b:28}}; drawAxes(svg,w,h,m);
  const n=Math.max(1,arr.length); const pw=(w-m.l-m.r)/n;
  arr.forEach((d,i)=>{{
    const x=m.l+i*pw+1; const bw=Math.max(1,pw-2);
    const val=(d[key]||0); const bh=(val/yMax)*(h-m.t-m.b);
    const r=document.createElementNS(ns,'rect'); r.setAttribute('x',x); r.setAttribute('y',h-m.b-bh); r.setAttribute('width',bw); r.setAttribute('height',bh); r.setAttribute('fill',color); svg.appendChild(r);
  }});
}}

function lineChart(svgId, arr) {{
  const svg=document.getElementById(svgId); const ns='http://www.w3.org/2000/svg';
  const w=svg.clientWidth||560,h=svg.clientHeight||280; const m={{l:38,r:12,t:10,b:28}}; drawAxes(svg,w,h,m);
  if(!arr.length) return;
  const maxv=Math.max(...arr,1); const step=(w-m.l-m.r)/Math.max(1,arr.length-1);
  const pts=arr.map((v,i)=>{{ const x=m.l+i*step; const y=h-m.b-((v/maxv)*(h-m.t-m.b)); return `${{x}},${{y}}`; }}).join(' ');
  const pl=document.createElementNS(ns,'polyline'); pl.setAttribute('points',pts); pl.setAttribute('fill','none'); pl.setAttribute('stroke','#2f6dd6'); pl.setAttribute('stroke-width','2'); svg.appendChild(pl);
}}

const t=DATA.timeline;
barChartStacked('timeline', t, Math.max(1,...t.map(x=>x.count)));
barChartSingle('velocity', DATA.velocity, 'fail_rate', Math.max(0.01,...DATA.velocity.map(x=>x.fail_rate)), '#c83a3a');
lineChart('headway', DATA.headway);

const tbody=document.querySelector('#veltable tbody');
DATA.velocity.forEach(v=>{{
  const tr=document.createElement('tr');
  tr.innerHTML=`<td>${{v.bucket}}</td><td>${{v.total}}</td><td>${{v.fail}}</td><td>${{(v.fail_rate*100).toFixed(1)}}%</td>`;
  tbody.appendChild(tr);
}});
</script>
</body>
</html>
"""

    out_path.write_text(html, encoding="utf-8")
    print(f"Wrote dashboard: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
