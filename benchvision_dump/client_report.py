"""Self-contained report for runs without verified server samples."""
from html import escape
import math
from pathlib import Path

from .report import overview
from .capture.detector import parse_flags


def render(root, record, result, reason):
    def value(key):
        v = result.get(key)
        if type(v) is int:
            return f"{v:,}"
        if type(v) is not float or not math.isfinite(v):
            return "—"
        return f"{v:,.3f}".rstrip("0").rstrip(".")

    metrics = [("完成请求", "completed"), ("失败请求", "failed"), ("压测时长 (s)", "duration"),
               ("请求吞吐 (req/s)", "request_throughput"), ("输出吞吐 (token/s)", "output_throughput"),
               ("总吞吐 (token/s)", "total_token_throughput"), ("输入 Token", "total_input_tokens"),
               ("输出 Token", "total_output_tokens")]
    cards = "".join(f"<div>{label}<b>{value(key)}</b></div>" for label, key in metrics)
    rows = ""
    for key, label in (("ttft", "首 Token"), ("tpot", "每输出 Token"), ("itl", "Token 间隔"), ("e2el", "端到端")):
        cells = "".join(f"<td>{value(stat+'_'+key+'_ms')}</td>" for stat in ("mean","median","p90","p99"))
        rows += f"<tr><th>{label}</th>{cells}</tr>"
    model = escape(str(result.get("model_id") or result.get("model") or "未提供模型名"))
    flags, _ = parse_flags(record.get("argv") or [])
    workload = {k: flags.get("--"+k.replace("_", "-")) for k in
                ("dataset_name", "random_input_len", "random_output_len")}
    inputs = overview.inputs(result, workload, {}, [], overview.lengths(result))
    style = Path(__file__).with_name("overview-style.html")
    overview_css = style.read_text(encoding="utf-8") if style.exists() else ""
    html = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>BenchVision · 客户端压测报告</title><style>
body{{font:15px/1.6 system-ui;color:#202b39;background:#f6f8fb;max-width:1024px;margin:5vh auto;padding:0 16px;overflow-wrap:anywhere}}
h1{{font-size:24px}}h2{{font-size:18px;margin:0;background:#eaf1fa;padding:12px 18px}}
section,aside{{background:white;border:1px solid #cad7e6;border-radius:12px;margin:20px 0;overflow:auto}}
aside{{padding:14px;background:#fff6e7;border-color:#e6cb97}}article{{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr))}}
article>div{{padding:18px;color:#516174}}b{{display:block;font-size:24px;color:#202b39}}
table{{border-collapse:collapse;width:100%;white-space:nowrap}}th,td{{text-align:right;padding:10px;border-bottom:1px solid #edf1f6}}th:first-child{{text-align:left}}
body{{--border:#cad7e6;--blue:#2563ba;--background:white;--muted-foreground:#516174}}
</style>{overview_css}{overview.heading("BenchVision · 客户端压测报告")}
<p>{model} · {escape(record["id"])} · {escape(record["status"])}</p>
<aside>仅展示客户端实测数据。{escape(reason)}。未采集的指标以「—」表示。</aside>
{inputs}
<section id="bv-client-results"><h2 style="background:#e5f5ee">输出指标 · 性能测试结果</h2><article>{cards}</article></section>
<section id="bv-client-latency"><h2>延迟（ms）</h2><table><thead><tr><th>指标</th><th>平均</th><th>中位数</th><th>P90</th><th>P99</th></tr></thead><tbody>{rows}</tbody></table></section></html>"""
    folder = root / "report"
    folder.mkdir(exist_ok=True)
    (folder / "report.html").write_text(html, encoding="utf-8")
