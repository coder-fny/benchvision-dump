"""Explicit process identity and service capability checks."""
from __future__ import annotations

import hashlib
import json
import subprocess
import time

from .metrics import GAUGES, number, stamp

ESTIMATES = ("estimated_flops_per_gpu_total", "estimated_read_bytes_per_gpu_total",
             "estimated_write_bytes_per_gpu_total")
SPEC = ("spec_decode_num_drafts_total", "spec_decode_num_draft_tokens_total",
        "spec_decode_num_accepted_tokens_total")
AVAILABLE = {"available", "available_pending_activity", "worker_log_selected"}


def identities(config):
    cache, rows = {}, []
    for target in config["targets"]:
        cmd = target.get("identity_command")
        row = dict(run_id=config["run_id"], target_id=target["target_id"],
                   status="identity_missing", identity=None)
        rows.append(row)
        if not cmd:
            continue
        if not isinstance(cmd, list) or not all(isinstance(x, str) for x in cmd):
            raise ValueError("identity_command 需要参数列表")
        if tuple(cmd) not in cache:
            try:
                raw = subprocess.run(cmd, check=True, timeout=target.get("identity_timeout_ms", 15000)/1000,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL).stdout
                if len(raw) > 2*1024*1024:
                    raise ValueError("identity too large")
                data = json.loads(raw)
                if data.get("schema_version") != "capture.identity.v1":
                    raise ValueError("identity schema")
                cache[tuple(cmd)] = dict(status="observed", captured_at=stamp(time.time()),
                                         source_sha256=hashlib.sha256(raw).hexdigest(), identity=data)
            except (OSError, ValueError, AttributeError, subprocess.SubprocessError) as exc:
                cache[tuple(cmd)] = dict(status="identity_error", error=type(exc).__name__)
        row.update(cache[tuple(cmd)])
    return rows


def continuity(a, b, engines):
    a, b = a or {}, b or {}
    missing, changed = [], []

    def check(key, first, last):
        if first in (None, "") or last in (None, ""):
            missing.append(key)
        elif first != last and str(first) != str(last):
            changed.append(key)

    check("host_boot_id", a.get("host_boot_id"), b.get("host_boot_id"))
    for label in ("exporter", "engine"):
        for engine in (engines if label == "engine" else [None]):
            def process(obj):
                return obj.get("exporter") or {} if engine is None else (obj.get("engines") or {}).get(str(engine)) or {}
            for field in ("pid", "start_ticks"):
                key = ("exporter" if engine is None else f"engine.{engine}") + "." + field
                check(key, process(a).get(field), process(b).get(field))
    for key in ("container_id", "image_id", "container_started_at", "worker_start_ticks"):
        if a.get(key) or b.get(key):
            check(key, a.get(key), b.get(key))
    return dict(status="identity_unverified" if missing else "process_changed" if changed else "verified_at_boundaries",
                verified=not (missing or changed), missing=missing, changed=changed)


def assess(t, record, rows, identity, req):
    checks = []
    role, key = t["role"], t["target_id"]
    actual = identity or {}
    runtime = actual.get("runtime") or {}
    available = "available_pending_activity"
    names = {x["name"][5:] for x in rows if x["name"].startswith("vllm:")}

    def required(feature):
        settings = req.get(feature, {})
        return settings.get("required") and role in settings.get("roles", "PD")

    def add(feature, status, needed=True):
        checks.append(dict(target_id=key, role=role, feature=feature, status=status, required=bool(needed)))

    contract = t.get("startup_contract")
    if contract:
        seen = runtime.get("startup_observation", {})
        ok = (contract.get("planned_status") == "prepared_not_launched"
              and actual.get("image_id") == contract.get("image_id")
              and seen.get("argv_tail") == contract.get("argv_tail")
              and all(seen.get("environment", {}).get(k) == v for k, v in contract.get("environment", {}).items())
              and (not contract.get("logging_config_sha256")
                   or seen.get("logging_config_sha256") == contract["logging_config_sha256"]))
        add("startup_contract", "available" if ok else "runtime_unverified")
    engines = set(map(str, t["engine_ids"]))
    unknown = {r["labels"]["engine"] for r in rows if "engine" in r["labels"]} - engines
    add("metrics", "fetch_or_parse_failure" if record["status"] != "observed" else
        "engine_membership_changed" if unknown else "available")
    for engine in sorted(engines):
        own = [r for r in rows if r["labels"].get("engine") == engine and number(r["value"])]
        valid = all(sum(r["name"] == "vllm:"+field for r in own) == 1 for field in GAUGES)
        add("engine_gauges", "available" if valid else "missing")
        if required("pd_supply"):
            reasons = req["pd_supply"].get("success_finish_reasons", ("stop", "length"))
            valid = any(r["name"] == "vllm:request_success_total" and
                        r["labels"].get("finished_reason") in reasons for r in own)
            add("pd_supply", available if valid else "missing")
    for feature, fields in (("prefix_cache", ("prefix_cache_queries_total", "prefix_cache_hits_total")),
                            ("external_kv", ("external_prefix_cache_queries_total", "external_prefix_cache_hits_total")),
                            ("preemption", ("num_preemptions_total",))):
        status = "missing" if set(fields) - names else available
        settings = [r["labels"].get("enable_prefix_caching")
                    for r in rows if r["name"] == "vllm:cache_config_info"]
        if feature == "prefix_cache" and settings and set(settings) == {"False"} and status == available:
            status = "disabled"
        add(feature, status, required(feature))
    if role == "D" and required("spec_decode"):
        add("spec_decode", "missing" if set(SPEC)-names else available)
        if req.get("acceptance") == "natural":
            spec = runtime.get("speculative_config") or {}
            synthetic = (spec.get("rejection_sample_method") == "synthetic"
                         or {"synthetic_acceptance_length", "synthetic_acceptance_rates"}.intersection(spec))
            add("acceptance", "runtime_unverified" if not spec else "synthetic_configured" if synthetic else "available")
    if required("mfu"):
        enabled = runtime.get("enable_mfu_metrics")
        add("mfu", "missing" if set(ESTIMATES)-names else
            available if enabled is True else "disabled" if enabled is False else "runtime_unverified")
    if role == "D" and required("mooncake"):
        opt = req["mooncake"]
        logs = any(key == item.get("target_id") or key in item.get("engine_map", {}).values()
                   for item in opt.get("logs", []))
        mode = opt.get("mode", "auto")
        native = {"mooncake_xfer_time_seconds_count", "mooncake_bytes_transferred_count"} <= names
        wired = runtime.get("mooncake_stats", {}).get("native_recording")
        if mode == "worker_log" or mode == "auto" and logs and (not native or wired != "verified"):
            add("mooncake", "worker_log_selected" if logs else "worker_log_missing")
        else:
            add("mooncake", available if native and wired != "missing_call_sites" else "missing")
    if req.get("identity", {}).get("required", True) or required("pd_supply"):
        proof = continuity(actual, actual, engines)
        add("identity", "available" if proof["verified"] else proof["status"])
    return checks
