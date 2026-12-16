"""Optional Observer 0.3.5 bridge. Imported only for an opted-in bench serve."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .capture import detector, result_scan
from .eplb import LogWindow


def _log(message):
    print(f"[bvd observer] {message}", file=sys.stderr)


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def start(argv, run_id):
    if any(x in ("-h", "--help", "--version") for x in argv):
        return None
    if any(x.split("=")[0] in ("--observer", "--observer-config") for x in argv):
        _log("已指定原生 Observer，跳过 BVD 采集器以避免重复采集")
        return None
    if os.getenv("BMV_AUTO_SAVE", "1").strip().lower() in {"0", "false", "no", "off"}:
        if not {"--save-result", "--append-result"}.intersection(argv):
            _log("自动保存已关闭，需要显式指定 --save-result 才能生成报告")
            return None
    session = None
    try:
        from importlib.metadata import version
        import vllm_bench_observer

        if version("vllm-bench-observer") != "0.3.5":
            raise ValueError("需要原版 vllm-bench-observer==0.3.5")
        resources = Path(vllm_bench_observer.__file__).parent / "resources"
        settings = json.loads(Path(os.environ["BMV_OBSERVER_CONFIG"]).read_text(encoding="utf-8"))
        session = Session(resources, settings, run_id)
        session.begin(argv)
        return session
    except Exception as exc:
        if session:
            session.stop()
        _log(f"未启用，继续原有 BVD 流程。{exc}")
        return None


class Session:
    def __init__(self, resources, settings, run_id):
        self.pid = os.getpid()
        self.resources = resources
        self.settings = settings
        self.run_id = run_id
        self.node = settings.get("node", "node")
        self.root = Path(settings["output_dir"]).expanduser().resolve() / run_id
        self.capture = self.root / "capture"
        self.process = None
        self.ready = None

    def begin(self, argv):
        config = dict(self.settings["capture"], run_id=self.run_id, stop_file="STOP")
        self.interval = float(config.get("interval_ms", 1000)) / 1000
        if not 0 < self.interval <= 60 or config["duration_ms"] <= self.interval*1000:
            raise ValueError("采样间隔或采集时长无效")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=False)
        source = self.root / "collector-input.json"
        _write(source, config)
        cli = self.resources / "skill/scripts/capture-kit/capture-cli.mjs"
        with (self.root / "collector.log").open("wb") as log:
            self.process = subprocess.Popen(
                [self.node, str(cli.resolve()), "collect", str(source), str(self.capture), "--execute"],
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + self.settings.get("ready_timeout_seconds", 60)
        while not (self.capture / "SESSION_READY.json").exists():
            if self.process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError(f"预检失败或超时，见 {self.root}/collector.log")
            time.sleep(0.05)
        self.ready = time.monotonic()
        # Use a dedicated filename to prevent a concurrent run being attributed to us.
        target = detector.bench_target(argv)
        extra = []
        if not (target["save"] or target["append"]):
            extra.append("--save-result")
        if "--save-detailed" not in argv:
            extra.append("--save-detailed")
        name = target["result_filename"] or f"bvd_{self.run_id}.json"
        if not target["result_filename"]:
            extra.extend(["--result-filename", name])
        self.path = (Path(target["result_dir"] or ".") / name).resolve()
        self.previous = self.signature()
        if self.previous and not target["append"] and not target["result_filename"]:
            raise FileExistsError(self.path)
        self.eplb = LogWindow(config)
        argv.extend(extra)
        _log(f"采集中 {self.root}")

    def signature(self):
        try:
            info = self.path.stat()
            return info.st_mtime_ns, info.st_size, info.st_ino
        except FileNotFoundError:
            return None

    def result(self):
        if self.signature() != self.previous and self.path.is_file():
            obj = result_scan._load_json_or_last_line(self.path)
            if result_scan.looks_like_vllm_result(obj) == "serve":
                return self.path, obj, "serve"
        _log(f"缺少本轮压测结果 {self.path}")
        return None, None, None

    def stop(self):
        if hasattr(self, "eplb"):
            self.eplb.finish()
        proc = self.process
        if proc is None or proc.poll() is not None:
            return
        try:
            if self.ready:
                time.sleep(max(0, self.ready + self.interval + 0.05 - time.monotonic()))
            self.capture.mkdir(exist_ok=True)
            (self.capture / "STOP").touch()
            proc.wait(timeout=self.settings.get("stop_timeout_seconds", 60))
        except Exception as exc:
            _log(f"采集器停止异常 {exc}")
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def render(self, record, obj, eligible):
        if not obj:
            return
        try:
            _write(self.root / "client-result.json", obj)
            _write(self.root / "eplb-log.json", {
                "run_id": self.run_id, "events": self.eplb.events,
                "warnings": self.eplb.warnings,
            })
            settings = dict(self.settings.get("report", {}))
            settings.setdefault("title", "BenchVision · vLLM 推理压测")
            _write(self.root / "report-settings.json", settings)
            flags, _ = detector.parse_flags(record["argv"])
            workload = {k: flags["--"+k.replace("_", "-")] for k in
                        ("dataset_name", "random_input_len", "random_output_len", "seed",
                         "metric_percentiles", "percentile_metrics")
                        if "--"+k.replace("_", "-") in flags}
            server = record["server"]
            keep = ("role", "run_id", "model", "tensor_parallel_size", "pipeline_parallel_size",
                    "data_parallel_size", "kv_connector", "vllm_commit", "vllm_version",
                    "runtime_environment", "launch_argv", "env_snapshot")
            _write(self.root / "benchvision.json", {
                "id": record["id"], "status": record["status"], "eligible": eligible,
                "topology": record["topology_mode"], "validity": record["validity"] if record["drift"] else "未核验",
                "workload": workload, "environment": record["env"].get("runtime_environment"),
                "instances": [{k: m[k] for k in keep if k in m}
                              for m in server.get("instances") or [server]],
            })
            with (self.root / "report-build.log").open("wb") as log:
                for script in (self.resources / "normalize-report.mjs", Path(__file__).with_name("offline.mjs")):
                    subprocess.run([self.node, str(script), str(self.root)], check=True,
                                   stdout=log, stderr=subprocess.STDOUT, timeout=180)
            _log(f"报告 {self.root}/report/report.html")
        except Exception as exc:
            _log(f"报告生成失败 {exc}，见 {self.root}/report-build.log")
