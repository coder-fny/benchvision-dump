"""Prometheus text and collection time windows. Missing observations stay missing."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import re

_LINE = re.compile(
    r'([a-zA-Z_:][\w:]*)(?:\{(.*)\})?\s+([+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|Inf)|NaN)(?:\s+(\d+))?\s*')
_LABEL = re.compile(r'\s*(\w+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*(?:,|$)')
_ESCAPE = re.compile(r'\\([n\\"])')
GAUGES = ("num_requests_running", "num_requests_waiting", "kv_cache_usage_perc")


def number(x):
    return type(x) in (float, int) and math.isfinite(x)


def dumps(data):
    return json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def write(path, data):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(dumps(data), encoding="utf-8")
    temp.replace(path)


def stamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(text):
    types, units, rows, errors = {}, {}, [], []
    for line_no, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if line.startswith("#"):
            parts = line.split()
            if len(parts) >= 4 and parts[1] in ("TYPE", "UNIT"):
                (types if parts[1] == "TYPE" else units)[parts[2]] = parts[3]
            continue
        m = _LINE.fullmatch(line)
        if m:
            name, body, raw, timestamp = m.groups()
            body, pos, labels = body or "", 0, {}
            while pos < len(body):
                match = _LABEL.match(body, pos)
                if not match or match[1] in labels:
                    break
                labels[match[1]] = _ESCAPE.sub(lambda x: "\n" if x[1] == "n" else x[1], match[2])
                pos = match.end()
            if not body[pos:].strip():
                value = float(raw)
                family = re.sub(r'_(?:bucket|sum|count|created)$', '', name)
                rows.append(dict(name=name, labels=labels, value=value if number(value) else None,
                                 raw_value=raw, status="observed" if number(value) else "nonfinite",
                                 type=types.get(name, types.get(family, "unknown")),
                                 unit=units.get(name, units.get(family)),
                                 timestamp=int(timestamp) if timestamp else None,
                                 source=None, source_line=line_no))
                continue
        errors.append(dict(line=line_no, raw=line, status="parse_failure"))
    return rows, errors


def series(row):
    return row["name"], tuple(sorted(row["labels"].items()))


def samples(record):
    if not record or record["status"] != "observed":
        return []
    return parse(record["raw_text"])[0]


def interval(first, last):
    a, b = first.get("clock", {}), last.get("clock", {})
    clocks = [r.get(k, {}) for r in (a, b) for k in ("start", "end")]
    if (not clocks[0].get("clock_id") or len({c.get("clock_id") for c in clocks}) != 1
            or not all(number(c.get("monotonic_ms")) for c in clocks)):
        return dict(status="unverified_clock", rate_allowed=False)
    x, y, u, v = (c["monotonic_ms"] for c in clocks)
    low, high = (u-y)/1000, (v-x)/1000
    if not x <= y < u <= v:
        return dict(status="invalid_or_overlapping_window", rate_allowed=False)
    return dict(status="bounded_window", rate_allowed=True, min_seconds=low, max_seconds=high,
                mid_seconds=(low+high)/2, method="collector_monotonic_fetch_bracket")


def diff(first, last):
    return last-first if number(first) and number(last) and 0 <= first <= last else None
