"""Numeric EPLB history shared by the rank-zero logger and API replicas.

No stdout redirection, device reads, HTTP calls or file writes per request.
Each service owns a private bounded mmap. Readers use independent cursors.
"""
import atexit
import hashlib
import logging
import math
import mmap
import os
import re
import stat
import struct
import tempfile
import time
import threading
from functools import lru_cache
from pathlib import Path

from .metric_events import event

ENV = "BMV_OBS_EPLB"
CAPACITY = 8192
HEADER = struct.Struct("<Q")
SLOT = struct.Struct("<QdB8s4dQ")
FIELDS = {
    "eplb": ("step", "avg_tokens", "max_tokens", "balancedness"),
    "rebalance": ("current_mean", "current_max", "updated_mean", "updated_max"),
    "rearranged": ("duration_s",),
    "skipped": ("current", "proposed"),
}
KINDS = tuple(FIELDS)
KEY_SIZE = 32
SIZE = HEADER.size + CAPACITY * SLOT.size + KEY_SIZE
_history = None


class History:
    def __init__(self, fd, session):
        self.buf = mmap.mmap(fd, SIZE)
        self.session = session
        self.writer = threading.Lock()

    def append(self, item, model=b''):
        kind = item['kind']
        values = [item[k] for k in FIELDS[kind]]
        self._put(KINDS.index(kind), model, *(values + [0.] * (4-len(values))))

    def step(self, args):
        # vLLM already computed the scalars. Avoid formatting & parsing a second time.
        step, model, avg, maximum, ratio = args[:5]
        if (type(model) is not str or not all(type(v) in (int, float) and math.isfinite(v)
                                              for v in (step, avg, maximum, ratio))
                or step < 0 or maximum <= 0 or avg < 0 or not 0 <= ratio <= 1):
            return
        self._put(KINDS.index("eplb"), model_id(model), step, avg, maximum, ratio)

    def _put(self, kind, model, a, b, c, d):
        # The async rearranger and the rank-zero step logger share a process.
        # Never wait on contention in the engine.
        if not self.writer.acquire(False):
            return
        try:
            self._write(kind, model, a, b, c, d)
        finally:
            self.writer.release()

    def _write(self, kind, model, a, b, c, d):
        seq = HEADER.unpack_from(self.buf)[0] + 1
        off = HEADER.size + (seq % CAPACITY) * SLOT.size
        SLOT.pack_into(self.buf, off, seq, time.time(), kind, model, a, b, c, d, seq)
        HEADER.pack_into(self.buf, 0, seq)

    def snapshot(self, after=None):
        end = HEADER.unpack_from(self.buf)[0]
        out = dict(session=self.session, cursor=end, events=[])
        if after is None:
            return out
        start = max(after, end-CAPACITY)
        out['lost'] = start-after
        now = time.time()
        for i in range(start+1, end+1):
            off = HEADER.size + (i % CAPACITY) * SLOT.size
            first, ts, k, model, *values, last = SLOT.unpack_from(self.buf, off)
            if first != i or last != i or k >= len(FIELDS):
                out['lost'] += 1
                continue
            kind = KINDS[k]
            item = dict(zip(FIELDS[kind], values))
            if model != bytes(8):
                item['model_id'] = model.hex()
            out['events'].append(dict(item, kind=kind, age_s=max(0, now-ts)))
        return out


@lru_cache(maxsize=16)
def model_id(name):
    return hashlib.blake2s(name.encode(), digest_size=8).digest()


class Observer(logging.Filter):
    # Filters on the emitting logger survive vLLM's logging reconfiguration.
    def filter(self, record):
        try:
            if isinstance(record.msg, str) and record.msg.startswith((
                    "EPLB step:", "Expert hotness imbalance", "Async EPLB rearranged",
                    "Rearranged experts", "[EPLB] Skip rearrange")):
                if (record.msg.startswith("EPLB step: %d for model %s: avg_tokens=")
                        and isinstance(record.args, tuple) and len(record.args) >= 5):
                    _history.step(record.args)
                    return True
                line = record.getMessage()
                item = event(line)
                if item and item["kind"] in FIELDS:
                    model = b''
                    if item['kind'] == 'eplb':
                        model = model_id(line.partition(' for model ')[2].partition(': avg_tokens=')[0])
                    _history.append(item, model)
        except Exception:
            pass  # Never interrupt or suppress the service's log.
        return True


def install(owner=False):
    global _history
    if _history is not None:
        return
    root = Path('/dev/shm') if Path('/dev/shm').is_dir() else Path(tempfile.gettempdir())
    if owner:
        fd, filename = tempfile.mkstemp(prefix='bvd-ep-', dir=root)
        path = Path(filename)
        pid = os.getpid()
        atexit.register(lambda: path.unlink(missing_ok=True) if os.getpid() == pid else None)
    else:
        name = os.environ.get(ENV, '')
        if not re.fullmatch(r'bvd-ep-[a-z0-9_]{8}', name):
            return
        path = root / name
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if owner:
            os.ftruncate(fd, SIZE)
            if hasattr(os, 'posix_fallocate'):
                os.posix_fallocate(fd, 0, SIZE)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_size != SIZE
                or info.st_uid != os.getuid() or info.st_mode & 0o077):
            return
        _history = History(fd, hashlib.sha256(path.name.encode()).hexdigest()[:16])
        if owner:
            _history.buf[-KEY_SIZE:] = os.urandom(KEY_SIZE)
    finally:
        os.close(fd)
    os.environ[ENV] = path.name
    for module in ('eplb_state', 'async_worker', 'rebalance_execute'):
        logging.getLogger('vllm.distributed.eplb.' + module).addFilter(Observer())


def snapshot(after=None, kv=None):
    if not _history:
        return {}
    result = _history.snapshot(after)
    if kv:
        try:
            from . import kvlog
            secret = _history.buf[-KEY_SIZE:]
            if any(secret) and ((after is None) == (kv == "start")):
                result["kv"] = kvlog.boundary(secret, kv)
        except Exception:
            result["kv"] = {}
    return result


class Cursor:
    """Per-benchmark high-water mark, never reset server state."""
    def __init__(self, url, opener, timeout, decode=False):
        self.url = url + "/_perf_meta/eplb"
        self.opener = opener
        self.timeout = min(timeout, .8)
        self.session = None
        self.seq = None
        self.decode = decode
        self.kv_cursor = None
        self.kv_status = "日志采集不可用"

    def read(self, final):
        import json
        import urllib.request
        from .. import perfmeta
        if final and self.seq is None:
            return {}
        try:
            url = self.url + ("?after=" + str(self.seq) if final else "")
            if self.decode and not final:
                url += "?kv=start"
            elif self.kv_cursor:
                from urllib.parse import urlencode
                url += "&" + urlencode({"kv": self.kv_cursor})
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            token = perfmeta.auth_token()
            if token:
                req.add_unredirected_header("Authorization", "Bearer " + token)
            before = time.time()
            with self.opener.open(req, timeout=3 if final and self.kv_cursor else self.timeout) as response:
                body = response.read((7 if self.kv_cursor else 3) * 1024 * 1024)
            data = json.loads(body)
            seq, session = data['cursor'], data['session']
            if type(seq) is not int or seq < 0 or not re.fullmatch('[a-f0-9]{16}', session):
                raise ValueError()
            if not final:
                self.seq, self.session = seq, session
                if self.decode:
                    kv = data.get("kv") or {}
                    cursor = kv.get("cursor")
                    if isinstance(cursor, str) and len(cursor) <= 256:
                        self.kv_cursor = cursor
                    elif kv.get("status") == "no_file":
                        self.kv_status = "未发现可读文件日志"
                return {"ep_status": "started"}
            if session != self.session or seq < self.seq:
                return {"ep_status": "restarted"}
            events = []
            if len(data['events']) > CAPACITY:
                raise ValueError()
            for item in data['events']:
                kind = item['kind']
                values = {key: float(item[key]) for key in FIELDS[kind]}
                age = float(item['age_s'])
                if not all(math.isfinite(x) and x >= 0 for x in [age, *values.values()]):
                    raise ValueError()
                if kind == 'eplb' and (values['balancedness'] > 1 or not values['max_tokens']):
                    continue
                if re.fullmatch('[a-f0-9]{16}', item.get('model_id','')):
                    values['model_id'] = item['model_id']
                events.append(dict(values, kind=kind, timestamp_unix=before-age))
            result = dict(events=events, ep_status="complete", ep_lost=int(data.get("lost",0)))
            if self.decode:
                result["kv_log_status"] = self.kv_status
                if self.kv_cursor:
                    try:
                        from .kvlog import decode
                        numeric = decode(data.get("kv") or {})
                        result["kv_log_status"] = numeric["kv_log_status"]
                        events.extend(numeric.get("events", []))
                    except Exception:
                        result["kv_log_status"] = "日志解析失败"
            return result
        except Exception:
            return {"ep_status": "unavailable"}
