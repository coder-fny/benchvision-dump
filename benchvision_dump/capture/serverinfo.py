"""Client-side HTTP introspection of the benchmarked vLLM server.

Sources, in order (all unauthenticated unless noted):
1. ``GET /server_info?config_format=json``  -- full VllmConfig; only exposed
   when the server runs with ``VLLM_SERVER_DEV_MODE=1`` (the dump hook
   enables it by default; set BMV_SERVER_DEV_MODE=0 to opt out).
   No auth needed: the auth middleware only guards /v1, /v2, /inference.
2. ``GET /version``                         -- always present, {"version": ...}
3. ``GET /v1/models``                       -- model ids; needs Bearer when
   the server sets --api-key (bench clients pass it via OPENAI_API_KEY).

All calls have a short timeout and run at process exit, never blocking the
benchmark itself. Returns None on total failure.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

# (section, key) -> flat key, taken from VllmConfig when /server_info works.
# Field names verified against vLLM 0.19.1 / 0.20.2 / 0.21.1rc; legacy names
# (kv_cache_dtype, chunked_prefill_size) kept for older releases.
_CONFIG_FIELDS = (
    ("parallel_config", "tensor_parallel_size"),
    ("parallel_config", "pipeline_parallel_size"),
    ("parallel_config", "data_parallel_size"),
    ("cache_config", "enable_prefix_caching"),
    ("cache_config", "gpu_memory_utilization"),
    ("cache_config", "cache_dtype"),
    ("cache_config", "kv_cache_dtype"),
    ("cache_config", "block_size"),
    ("scheduler_config", "max_num_seqs"),
    ("scheduler_config", "max_num_batched_tokens"),
    ("scheduler_config", "chunked_prefill_size"),
    ("scheduler_config", "enable_chunked_prefill"),
    ("model_config", "max_model_len"),
    ("model_config", "quantization"),
    ("model_config", "dtype"),
    ("model_config", "model"),
    ("compilation_config", "level"),
    ("speculative_config", "method"),
    ("speculative_config", "num_speculative_tokens"),
)


def _http_get_json(url: str, timeout: float, headers: dict | None = None):
    req = urllib.request.Request(url, headers={"Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _extract_config(server_info: dict) -> dict:
    vcfg = server_info.get("vllm_config")
    if not isinstance(vcfg, dict):
        return {}
    flat = {}
    for section, key in _CONFIG_FIELDS:
        sec = vcfg.get(section)
        if isinstance(sec, dict) and key in sec and key not in flat:
            flat[key] = sec[key]
    return flat


def _auth_headers() -> dict:
    key = os.environ.get("OPENAI_API_KEY") or os.environ.get("VLLM_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


def fetch(base_url: str, timeout: float = 2.5) -> dict | None:
    """Best-effort introspection; never raises."""
    base = (base_url or "").rstrip("/")
    if not base:
        return None
    if "://" not in base:
        base = "http://" + base

    # 1. /server_info (needs VLLM_SERVER_DEV_MODE=1 on the server)
    try:
        info = _http_get_json(f"{base}/server_info?config_format=json", timeout)
        out = {
            "source": "server_info",
            "info": _extract_config(info),
            "raw_keys": sorted(info.keys()) if isinstance(info, dict) else [],
        }
        venv = info.get("vllm_env") if isinstance(info, dict) else None
        if isinstance(venv, dict):
            out["env_snapshot"] = {str(k): v for k, v in list(venv.items()) if isinstance(v, (str, int, float, bool))}
        return out
    except Exception:
        pass

    # 2. /version (always available, unauthenticated)
    version = None
    try:
        resp = _http_get_json(f"{base}/version", timeout)
        if isinstance(resp, dict) and "version" in resp:
            version = str(resp["version"])
    except Exception:
        pass

    # 3. /v1/models (may need auth; degrade quietly)
    model = None
    try:
        resp = _http_get_json(f"{base}/v1/models", timeout, headers=_auth_headers())
        data = resp.get("data") if isinstance(resp, dict) else None
        if isinstance(data, list) and data:
            model = data[0].get("id")
            if version is None and data[0].get("max_model_len"):
                pass
    except Exception:
        pass

    if version is None and model is None:
        return None
    info = {}
    if version:
        info["vllm_version"] = version
    if model:
        info["model"] = model
    return {"source": "version" if version else "models", "info": info}
