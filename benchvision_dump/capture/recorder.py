"""Assemble and persist the run record (one JSON per benchmark run)."""
from __future__ import annotations

import shlex
import re
import uuid
from datetime import datetime

from . import envbaseline
from .. import config, perfmeta
from . import envinfo, envpolicy, runstate

SCHEMA_VERSION = 2

# Keys of the benchmark-config preamble that vLLM embeds in the result JSON.
CONFIG_KEYS = (
    "date", "endpoint_type", "backend", "label", "model_id", "tokenizer_id",
    "num_prompts", "request_rate", "burstiness", "max_concurrency",
    "ramp_up_strategy", "ramp_up_start_rps", "ramp_up_end_rps",
    "dataset_name", "dataset_path", "input_len", "output_len",
    "random_input_len", "random_output_len", "random_range_ratio",
    "sharegpt_input_len", "sharegpt_output_len", "custom_output_len",
    "seed", "temperature", "top_p", "metric_percentiles", "percentile_metrics",
    "goodput_slo", "served_model_name", "endpoint",
)

_METRIC_KEY_RE = re.compile(
    r"^(mean|median|std|p\d+(?:\.\d+)?)_(ttft|tpot|itl|e2el)_(ms|s)$"
)

REQUEST_ARRAYS = ("input_lens", "output_lens", "ttfts", "latencies", "queue_times",
                  "request_start_times", "request_end_times", "tpots", "itls")
_MAX_LIST = 64          # longer arrays (e.g. --save-detailed ttfts) are dropped
_MAX_STR = 400          # truncate oversized strings (generated_texts etc.)


def split_result(result: dict) -> tuple:
    """Split a raw vLLM result dict into (config, metrics, extra)."""
    conf: dict = {}
    metrics: dict = {}
    extra: dict = {}
    if not isinstance(result, dict):
        return conf, metrics, extra
    for key, val in result.items():
        if key in CONFIG_KEYS and not isinstance(val, (list, dict)):
            conf[key] = val
        elif key in REQUEST_ARRAYS and isinstance(val, list):
            extra[key] = val
        elif isinstance(val, bool) or isinstance(val, (int, float)):
            if key in CONFIG_KEYS:
                conf[key] = val
            else:
                metrics[key] = val
        elif isinstance(val, str) and _METRIC_KEY_RE.match(key):
            try:
                metrics[key] = float(val)
            except ValueError:
                extra[key] = val
        else:
            if isinstance(val, str) and len(val) > _MAX_STR:
                val = val[:_MAX_STR] + "…"
            if isinstance(val, list) and len(val) > _MAX_LIST:
                metrics.setdefault("_dropped", {})[key] = f"<list len={len(val)}>"
                continue
            extra[key] = val
    return conf, metrics, extra


def _trim_metrics(metrics: dict) -> dict:
    out = dict(metrics)
    for key, val in list(out.items()):
        if isinstance(val, list) and len(val) > _MAX_LIST:
            out.pop(key)
            out.setdefault("_dropped", {})[key] = f"<list len={len(val)}>"
    return out


def decide_status(metrics: dict | None, error: dict | None) -> str:
    """ok / partial / interrupted / no_result (aborted is set by reconciliation)."""
    if not metrics:
        return runstate.STATUS_INTERRUPTED if error else runstate.STATUS_NO_RESULT
    failed = metrics.get("failed") or 0
    return runstate.STATUS_OK if not failed else runstate.STATUS_PARTIAL


def _topology_mode(perf_meta: dict | None) -> str:
    """single | multi_node | pd_disaggregated."""
    if perf_meta:
        mode = perf_meta.get("topology_mode")
        if mode:
            return mode
        if perf_meta.get("role") in ("prefill", "decode", "pd_aggregate"):
            return "pd_disaggregated"
    return "single"


def _drift(run_state: dict, perf_meta: dict | None) -> dict | None:
    """Detect a server restart between bench start and bench end."""
    start = (run_state or {}).get("server_run_id_start")
    end = (perf_meta or {}).get("run_id")
    if not start or not end:
        return None
    return {"start_run_id": start, "end_run_id": end, "restarted": start != end}


def _validity(run_state: dict, perf_meta: dict | None) -> str:
    """ok | restarted — restarted records are kept but filtered by the platform."""
    drift = _drift(run_state, perf_meta)
    if drift and drift.get("restarted"):
        return "restarted"
    return "ok"


def build_record(
    tool: str,
    argv: list,
    result_path,
    result_obj,
    result_kind: str | None,
    target: dict,
    server: dict | None,
    run_state: dict,
    env: dict,
    injected: bool = False,
    source: str = "auto",
    perf_meta: dict | None = None,
) -> dict:
    conf, metrics, extra = split_result(result_obj) if result_obj else ({}, None, {})
    if not result_obj:
        # no result file (interrupted / no_result): fall back to the
        # argv-parsed target so the run still groups into the right series
        target = run_state.get("target") or {}
        conf = {
            k: v for k, v in {
                "model_id": target.get("model"),
                "label": target.get("label"),
                "num_prompts": target.get("num_prompts"),
                "request_rate": target.get("request_rate"),
                "dataset_name": target.get("dataset_name"),
                "dataset_path": target.get("dataset_path"),
            }.items() if v is not None
        }
    status = decide_status(metrics, run_state.get("error"))

    # quality check: completed < num_prompts means degraded run
    if metrics and status == runstate.STATUS_OK:
        completed = metrics.get("completed")
        num_prompts = conf.get("num_prompts")
        try:
            if completed is not None and num_prompts is not None and int(completed) < int(num_prompts):
                status = runstate.STATUS_PARTIAL
        except (TypeError, ValueError):
            pass

    now = datetime.now().astimezone()
    rid = f"{now.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"

    server_launch = envpolicy.instance_launch(server or {})
    server_field = {
        "base_url": target.get("base_url"),
        "source": (server or {}).get("source"),
        "info": (server or {}).get("info") or {},
        **server_launch,
        "session_id": None,
    }
    # Deterministic association: the run carries the server's own run_id, so
    # the platform no longer has to guess by port/host/time.
    if perf_meta:
        server_field["run_id"] = perf_meta.get("run_id")
        server_field["cluster_run_id"] = perfmeta.cluster_run_id(perf_meta)
        # Every member process id is kept: PD / multi-node deployments have more
        # than one, and the platform matches on any of them.
        run_ids = [perf_meta.get("run_id")]
        run_ids += [m.get("run_id") for m in (perf_meta.get("instances") or [])]
        server_field["run_ids"] = [r for r in run_ids if r]
        server_field["meta"] = perfmeta.summarize(perf_meta)
        if perf_meta.get("instances"):
            server_field["instances"] = [
                perfmeta.instance_summary(m) if "argv" in m else {**m, **envpolicy.instance_launch(m)}
                for m in perf_meta["instances"]
            ]

        elif _topology_mode(perf_meta) not in ("prefill_only", "decode_only", "pd_disaggregated"):
            # A direct endpoint reports its own process, without an instances wrapper.
            server_field["instances"] = [perfmeta.instance_summary(perf_meta)]

    bench_argv = envpolicy.launch_argv(run_state.get("argv") or argv)
    record = {
        "schema_version": SCHEMA_VERSION,
        "type": "bench_run",
        "id": rid,
        "captured_at": now.isoformat(timespec="seconds"),
        "source": source,
        "tool": tool,
        "result_kind": result_kind,
        "result_file": str(result_path) if result_path else None,
        "injected_save": injected,
        "status": status,
        "error": run_state.get("error"),
        "signal": run_state.get("signal"),
        "pid": run_state.get("pid"),
        "hostname": run_state.get("hostname") or env.get("hostname", ""),
        "started_at": run_state.get("started_at"),
        "ended_at": run_state.get("ended_at"),
        "duration": run_state.get("duration"),
        "argv": bench_argv,
        "benchmark_command": shlex.join(bench_argv),
        "config": {**conf, "extra": extra} if extra else conf,
        "metrics": _trim_metrics(metrics) if metrics else None,
        "env": env,
        "server": server_field,
        "topology_mode": _topology_mode(perf_meta),
        "drift": _drift(run_state, perf_meta),
        "validity": _validity(run_state, perf_meta),
        "notes": "",
        "tags": [],
    }
    return record


def pd_archive(record: dict) -> dict:
    """Serialize an admitted run once per benchmark and once per service instance."""
    fields = ("type", "source", "id", "topology_mode", "captured_at", "started_at",
              "ended_at", "duration", "status", "validity", "argv", "metrics")
    archive = {key: record[key] for key in fields}
    archive["schema_version"] = 3
    for key in ("error", "signal", "drift"):
        if record.get(key) is not None:
            archive[key] = record[key]
    # Keep per-request measurements as well as the scalar aggregates.
    extra = record["config"].get("extra", {})
    archive["metrics"] = dict(record["metrics"])
    archive["config"] = {k:v for k,v in record["config"].items() if k in CONFIG_KEYS}
    for key in REQUEST_ARRAYS + ("request_goodput",):
        if extra.get(key) is not None:
            archive["metrics"][key] = extra[key]
    member_fields = ("role", "run_id", "host_ip", "port", "launch_argv", "env_snapshot", "env_baseline_id", "env_delta", "launch_env")
    server = record["server"]
    archive["server"] = {
        "cluster_run_id": server["cluster_run_id"],
        "instances": [{key: item[key] for key in member_fields if key in item}
                      for item in map(envbaseline.compact, server["instances"])],
    }
    profiles = []

    def reference(meta):
        profile = meta.get("runtime_environment") or envinfo.legacy_environment(meta)
        if profile not in profiles:
            profiles.append(profile)
        return profiles.index(profile)

    archive["benchmark_environment_ref"] = reference(record["env"])
    for member, stored in zip(server["instances"], archive["server"]["instances"]):
        stored["environment_ref"] = reference(member)
    archive["environments"] = profiles
    return archive


def save(record: dict):
    path = config.runs_dir() / f"{record['id']}.json"
    config.atomic_write_json(path, record)
    return path
