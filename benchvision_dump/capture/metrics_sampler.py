"""Sample vLLM, Mooncake, worker logs and local NPUs during a benchmark."""
from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import socket
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from benchvision_dump import config, perfmeta
from . import DEFAULT_INTERVAL_MS, DEFAULT_TIMEOUT_MS, metric_events, pdinfo
from .metric_values import Series

_LIMIT = 8 * 1024 * 1024
_ROLES = {"prefill": "P", "decode": "D", "P": "P", "D": "D"}


def _origin(url):
    parts = urlsplit(url if "://" in url else "http://" + url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or parts.port == 0):
        raise ValueError("invalid metrics endpoint")
    return parts.scheme + "://" + parts.netloc


def instance_url(node, base):
    host = str(node.get("host_ip") or node.get("host") or "").strip("[]")
    if host in {"localhost", "127.0.0.1", "::1", "::", "0.0.0.0"}:
        host = urlsplit(_origin(base)).hostname
    if not host or not node.get("port"):
        raise ValueError("missing_instance_address")
    return _origin("http://{}:{}".format("[" + host + "]" if ":" in host else host, int(node["port"])))


def discover(base, meta, router=None):
    explicit = perfmeta.pd_endpoints()
    members = (meta or {}).get("instances") or []
    router = router or {}
    targets = []
    if explicit:
        for url in explicit:
            origin = _origin(url)
            match = next((m for m in members if m.get("port") and
                          (m.get("host_ip") or m.get("host")) and instance_url(m, base) == origin), {})
            targets.append(dict(url=origin, role=_ROLES.get(match.get("role"), "unknown")))
    elif router.get("prefill") or router.get("decode"):
        for role in ("prefill", "decode"):
            for m in router.get(role, []):
                targets.append(dict(url=instance_url(m, base), role=_ROLES[role]))
    elif members:
        for m in members:
            targets.append(dict(url=instance_url(m, base), role=_ROLES.get(m.get("role"), "unknown")))
    elif base and not router and (meta or {}).get("role") != "pd_aggregate":
        targets.append(dict(url=_origin(base), role=_ROLES.get((meta or {}).get("role"), "single")))
    if router.get("expected") and any(
            sum(t["role"] == _ROLES[role] for t in targets) != n
            for role, n in router["expected"].items()):
        raise ValueError("router_member_count_mismatch")
    return targets


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _identity(target, lines):
    pid = target.get("pid")
    if pid:
        # Only an explicitly configured local PID, never a PID received over HTTP.
        raw = Path("/proc", str(int(pid)), "stat").read_text()
        return {"pid": int(pid), "start_ticks": int(raw.rsplit(")", 1)[1].split()[19])}
    for line in lines:
        if line.startswith("process_start_time_seconds "):
            start = float(line.split()[1])
            if math.isfinite(start) and start > 0:
                return {"start_unix": start}
    if target.get("check_meta"):
        meta = perfmeta.fetch(target["url"], timeout=0.5) or {}
        if meta.get("run_id"):
            return {"run_id": meta["run_id"], "pid": meta.get("pid"),
                    "role": _ROLES.get(meta.get("role"), "unknown")}
    return None


class Sampler:
    def __init__(self, targets, interval=DEFAULT_INTERVAL_MS / 1000, duration=7200, timeout=DEFAULT_TIMEOUT_MS / 1000, directory=None):
        if not (0.1 <= interval <= 60 and interval < duration <= 86400 and 0 < timeout <= 60):
            raise ValueError("invalid sampling timing")
        self.interval, self.duration, self.timeout = interval, duration, timeout
        self.owner = os.getpid()
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.samples = self.errors = 0
        self.sources = {}
        self.series = {}
        self.events = {}
        self.threads = []
        for i, item in enumerate(targets):
            target = dict(url=item) if isinstance(item, str) else dict(item)
            role = target.get("role", "single")
            role = _ROLES.get(role, role)
            kind = target.get("kind", "vllm")
            key = target.get("target_id", role + str(i))
            if not re.fullmatch(r"[\w.-]{1,80}", key) or key in self.sources:
                raise ValueError("duplicate_or_invalid_target_id")
            target.update(target_id=key, role=role, kind=kind)
            if kind in ("vllm", "mooncake"):
                url = _origin(target["url"])
                if any(s.get("url") == url for s in self.sources.values()):
                    raise ValueError("duplicate_endpoint")
                target["url"] = url
                self.series[key] = Series(kind == "mooncake", target.get("engine_ids", []))
            elif kind == "log":
                try:
                    target["tail"] = metric_events.LogTail(target["path"])
                except (OSError, ValueError):
                    target["tail"] = None
                self.events[key] = {}
            elif kind != "npu":
                raise ValueError("invalid_source_kind")
            self.sources[key] = target
        if not 1 <= len(self.sources) <= 32:
            raise ValueError("expected_1_to_32_targets")
        self.targets = [s["url"] for s in self.sources.values() if "url" in s]
        directory = directory or config.runs_dir() / "metrics"
        directory.mkdir(parents=True, exist_ok=True)
        self.file = tempfile.NamedTemporaryFile(dir=directory, prefix=".sampling-", delete=False)
        self.path = Path(self.file.name)
        self.stream = gzip.GzipFile(filename="", fileobj=self.file, mode="wb", compresslevel=1)
        self.opener = urllib.request.build_opener(_NoRedirect)
        self.ep = {}
        self.until = time.monotonic() + duration
        self.missed = dict.fromkeys(self.sources, 0)
        self.host = socket.gethostname()

    def enable_eplb(self):
        from .eplb import Cursor
        explicit = {t["role"] for t in self.sources.values() if t["kind"] == "log"}
        for key, target in self.sources.items():
            if target["kind"] == "vllm" and target["role"] not in explicit:
                self.ep[key] = Cursor(target["url"], self.opener, self.timeout)
                self.events[key] = {}

    def start(self):
        for key in self.sources:
            thread = threading.Thread(target=self._poll, args=(key,), daemon=True)
            thread.start()
            self.threads.append(thread)

    def _http(self, target):
        req = urllib.request.Request(target["url"] + "/metrics", headers={"Accept": "text/plain"})
        opener = self.opener.open
        with opener(req, timeout=self.timeout) as response:
            payload = response.read(_LIMIT + 1)
        if len(payload) > _LIMIT:
            raise ValueError("response_too_large")
        lines = payload.decode().splitlines()
        stamp = time.monotonic()
        prefixes = ("master_", "segment_", "mooncake_") if target["kind"] == "mooncake" else ("vllm:",)
        raw = [line for line in lines if line.startswith(prefixes)]
        if not raw:
            raise ValueError("no_metrics")
        try:
            identity = _identity(target, lines)
        except (OSError, ValueError, IndexError):
            identity = None
        return raw, stamp, identity

    def _sample(self, key, final=False):
        if key not in self.sources:
            key = next(k for k, t in self.sources.items() if t.get("url") == key)
        target = self.sources[key]
        kind = target["kind"]
        row = dict(timestamp_unix=time.time(), endpoint=target.get("url", self.host),
                   target_id=key, role=target["role"], kind=kind)
        if final:
            row["phase"] = "final"
        try:
            if kind == "npu":
                row.update(metric_events.npu())
            elif kind == "log":
                if not target["tail"]:
                    target["tail"] = metric_events.LogTail(target["path"])
                row.update(target["tail"].read())
            else:
                raw, stamp, identity = self._http(target)
                row["samples"] = raw
                if target.get("check_meta") and row["role"] == "unknown" and identity:
                    row["role"] = target["role"] = identity.get("role", "unknown")
                row.update(self.series[key].update(raw, stamp, identity))
        except Exception as exc:
            row["error"] = str(exc) if type(exc) is ValueError else type(exc).__name__
            if hasattr(exc, "code"):
                row["http_status"] = exc.code
            if key in self.series:
                self.series[key].mark_gap()
        if key in self.ep and (final or not target.get("ep_started")):
            target["ep_started"] = True
            row.update(self.ep[key].read(final))
        with self.lock:
            if self.stream.closed:
                return
            for event in row.get("events", []):
                counts = self.events[key]
                counts[event["kind"]] = counts.get(event["kind"], 0) + 1
            try:
                self.stream.write((json.dumps(row, ensure_ascii=False) + "\n").encode())
            except OSError:
                self.stop_event.set()
                self.errors += 1
                return
            if "error" in row:
                self.errors += 1
            else:
                self.samples += 1

    def final_snapshot(self):
        self.stop()
        self._join()
        if time.monotonic() >= self.until:
            return
        # One slow target must not multiply the exit latency by the number of ranks.
        previous = self.threads
        self.threads = []
        for key, thread in zip(self.sources, previous or [None] * len(self.sources)):
            if thread and thread.is_alive():
                self.errors += 1
                continue
            if not previous:
                self._sample(key, final=True)
                continue
            task = threading.Thread(target=self._sample, args=(key, True), daemon=True)
            task.start()
            self.threads.append(task)
        self._join()

    def _poll(self, key):
        deadline = time.monotonic()
        while not self.stop_event.is_set() and time.monotonic() < self.until:
            self._sample(key)
            deadline += self.interval
            now = time.monotonic()
            if deadline < now:
                skipped = math.floor((now - deadline) / self.interval) + 1
                self.missed[key] += skipped
                if key in self.series:
                    self.series[key].mark_gap()
                deadline += skipped * self.interval
            self.stop_event.wait(min(deadline, self.until) - now)

    def _join(self):
        end = time.monotonic() + max(4.1, self.timeout + 0.6)
        for thread in self.threads:
            thread.join(max(0, end - time.monotonic()))

    def stop(self):
        self.stop_event.set()

    def finish(self, run_id=None):
        if self.owner != os.getpid():
            return None
        self.stop()
        self._join()
        with self.lock:
            try:
                self.stream.close()
                self.file.close()
                if run_id:
                    if Path(run_id).name != run_id:
                        raise ValueError("invalid run id")
                    dest = self.path.with_name(run_id + ".jsonl.gz")
                    self.path.replace(dest)
                    summary = {key: series.summary() for key, series in self.series.items()}
                    return dict(path="metrics/" + dest.name, interval_s=self.interval, timeout_s=self.timeout,
                                endpoints=self.targets, snapshots=self.samples, errors=self.errors,
                                targets=[{k: v for k, v in src.items() if k in ("target_id", "url", "role", "kind")}
                                         for src in self.sources.values()],
                                summary=summary, events=self.events, host=self.host, missed=self.missed,
                                duration_limit_reached=time.monotonic() >= self.until)
            finally:
                self.path.unlink(missing_ok=True)


def start(base_url, meta, *, discover_router=False, directory=None):
    if os.environ.get("BMV_METRICS", "1").strip().lower() in ("0", "off", "false", "no"):
        return None
    filename = os.getenv("BMV_METRICS_CONFIG")
    opts = json.loads(Path(filename).expanduser().read_text()) if filename else {}
    targets = opts.get("targets")
    if targets is None:
        router = None
        if discover_router and base_url and not (
                perfmeta.pd_endpoints() or (meta or {}).get("instances") or (meta or {}).get("role")):
            router = pdinfo.fetch(_origin(base_url), timeout=0.8)
        targets = discover(base_url, meta, router)
        if len(targets) > 32:
            raise ValueError("too_many_targets")
        if discover_router and perfmeta.pd_endpoints():
            for target in targets:
                if target["role"] == "unknown":
                    node = perfmeta.fetch(target["url"], timeout=0.5) or {}
                    target["role"] = _ROLES.get(node.get("role"), "unknown")
        for target in targets:
            target["check_meta"] = bool(opts.get("check_meta", False))
    targets = targets + opts.get("extra_targets", [])
    if not targets:
        return None
    sampler = Sampler(targets, opts.get("interval_ms", DEFAULT_INTERVAL_MS) / 1000,
                      opts.get("duration_ms", 7200000) / 1000,
                      opts.get("timeout_ms", DEFAULT_TIMEOUT_MS) / 1000, directory=directory)
    try:
        if (discover_router or filename) and opts.get("eplb", True):
            sampler.enable_eplb()
        sampler.start()
    except Exception:
        sampler.finish()
        raise
    return sampler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--seconds", type=float, default=15)
    args = parser.parse_args()
    if not 0 < args.seconds <= 86400:
        parser.error("seconds must be in (0, 86400]")
    os.environ["BMV_METRICS_CONFIG"] = args.config
    sampler = start(None, None)
    if not sampler:
        parser.error("no targets or BMV_METRICS disabled")
    rid = uuid.uuid4().hex
    try:
        time.sleep(min(sampler.duration, args.seconds))
    except KeyboardInterrupt:
        pass
    finally:
        sampler.final_snapshot()
        info = sampler.finish(rid)
    out = config.runs_dir() / "metrics" / (rid + ".json")
    config.atomic_write_json(out, dict(info, run_id=rid))
    print(out, info["snapshots"], "snapshots,", info["errors"], "errors")
    if not info["snapshots"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
