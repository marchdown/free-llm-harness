from free_llm_harness.tailnet import normalize_nodes, rendezvous_candidates


def test_normalize_nodes_extracts_services_routes_and_counts_online():
    status = {
        "MagicDNSSuffix": "example.ts.net",
        "Self": {
            "HostName": "deskfloor",
            "DNSName": "deskfloor.example.ts.net.",
            "Online": True,
            "Active": True,
            "TailscaleIPs": ["100.64.0.1"],
        },
        "Peer": {
            "node-a": {
                "HostName": "ghostty",
                "DNSName": "ghostty.example.ts.net.",
                "Online": True,
                "Active": True,
                "TailscaleIPs": ["100.64.0.2"],
                "Services": [{"Proto": "tcp", "Port": 22, "Description": "ssh"}],
                "AllowedIPs": ["10.0.0.0/24"],
            },
            "node-b": {
                "HostName": "grafana",
                "Online": False,
                "Active": False,
                "TailscaleIPs": ["100.64.0.3"],
            },
        },
    }
    normalized = normalize_nodes(status)
    assert normalized["tailnet"] == "example.ts.net"
    assert normalized["self"]["hostname"] == "deskfloor"
    assert normalized["total_nodes"] == 2
    assert normalized["online_nodes"] == 1
    assert normalized["nodes"][0]["hostname"] == "ghostty"
    assert normalized["nodes"][0]["services"] == ["tcp/22 ssh"]
    assert normalized["nodes"][0]["routes"] == ["10.0.0.0/24"]


def test_rendezvous_candidates_filters_and_sorts():
    normalized = {
        "captured_at": "2026-04-28T00:00:00Z",
        "tailnet": "example.ts.net",
        "self": {"hostname": "deskfloor", "dns_name": "deskfloor.example.ts.net", "ips": ["100.64.0.1"]},
        "nodes": [
            {
                "hostname": "ghostty",
                "dns_name": "ghostty.example.ts.net",
                "ips": ["100.64.0.2"],
                "services": ["tcp/22 ssh", "tcp/443 web"],
                "routes": ["10.0.0.0/24"],
                "online": True,
                "active": True,
            },
            {
                "hostname": "cache",
                "dns_name": "cache.example.ts.net",
                "ips": ["100.64.0.3"],
                "services": [],
                "routes": [],
                "online": True,
                "active": False,
            },
        ],
    }
    plan = rendezvous_candidates(normalized, to_filter="gho", service_filter="web", max_pairs=10)
    assert plan["total_candidates"] == 1
    assert plan["candidates"][0]["to"] == "ghostty"
    assert plan["candidates"][0]["score"] > 0
