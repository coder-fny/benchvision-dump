"""Server-side session capture: record `vllm serve` launches.

The auto-hook runs inside the API-server process, so at startup we can
record the exact launch argv and the server-process environment (the only
reliable source of VLLM_*/NCCL_*/CUDA* settings, including values exported
by launch scripts). The web layer later joins benchmark runs to sessions
by port + time window + model.

By default the hook enables VLLM_SERVER_DEV_MODE on the server, which
exposes /server_info for client-side introspection. Set BMV_SERVER_DEV_MODE=0
to opt out.
"""
from __future__ import annotations

import os
import socket
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import envbaseline
from .. import config
from . import detector, envinfo, envpolicy, modelinfo

_state: dict = {}


def _get_pod_ip() -> str:
    """Get the pod's primary IP address for cross-pod matching."""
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


def _server_run_id() -> str:
    try:
        from .. import perfmeta

        return perfmeta.run_id()
    except Exception:
        return ""


def start(argv, target: dict) -> None:
    sid = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"
    host_info = {}
    try:
        host_info = envinfo.host_summary()
    except Exception:
        pass

    try:
        from . import vcsinfo

        vcs = vcsinfo.collect_all()
    except Exception:
        vcs = {}

    # Read the model's config.json for canonical model identification.
    model_config = None
    try:
        model_config = modelinfo.read_config(target.get("model"))
    except Exception:
        pass

    session = {
        "schema_version": 1,
        "type": "server_session",
        "id": sid,
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "started_epoch": time.time(),
        "ended_at": None,
        "pid": os.getpid(),
        "hostname": host_info.get("hostname", ""),
        "host_ip": _get_pod_ip(),
        "user": host_info.get("user", ""),
        "host": target.get("host"),
        "port": target.get("port"),
        "model": target.get("model"),
        "model_config": model_config,
        "role": target.get("role"),
        "grpc": target.get("grpc", False),
        "argv": envpolicy.launch_argv(argv),
        "vllm_version": host_info.get("vllm_version"),
        "vllm_commit": host_info.get("vllm_commit"),
        "runtime_environment": host_info.get("runtime_environment"),
        "stack": host_info.get("stack") or None,
        "vcs": vcs or None,
        "gpus": host_info.get("gpus", []),
        "npus": host_info.get("npus", []),
        **envbaseline.capture(),
        # Same id the /_perf_meta endpoint reports: lets the platform join a
        # benchmark run to this session without heuristics.
        "server_run_id": _server_run_id(),
    }
    path = config.servers_dir() / f"{sid}.json"
    # Decision 2026-12-02: nothing is written before the engine is ready.
    # The snapshot lives in memory only; a failed startup (OOM, HCCL, bad
    # args) therefore leaves no record behind.
    _state["path"] = str(path)
    _state["session"] = session
    # Owner pid: vLLM forks engine-core children that inherit this module
    # state; finish() uses this to let only the writing process stamp ended_at.
    _state["pid"] = os.getpid()
    _state["persisted"] = False

    # Explicit opt-in only. Never add shell source to /_perf_meta or the JSON archive.
    script_path = os.environ.get("BMV_OBS_LAUNCH_SCRIPT")

    def _persist_when_ready() -> None:
        """Persist the session once the engine serves."""
        try:
            config.atomic_write_json(path, envbaseline.compact(session))
        except Exception:
            return  # unwritable home: never break the server
        _state["persisted"] = True
        if script_path:
            try:
                from .launch_scripts import snapshot
                snapshot(script_path, config.home_dir()/"launch-scripts"/(sid+".sh"))
            except (OSError, RuntimeError, ValueError) as exc:
                import sys
                print(f"[bvd] 启动脚本未保存（{type(exc).__name__}）", file=sys.stderr)
    try:
        from .. import perfmeta

        perfmeta.start_readiness_probe(
            target.get("port") or 8000, host=target.get("host")
        )
        perfmeta.on_ready(_persist_when_ready)
    except Exception:
        # Without the readiness machinery we cannot prove the server is usable;
        # stay silent rather than write a possibly half-started record.
        pass

    # Enable VLLM_SERVER_DEV_MODE by default so /server_info is readable.
    # Set BMV_SERVER_DEV_MODE=0 to opt out.
    if config.env_flag("BMV_SERVER_DEV_MODE", "1"):
        # must happen before vllm.envs is imported (the .pth hook is early enough)
        os.environ.setdefault("VLLM_SERVER_DEV_MODE", "1")


def finish() -> None:
    """Atexit: stamp ended_at so the session has a lifetime for time-window joins.

    Guarded by pid: vLLM forks engine-core children that inherit this
    module's state; only the process that actually wrote the session may
    stamp its end (otherwise an early-exiting child closes the session
    while the real server is still serving).
    """
    path = _state.get("path")
    session = _state.get("session")
    if not path or not session:
        return
    if not _state.get("persisted"):
        return  # never became ready: nothing was written, nothing to close
    if _state.get("pid") != os.getpid():
        return
    try:
        session["ended_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        session["ended_epoch"] = time.time()
        session["duration_s"] = round(session["ended_epoch"] - session.get("started_epoch", 0), 1)
        config.atomic_write_json(Path(path), envbaseline.compact(session))

    except Exception:
        pass
