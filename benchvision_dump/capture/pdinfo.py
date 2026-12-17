"""PD (Prefill-Decode separation) topology detection via the router API.

When a benchmark hits a PD router (load-balance proxy), the router knows
which workers are prefill and which are decode. This module queries the
router at benchmark start and exit and returns the topology so the platform can
match captured sessions to their roles.

Router API (vllm-ascend load_balance_proxy_server_example.py):
  GET  /healthcheck → {status, prefill_instances: N, decode_instances: M}
  POST /instances/add {"type":"prefill","instances":[]}
       → {current_prefill_instances: ["host:port",...], current_decode_instances: [...]}

Stdlib only (urllib), never raises, 3s timeout.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

_TIMEOUT = 3.0


def _normalize_host(host: str) -> str:
    h = (host or "").strip().lower()
    if h in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "::", ""):
        return "0.0.0.0"
    return h


def instance_url(member, base):
    """Resolve a worker address relative to its router, including wildcard binds."""
    host = member.get("host_ip") or member.get("host") or ""
    if host in ("0.0.0.0", "::", "localhost", "127.0.0.1", "::1"):
        host = urlsplit(base).hostname
    port = int(member.get("port") or 0)
    if not host or not re.fullmatch(r'[\w.:-]+', host) or not 0 < port < 65536:
        raise ValueError("实例地址不可用")
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _http_get_json(url: str, timeout: float, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _http_post_json(url: str, body: dict, timeout: float, headers: dict | None = None):
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _auth_headers() -> dict:
    key = os.environ.get("OPENAI_API_KEY") or os.environ.get("VLLM_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


def _parse_instances(host_ports: list) -> list:
    """Parse ["host:port", ...] into [{"host": ..., "port": ...}, ...]."""
    out = []
    for hp in host_ports or []:
        if not isinstance(hp, str) or ":" not in hp:
            continue
        host, _, port = hp.rpartition(":")
        try:
            out.append({"host": _normalize_host(host), "port": str(int(port))})
        except ValueError:
            continue
    return out


def fetch(base_url: str, timeout: float = _TIMEOUT) -> dict | None:
    """Query the PD router for prefill/decode worker topology.

    Returns ``{"prefill": [{"host","port"}], "decode": [{"host","port"}]}``
    or ``None`` when the endpoint is not a PD router or the query fails.
    """
    base = (base_url or "").rstrip("/")
    if not base:
        return None
    if "://" not in base:
        base = "http://" + base
    headers = _auth_headers()

    # 1. Try load_balance_proxy router: GET /healthcheck
    try:
        hc = _http_get_json(f"{base}/healthcheck", timeout, headers)
    except Exception:
        hc = None

    if isinstance(hc, dict) and ("prefill_instances" in hc or "decode_instances" in hc):
        # load_balance_proxy router detected
        prefill_n = int(hc.get("prefill_instances", 0))
        decode_n = int(hc.get("decode_instances", 0))
        topo = {"prefill": [], "decode": [], "source": "load_balance_proxy",
                "expected": {"prefill": prefill_n, "decode": decode_n}}
        if prefill_n <= 0 and decode_n <= 0:
            return topo  # healthcheck exists but no PD workers

        # POST /instances/add with empty instances — get full topology
        try:
            resp = _http_post_json(
                f"{base}/instances/add",
                {"type": "prefill", "instances": []},
                timeout, headers,
            )
        except Exception:
            return topo
        if not isinstance(resp, dict):
            return topo
        prefill = _parse_instances(resp.get("current_prefill_instances"))
        decode = _parse_instances(resp.get("current_decode_instances"))
        return {**topo, "prefill": prefill, "decode": decode}

    # 2. Try conductor router: GET /v1/metrics-json
    # The conductor has no /healthcheck, but /v1/metrics-json returns
    # prefill/decode fields that confirm PD mode (no host:port topology).
    try:
        metrics = _http_get_json(f"{base}/v1/metrics-json", timeout, headers)
    except Exception:
        return None
    if isinstance(metrics, dict):
        data = metrics.get("data") if isinstance(metrics.get("data"), dict) else metrics
        if isinstance(data, dict) and (
            "num_requests_prefill_running" in data
            or "num_requests_decode_running" in data
            or "prefill_block_usage_perc" in data
            or "decode_block_usage_perc" in data
        ):
            # Conductor PD confirmed — topology comes from session argv (kv_role)
            return {"prefill": [], "decode": [], "source": "conductor_metrics"}

    return None
