"""Local HTML reports for vllm bench serve, with optional Python metrics collection."""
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


def enabled(argv):
    if os.getenv("BMV_OBSERVER_ENABLE", "1").strip().lower() in {"0", "false", "no", "off"}:
        return False
    if any(x in ("-h", "--help", "--version") for x in argv):
        return False
    if any(x.split("=")[0] in ("--observer", "--observer-config") for x in argv):
        _log("已指定原生 Observer，跳过 BVD 采集器以避免重复采集")
        return False
    if os.getenv("BMV_AUTO_SAVE", "1").strip().lower() in {"0", "false", "no", "off"}:
        if not {"--save-result", "--append-result"}.intersection(argv):
            _log("自动保存已关闭，需要显式指定 --save-result 才能生成报告")
            return False
    return True


def start(argv, run_id, meta=None, router=None):
    if not enabled(argv):
        return None
    settings = {"output_dir": "./benchmark-output"}
    manual = os.getenv("BMV_OBSERVER_CONFIG")
    config_error = False
    if manual:
        try:
            data = json.loads(Path(manual).expanduser().read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("配置应为 JSON 对象")
            settings.update(data)
        except (OSError, ValueError, RuntimeError) as exc:
            _log(f"无法读取 BMV_OBSERVER_CONFIG，使用客户端报告。{exc}")
            config_error = True
    try:
        session = Session(settings, run_id)
        session.root.mkdir(mode=0o700, parents=True, exist_ok=False)
        session.prepare_result(argv)
    except Exception as exc:
        _log(f"无法初始化报告，继续原有 BVD 归档。{exc}")
        return None
    if config_error:
        session.reason = "无法读取 BMV_OBSERVER_CONFIG，请检查文件路径和 JSON 格式"
        return session
    try:
        if not manual:
            from .discovery import discover
            settings.update(discover(detector.bench_target(argv)["base_url"], meta, router))
            _log("自动识别 " + settings["discovery"])
        session.begin(argv)
    except Exception as exc:
        if isinstance(exc, ValueError):
            session.reason = str(exc)
        else:
            session.reason = "服务端采集预检失败，请检查 collector.log 和采集配置"
        session.stop()
        detail = "" if str(exc) == session.reason else f"（{exc}）"
        _log(f"使用客户端报告。{session.reason}{detail}")
    return session


class Session:
    def __init__(self, settings, run_id):
        self.pid = os.getpid()
        self.settings = settings
        self.run_id = run_id
        self.root = Path(settings["output_dir"]).expanduser().resolve() / run_id
        self.capture = self.root / "capture"
        self.process = None
        self.ready = None
        self.reason = None

    def begin(self, argv):
        config = dict(self.settings["capture"], run_id=self.run_id, stop_file="STOP")
        self.interval = float(config.get("interval_ms", 1000)) / 1000
        if not 0 < self.interval <= 60 or config["duration_ms"] <= self.interval*1000:
            raise ValueError("采样间隔或采集时长无效")
        from .capture.launch_scripts import capture_sources
        try:
            copies = capture_sources(self.root, config, os.getenv("BMV_OBS_LAUNCH_SCRIPTS"))
            for target, item in copies.items():
                if "error" in item:
                    _log(f"{target} 启动脚本未保存，{item['error']}")
        except (ValueError, OSError, TypeError) as exc:
            _log(f"启动脚本配置或写入失败，继续采集（{type(exc).__name__}）")
        source = self.root / "collector-input.json"
        _write(source, config)
        with (self.root / "collector.log").open("wb") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "benchvision_dump.dynamic.collector", str(source), str(self.pid)],
                stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        deadline = time.monotonic() + self.settings.get("ready_timeout_seconds", 8 if "discovery" in self.settings else 60)
        while not (self.capture / "SESSION_READY.json").exists():
            if self.process.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError(f"预检失败或超时，见 {self.root}/collector.log")
            time.sleep(0.05)
        self.ready = time.monotonic()
        self.eplb = LogWindow(config)
        if "--save-detailed" not in argv:
            argv.append("--save-detailed")
        _log(f"采集中 {self.root}")

    def prepare_result(self, argv):
        # Use a dedicated filename to prevent a concurrent run being attributed to us.
        target = detector.bench_target(argv)
        extra = []
        if not (target["save"] or target["append"]):
            extra.append("--save-result")
        name = target["result_filename"] or f"bvd_{self.run_id}.json"
        if not target["result_filename"]:
            extra.extend(["--result-filename", name])
        self.path = (Path(target["result_dir"] or ".") / name).resolve()
        self.previous = self.signature()
        if self.previous and not target["append"] and not target["result_filename"]:
            raise FileExistsError(self.path)
        argv.extend(extra)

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
            try:
                self.eplb.finish()
            except Exception as exc:
                _log(f"EPLB 日志读取失败 {exc}")
        proc = self.process
        if proc is None or proc.poll() is not None:
            return
        try:
            if self.ready:
                time.sleep(max(0, self.ready + self.interval + 0.05 - time.monotonic()))
            self.capture.mkdir(exist_ok=True)
            (self.capture / "STOP").touch()
            proc.wait(timeout=2 if not self.ready else self.settings.get("stop_timeout_seconds", 60))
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
            if not self.reason:
                try:
                    self.render_full(record, eligible)
                except Exception as exc:
                    self.reason = "服务端报告构建失败，详见 report-build.log"
                    _log(f"{self.reason}（{exc}）")
            if self.reason:
                from .client_report import render
                render(self.root, record, obj, self.reason)
            _log(f"报告 {self.root}/report/report.html")
        except Exception as exc:
            _log(f"报告写入失败 {exc}")

    def render_full(self, record, eligible):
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
            "topology": self.settings.get("discovery", record["topology_mode"]), "validity": record["validity"] if record["drift"] else "未核验",
            "workload": workload, "environment": record["env"].get("runtime_environment"),
            "instances": [{k: m[k] for k in keep if k in m}
                          for m in server.get("instances") or [server]],
        })
        from .report.generator import render
        import traceback
        with (self.root / "report-build.log").open("w", encoding="utf-8") as log:
            try:
                if self.process is None or self.process.returncode != 0:
                    raise RuntimeError("采集进程异常退出，请检查 collector.log")
                render(self.root)
            except Exception:
                traceback.print_exc(file=log)
                raise
