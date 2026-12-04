"""Minimal reconciliation for bvd reconcile (no Store dependency)."""
from __future__ import annotations

from datetime import datetime

from . import config
from .capture import runstate


def reconcile() -> int:
    count = 0
    for path, marker in runstate.find_orphan_markers():
        try:
            if marker is None:
                marker = {"id": path.stem, "argv": [], "tool": "unknown"}
            conf = {}
            try:
                from .capture import detector
                t = detector.bench_target(marker.get("argv") or [])
                conf = {k: v for k, v in {
                    "model_id": t.get("model"), "label": t.get("label"),
                    "num_prompts": t.get("num_prompts"),
                    "request_rate": t.get("request_rate"),
                }.items() if v is not None}
            except Exception:
                pass
            record = {
                "schema_version": 1, "type": "bench_run",
                "id": marker.get("id") or path.stem,
                "captured_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "source": "auto", "tool": marker.get("tool") or "unknown",
                "status": runstate.STATUS_ABORTED,
                "error": {"type": "aborted", "message": "进程被硬杀或丢失"},
                "argv": marker.get("argv") or [], "config": conf, "metrics": None,
                "env": {"hostname": marker.get("hostname") or ""},
                "server": {"base_url": None, "source": None, "info": {},
                           "env_snapshot": None, "launch_argv": None, "session_id": None},
                "notes": "", "tags": ["aborted"],
            }
            config.atomic_write_json(config.home_dir() / "diagnostics" / "aborted" / f"{record['id']}.json", record)
            path.unlink(missing_ok=True)
            count += 1
        except Exception:
            continue
    return count
