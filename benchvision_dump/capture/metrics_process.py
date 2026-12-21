"""Keep all sampler threads, parsing and compression outside the benchmark."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from benchvision_dump import config


def enabled():
    return os.getenv("BMV_METRICS", "1").strip().lower() not in {"0", "off", "false", "no"}


class Background:
    def __init__(self, base_url, meta):
        self.owner = os.getpid()
        self.tmp = tempfile.TemporaryDirectory(prefix="bvd-", dir=config.runs_dir())
        self.root = Path(self.tmp.name)
        self.sent = False
        # Use the very same source tree without running .pth hooks a second time.
        code = ("import os,sys;sys.path.insert(0,sys.argv[1]);"
                "from benchvision_dump.capture.metrics_process import worker;"
                "worker(sys.argv[2])")
        members = [{k: m.get(k) for k in ("host", "host_ip", "port", "role")}
                   for m in (meta or {}).get("instances", [])]
        settings = dict(base=base_url, meta=dict(role=(meta or {}).get("role"), instances=members)
                        if meta else None)
        (self.root / "input.json").write_text(json.dumps(settings))
        env = dict(os.environ, BMV_DISABLE="1", BMV_HOME=str(config.home_dir().resolve()))
        self.proc = subprocess.Popen(
            [sys.executable, "-S", "-c", code, str(Path(__file__).resolve().parents[2]),
             str(self.root.resolve())], env=env, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def stop(self):
        if self.owner == os.getpid() and not self.sent:
            self.sent = True
            try:
                self.proc.stdin.write(b"stop\n")
                self.proc.stdin.close()
            except OSError:
                pass

    def final_snapshot(self):
        self.stop()

    def finish(self, run_id=None):
        if self.owner != os.getpid():
            return None
        self.stop()
        try:
            try:
                # The request in flight and the final snapshot are serial per target.
                # This wait occurs after the benchmark clock has stopped.
                self.proc.wait(timeout=125)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                return {"error": "sampler_timeout"} if run_id else None
            if not run_id:
                return None
            if self.proc.returncode:
                return {"error": "sampler_failed"}
            data = json.loads((self.root / "summary.json").read_text())
            if "error" not in data:
                dest = config.runs_dir() / "metrics" / (run_id + ".jsonl.gz")
                dest.parent.mkdir(parents=True, exist_ok=True)
                (self.root / "samples.gz").replace(dest)
                data["path"] = "metrics/" + dest.name
            return data
        finally:
            self.tmp.cleanup()


def launch(base_url, meta):
    if not enabled() or any(a.split("=")[0] in ("--observer", "--observer-config") for a in sys.argv):
        return None
    config.runs_dir().mkdir(parents=True, exist_ok=True)
    return Background(base_url, meta)


def worker(directory):
    import resource
    import select
    import time
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass
    from .metrics_sampler import start
    root = Path(directory)
    settings = json.loads((root / "input.json").read_text())
    try:
        sampler = start(settings["base"], settings["meta"], discover_router=True, directory=root)
        if not sampler:
            raise ValueError("no_targets")
        ready, _, _ = select.select([sys.stdin], [], [], max(0, sampler.until - time.monotonic()))
        if ready:
            if not sys.stdin.readline():
                sampler.finish()
                return
            sampler.final_snapshot()
        data = sampler.finish("samples")
        (root / "samples.jsonl.gz").replace(root / "samples.gz")
    except Exception as exc:
        data = {"error": type(exc).__name__}
    usage = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    data["collector"] = {
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "child_cpu_seconds": children.ru_utime + children.ru_stime,
        "peak_rss_kib": usage.ru_maxrss / 1024 if sys.platform == "darwin" else usage.ru_maxrss,
        "nice": os.nice(0),
    }
    config.atomic_write_json(root / "summary.json", data)
