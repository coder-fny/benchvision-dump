"""Locate and validate the result JSON produced by a benchmark run.

Detection is schema-based (works across vLLM versions and both entry
points); nothing here depends on vLLM internals.

Search order:
1. exact paths from argv (--output-json)
2. parsed --result-dir
3. <BMV_HOME>/.incoming (our auto-injected files)
4. the process cwd

Only files modified after process start are considered; JSONL append
files contribute their last valid line.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .. import config
from . import detector

_SERVING_KEYS = (
    "request_throughput",
    "output_throughput",
    "total_token_throughput",
    "request_goodput",
)
_THROUGHPUT_KEYS = ("tokens_per_second", "requests_per_second")

_METRIC_KEY_RE = re.compile(
    r"^(mean|median|std|p\d+(?:\.\d+)?)_(ttft|tpot|itl|e2el)_(ms|s)$"
)


def looks_like_vllm_result(obj) -> str | None:
    """Return 'serve' | 'throughput' | None for a parsed JSON object."""
    if not isinstance(obj, dict):
        return None
    if any(k in obj for k in _SERVING_KEYS):
        return "serve"
    if all(k in obj for k in _THROUGHPUT_KEYS):
        return "throughput"
    return None


def _load_json_or_last_line(path: Path):
    """Parse whole-file JSON; fall back to the last valid JSONL line."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        return json.loads(text)
    except Exception:
        pass
    lines = [ln for ln in text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        try:
            obj = json.loads(ln)
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def _candidate_dirs(target: dict, home: Path) -> list:
    dirs: list = []
    if target.get("result_dir"):
        dirs.append(Path(target["result_dir"]).expanduser())
    dirs.append(config.incoming_dir(home))
    dirs.append(Path.cwd())
    seen, uniq = set(), []
    for d in dirs:
        key = str(d.resolve()) if d.exists() else str(d)
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    return uniq


def _glob_result_files(d: Path) -> list:
    """Result file candidates in a directory: top-level + one subdir level.

    Covers fork benchmarks that write results/ or output/ subdirectories or
    append to *.jsonl; validation + mtime filtering keeps false positives out.
    """
    paths: list = list(d.glob("*.json")) + list(d.glob("*.jsonl"))
    try:
        for sub in d.iterdir():
            if sub.name.startswith("."):
                continue
            if sub.is_dir():
                paths += sub.glob("*.json")
                paths += sub.glob("*.jsonl")
    except OSError:
        pass
    return paths


def find_result(start_epoch: float, target: dict, home: Path | None = None, slack: float = 5.0):
    """Return (path, parsed_obj, tool_kind) for the freshest new result file.

    ``tool_kind`` is the benchmark kind ('serve' | 'throughput'), not the
    detector kind.
    """
    home = home or config.home_dir()
    candidates: list = []  # (mtime, path)

    # 1. exact paths from argv (--output-json for throughput)
    exact = target.get("output_json")
    if exact:
        p = Path(exact).expanduser()
        if p.is_file():
            candidates.append((p.stat().st_mtime, p))

    since = start_epoch - slack
    for d in _candidate_dirs(target, home):
        try:
            if not d.is_dir():
                continue
            for p in _glob_result_files(d):
                try:
                    mtime = p.stat().st_mtime
                except OSError:
                    continue
                if mtime >= since:
                    candidates.append((mtime, p))
        except OSError:
            continue

    # Prefer an explicit --result-filename match, then the newest file.
    candidates.sort(key=lambda x: x[0], reverse=True)
    wanted = target.get("result_filename")
    if wanted:
        for mtime, p in candidates:
            if p.name == wanted:
                candidates = [(mtime, p)] + [(m, q) for m, q in candidates if q != p]
                break

    for _mtime, path in candidates:
        obj = _load_json_or_last_line(path)
        kind = looks_like_vllm_result(obj)
        if kind:
            return path, obj, kind
    return None, None, None


def maybe_cleanup_injected(path: Path, injected: bool, max_age_days: int = 7) -> None:
    """Remove our transport files after capture; GC stale .incoming files."""
    if injected:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        cutoff = time.time() - max_age_days * 86400
        for p in config.incoming_dir().glob("*.json"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                pass
    except Exception:
        pass
