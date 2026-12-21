"""Read only the appended portion of Decode file logs at the final boundary."""
import base64
import hashlib
import re
import os
import stat
import struct
import time
import zlib
from pathlib import Path

from .metric_events import event

MAX_BYTES = 64 << 20
MAX_EVENTS = 100000
ROW = struct.Struct("<iIdQ")
MARK = b"KV cache transfer for requests "


def sources(pid="self"):
    """Never follow a client-supplied filename or a remote PID."""
    seen = set()
    for fd in ("1", "2"):
        try:
            link = Path("/proc", str(pid), "fd", fd)
            info = link.stat()
            if not stat.S_ISREG(info.st_mode):
                continue
            path = Path(os.readlink(link))
            if not path.is_absolute() or not os.path.samestat(path.stat(), info):
                continue
        except OSError:
            continue
        if path not in seen:
            seen.add(path)
            yield path
        # Multi-host deployments often redirect a headless peer to the
        # matching worker directory on the same private shared volume.
        if path.name == "server.log" and path.parent.name == "head":
            peer = path.parent.parent / "worker" / path.name
            try:
                if (not peer.parent.is_symlink() and not peer.is_symlink()
                        and peer.stat().st_uid == info.st_uid and peer not in seen):
                    seen.add(peer)
                    yield peer
            except OSError:
                pass


def positions(paths):
    result = {}
    for path in paths:
        try:
            st = path.lstat()
            if stat.S_ISREG(st.st_mode):
                key = hashlib.sha256(f"{st.st_dev}:{st.st_ino}".encode()).hexdigest()[:20]
                result[key] = (path, st.st_size, st.st_dev, st.st_ino)
        except OSError:
            pass
    return result


def snapshot(paths, cursor=None):
    current = positions(paths)
    if not current:
        return {"status": "no_file"}
    if cursor is None:
        return {"status": "started", "cursor": ",".join(
            f"{key}:{info[1]}" for key, info in sorted(current.items()))}
    offsets = {key: int(n) for key, n in (pair.split(":") for pair in cursor.split(","))}
    if offsets.keys() != current.keys() or any(
            not 0 <= offsets[k] <= v[1] for k, v in current.items()):
        return {"status": "rotated"}
    if sum(v[1]-offsets[k] for k, v in current.items()) > MAX_BYTES:
        return {"status": "limit"}
    end = time.monotonic() + 2
    buf = bytearray()
    partial = False
    for key, (path, size, dev, ino) in current.items():
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            if (st.st_dev, st.st_ino) != (dev, ino) or st.st_size < size:
                return {"status": "rotated"}
            pos = offsets[key]
            f.seek(max(0, pos-1))
            skip = bool(pos and f.read(1) != b"\n")
            remaining = size - pos
            while remaining:
                if time.monotonic() > end:
                    return {"status": "limit"}
                line = f.readline(min(65536, remaining))
                remaining -= len(line)
                if not line:
                    return {"status": "rotated"}
                incomplete = not line.endswith(b"\n")
                if not skip and not incomplete and MARK in line:
                    e = event(line.decode("utf-8", "replace"))
                    if e and e["kind"] == "mooncake_read":
                        if len(buf) >= MAX_EVENTS * ROW.size:
                            return {"status": "limit"}
                        buf.extend(ROW.pack(int(e["engine"] or -1), int(e["ranges"]),
                                            e["duration_ms"], int(e["bytes"])))
                    else:
                        partial = True
                if incomplete or skip:
                    partial = True
                skip = incomplete
    return {"status": "partial" if partial else "complete" if buf else "empty",
            "files": len(current), "data": base64.b64encode(zlib.compress(buf, 1)).decode()}


def decode(result):
    import math
    state = result.get("status")
    if state not in ("complete", "partial", "empty", "rotated", "no_file", "limit"):
        return {"kv_log_status": "日志不可用"}
    if state in ("rotated", "no_file", "limit", "empty"):
        return {"kv_log_status": {"rotated": "日志被替换或截断", "no_file": "未发现可读文件日志",
                                  "limit": "超过解析上限，已舍弃", "empty": "未匹配到 READ"}[state]}
    decoder = zlib.decompressobj()
    raw = decoder.decompress(base64.b64decode(result["data"], validate=True), MAX_EVENTS*ROW.size+1)
    if not decoder.eof or decoder.unused_data or len(raw) > MAX_EVENTS*ROW.size or len(raw)%ROW.size:
        raise ValueError("invalid READ data")
    events = []
    for engine, ranges, ms, size in ROW.iter_unpack(raw):
        if not math.isfinite(ms) or ms < 0:
            raise ValueError("invalid READ duration")
        events.append(dict(kind="mooncake_read", engine=str(engine) if engine >= 0 else None,
                           ranges=ranges, duration_ms=ms, bytes=size))
    return dict(kv_log_status="部分日志行不完整" if state=="partial" else "已解析新增日志",
                events=events)


def boundary(secret, value, paths=None):
    """Issue a short-lived mark shared by API replicas. No path or offset input."""
    import hmac
    if paths is None:
        paths = sources()
    if value == "start":
        result = snapshot(paths)
        if "cursor" in result:
            mark = str(int(time.time())) + "." + result["cursor"]
            sig = hmac.digest(secret, mark.encode(), "sha256").hex()
            result["cursor"] = mark + "." + sig
        return result
    if not value or len(value) > 256 or not re.fullmatch(r"[a-f0-9.:,]+", value):
        return {}
    mark, _, sig = value.rpartition(".")
    if not hmac.compare_digest(hmac.digest(secret, mark.encode(), "sha256").hex(), sig):
        return {}
    stamp, _, offsets = mark.partition(".")
    if not 0 <= time.time()-int(stamp) <= 86460:
        return {}
    return snapshot(paths, offsets)
