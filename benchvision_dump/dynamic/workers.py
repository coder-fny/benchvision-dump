"""Optional worker evidence, limited to newly appended bytes."""
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re

from .metrics import dumps

_TRANSFER = re.compile(
    # vLLM omits singleton parallel dimensions, including DP when DP size is one.
    r'Worker(?:_DP(\d+))?(?:_PP\d+)?(?:_PCP\d+)?(?:_TP(\d+))?(?:_DCP\d+)?_EP(\d+).*?INFO (\d\d-\d\d \d\d:\d\d:\d\d).*?'
    r'KV cache transfer for requests (\[.*?\]) took ([\d.]+) ms \((\d+) ranges, (\d+) bytes\)'
    r'.*?local_ip (\S+) local_device_id (\d+) remote_session_id (\S+)')
_TAGS = {"error": r'\b(ERROR|CRITICAL|FATAL)\b|Traceback \(most recent call last\)',
         "warning": r'\bWARN(?:ING)?\b', "preemption_or_recompute_message": "preempt|recomput",
         "prefix_cache_message": "prefix.?cache|cache hit rate", "spec_decode_message": "speculat|draft|acceptance",
         "kv_transfer_message": "mooncake|KV cache transfer",
         "runtime_configuration": "enable_mfu_metrics|non-default args|Initializing.*engine",
         "periodic_engine_statistics": "Avg prompt throughput|Avg generation throughput|Running:.*Waiting:"}


def log_windows(config):
    windows = {}
    logs = config.get("requirements", {}).get("mooncake", {}).get("logs", [])
    for source in logs + config.get("vllm_logs", []):
        key = source["id"]
        path = Path(source["path"]).expanduser()
        if key in windows or not re.fullmatch(r'[\w-]+', key) or not path.is_file():
            raise ValueError("日志路径无效或 ID 重复")
        with path.open("rb"):
            windows[key] = source, path, path.stat()
    return windows


def transfer(text, source):
    match = _TRANSFER.search(text)
    if not match:
        return dict(status="unparsed_transfer_message")
    ids = re.findall(r"""['"]([A-Za-z0-9:._/-]+)['"]""", match[5])
    if not ids:
        return dict(status="unparsed_request_list")
    epoch = None
    if source.get("year") and source.get("utc_offset_minutes") is not None:
        ts = datetime.fromisoformat(str(source["year"])+"-"+match[4]).replace(tzinfo=timezone.utc)
        epoch = int(ts.timestamp()*1000-source["utc_offset_minutes"]*60000)
    return dict(status="success_api_event", dp=int(match[1] or 0), tp=int(match[2]) if match[2] else None,
                ep=int(match[3]), timestamp_raw=match[4], timestamp_epoch_ms=epoch, request_ids=ids,
                duration_ms=float(match[6]), ranges=int(match[7]), logical_bytes=int(match[8]),
                local_ip=match[9], local_device_id=int(match[10]), remote_session_id=match[11])


def finish_logs(windows, folder, run_id):
    folder.mkdir(parents=True)
    summaries = []
    for key, (item, path, first) in windows.items():
        counts, failed = {}, 0
        result = dict(run_id=run_id, source_id=key,
                      status="log_rotated_coverage_gap", events_by_target=counts)
        summaries.append(result)
        try:
            end = path.stat()
            if (first.st_ino, first.st_dev) != (end.st_ino, end.st_dev) or first.st_size > end.st_size:
                continue
            raw = folder/(key+".log")
            sha = hashlib.sha256()
            with path.open("rb") as src, raw.open("xb") as dst:
                src.seek(first.st_size)
                while src.tell() < end.st_size:
                    chunk = src.read(min(1024*1024, end.st_size-src.tell()))
                    if not chunk:
                        break
                    sha.update(chunk)
                    dst.write(chunk)
            if raw.stat().st_size != end.st_size-first.st_size:
                continue
            with raw.open(encoding="utf-8", errors="replace") as lines, \
                    (folder/(key+".events.jsonl")).open("x", encoding="utf-8") as events, \
                    (folder/(key+".diagnostics.jsonl")).open("x", encoding="utf-8") as diagnostics:
                for index, line in enumerate(lines, 1):
                    meta = dict(run_id=run_id, source_id=key, source_line_in_capture=index,
                                target_id=item.get("target_id"))
                    tags = [k for k, pattern in _TAGS.items() if re.search(pattern, line, re.I)]
                    if tags:
                        diagnostics.write(dumps(dict(meta, tags=tags, raw_line=line.rstrip()))+"\n")
                    if "KV cache transfer" not in line:
                        continue
                    e = transfer(line, item)
                    target = item.get("engine_map", {}).get(str(e.get("dp")), item.get("target_id"))
                    if e["status"] != "success_api_event":
                        failed += 1
                    elif target:
                        counts[target] = counts.get(target, 0)+1
                    events.write(dumps(dict(meta, target_id=target, **e))+"\n")
            result.update(status="captured_new_bytes", raw_sha256=sha.hexdigest(), parse_failures=failed)
        except (OSError, ValueError) as exc:
            result.update(status="log_error", error=type(exc).__name__)
    return summaries
