"""Interruption handling: pending start-markers, exit-status tracking, signals.

Three interruption tiers (see README):

1. soft interrupt (Ctrl+C / unhandled exception / SIGTERM):
   ``sys.excepthook`` records the reason, the atexit hook writes a
   ``status=interrupted`` record.
2. hard kill (SIGKILL / power loss): the pending start-marker survives;
   the store lazily reconciles orphans into ``status=aborted`` records.
3. quality issues: a result file exists but ``failed > 0`` or
   ``completed < num_prompts`` -> ``status=partial``.
"""
from __future__ import annotations

import os
import signal
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from .. import config
from .envpolicy import launch_argv

STATUS_OK = "ok"
STATUS_PARTIAL = "partial"
STATUS_INTERRUPTED = "interrupted"
STATUS_ABORTED = "aborted"
STATUS_NO_RESULT = "no_result"

# Process-local state, populated by install().
_state: dict = {}


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def install(tool: str, argv) -> None:
    """Called by autohook for detected bench processes, before main() runs."""
    marker_id = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"
    # pre-parse the benchmark target: survives Ctrl+C (no result file -> no
    # config preamble), so interrupted runs still group into the right series
    try:
        from . import detector

        target = detector.bench_target(argv)
    except Exception:
        target = None
    _state.update(
        tool=tool,
        argv=launch_argv(argv),
        marker_id=marker_id,
        started_epoch=time.time(),
        started_at=_now_iso(),
        error=None,
        signal=None,
        target=target,
    )
    try:
        import socket

        _state["hostname"] = socket.gethostname()
    except Exception:
        _state["hostname"] = ""
    _state["pid"] = os.getpid()

    _write_marker()
    _install_excepthook()
    _install_sigterm_handler()


def _marker_path() -> Path | None:
    mid = _state.get("marker_id")
    if not mid:
        return None
    return config.pending_dir() / f"{mid}.json"


def _write_marker() -> None:
    path = _marker_path()
    if path is None:
        return
    try:
        config.atomic_write_json(
            path,
            {
                "schema_version": 1,
                "type": "bench_marker",
                "id": _state["marker_id"],
                "tool": _state.get("tool"),
                "argv": _state.get("argv"),
                "pid": _state.get("pid"),
                "hostname": _state.get("hostname"),
                "started_at": _state.get("started_at"),
                "started_epoch": _state.get("started_epoch"),
            },
        )
    except Exception:
        # unwritable BMV_HOME (e.g. read-only) must never break the benchmark
        _state.pop("marker_id", None)


def _install_excepthook() -> None:
    prev = sys.excepthook

    def hook(tp, val, tb):
        try:
            _state["error"] = {
                "type": getattr(tp, "__name__", str(tp)),
                "message": str(val)[:300],
            }
            if getattr(tp, "__name__", "") == "KeyboardInterrupt":
                _state["signal"] = "SIGINT"
        except Exception:
            pass
        prev(tp, val, tb)

    sys.excepthook = hook


def _install_sigterm_handler() -> None:
    """Convert SIGTERM into SystemExit(143) so the atexit hook still runs.

    Chains to any previously installed handler. Default SIGTERM behaviour
    (immediate death, no atexit) would lose the capture.
    """
    try:
        prev = signal.getsignal(signal.SIGTERM)

        def handler(signum, frame):
            _state["signal"] = "SIGTERM"
            try:
                if callable(prev) and prev not in (signal.SIG_DFL, signal.SIG_IGN):
                    prev(signum, frame)
            except Exception:
                pass
            sys.exit(143)

        signal.signal(signal.SIGTERM, handler)
    except Exception:
        # not main thread / not supported: rely on marker reconciliation
        pass


def record_exit_status() -> None:
    """Fill ended_at / duration / exit info into state (called from atexit)."""
    _state["ended_at"] = _now_iso()
    _state["ended_epoch"] = time.time()
    _state["duration"] = round(_state.get("ended_epoch", 0) - _state.get("started_epoch", 0), 3)


def delete_marker() -> None:
    path = _marker_path()
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


def note(key: str, value) -> None:
    """Record extra process-local state (e.g. the server run id baseline)."""
    _state[key] = value


def state() -> dict:
    return dict(_state)


def pid_alive(hostname: str, pid) -> bool:
    """Best-effort liveness check; only meaningful for local PIDs."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
            if h:
                kernel32.CloseHandle(h)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def find_orphan_markers(hostname: str | None = None, stale_hours: float | None = None) -> list:
    """Pending markers whose process is gone (hard-killed bench runs)."""
    import socket

    if hostname is None:
        try:
            hostname = socket.gethostname()
        except Exception:
            hostname = ""
    cutoff = time.time() - (stale_hours if stale_hours is not None else config.stale_hours())

    orphans = []
    pdir = config.pending_dir()
    try:
        entries = list(pdir.glob("*.json"))
    except Exception:
        return []
    for path in entries:
        try:
            marker = config.read_json(path)
        except Exception:
            # unreadable marker: treat by age only
            try:
                if path.stat().st_mtime < cutoff:
                    orphans.append((path, None))
            except OSError:
                pass
            continue
        local = marker.get("hostname") == hostname
        if local and not pid_alive(marker.get("hostname", ""), marker.get("pid")):
            orphans.append((path, marker))
        elif path.stat().st_mtime < cutoff:
            # remote-host marker (or local pid check undecidable): age wins
            orphans.append((path, marker))
    return orphans
