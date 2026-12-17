"""Assemble a single, network-independent HTML file with no external runtime."""
import hashlib
from html import escape
import json
from pathlib import Path
import re

from ..dynamic.metrics import number
from . import panels, server
from .charts import charts, inline, template, total
from .normalize import ASSETS, normalize

BASE = ASSETS.parents[1]


def text(name):
    return (BASE/name).read_text(encoding="utf-8")


def peak(summary):
    events = []
    requests = summary["requests"]
    if not requests or len(requests) != summary["client_summary"].get("num_prompts"):
        return "未验证"
    for row in requests:
        t, d = row["client_start_s"], row["latency_s"]
        if not number(t) or not number(d) or d <= 0:
            return "未验证"
        events.extend([(t, 1), (t+d, -1)])
    current = maximum = 0
    for _, delta in sorted(events):
        current += delta
        maximum = max(current, maximum)
    return maximum


def ratio(rows, role, numerator, denominator):
    def values(name):
        result = {}
        for row in rows:
            if row["role"] != role or row["metric"] != name or row.get("labels"):
                continue
            if row["engine"] in result or row.get("enabled") is False:
                return {}
            result[row["engine"]] = server.delta(row)
        return result
    a, b = values(numerator), values(denominator)
    n, d = total(a.values()), total(b.values())
    return n/d if d and n is not None and a.keys() == b.keys() else None


def kpis(summary, records):
    client = summary["client_summary"]
    duration = client.get("duration")

    def value(k):
        return client[k] if client.get(k) is not None else "未提供"

    def num(v, n=3):
        return f"{v:.{n}f}" if number(v) else "未提供"

    def throughput(key):
        v = client.get(key+"_throughput")
        tokens = client.get("total_"+key+"_tokens")
        if not number(v) and number(tokens) and number(duration) and duration > 0:
            v = tokens/duration
        return num(v, 2)
    qps, cards = client.get("request_throughput"), summary.get("cards")
    per = qps/cards if number(qps) and number(cards) and cards > 0 else None
    cards = [("配置 CC / RR", f'{value("max_concurrency")} / {value("request_rate")}', "RR：请求发送配置"),
             ("客户端峰值在途", peak(summary), "按逐请求开始和结束时间计算"),
             ("总QPS", num(qps), "request/s"), ("全部资源单卡QPS", num(per, 5), "request/s/card"),
             ("完成 / 失败", f'{value("completed")} / {value("failed")}', "客户端计数 · 时长 "+num(duration)+" s"),
             ("平均输入 TPS", throughput("input"), "token/s · 客户端总输入 / bench时长"),
             ("平均输出 TPS", throughput("output"), "token/s · 客户端总输出 / bench时长")]
    for metric in ("e2el", "ttft", "tpot", "itl"):
        suffix = "_"+metric+"_ms"
        stats = [client.get(p+suffix) for p in ("mean", "p50", "p99")]
        if stats[1] is None:
            stats[1] = client.get("median"+suffix)
        cards.append((metric.upper()+" · 平均/P50/P99", " / ".join(num(x, 2) for x in stats),
                      ("ms/token" if metric == "tpot" else "ms")+" · 客户端"))
    for role, key, title, note in (("P", server.CACHED, "P 总缓存命中率（本地 + external）", "% · P缓存总token / P查询token"),
                                   ("D", server.HITS, "D 平均 Prefix Cache 命中率", "% · 本地查询token加权；快照窗口")):
        v = ratio(records, role, key, server.QUERIES)
        cards.append((title, num(v*100 if v is not None else None, 2), note))
    al = ratio(records, "D", server.SPEC[2], server.SPEC[0])
    bonus = (summary.get("spec_acceptance_definition") or {}).get("includes_bonus_token") is True
    cards.append(("平均接受长度 AL（含目标token）" if bonus else "平均接受长度（draft）",
                  num(al+bonus if al is not None else None),
                  ("token/轮 · 1 + " if bonus else "draft token/轮 · ")+"D侧接受增量 / draft轮数"))
    return "".join(f'<div><span>{label}</span><strong>{escape(str(v))}</strong><small>{note}</small></div>'
                   for label, v, note in cards)


def notice(policy):
    if policy.get("mode") == "natural":
        if not (policy.get("runtime_verified") is True and policy.get("synthetic_parameters_absent") is True
                and re.fullmatch("[a-fA-F0-9]{64}", policy.get("evidence_sha256", ""))):
            raise ValueError("自然采纳缺少实际运行配置及证据哈希")
        return ""
    if policy.get("mode") == "synthetic":
        return '<aside id="acceptance-policy-warning"><strong>受控采纳测试 · 不符合自然采纳要求</strong></aside>'
    return '<p class="text-small text-muted" id="acceptance-policy-unverified">采纳策略未验证：不能将本报告标为自然采纳实验。</p>'


def request_block(rows):
    if not rows:
        return ""
    data = [dict(id=r["client_request_id"], input=r["input_tokens"], output=r["output_tokens"],
                 cache=r["cached_tokens"], ttft=r["ttft_s"], latency=r["latency_s"], start=r["client_start_s"],
                 trace=r["trace_id"], server=r["server_request_id"], index=r["source_index"]) for r in rows]
    return template("requests.html", COUNT=str(len(data)), REQUESTS=inline(data))


def render(root):
    root = Path(root)
    config = json.loads((root/"collector-input.json").read_bytes())
    coverage = json.loads((root/"capture/analysis/coverage.json").read_bytes())
    summary, frames, metrics = normalize(root, config, coverage)
    info = panels.metadata(root, config, coverage, summary["client_summary"], frames)
    eplb = panels.eplb(root, config, frames)
    section = ""
    if eplb["series"] or eplb["warnings"] or config.get("eplb_logs"):
        section = (text("eplb-panel.html")+"<script>\n(()=>{\n"+text("eplb-view.mjs").replace("export function", "function")
                   + '\nshowEplb(document.getElementById("eplb"),'+inline(eplb) +
                   ','+inline(config.get("scenario_kind") == "single")
                   + ');\n})();\n</script>')
    source = "本轮本地采集目录"
    contract = dict(run_id=config["run_id"], source=source, template_version="1.5.0", generator="BenchVision Python",
                    asset_sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in sorted(ASSETS.glob("*")) if p.is_file()},
                    default_window="observed_activity_plus_2_samples", raw_points_unchanged=True, full_window_available=True)
    page = template("template.html", TITLE=escape(summary["title"]), STYLES=text("report-style.html"),
                    VIEW=text("report-view.mjs").replace("export function", "function"), NOTICE=notice(summary["acceptance_policy"]),
                    KIND=escape(summary["data_kind"]), SCENARIO=escape(summary["scenario_kind"]), ID=escape(config["run_id"]),
                    CONTEXT=escape(summary["context"]), KPIS=kpis(summary, metrics["records"]), COUNT=str(len(summary["requests"])),
                    PANEL=text("panel.html").replace("OFFLINE_DATA", inline(info)),
                    ORIGIN="模拟数据 · 不是真实测试" if summary["data_kind"] == "simulated" else "真实历史数据",
                    EVIDENCE=escape(summary["evidence_note"]), SUBTITLE=escape(summary["subtitle"]), FACTS="", SOURCE=source,
                    RENDERER=(ASSETS/"charts.js").read_text(encoding="utf-8"), SERVER=server.sections(metrics, frames, summary, section),
                    REQUEST_BLOCK=request_block(summary["requests"]), CONTRACT=escape(json.dumps(contract, ensure_ascii=False, indent=2)),
                    POLICY=inline(dict(acceptance_policy=summary["acceptance_policy"])), **charts(frames))
    dest = root/"report/report.html"
    temp = dest.with_suffix(".tmp")
    temp.write_text(page, encoding="utf-8")
    temp.replace(dest)
    return dest
