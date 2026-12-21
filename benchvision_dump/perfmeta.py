"""Server metadata snapshot + cross-machine association primitives.

Design (see 整体设计思路): the server exposes ``GET /_perf_meta`` and the
benchmark client pulls it over the same HTTP channel it already uses for
inference. Association therefore no longer depends on port/host/time
heuristics — the client carries the server's ``run_id`` into its record.

This module is imported by the auto-hook, so module level stays stdlib-only
and cheap; everything expensive happens inside functions.
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

ENDPOINT_PATH = "/_perf_meta"
REGISTER_PATH = "/_perf_meta/register_worker"
PLUGIN_NAME = "benchvision_meta"

_TIMEOUT = 2.5

_run_id = None
_snapshot = None
_workers = {}
_ready = False
_ready_hooks = []


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


_JSONABLE_MAX_DEPTH = 6


def _jsonable(value, _seen=None, _depth=0):
    """Coerce vLLM config objects into plain JSON-safe values.

    ``args.kv_transfer_config`` is a pydantic dataclass, not a dict, so putting
    it into the snapshot made ``JSONResponse`` raise and the endpoint answer
    500 instead of the snapshot (seen on the first PD run).

    Objects can be self-referencing (Mock, pydantic models), so depth and
    cycle guards are required — without them this recurses until the process
    dies with a stack overflow.
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if _seen is None:
        _seen = set()
    if _depth >= _JSONABLE_MAX_DEPTH:
        return str(value)
    marker = id(value)
    if marker in _seen:
        return str(value)
    _seen.add(marker)
    try:
        if isinstance(value, dict):
            return {str(k): _jsonable(v, _seen, _depth + 1) for k, v in value.items()}
        if isinstance(value, (list, tuple, set)):
            return [_jsonable(v, _seen, _depth + 1) for v in value]
        for attr in ("model_dump", "to_dict"):
            func = getattr(value, attr, None)
            if callable(func):
                try:
                    return _jsonable(func(), _seen, _depth + 1)
                except Exception:
                    pass
        if hasattr(value, "__dict__"):
            try:
                return _jsonable(vars(value), _seen, _depth + 1)
            except Exception:
                pass
        return str(value)
    finally:
        _seen.discard(marker)


def run_id() -> str:
    """Process-wide server run id, created on first use."""
    global _run_id
    if _run_id is None:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        _run_id = f"{ts}_{uuid.uuid4().hex}"
    return _run_id


def reset_state() -> None:
    """Test helper: forget run id, cached snapshot, workers and readiness."""
    global _run_id, _snapshot, _ready
    _run_id = None
    _snapshot = None
    _ready = False
    _ready_hooks.clear()
    _workers.clear()


def is_ready() -> bool:
    """True once the engine finished loading and /health answers 200."""
    return _ready


def on_ready(callback) -> None:
    """Run callback exactly once when readiness is reached."""
    if _ready:
        try:
            callback()
        except Exception:
            pass
        return
    _ready_hooks.append(callback)


def set_ready(value: bool = True) -> None:
    """Flip readiness; fires pending callbacks once."""
    global _ready
    if _ready == value:
        return
    _ready = value
    if not value:
        return
    pending, _ready_hooks[:] = list(_ready_hooks), []
    for callback in pending:
        try:
            callback()
        except Exception:
            pass


_WILDCARD_HOSTS = ("", "0.0.0.0", "::", "[::]", "*")


def probe_host(host) -> str:
    """Host to poll locally: a wildcard bind must be reached via loopback.

    When vLLM binds a concrete address (``--host 192.0.2.10``) the loopback
    interface is not listening at all, so probing 127.0.0.1 never succeeds and
    readiness would stay False forever (seen on the A5 cross-machine run).
    """
    host = (host or "").strip()
    return "127.0.0.1" if host in _WILDCARD_HOSTS else host


def start_readiness_probe(port: int, timeout: float = 900.0, interval: float = 2.0,
                          host=None) -> None:
    """Background /health poller: readiness means weights loaded and serving."""
    import threading

    def _probe() -> None:
        deadline = time.time() + timeout
        url = f"http://{probe_host(host)}:{int(port)}/health"
        while time.time() < deadline:
            if is_ready():
                return
            try:
                with urllib.request.urlopen(url, timeout=2) as resp:
                    if 200 <= getattr(resp, "status", 0) < 300:
                        set_ready(True)
                        return
            except Exception:
                pass
            time.sleep(interval)

    try:
        threading.Thread(target=_probe, name="bmv-ready-probe", daemon=True).start()
    except Exception:
        pass


def register_self_if_worker() -> None:
    """Worker nodes register with the master only after their engine is ready."""
    try:
        rank = os.environ.get("NODE_RANK") or os.environ.get("RANK")
        if rank is None or int(rank) == 0:
            return
        payload = get_snapshot()
        payload["node_rank"] = int(rank)
        register_to_master(payload)
    except Exception:
        pass


def local_ip() -> str:
    """Best-effort pod/container IP (not the loopback)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        try:
            return socket.gethostbyname(socket.gethostname())
        except Exception:
            return ""


def _base_snapshot() -> dict:
    """Reuse what the auto-hook already collected for this process, if any."""
    try:
        from .capture import serversession

        session = serversession._state.get("session") or {}
        if session:
            return dict(session)
    except Exception:
        pass
    return {}


def _collect() -> dict:
    """Collect the heavy parts (hardware, versions, env) once."""
    snap = _base_snapshot()
    if not snap:
        try:
            from .capture import envinfo, envbaseline, modelinfo, vcsinfo

            host = envinfo.host_summary()
            snap = {
                "hostname": host.get("hostname", ""),
                "host_ip": local_ip(),
                "user": host.get("user", ""),
                "vllm_version": host.get("vllm_version"),
                "vllm_commit": host.get("vllm_commit"),
                "runtime_environment": host.get("runtime_environment"),
                "stack": host.get("stack") or None,
                "gpus": host.get("gpus", []),
                "npus": host.get("npus", []),
                "vcs": vcsinfo.collect_all() or None,
                **envbaseline.capture(),
                "model_config": None,
            }
            try:
                snap["model_config"] = modelinfo.read_config(None)
            except Exception:
                pass
        except Exception:
            snap = {}
    return snap


def init_from_args(args=None) -> dict:
    """Seed the snapshot from vLLM's parsed CLI namespace (endpoint plugin)."""
    global _snapshot
    snap = _snapshot if _snapshot is not None else _collect()
    if args is not None:
        for attr, key in (
            ("model", "model"),
            ("host", "host"),
            ("port", "port"),
            ("served_model_name", "served_model_name"),
            ("tensor_parallel_size", "tensor_parallel_size"),
            ("pipeline_parallel_size", "pipeline_parallel_size"),
            ("data_parallel_size", "data_parallel_size"),
            ("enable_expert_parallel", "enable_expert_parallel"),
            ("kv_transfer_config", "kv_transfer_config"),
        ):
            try:
                value = getattr(args, attr, None)
                if value is not None and key not in snap:
                    snap[key] = _jsonable(value)
            except Exception:
                pass
    _snapshot = snap
    return snap


def get_snapshot() -> dict:
    """Full snapshot served at ``GET /_perf_meta`` (cached)."""
    global _snapshot
    snap = _snapshot if _snapshot is not None else _collect()
    out = _jsonable(dict(snap))
    out.setdefault("schema_version", 1)
    out["type"] = "perf_meta"
    out["run_id"] = run_id()
    out.setdefault("pid", os.getpid())
    from .capture.envpolicy import launch_argv
    out["argv"] = launch_argv(out.get("argv", __import__("sys").argv))
    out.setdefault("started_at", _now_iso())
    out.setdefault("started_epoch", time.time())
    out.setdefault("role", _role_from_snapshot(snap))
    out["ready"] = _ready
    out["workers"] = list(_workers.values())
    out["topology_mode"] = topology_mode(out)
    _snapshot = out
    return out


def _role_from_snapshot(snap: dict) -> str | None:
    role = snap.get("role")
    if role:
        return role
    cfg = snap.get("kv_transfer_config")
    if isinstance(cfg, dict):
        kv = str(cfg.get("kv_role") or "")
        if "producer" in kv:
            return "prefill"
        if "consumer" in kv:
            return "decode"
    return None


def topology_mode(meta: dict) -> str:
    """single | multi_node | pd_disaggregated."""
    role = meta.get("role")
    if role in ("prefill", "decode"):
        return "pd_disaggregated"
    workers = meta.get("workers") or []
    if len(workers) > 1 or (workers and meta.get("data_parallel_size", 1) not in (None, 1)):
        return "multi_node"
    return "single"


def register_worker(payload: dict) -> None:
    """Register one worker node's snapshot (multi-node / torchrun)."""
    if not isinstance(payload, dict):
        return
    key = str(payload.get("node_rank", payload.get("rank", len(_workers))))
    payload.setdefault("registered_at", _now_iso())
    _workers[key] = payload


def workers() -> dict:
    return dict(_workers)


# ------------------------------------------------------------------ client


def _endpoint(base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if not base:
        return ""
    if "://" not in base:
        base = "http://" + base
    return base + ENDPOINT_PATH


def fetch(base_url: str, timeout: float = _TIMEOUT) -> dict | None:
    """GET /_perf_meta from a server; None when unavailable (older builds)."""
    url = _endpoint(base_url)
    if not url:
        return None
    try:
        headers = {"Accept": "application/json"}
        token = auth_token()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def fetch_many(base_urls, timeout: float = _TIMEOUT) -> list:
    """Fan out to several instances (PD prefill/decode) and collect snapshots."""
    out = []
    for base in base_urls or []:
        meta = fetch(base, timeout=timeout)
        if meta:
            out.append(meta)
    return out


def run_id_of(meta) -> str:
    return str((meta or {}).get("run_id") or "")


def instance_summary(meta: dict) -> dict:
    from .capture.envpolicy import instance_launch

    from .capture.envinfo import legacy_environment

    return {**summarize(meta), **instance_launch(meta),
            "runtime_environment": meta.get("runtime_environment") or legacy_environment(meta)}


def summarize(meta: dict | None) -> dict | None:
    """Compact view stored in the run record (full snapshot goes to JSONL)."""
    if not meta:
        return None
    kv = _jsonable(meta.get("kv_transfer_config") or {})
    if not isinstance(kv, dict):
        kv = {}
    return {
        "run_id": meta.get("run_id"),
        "cluster_run_id": cluster_run_id(meta),
        "topology_mode": meta.get("topology_mode"),
        "role": meta.get("role"),
        # Readiness must survive summarisation: the platform uses it to tell a
        # fully-serving PD pair from a half-started one.
        "ready": meta.get("ready"),
        "model": meta.get("model"),
        "served_model_name": meta.get("served_model_name"),
        "host": meta.get("host"),
        "host_ip": meta.get("host_ip"),
        "port": meta.get("port"),
        "pid": meta.get("pid"),
        "node_rank": meta.get("node_rank"),
        # Parallelism + KV role are what make P and D instances distinguishable.
        "tensor_parallel_size": meta.get("tensor_parallel_size"),
        "pipeline_parallel_size": meta.get("pipeline_parallel_size"),
        "data_parallel_size": meta.get("data_parallel_size"),
        "kv_connector": kv.get("kv_connector"),
        "kv_role": kv.get("kv_role"),
        "kv_port": kv.get("kv_port"),
        "vllm_version": meta.get("vllm_version"),
        "vllm_commit": meta.get("vllm_commit"),
        "stack": meta.get("stack"),
        "npu_count": len(meta.get("npus") or []),
        "gpu_count": len(meta.get("gpus") or []),
        "workers": meta["workers"] if isinstance(meta.get("workers"), int) else len(meta.get("workers") or []),
        "started_at": meta.get("started_at"),
    }


# ------------------------------------------------- decisions (2026-12-02)

_AUTH_TOKEN_ENV = "VLLM_PERF_TOKEN"
_DISABLE_ENV = "VLLM_PERF_TRACKER_DISABLE"
_PD_ENDPOINTS_ENV = "VLLM_PERF_PD_ENDPOINTS"
_MASTER_PORT_ENV = "VLLM_PERF_MASTER_PORT"


def disabled() -> bool:
    """Global escape hatch: VLLM_PERF_TRACKER_DISABLE=1."""
    return os.environ.get(_DISABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def auth_token() -> str:
    """Token required by /_perf_meta (empty = open)."""
    return os.environ.get(_AUTH_TOKEN_ENV, "").strip()


def check_auth(header_value: str | None) -> bool:
    """Accept Bearer <token> / raw token when a token is configured."""
    expected = auth_token()
    if not expected:
        return True
    if not header_value:
        return False
    value = str(header_value).strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value == expected


def cluster_run_id(meta: dict | None = None) -> str:
    """Deterministic aggregate fingerprint for multi-node / PD deployments."""
    meta = meta or {}
    run = meta.get("run_id")
    if run:
        return str(run)
    members = [str(m.get("run_id")) for m in (meta.get("instances") or []) if m.get("run_id")]
    if members:
        return "pd:" + "+".join(members)
    return run_id()


def pd_endpoints() -> list:
    """Explicit P/D endpoints for the client-side fan-out (VLLM_PERF_PD_ENDPOINTS)."""
    raw = os.environ.get(_PD_ENDPOINTS_ENV, "")
    return [u.strip() for u in raw.replace(";", ",").split(",") if u.strip()]


def master_port() -> int:
    """VLLM_PERF_MASTER_PORT -> --port in argv -> 8000."""
    env = os.environ.get(_MASTER_PORT_ENV, "").strip()
    if env.isdigit():
        return int(env)
    argv = list(getattr(__import__("sys"), "argv", []))
    for i, item in enumerate(argv):
        if item == "--port" and i + 1 < len(argv) and str(argv[i + 1]).isdigit():
            return int(argv[i + 1])
        if isinstance(item, str) and item.startswith("--port="):
            value = item.split("=", 1)[1]
            if value.isdigit():
                return int(value)
    return 8000


def _post_json(url: str, payload: dict, timeout: float = 2.0) -> bool:
    import urllib.request

    headers = {"Content-Type": "application/json"}
    token = auth_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def register_to_master(payload: dict, host: str | None = None) -> None:
    """Async, non-blocking worker registration with exponential backoff.

    Never raises and never blocks vLLM startup: failures only log a warning.
    """
    import threading

    target_host = host or os.environ.get("MASTER_ADDR") or "127.0.0.1"
    url = f"http://{target_host}:{master_port()}{REGISTER_PATH}"

    def _worker() -> None:
        delay = 1.0
        for attempt in range(5):
            if _post_json(url, payload):
                return
            if attempt == 4:
                break
            time.sleep(delay)
            delay *= 2
        try:
            import logging

            logging.getLogger(__name__).warning(
                "[bmv] worker registration to %s failed after retries", url
            )
        except Exception:
            pass

    try:
        threading.Thread(target=_worker, name="bmv-register-worker", daemon=True).start()
    except Exception:
        pass
