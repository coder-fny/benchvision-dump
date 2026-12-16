"""Bounded, append-only reads of EPLB records in explicitly mapped worker logs."""
import math
import os
from pathlib import Path
import re
import stat

_NUMBER = r"[0-9]+(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?"
_STEP = re.compile(
    rf"EPLB step:\s*(\d+) for model (.+?): avg_tokens=({_NUMBER}),\s*"
    rf"max_tokens=({_NUMBER}),\s*balancedness=({_NUMBER})(?=,|\s|$)")
_ASCEND = re.compile(
    rf"Expert hotness imbalance, current: mean=({_NUMBER}) max=({_NUMBER}),\s*"
    rf"updated: mean=({_NUMBER}) max=({_NUMBER})(?=,|\s|$)")
_TIME = re.compile(r"(?:\d{4}-)?\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:[.,]\d+)?")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def parse_event(line):
    line = _ANSI.sub("", line)
    timestamp = _TIME.search(line)
    time = timestamp[0] if timestamp else None
    match = _STEP.search(line)
    if match:
        step, model, avg, peak, ratio = match.groups()
        avg, peak, ratio = map(float, (avg, peak, ratio))
        if math.isfinite(avg) and 0 < peak < math.inf and 0 <= ratio <= 1:
            return dict(time=time, step=int(step), model=model, balancedness=ratio,
                        avg_tokens=avg, max_tokens=peak)
    match = _ASCEND.search(line)
    if match:
        values = list(map(float, match.groups()))
        if all(1 <= v < math.inf for v in values):
            return dict(time=time, **dict(zip(
                ('current_mean', 'current_max', 'update_mean', 'update_max'), values)))
    return None


class LogWindow:
    """Record a byte window, never upload or copy full lines into the report."""
    def __init__(self, config):
        self.files = []
        self.warnings = []
        self.events = []
        targets = {t['target_id'] for t in config['targets']}
        seen = set()
        for item in config.get('eplb_logs') or []:
            target = item.get('target_id') if isinstance(item, dict) else None
            if not isinstance(target, str) or target not in targets:
                self.warnings.append("EPLB 日志未关联到有效 target_id")
                continue
            try:
                path = Path(item['path']).expanduser()
                info = path.stat()
                key = (info.st_dev, info.st_ino)
                if not stat.S_ISREG(info.st_mode) or key in seen:
                    raise ValueError()
                seen.add(key)
                self.files.append((target, path, key, info.st_size))
            except (OSError, KeyError, TypeError, ValueError):
                self.warnings.append(f"{target} 日志不存在、重复或不可用")

    def finish(self):
        for index, (target, path, key, offset) in enumerate(self.files, 1):
            try:
                with path.open('rb') as stream:
                    info = os.fstat(stream.fileno())
                    end = info.st_size
                    if (info.st_dev, info.st_ino) != key or end < offset:
                        self.warnings.append(f"{target} 日志轮转或截断，跳过该文件")
                        continue
                    stream.seek(offset)
                    while stream.tell() < end:
                        raw = stream.readline(end - stream.tell())
                        if not raw:
                            break
                        if b'EPLB step:' not in raw and b'Expert hotness imbalance' not in raw:
                            continue
                        event = parse_event(raw.decode('utf-8', errors='replace'))
                        if event:
                            self.events.append(dict(target=target, file=index, **event))
                        else:
                            self.warnings.append(f"{target} 已排除空载或无法解析的 EPLB 日志")
            except (OSError, ValueError):
                self.warnings.append(f"{target} 日志读取失败")
        self.warnings = list(dict.fromkeys(self.warnings))
