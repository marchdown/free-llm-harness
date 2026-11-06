from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from typing import Any, Dict, List, Optional


class TailnetError(RuntimeError):
    pass


def tailscale_available(binary: str = "tailscale") -> bool:
    return shutil.which(binary) is not None


def _run_cmd(cmd: List[str], timeout_seconds: int = 12) -> str:
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except FileNotFoundError as e:
        raise TailnetError(f"tailscale binary not found: {cmd[0]}") from e
    except subprocess.TimeoutExpired as e:
        raise TailnetError(f"command timed out after {timeout_seconds}s: {' '.join(cmd)}") from e

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()
        reason = stderr or stdout or f"exit code {proc.returncode}"
        raise TailnetError(f"command failed: {' '.join(cmd)} :: {reason}")
    return proc.stdout


def fetch_status(binary: str = "tailscale", timeout_seconds: int = 12) -> Dict[str, Any]:
    output = _run_cmd([binary, "status", "--json"], timeout_seconds=timeout_seconds)
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError as e:
        raise TailnetError(f"invalid JSON from tailscale status: {e}") from e
    if not isinstance(parsed, dict):
        raise TailnetError("unexpected tailscale status payload shape")
    return parsed


def _safe_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(x) for x in value if x is not None]


def _service_text(service_obj: Any) -> str:
    if isinstance(service_obj, dict):
        proto = str(service_obj.get("Proto", "")).strip()
        port = str(service_obj.get("Port", "")).strip()
        desc = str(service_obj.get("Description", "")).strip()
        pieces = [x for x in [f"{proto}/{port}" if proto or port else "", desc] if x]
        return " ".join(pieces).strip()
    return str(service_obj).strip()


def _node_summary(node: Dict[str, Any], fallback_name: str = "") -> Dict[str, Any]:
    hostname = str(node.get("HostName") or fallback_name or "").strip()
    dns_name = str(node.get("DNSName") or "").strip().rstrip(".")
    node_id = str(node.get("ID") or node.get("NodeID") or "").strip()
    tags = _safe_list(node.get("Tags"))
    ips = _safe_list(node.get("TailscaleIPs"))
    routes = _safe_list(node.get("PrimaryRoutes") or node.get("AllowedIPs") or [])
    services_raw = node.get("Services")
    services: List[str] = []
    if isinstance(services_raw, list):
        services = [s for s in (_service_text(x) for x in services_raw) if s]
    return {
        "id": node_id,
        "hostname": hostname,
        "dns_name": dns_name,
        "online": bool(node.get("Online", False)),
        "active": bool(node.get("Active", False)),
        "os": str(node.get("OS") or "").strip(),
        "user": str(node.get("User") or "").strip(),
        "ips": ips,
        "tags": tags,
        "routes": routes,
        "services": services,
    }


def normalize_nodes(status: Dict[str, Any]) -> Dict[str, Any]:
    peers_raw = status.get("Peer") or {}
    nodes: List[Dict[str, Any]] = []
    if isinstance(peers_raw, dict):
        for key, peer in peers_raw.items():
            if isinstance(peer, dict):
                nodes.append(_node_summary(peer, fallback_name=str(key)))

    self_raw = status.get("Self")
    self_node: Dict[str, Any] = {}
    if isinstance(self_raw, dict):
        self_node = _node_summary(self_raw, fallback_name="self")
        self_node["is_self"] = True
    for n in nodes:
        n["is_self"] = False

    nodes_sorted = sorted(nodes, key=lambda n: (not n.get("online", False), n.get("hostname", "")))
    online_nodes = sum(1 for n in nodes_sorted if n.get("online"))
    return {
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tailnet": str(status.get("MagicDNSSuffix") or "").strip("."),
        "self": self_node,
        "nodes": nodes_sorted,
        "total_nodes": len(nodes_sorted),
        "online_nodes": online_nodes,
    }


def ping_node(
    target: str,
    binary: str = "tailscale",
    timeout_seconds: int = 8,
    count: int = 1,
) -> Dict[str, Any]:
    output = _run_cmd([binary, "ping", "-c", str(max(1, count)), target], timeout_seconds=timeout_seconds)
    latency_ms = None
    m = re.search(r"time[= ]([0-9]+(?:\.[0-9]+)?)\s*ms", output)
    if m:
        latency_ms = float(m.group(1))
    return {
        "target": target,
        "ok": True,
        "latency_ms": latency_ms,
        "output_excerpt": output.strip().splitlines()[-1] if output.strip() else "",
    }


def _match_text(node: Dict[str, Any], query: Optional[str]) -> bool:
    if not query:
        return True
    q = query.lower().strip()
    if not q:
        return True
    blob = " ".join(
        [
            str(node.get("hostname", "")),
            str(node.get("dns_name", "")),
            " ".join(node.get("ips", [])),
            " ".join(node.get("services", [])),
            " ".join(node.get("routes", [])),
            " ".join(node.get("tags", [])),
        ]
    ).lower()
    return q in blob


def rendezvous_candidates(
    normalized: Dict[str, Any],
    from_filter: Optional[str] = None,
    to_filter: Optional[str] = None,
    service_filter: Optional[str] = None,
    max_pairs: int = 20,
) -> Dict[str, Any]:
    self_node = normalized.get("self") or {}
    nodes = normalized.get("nodes") or []
    sources = [self_node] if self_node else []
    if from_filter:
        source_pool = [self_node] + nodes if self_node else nodes
        sources = [n for n in source_pool if _match_text(n, from_filter)]
    targets = [n for n in nodes if _match_text(n, to_filter) and _match_text(n, service_filter)]

    pairs: List[Dict[str, Any]] = []
    for src in sources:
        for dst in targets:
            if src.get("hostname") and src.get("hostname") == dst.get("hostname"):
                continue
            score = 0.0
            if dst.get("online"):
                score += 2.0
            if dst.get("active"):
                score += 1.0
            if dst.get("services"):
                score += min(3.0, len(dst.get("services", [])) * 0.6)
            if dst.get("routes"):
                score += min(2.0, len(dst.get("routes", [])) * 0.4)
            pairs.append(
                {
                    "from": src.get("hostname") or src.get("dns_name") or "self",
                    "to": dst.get("hostname") or dst.get("dns_name"),
                    "to_dns": dst.get("dns_name"),
                    "to_ips": dst.get("ips", []),
                    "services": dst.get("services", []),
                    "routes": dst.get("routes", []),
                    "online": bool(dst.get("online")),
                    "score": round(score, 2),
                }
            )

    pairs_sorted = sorted(pairs, key=lambda x: (-x.get("score", 0.0), x.get("to", "")))
    return {
        "captured_at": normalized.get("captured_at"),
        "tailnet": normalized.get("tailnet"),
        "from_filter": from_filter,
        "to_filter": to_filter,
        "service_filter": service_filter,
        "total_candidates": len(pairs_sorted),
        "candidates": pairs_sorted[: max(1, max_pairs)],
    }
