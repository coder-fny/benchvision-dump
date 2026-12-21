"""On-demand, per-Prometheus-directory snapshot worker and bounded batch protocol."""
import collections
import json
import math
import os
from pathlib import Path
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import zlib

PAGE = 4 << 20
RAW = 8 << 20
CAPACITY = 128 << 20
HEADER = struct.Struct("!ddI")
ROUTE = "/_perf_meta/snapshots"
_child = None
_launch = threading.Lock()


def _reader(root):
    """Cache the append-only mmap layout. Check against the installed exporter on changes."""
    from prometheus_client import CollectorRegistry, generate_latest, multiprocess
    from prometheus_client.mmap_dict import MmapedDict
    from prometheus_client.utils import floatToGoString
    registry = CollectorRegistry()
    multiprocess.MultiProcessCollector(registry, path=str(root))

    def full():
        return b"\n".join(s for s in generate_latest(registry).splitlines()
                          if s.startswith(b"vllm:"))

    def label(name, labels):
        if labels:
            name += "{" + ",".join(k + "=" + json.dumps(v, ensure_ascii=False)
                                   for k, v in sorted(labels.items())) + "}"
        return name.encode() + b" "

    def compile_plan(files):
        groups = collections.defaultdict(list)
        buckets = collections.defaultdict(dict)
        for index, path in enumerate(files):
            parts = path.stem.split("_")
            mode = parts[1].removeprefix("live") if parts[0] == "gauge" else "sum"
            for key, _, _, pos in MmapedDict.read_all_values_from_file(str(path)):
                metric, name, labels, _ = json.loads(key)
                if not name.startswith("vllm:"):
                    continue
                if mode == "all":
                    labels["pid"] = parts[2]
                if parts[0] == "histogram" and "le" in labels:
                    limit = float(labels.pop("le"))
                    key = label(metric + "_count", labels)
                    name = label(metric + "_bucket", dict(labels, le=floatToGoString(limit)))
                    buckets[key][limit] = name
                else:
                    name = label(name, labels)
                groups[name].append((index, pos, mode))
        cumulative = [(key, [series[x] for x in sorted(series)]) for key, series in buckets.items()]
        return groups, cumulative

    unpack = struct.Struct("dd").unpack_from

    def apply(plan, buffers):
        groups, cumulative = plan
        values = {}
        for key, sources in groups.items():
            idx, pos, mode = sources[0]
            val, ts = unpack(buffers[idx], pos)
            for i, offset, _ in sources[1:]:
                v, t = unpack(buffers[i], offset)
                if mode == "mostrecent":
                    if t > ts:
                        val, ts = v, t
                elif mode == "min":
                    val = min(val, v)
                elif mode == "max":
                    val = max(val, v)
                elif mode == "sum":
                    val += v
                else:
                    raise ValueError()
            values[key] = val
        for key, names in cumulative:
            count = 0.
            for name in names:
                count += values[name]
                values[name] = count
            values[key] = count
        return b"\n".join(k + floatToGoString(v).encode() for k, v in values.items())

    layout = plan = None

    def read():
        nonlocal layout, plan
        files = sorted(root.glob("*.db"))
        buffers, current = [], []
        for path in files:
            with path.open("rb") as src:
                header = src.read(4)
                if len(header) != 4:
                    return full()
                used = struct.unpack("i", header)[0]
                if not 8 <= used <= 64 << 20:
                    return full()
                current.append((path, os.fstat(src.fileno()).st_ino, used))
                buffers.append(header + src.read(used - 4))
        if current != layout:
            # Use the canonical collector for the first frame and unknown formats.
            body = full()
            try:
                candidate = compile_plan(files)
                def keys(data):
                    return {line.rsplit(b" ", 1)[0] for line in data.splitlines()}
                plan = candidate if keys(apply(candidate, buffers)) == keys(body) else None
            except Exception:
                plan = None
            layout = current
            return body
        return apply(plan, buffers) if plan else full()
    return read


class Ring:
    """One writer. Readers pin sequence numbers, never duplicate the buffer."""
    def __init__(self, read):
        self.read = read
        self.frames = collections.OrderedDict()
        self.leases = {}
        self.seq = self.size = 0

    def take(self):
        start = time.monotonic()
        raw = self.read()
        if not raw or len(raw) > RAW:
            raise ValueError("unsupported registry")
        blob = zlib.compress(raw, 1)
        if len(blob) > PAGE - 1024:
            raise ValueError("large frame")
        frame = HEADER.pack(start, time.monotonic() - start, len(blob)) + blob
        self.seq += 1
        self.frames[self.seq] = frame
        self.size += len(frame)
        while self.size > CAPACITY or len(self.frames) > 86402:
            self.size -= len(self.frames.popitem(last=False)[1])

    def expire(self, now):
        for key in list(self.leases):
            if self.leases[key]["expiry"] <= now:
                del self.leases[key]

    def reply(self, op, token, number):
        now = time.monotonic()
        self.expire(now)
        if op == "start":
            if len(self.leases) >= 32 or not 1 <= number <= 86400:
                raise ValueError()
            self.take()
            token = secrets.token_hex(16)
            self.leases[token] = dict(first=self.seq, expiry=now + number + 60)
            return json.dumps(dict(token=token, clock=now, ready=time.monotonic())).encode()
        lease = self.leases[token]
        if op == "close":
            del self.leases[token]
            return b"ok"
        if op != "read" or not 0 <= number <= 86402:
            raise ValueError()
        if "last" not in lease:
            try:
                self.take()
            except Exception:
                lease["failed"] = True
            lease.update(last=self.seq, expiry=now + 120)
        first = lease["first"]
        cursor = max(first + number, next(iter(self.frames)))
        stop = lease["last"]
        header = dict(offset=cursor-first, count=stop-first+1, failed=lease.get("failed", False))
        chunks = []
        size = 1024
        while cursor <= stop and len(chunks) < 128:
            chunk = self.frames[cursor]
            if size + len(chunk) > PAGE:
                break
            chunks.append(chunk)
            size += len(chunk)
            cursor += 1
        return json.dumps(header).encode() + b"\n" + b"".join(chunks)


def worker(path, parent):
    os.nice(15)
    path = Path(path)
    ring = Ring(_reader(path.parent.parent))
    with socket.socket(socket.AF_UNIX) as listener:
        path.unlink(missing_ok=True)
        listener.bind(str(path))
        listener.listen(8)
        tick = time.monotonic() + 1
        idle = tick + 5
        try:
            while os.getppid() == parent and path.exists():
                now = time.monotonic()
                ring.expire(now)
                active = any("last" not in x for x in ring.leases.values())
                if not ring.leases and now >= idle:
                    break
                if now >= tick:
                    if active:
                        try:
                            ring.take()
                        except Exception:
                            pass  # Gaps are counted from actual timestamps.
                    tick += max(1, int(time.monotonic() - tick) + 1)
                listener.settimeout(max(.001, tick - time.monotonic()))
                try:
                    conn, _ = listener.accept()
                except socket.timeout:
                    continue
                with conn:
                    conn.settimeout(2)
                    try:
                        with conn.makefile("rb") as stream:
                            args = json.loads(stream.readline(256))
                        result = ring.reply(*args)
                        if not active and args[0] == "start":
                            tick = json.loads(result)["clock"] + 1
                        idle = time.monotonic() + 5
                        conn.sendall(result)
                    except Exception:
                        continue
        finally:
            path.unlink(missing_ok=True)


def _spawn(path):
    import fcntl
    global _child
    with _launch, (path.parent / "owner").open("a") as lock:
        if _child is not None:
            _child.poll()
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        code = ("import sys;sys.path.insert(0,sys.argv[1]);"
                "from benchvision_dump.capture.snapshots import worker;"
                "worker(sys.argv[2],int(sys.argv[3]))")
        _child = subprocess.Popen(
            [sys.executable, "-c", code, str(Path(__file__).resolve().parents[2]),
             str(path), str(os.getpid())], pass_fds=(lock.fileno(),),
            env=dict(os.environ, BMV_DISABLE="1"), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        threading.Thread(target=_child.wait, daemon=True).start()


def relay(op, token, number):
    """Runs in a FastAPI thread. No imports of vLLM, no scrape in the API process."""
    if os.getenv("BMV_METRICS", "1").lower() in ("0", "off", "false", "no"):
        raise ValueError()
    root = Path(os.environ["PROMETHEUS_MULTIPROC_DIR"]).resolve(strict=True)
    private = root / ".bvd"
    if op == "start":
        private.mkdir(mode=0o700, exist_ok=True)
    st = private.lstat()
    if private.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise ValueError()
    path = private / "snap.sock"
    if op == "start":
        _spawn(path)
    for attempt in range(51):
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(4)
            try:
                conn.connect(str(path))
            except (FileNotFoundError, ConnectionRefusedError):
                if op != "start" or attempt == 50:
                    raise
                time.sleep(.02)
                continue
            conn.sendall(json.dumps([op, token, number]).encode() + b"\n")
            with conn.makefile("rb") as stream:
                data = stream.read(PAGE + 1)
            if not data or len(data) > PAGE:
                raise ValueError()
            return data


class Client:
    def __init__(self, url, opener, timeout):
        self.url = url + ROUTE
        self.opener = opener
        self.timeout = timeout
        self.token = ""
        self.lost = 0

    def call(self, op, number=0):
        from .. import perfmeta
        req = urllib.request.Request(self.url, data=json.dumps(
            dict(op=op, token=self.token, number=number)).encode(),
            headers={"Content-Type": "application/json"})
        if perfmeta.auth_token():
            req.add_unredirected_header("Authorization", "Bearer " + perfmeta.auth_token())
        with self.opener.open(req, timeout=self.timeout) as response:
            data = response.read(PAGE + 1)
        if len(data) > PAGE:
            raise ValueError("snapshot_page_size")
        return data

    def start(self, duration):
        reply = json.loads(self.call("start", math.ceil(duration)))
        clock = float(reply["clock"])
        token = reply["token"]
        if not math.isfinite(clock) or not isinstance(token, str) or len(token) != 32:
            raise ValueError()
        ready = float(reply["ready"])
        if not clock <= ready <= clock + self.timeout:
            raise ValueError()
        self.offset = time.monotonic() - ready
        self.wall = time.time() - time.monotonic()
        self.token = token

    def frames(self):
        cursor = 0
        previous = -math.inf
        total = None
        while True:
            # The first read freezes the end sequence. Retrying a page is idempotent.
            try:
                page = self.call("read", cursor)
            except OSError:
                time.sleep(.2)
                page = self.call("read", cursor)
            head, payload = page.split(b"\n", 1)
            meta = json.loads(head)
            count = meta["count"]
            if (type(count) is not int or not 1 <= count <= 86402 or
                    total not in (None, count) or type(meta["offset"]) is not int
                    or not cursor <= meta["offset"] < count):
                raise ValueError("snapshot_expired")
            self.lost += meta["offset"] - cursor
            cursor = meta["offset"]
            total = count
            pos = 0
            if not payload:
                raise ValueError("snapshot_empty")
            while pos < len(payload):
                stamp, cost, size = HEADER.unpack_from(payload, pos)
                stamp += self.offset
                pos += HEADER.size
                decoder = zlib.decompressobj()
                body = decoder.decompress(payload[pos:pos+size], RAW + 1)
                pos += size
                cursor += 1
                if (pos > len(payload) or not decoder.eof or decoder.unused_data or len(body) > RAW or
                        not previous < stamp <= time.monotonic() + self.timeout or
                        not 0 <= cost <= 86400 or cursor > total):
                    raise ValueError("invalid_snapshot")
                raw = body.decode().splitlines()
                if not raw or not all(s.startswith("vllm:") for s in raw):
                    raise ValueError("invalid_snapshot_metrics")
                previous = stamp
                yield raw, stamp, cost, cursor == total and not meta["failed"]
            if cursor == total:
                if meta["failed"]:
                    raise ValueError("snapshot_final_failed")
                return
