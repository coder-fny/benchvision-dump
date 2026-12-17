"""Data for offline charts. Only the view controls execute in the browser."""
import re

from ..dynamic.metrics import diff, dumps, number
from .normalize import ASSETS


def inline(data):
    return dumps(data).replace("<", r"\u003c").replace("\u2028", r"\u2028").replace("\u2029", r"\u2029")


def template(name, **fields):
    source = (ASSETS/name).read_text(encoding="utf-8")
    return re.sub(r"\{\{([A-Z0-9_]+)\}\}", lambda match: fields[match[1]], source)


def total(values):
    values = list(values)
    return sum(values) if values and all(map(number, values)) else None


def completions(frames, roles, engine_rates=None):
    """Track the most recent bad interval so rolling windows recover after a gap."""
    cumulative, rates = [], []
    invalid = {(r, key): -1 for r in roles for key in frames[0][r]}
    start = 0
    for i, f in enumerate(frames):
        while start < i and (f["t"]-frames[start+1]["t"])*60 >= 10:
            start += 1
        rate, completed = [f["t"]], [f["t"]]
        for role in roles:
            changes, speeds = [], []
            for key, cur in f[role].items():
                prev = frames[max(0, i-1)][role][key]
                count = cur["request_success_total"]
                change = diff(prev["request_success_total"], count)
                if change is None or cur.get("request_counter_schema") != prev.get("request_counter_schema") or not cur.get("request_counter_schema"):
                    invalid[role, key] = i
                if i and not cur["counter_rates_allowed"]:
                    # Raw cumulative counts remain useful with unverified identity.
                    invalid[role, key] = i
                changes.append(change)
                target = cur["source_target"]
                a, b = (x["fetch_windows"][target].get("monotonic_mid_ms") for x in (frames[start], f))
                if invalid[role, key] <= start and (f["t"]-frames[start]["t"])*60 >= 10 and number(a) and number(b) and b > a:
                    n = diff(frames[start][role][key]["request_success_total"], count)
                    if n is not None:
                        speed = n/((b-a)/1000)
                        speeds.append(speed)
                        if engine_rates is not None:
                            series = engine_rates.setdefault(role, {})
                            if key not in series:
                                series[key] = [None] * len(frames)
                            series[key][i] = speed
            previous = cumulative[-1][len(completed)] if i else 0
            completed.append(total([previous, total(changes)]))
            rate.append(total(speeds) if len(speeds) == len(changes) else None)
        rates.append(rate)
        cumulative.append(completed)

    def view(label, metric, unit, rows):
        if any(number(v) for row in rows for v in row[1:]):
            return dict(label=label, title="P / D "+("累计完成计数" if metric == "完成" else label),
                        columns=["分钟"]+[r+" "+metric for r in roles], rows=rows,
                        spec=dict(type="line", yLabel=unit, dashed=[False]*len(roles)))
    qps = view("完成速率 QPS", "QPS", "request/s · 约10秒滚动窗", rates)
    counts = view("累计完成", "完成", "请求数（相对采集首点）", cumulative)
    if not (qps or counts):
        return ""
    obj = dict(qps or counts, note="按 P、D 端各自的实际抓取时间计算完成速率。" if qps else "")
    if qps and counts:
        obj["views"] = dict(qps=qps, completed=counts)
    return ('<section id="pd-chart-qps" data-viz-composition><div data-viz-container></div>'
            '<script type="application/json" data-viz-chart>'+inline(obj)+'</script></section>')


def charts(frames, engine_rates=None):
    roles = [r for r in ("P", "D") if frames[0][r]]
    names = " / ".join(roles)

    def chart(key, title, labels, fields, unit):
        columns = [r+" "+l for r in roles for l in labels]
        rows = []
        for i, f in enumerate(frames if fields else []):
            def read(role, field):
                if key != "external":
                    return total(e[field] for e in f[role].values())
                if i == 0:
                    return None
                prev = frames[i-1]
                delta = total(diff(prev[role][eid][field], e[field]) if e["counter_rates_allowed"] else None
                              for eid, e in f[role].items())
                return delta/((f["t"]-prev["t"])*60) if delta is not None else None
            rows.append([f["t"]]+[read(r, k) for r in roles for k in fields])
        return inline(dict(id=key, title=title, columns=["分钟"]+columns, rows=rows,
                           spec=dict(type="line", x="分钟", y=columns, yLabel=unit)))
    defs = {}
    for key, label, unit in (("kv_cache_usage_perc", "KV 占用比例", "比例"), ("num_requests_running", "运行请求数", "请求数"),
                             ("num_requests_waiting", "等待请求数", "请求数")):
        peak = max((e[key] for f in frames for e in f[roles[-1]].values() if number(e[key])), default=0)
        defs[key] = dict(label=label, unit=unit, percent=unit == "比例", max=peak)
    return dict(QPS=completions(frames, roles, engine_rates), BALANCES=inline(dict(defs=defs)), DATA=inline(frames),
                CHART_0=chart("queue", "请求负载 · "+names, ["运行", "等待"],
                              ["num_requests_running", "num_requests_waiting"], "请求数"),
                CHART_1=chart("reason", "等待原因 · "+names, ["capacity", "deferred"],
                              ["num_requests_waiting_by_reason:capacity", "num_requests_waiting_by_reason:deferred"], "请求数"),
                CHART_2=chart("cache", roles[-1]+" engine 均衡", [], [], "比例"),
                CHART_3=chart("external", "外部 KV 查询 / 命中增量", ["查询", "命中"],
                              ["external_prefix_cache_queries_total", "external_prefix_cache_hits_total"], "token/s"))
