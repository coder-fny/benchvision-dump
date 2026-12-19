"""Bounded local log tails and optional Ascend telemetry."""
import math
import os
import re
import stat
import subprocess
from pathlib import Path

from .envinfo import _row_cells

_STEP = re.compile(r'EPLB step:\s*(\d+) for model .*?: avg_tokens=([\d.]+),\s*max_tokens=([\d.]+),\s*balancedness=([\d.]+)')
_HOT = re.compile(r'Expert hotness imbalance, current: mean=([\d.]+) max=([\d.]+),\s*updated: mean=([\d.]+) max=([\d.]+)')
_ASYNC = re.compile(r'Async EPLB rearranged (\d+)/(\d+) layers of .*? in ([\d.]+) s')
_SYNC = re.compile(r'Rearranged experts\s+in ([\d.]+) s')
_SKIP = re.compile(r'\[EPLB\] Skip rearrange: imbalance ([\d.]+) -> ([\d.]+)')
_READ = re.compile(r'KV cache transfer for requests .*? took ([\d.]+) ms \((\d+) ranges, (\d+) bytes\)')
_TIME = re.compile(r'(?:\d{4}-)?\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?')
_RANK = re.compile(r'\b(?:Worker|EngineCore)_DP(\d+)')


def event(line):
    line = re.sub(r'\x1b\[[0-9;]*m', '', line)
    async_done = _ASYNC.search(line)
    if async_done and async_done[1] != async_done[2]:
        return None
    for kind, pattern, keys in (
        ("eplb", _STEP, ("step", "avg_tokens", "max_tokens", "balancedness")),
        ("rebalance", _HOT, ("current_mean", "current_max", "updated_mean", "updated_max")),
        ("skipped", _SKIP, ("current", "proposed")),
        ("rearranged", _ASYNC if async_done else _SYNC, ("duration_s",)),
        ("mooncake_read", _READ, ("duration_ms", "ranges", "bytes")),
    ):
        match = pattern.search(line)
        if match:
            try:
                data = dict(zip(keys, map(float, match.groups()[-len(keys):])))
            except ValueError:
                return None
            if not all(math.isfinite(v) for v in data.values()):
                return None
            if kind == "eplb" and (not data["max_tokens"] or data["balancedness"] > 1):
                return None
            if kind == "mooncake_read" and data["duration_ms"]:
                data["bytes_per_s"] = 1000 * data["bytes"] / data["duration_ms"]
            rank, stamp = _RANK.search(line), _TIME.search(line)
            return dict(data, kind=kind, engine=rank[1] if rank else None,
                        log_time=stamp[0] if stamp else None)
    return None


class LogTail:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        info = self.path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("log_not_regular")
        self.key = info.st_dev, info.st_ino
        self.pos = info.st_size
        self.partial = b""

    def read(self):
        with self.path.open("rb") as f:
            info = os.fstat(f.fileno())
            key = info.st_dev, info.st_ino
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("log_not_regular")
            if key != self.key or info.st_size < self.pos:
                self.pos, self.key, self.partial = 0, key, b""
                raise ValueError("log_rotated")
            f.seek(self.pos)
            block = f.read(4 * 1024 * 1024)
            self.pos = f.tell()
        lines = (self.partial + block).split(b"\n")
        self.partial = lines.pop()[-65536:]
        events = []
        for line in lines:
            if any(key in line for key in (b"EPLB", b"Expert hotness", b"KV cache transfer", b"Rearranged experts")):
                item = event(line.decode("utf-8", "replace"))
                if item:
                    events.append(item)
        return {"events": events, "behind_bytes": max(0, info.st_size - self.pos)}


def parse_npu(output):
    rows = output.splitlines()
    result = []
    for header, detail in zip(rows, rows[1:]):
        a, b = _row_cells(header), _row_cells(detail)
        if len(a) < 3 or len(b) < 3 or not re.match(r'^\d+\b', a[0]) or "Ascend" not in header:
            continue
        physical = a[-1].split()
        chip = b[-1].split()
        pairs = re.findall(r'([\d,]+)\s*/\s*([\d,]+)', b[-1])
        if not physical or not chip or len(pairs) < 2:
            continue
        used, total = (int(x.replace(",", "")) for x in pairs[-1])
        def number(s):
            return float(s) if re.fullmatch(r'\d+(?:\.\d+)?', s) else None
        result.append(dict(index=int(a[0].split()[0]), chip=b[0].split()[0] if b[0] else None,
                           power_w=number(physical[0]), utilization_pct=number(chip[0]),
                           hbm_used_mb=used, hbm_total_mb=total))
    return result


def npu():
    output = subprocess.check_output(["npu-smi", "info"], timeout=4, text=True,
                                     stderr=subprocess.DEVNULL)
    devices = parse_npu(output)
    if not devices:
        raise ValueError("no_npu_rows")
    return {"devices": devices}
