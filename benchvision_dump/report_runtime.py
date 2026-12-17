"""Check the Python report engine and export the optional identity helper."""
from pathlib import Path
import platform
import shutil
import sys

ROOT = Path(__file__).resolve().parent
FILES = ("report/assets/comparisons.js", "report/assets/timeline.js", "report/assets/timeline.html", "report/assets/charts.js", "report/assets/template.html", "report/assets/catalog.json",
         "report/assets/requests.html", "report/assets/worker.html", "report-view.mjs", "eplb-view.mjs",
         "panel.html", "overview-style.html", "overview-heading.html", "eplb-panel.html", "report-style.html", "dynamic/capture_identity.py", "dynamic/config.example.json")


def doctor(args):
    from . import __version__
    print(f"BenchVision {__version__} · {platform.machine()} · {sys.executable}")
    for name in FILES:
        if not (ROOT/name).is_file():
            raise ValueError(f"报告资源不完整，缺少 {name}")
    from .dynamic.collector import validate
    from .report.generator import render
    print(f"Python {platform.python_version()} · {validate.__module__} · {render.__module__}")
    print("离线报告环境检查通过。动态曲线还需要压测端能访问推理实例的 /metrics。")
    return 0


def export_assets(args):
    target = Path(args.directory).expanduser()
    target.mkdir(parents=True, exist_ok=False)
    folder = target/"scripts/capture-kit/capture"
    folder.mkdir(parents=True)
    for name in ("capture_identity.py", "config.example.json"):
        shutil.copy2(ROOT/"dynamic"/name, folder/name)
    print(f"可选身份采集脚本与配置已导出到 {folder.resolve()}")
    return 0
