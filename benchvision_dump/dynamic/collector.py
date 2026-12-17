"""Short-lived Python sampler; the benchmark process owns the STOP file."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.request import build_opener
import uuid

from ..discovery import _NoRedirect
from . import quality
from .metrics import dumps, parse, stamp, write
from .workers import log_windows, finish_logs

CLOCK = uuid.uuid4().hex


def validate(config):
    if config.get("template_only") or not config.get("targets") or not config.get("run_id"):
        raise ValueError("请指定有效的采集目标")
    interval = config.setdefault("interval_ms", 1000)
    if not 0 < config.setdefault("timeout_ms", 1000) <= interval <= 60000:
        raise ValueError("需要 0 < timeout_ms ≤ interval_ms ≤ 60000")
    if not interval < config["duration_ms"] < math.inf:
        raise ValueError("采集总时长必须大于采样间隔")
    seen = set()
    for t in config["targets"]:
        name = t["target_id"]
        u = urlsplit(t["url"])
        ids = list(map(str, t["engine_ids"]))
        if (not re.fullmatch(r"[a-zA-Z0-9_-]+", name) or name in seen
                or t["role"] not in ("P", "D") or not t["instance_id"]
                or not ids or len(set(ids)) != len(ids)):
            raise ValueError("采集目标或 Engine 配置无效")
        if not u.hostname or u.scheme not in ("http", "https") or u.username is not None:
            raise ValueError("请使用不含凭证的 HTTP 或 HTTPS 指标地址")
        t["engine_ids"] = ids
        seen.add(name)


def mark():
    return dict(clock_id=CLOCK, monotonic_ms=time.monotonic_ns()/1e6, wall=stamp(time.time()))


def fetch(target, config, kind, scheduled=None, origin=0):
    begin = mark()
    code = error = raw = None
    rows, errors = [], []
    try:
        with build_opener(_NoRedirect).open(target["url"], timeout=config["timeout_ms"]/1000) as res:
            code = res.status
            body = res.read(8*1024*1024+1)
            if len(body) > 8*1024*1024:
                raise ValueError("metrics response exceeds 8 MiB")
            raw = body.decode("utf-8", errors="replace")
        rows, errors = parse(raw)
    except Exception as exc:
        code = getattr(exc, "code", code)
        error = type(exc).__name__
    end = mark()
    item = {k: target[k] for k in ("target_id", "role", "instance_id", "engine_ids", "url")}
    item.update(run_id=config["run_id"], schema_version="2.0", clock=dict(start=begin, end=end),
                fetch_start=begin["wall"], fetch_end=end["wall"], scheduled_at=scheduled or begin["wall"],
                duration_ms=end["monotonic_ms"]-begin["monotonic_ms"], http_status=code,
                status="fetch_failure" if error else "parse_failure" if errors else "observed",
                error=error, raw_text=raw, parse_errors=errors)
    if kind == "sample":
        item.update(monotonic_start_ms=begin["monotonic_ms"]-origin,
                    monotonic_end_ms=end["monotonic_ms"]-origin)
    else:
        item["kind"] = kind
    return item, rows


def snapshot(pool, config, folder, kind):
    items = list(pool.map(partial(fetch, config=config, kind=kind), config["targets"]))
    for record, _ in items:
        directory = folder / record["target_id"]
        directory.mkdir(parents=True, exist_ok=True)
        write(directory / (kind+".json"), record)
    return items


def collect(config, dest, pool, metrics, parent_pid):
    targets = config["targets"]
    interval = config["interval_ms"]
    origin = time.monotonic_ns()/1e6
    wall = time.time_ns()//1_000_000
    stop = threading.Event()
    ready = [threading.Event() for _ in targets]

    def sample(target, available):
        slot = 0
        path = metrics / target["target_id"] / "samples.jsonl"
        with path.open("x", encoding="utf-8") as output:
            while slot*interval < config["duration_ms"]:
                delay = (origin + slot*interval - time.monotonic_ns()/1e6)/1000
                if stop.wait(max(0, delay)) or (dest/"STOP").exists():
                    return
                record, _ = fetch(target, config, "sample", stamp((wall+slot*interval)/1000), origin)
                following = max(slot+1, int(record["monotonic_end_ms"]//interval)+1)
                record["skipped_scheduled_points"] = following-slot-1
                output.write(dumps(record)+"\n")
                output.flush()
                if record["status"] == "observed":
                    available.set()
                slot = following
            stop.wait(max(0, (origin+config["duration_ms"])/1000-time.monotonic()))

    jobs = [pool.submit(sample, t, event) for t, event in zip(targets, ready)]
    started = False
    try:
        while True:
            if parent_pid is not None and os.getppid() != parent_pid:
                return "parent_exited"
            if (dest/"STOP").exists():
                return "stop_file"
            elapsed = time.monotonic_ns()/1e6-origin
            if not started and all(e.is_set() for e in ready):
                write(dest/"SESSION_READY.json", dict(run_id=config["run_id"], at=stamp(time.time()),
                                                      targets=[t["target_id"] for t in targets]))
                started = True
            if not started and elapsed > config.get("first_sample_timeout_ms", max(5000, 3*interval)):
                raise RuntimeError("First sample timeout")
            if any(j.done() for j in jobs) or elapsed >= config["duration_ms"]:
                return "duration_backstop_or_external_abort"
            stop.wait(0.05)
    finally:
        stop.set()
        for job in jobs:
            job.result()


def run(config, dest, parent_pid=None):
    from .analysis import analyze
    validate(config)
    dest.mkdir(mode=0o700)
    write(dest/"capture-config.json", config)
    rid = config["run_id"]
    metrics = dest/"raw/metrics"
    requirements = config.get("requirements", {})
    targets = config["targets"]
    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        before = quality.identities(config)
        write(dest/"identity_before.json", before)
        initial = snapshot(pool, config, metrics, "before")
        checks = [check for t, (r, rows), ident in zip(targets, initial, before)
                  for check in quality.assess(t, r, rows, ident["identity"], requirements)]
        blockers = [c for c in checks if c["required"] and c["status"] not in quality.AVAILABLE]
        write(dest/"preflight.json", dict(run_id=rid, checks=checks, blockers=blockers,
              status="blocked_no_workload" if blockers else "ready_pending_activity_validation"))
        if blockers:
            write(dest/"capture-result.json", dict(run_id=rid,
                  status="preflight_blocked_no_workload", blockers=blockers))
            raise ValueError(dumps(blockers))
        windows = log_windows(config)
        reason = collect(config, dest, pool, metrics, parent_pid)
        snapshot(pool, config, metrics, "after")
        after = quality.identities(config)
        write(dest/"identity_after.json", after)
        logs = finish_logs(windows, dest/"raw/worker_logs", rid)
    coverage, gaps = analyze(config, dest, before, after, logs)
    coverage.update(stop_reason=reason, pending_activity_checks=[
                    c for c in checks if c["status"] == "available_pending_activity"])
    write(dest/"analysis/coverage.json", coverage)
    status = "captured_with_observability_gaps" if gaps or reason != "stop_file" else "capture_complete"
    write(dest/"capture-result.json", dict(run_id=rid, status=status, stop_reason=reason,
                                           coverage="analysis/coverage.json", service_changes=[]))
    files = []
    for path in sorted(dest.rglob("*")):
        if path.is_file():
            sha = hashlib.sha256()
            with path.open("rb") as f:
                for chunk in iter(lambda: f.read(1024*1024), b""):
                    sha.update(chunk)
            files.append(dict(path=path.relative_to(dest).as_posix(),
                         bytes=path.stat().st_size, sha256=sha.hexdigest()))
    write(dest/"capture-manifest.json", dict(run_id=rid, version="capture.v1", status=status, files=files))
    print(status)


if __name__ == "__main__":
    source = Path(sys.argv[1])
    cfg = json.loads(source.read_text(encoding="utf-8"))
    run(cfg, source.parent/"capture", int(sys.argv[2]))
