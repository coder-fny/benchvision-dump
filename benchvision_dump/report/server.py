"""Server-side snapshots, guarded estimates and specialty plots."""
from collections import defaultdict
from html import escape
import math

from ..dynamic.metrics import diff, number
from ..dynamic.quality import ESTIMATES, SPEC
from .charts import inline, template, total
from .normalize import CATALOG

QUERIES = "prefix_cache_queries_total"
HITS = "prefix_cache_hits_total"
CACHED = "prompt_tokens_cached_total"


def fmt(v):
    return f"{v:,.4f}".rstrip("0").rstrip(".") if number(v) else "缺失"


def delta(row):
    return diff(row.get("before"), row.get("after"))


def histogram(row):
    a, b = row["before"] or {}, row["after"] or {}
    return tuple(diff(a.get(k), b.get(k)) for k in ("count", "sum"))


def quantile(row, q):
    a, b = row["before"]["buckets"], row["after"]["buckets"]
    n, s = histogram(row)
    if not n or s is None or a.keys() != b.keys() or "+Inf" not in a:
        return None
    try:
        bins = sorted((float(k), diff(a[k], b[k])) for k in a)
    except ValueError:
        return None
    if any(v is None or math.isnan(k) for k, v in bins) or bins[-1][1] != n:
        return None
    if any(x[1] > y[1] for x, y in zip(bins, bins[1:])):
        return None
    target, lower, prev = n*q, 0, 0
    for upper, count in bins:
        if count >= target:
            if not math.isfinite(upper):
                return None
            return lower+(upper-lower)*(target-prev)/(count-prev) if s else 0
        lower, prev = upper, count


def describe(row, kind, unit):
    a, b = row["before"], row["after"]
    window = row.get("window_seconds")
    if kind == "counter":
        d = delta(row)
        change = fmt(d)+" "+unit if d is not None else "缺测" if None in (a, b) else "计数回退"
        derived = "不计算"
        if d is not None and row.get("enabled") is not False:
            derived = fmt(d/window)+" "+unit+"/s" if window else "未核验快照窗口，不计算速率"
            if row["metric"] in ESTIMATES and not d:
                derived = "未见有效增长"
        return fmt(a), fmt(b), change, derived
    n, s = histogram(row)

    def display(value):
        return "count="+fmt(value["count"])+"；sum="+fmt(value["sum"]) if value else "缺失"
    if n is None or s is None:
        return display(a), display(b), "缺测" if not a or not b else "计数回退", "不计算"
    derived = fmt(s/n)+" "+unit+"/样本" if n else "无新增样本"
    if n and window and row["metric"] == "mooncake_bytes_transferred":
        derived += "；"+fmt(s/window/1e6)+" MB/s"
    if n and s and a.get("buckets") and b.get("buckets") and row["metric"] != "request_num_preemptions":
        for p in (50, 90, 99):
            v = quantile(row, p/100)
            derived += f"；P{p} "+(fmt(v)+" "+unit+"（桶内线性近似）" if v is not None else "不可估计")
    return display(a), display(b), fmt(n)+" 样本；Δsum="+fmt(s)+" "+unit, derived


def table(group, metrics):
    rows = []
    for name, label, kind, unit in group["metrics"]:
        for row in metrics[name]:
            labels = row.get("labels", {})
            identity = " / ".join([row["role"], row["engine"]]+[f"{k}={v}" for k, v in labels.items()])
            cells = "".join("<td>"+escape(x)+"</td>" for x in (identity, *describe(row, kind, unit)))
            rows.append(f"<tr><td><code>{name}</code><br>{label}</td>{cells}</tr>")
    if not rows:
        return ""
    return ('<details class="server-raw"><summary>查看原始计数与计算明细</summary><div class="table-responsive">'
            '<table class="table"><thead><tr><th>指标</th><th>角色 / engine / 标签</th><th>窗口前累计</th>'
            '<th>窗口后累计</th><th>窗口增量</th><th>派生值</th></tr></thead><tbody>'
            + "".join(rows)+"</tbody></table></div></details>")


def bar(title, unit, values, limit=None):
    if not values:
        return ""
    maximum = limit or max([1]+[v for _, v, _ in values if number(v)])
    roles = list(dict.fromkeys(r["role"] for r, _, _ in values))
    options = {"all": "全部 "+" / ".join(roles), **{r: "仅 "+r for r in roles}}
    items = []
    for row, value, detail in values:
        role = row["role"]
        engine = row["engine"]
        key = role+"/"+engine
        options[key] = role+" / engine "+engine
        identity = role+" / "+engine
        if "position" in row.get("labels", {}):
            identity += " / 位置 "+str(row["labels"]["position"])
        width = min(100, value/maximum*100) if number(value) else 0
        display = fmt(value) if number(value) else "无有效样本"
        note = f'<div class="metric-bar-detail text-small text-muted">{escape(detail)}</div>' if detail else ""
        items.append(f'<div class="metric-item" data-metric-value="{value if number(value) else ""}" '
                     f'data-metric-max="{maximum}" data-plot-role="{role}" data-plot-engine="{escape(key)}">'
                     f'<div class="metric-bar-row"><span class="metric-bar-label">{escape(identity)}</span>'
                     f'<div class="metric-track"><div class="metric-fill metric-{role.lower()}" style="width:{width}%"></div></div>'
                     f'<span class="metric-bar-value">{display}</span></div>{note}</div>')
    select = "".join(f'<option value="{escape(k)}">{escape(v)}</option>' for k, v in options.items())
    return (f'<figure class="metric-plot" aria-label="{title}"><figcaption>{title} '
            f'<span class="text-small text-muted">{unit}</span></figcaption><label class="form-label text-small">'
            f'本图范围<select class="form-select" data-plot-filter aria-label="{title} 筛选">{select}</select></label>'
            f'<div class="metric-scale"><span>0</span><span>{fmt(maximum)} {unit}</span></div>'
            + "".join(items)+'<div class="text-small text-muted">统一全组标尺；筛选仅影响本图。</div></figure>')


def measure(metrics, name, mode="delta", scale=1):
    values = []
    for r in metrics[name]:
        detail, value = "", None
        window = r.get("window_seconds")
        if mode == "delta":
            value = delta(r)
        elif mode == "rate":
            d = delta(r)
            if d and window and r.get("enabled") is not False:
                value = d/window
            detail = "窗口 "+fmt(window)+" 秒" if window else "无已验证的单调快照区间"
        else:
            n, s = histogram(r)
            divisor = n if mode == "mean" else window
            if n and divisor and s is not None:
                value = s/divisor
            if n is not None and s is not None:
                detail = "Δcount="+fmt(n)+"；Δsum="+fmt(s)+("；无新增样本" if n == 0 else "")
        values.append((r, value/scale if value is not None else None, detail))
    return values


def comparison(groups):
    """One chart per specialty. Share scales only across rows of the same unit."""
    limits = {"%": 100}
    for _, unit, values in groups:
        for _, value, _ in values:
            if number(value):
                limits[unit] = max(limits.get(unit, 0), value)
    parts = []
    for title, unit, values in groups:
        if not values:
            continue
        rows = []
        for r, value, detail in sorted(values, key=lambda entry: entry[0]["role"] != "P"):
            role, engine = escape(r["role"]), escape(r["engine"])
            label = engine + " " + " ".join(f"{escape(k)}={escape(v)}" for k, v in r.get("labels", {}).items())
            valid = number(value)
            width = 100*value/limits[unit] if valid and limits.get(unit) else 0
            display = (f"{value:,.2f}" if unit == "ms" else fmt(value)) if valid else "—"
            if valid and unit == "%":
                display += "%"
            rows.append(
                f'<div class="pd-entry" data-side="{role}" data-engine="{engine}" '
                f'data-metric-value="{value if valid else ""}" style="--fill:{width:.5f}%">'
                f'<span class="pd-engine"><b>{role}</b>{label.strip()}</span>'
                '<span class="pd-track" aria-hidden="true"></span>'
                f'<span class="pd-readout">{display}<br><small>{escape(detail)}</small></span></div>')
        parts.append(f'<div class="pd-group" data-name="{escape(title)}">'
                     f'<strong>{escape(title)} <small>{"" if unit == "%" else unit}</small></strong>'
                     f'<div class="pd-entries">{"".join(rows)}</div></div>')
    if not parts:
        return '<p class="text-small">本轮没有可对比的实例数据。</p>'
    return ('<div class="pd-compare" data-mode="bar"><div class="pd-options"></div>'
            + "".join(parts)+'<p class="text-small pd-empty" hidden></p></div>')


def cache(metrics):
    groups = []
    out = ""
    disabled = [r["role"]+" / "+r["engine"] for r in metrics[QUERIES] if r.get("enabled") is False]
    if disabled:
        out = '<p class="text-small">未启用本地Prefix Cache：'+escape("、".join(disabled))+"。不是缺测，也不展示0%命中。</p>"
    for name, queries, title in (
            ("external_"+HITS, "external_"+QUERIES, "外部 KV 命中率"),
            (HITS, QUERIES, "本地前缀缓存命中率"),
            (CACHED, QUERIES, "P 总缓存命中率")):
        matched = {(r["role"], r["engine"]): delta(r) for r in metrics[name] if not r.get("labels")}
        values = []
        for r in metrics[queries]:
            if r.get("labels") or r.get("enabled") is False or (name == CACHED and r["role"] != "P"):
                continue
            q, h = delta(r), matched.get((r["role"], r["engine"]))
            value = h/q*100 if q and h is not None and h <= q else None
            detail = "无新增查询，比例不适用" if q == 0 else "命中 "+fmt(h)+" / 查询 "+fmt(q)
            if q and h == 0:
                detail += "（未命中）"
            values.append((r, value, detail))
        if queries == QUERIES or any(v is not None for _, v, _ in values):
            groups.append((title, "%", values))
    return out+comparison(groups)


def transfer(metrics, events):
    out = ""
    native = any((histogram(r)[0] or 0) > 0 for r in metrics["mooncake_xfer_time_seconds"])
    if events:
        data = [dict(dp=e["dp"], duration=e["duration_ms"], bytes=e["logical_bytes"], time=e["timestamp_raw"],
                     requests=e["request_ids"]) for e in events]
        avg = sum(e["duration"] for e in data)/len(data)
        size = sum(e["bytes"] for e in data)/1e6
        stats = (f"Worker 日志记录 {len(data)} 次成功拉取，平均耗时 {fmt(avg)} ms，"
                 f"平均逻辑传输量 {fmt(size/len(data))} MB/次。调用次数按 worker 统计。")
        if not native:
            stats += "原生耗时直方图没有新增样本。"
        out = template("worker.html", STATS=stats, EVENTS=inline(data))
    elif not native:
        out = '<p class="text-small text-muted">原生耗时直方图无新增样本，本轮也没有可用的 worker READ 日志事件。传输次数、时延和失败率均无法确认。</p>'
    out += bar("平均 KV 传输耗时", "毫秒/传输", measure(metrics, "mooncake_xfer_time_seconds", "mean", .001))
    out += bar("窗口平均传输字节速率", "MB/s", measure(metrics, "mooncake_bytes_transferred", "hist-rate", 1e6))
    out += bar("平均单次传输量", "MB/传输", measure(metrics, "mooncake_bytes_transferred", "mean", 1e6))
    failures = measure(metrics, "mooncake_num_failed_transfers_total")
    if native or any(value for _, value, _ in failures):
        out += bar("原生记录的传输失败计数", "次", failures)
    return out


def acceptance(frames, bonus):
    points = []
    for a, b in zip(frames, frames[1:]):
        def change(name):
            return total(diff(a["D"][key][name], r[name]) if r["counter_rates_allowed"] else None
                         for key, r in b["D"].items())
        n, d = change(SPEC[2]), change(SPEC[0])
        points.append((b["t"], n/d+bonus if d and n is not None else None))
    peak = max((v for _, v in points if number(v)), default=None)
    if peak is None:
        return '<p class="text-small text-muted">平均接受长度折线：尚无逐采样draft/accepted计数，暂不能绘制；不把整轮均值复制成时间曲线。</p>'
    peak = max(1, peak)
    end = frames[-1]["t"]
    svg = ['<figure class="metric-plot" data-snapshot-chart="true"><figcaption>平均接受长度 · 折线图</figcaption>',
           '<svg viewBox="0 0 900 300" role="img" aria-label="平均接受长度随时间变化">']
    for i in range(5):
        y = 250-225*i/4
        svg.append(f'<line x1="58" x2="875" y1="{y}" y2="{y}" stroke="var(--border)"/>'
                   f'<text x="50" y="{y+4}" text-anchor="end" fill="currentColor">{peak*i/4:.2f}</text>'
                   f'<text x="{58+817*i/4}" y="278" text-anchor="middle" fill="currentColor">{end*60*i/4:.1f}s</text>')
    last = None
    for t, value in points:
        if value is None:
            last = None
            continue
        x, y = 58+817*t/end, 250-225*value/peak
        if last:
            svg.append(
                f'<line x1="{last[0]}" y1="{last[1]}" x2="{x}" y2="{y}" stroke="var(--orange)" stroke-width="2"/>')
        svg.append(
            f'<circle cx="{x}" cy="{y}" r="2" fill="var(--orange)"><title>{t*60:.2f}s · {value:.3f} token/轮</title></circle>')
        last = x, y
    return "".join(svg)+"</svg></figure>"


def speculative(metrics, frames, summary):
    proposed = {(r["engine"], r.get("labels", {}).get("position")): delta(r) for r in metrics[SPEC[1]]}
    positions = defaultdict(list)
    for r in metrics["spec_decode_num_accepted_tokens_per_pos_total"]:
        pos = r.get("labels", {}).get("position")
        if pos is not None and pos.isdigit():
            positions[pos].append((delta(r), proposed.get((r["engine"], pos))))
    values = []
    for pos in sorted(positions, key=int):
        pairs = positions[pos]
        n, d = total(x for x, _ in pairs), total(y for _, y in pairs)
        good = d and n is not None and all(x <= y for x, y in pairs)
        values.append((dict(role="D", engine="position "+pos), n/d*100 if good else None,
                       "接受 "+fmt(n)+" / 提出 "+fmt(d)))
    out = bar("逐位置平均接受概率", "%", values, 100)
    if not any(number(v) for _, v, _ in values):
        out += '<p class="text-small text-muted">逐位置平均接受概率：缺少各位置实际提出次数，暂不可计算；不以总draft轮数代替分母。</p>'
    if any(p["status"] == "verified_full_length_every_round" for p in summary["spec_position_proposal_proof"]):
        out += '<p class="text-small text-muted">逐位置提出分母由最大draft长度与每engine的总提出数=长度×轮数核验得到，非无条件使用总轮数。</p>'
    bonus = (summary.get("spec_acceptance_definition") or {}).get("includes_bonus_token") is True
    return out+acceptance(frames, bonus)


def estimates(metrics):
    valid = [r for k in ESTIMATES for r in metrics[k] if r.get("enabled") is not False and delta(r)]
    if not valid:
        return '<p class="text-small text-muted">本轮 FLOPs 与读写计数均未见有效增长。需核对 P、D 的 MFU 开关及模型估算器是否支持。</p>'
    if not any(r.get("window_seconds") for r in valid):
        return '<p class="text-small text-muted">估算计数已有增长。缺少验证通过的服务身份或单调快照区间，暂不计算速率。</p>'
    plots = "".join(bar(title, unit, measure(metrics, key, "rate", scale)) for key, title, unit, scale in zip(
        ESTIMATES, ("每卡估算计算速率", "每卡估算内存读取速率", "每卡估算内存写入速率"),
        ("TFLOP/s", "GB/s", "GB/s"), (1e12, 1e9, 1e9)))
    return f'<div class="metric-plot-grid">{plots}</div>'


def phase_means(metrics):
    fields = next(g["metrics"] for g in CATALOG if g["id"] == "phases")
    groups = []
    for name, label, *_ in fields:
        values = []
        for r, value, _ in measure(metrics, name, "mean", .001):
            count, seconds = histogram(r)
            detail = "缺测或计数回退" if count is None or seconds is None else fmt(count)+" 样本"
            values.append((r, value, detail))
        if any(number(v) for _, v, _ in values):
            groups.append((label, "ms", values))
    return comparison(groups)


def sections(server, frames, summary, eplb):
    metrics = defaultdict(list)
    for row in server["records"]:
        metrics[row["metric"]].append(row)
    plots = {
        "preemption": comparison([
            ("窗口抢占次数", "次", measure(metrics, "num_preemptions_total")),
            ("每请求平均抢占次数", "次/请求", measure(metrics, "request_num_preemptions", "mean"))]),
        "phases": phase_means(metrics),
        "prefix": cache(metrics), "mooncake": transfer(metrics, server["worker_log_events"]),
        "spec": speculative(metrics, frames, summary)}
    audit = server.get("runtime_audit") or {}
    no_spec = not any(delta(r) is not None for key in SPEC for r in metrics[key])
    source = escape(server["source"])
    if server["worker_log_events"]:
        source += "、D 侧 Worker 日志"
    out = ['<div class="server-metrics" id="server-metrics"><h2>服务端专项指标</h2>',
           f'<p>数据来自{source}。仅在快照间隔通过核验时计算速率。</p>']
    order = ("prefix", "phases", "preemption", "mooncake", "spec", "estimates")
    for group in sorted(CATALOG, key=lambda group: order.index(group["id"])):
        key = group["id"]
        if key == "spec":
            out.append(eplb)
        title, note = group["title"], group["note"]
        if key == "estimates":
            # Standalone MFU notices should not inherit the plot grid margins.
            if audit.get("estimates", {}).get("enabled") is False:
                title += " · 未启用"
                content = '<p>服务配置关闭了 MFU 估算。累计值为零不能说明设备没有计算或访存。</p>'
            else:
                content = estimates(metrics)
                if not any(delta(r) is not None for k in ESTIMATES for r in metrics[k]):
                    title += " · 缺少计数"
                elif not any(delta(r) for k in ESTIMATES for r in metrics[k]):
                    title += " · 计数无增长"
        elif key == "spec" and no_spec and metrics[SPEC[0]]:
            disabled = audit.get("spec", {}).get("enabled") is False
            title += " · 未启用" if disabled else " · 缺少计数"
            note = "D 侧未启用推测解码。" if disabled else "D 侧没有可用的 draft 和接受计数，请核对推测解码配置。"
            content = '<p data-spec-status>无法计算接受率和接受长度。</p>'
        elif key in ("prefix", "phases", "preemption"):
            content = plots[key]
        else:
            content = f'<div class="metric-plot-grid">{plots[key]}</div>'
        if key == "mooncake" and server["worker_log_events"]:
            title += f' · {len(server["worker_log_events"]):,} 条成功拉取记录'
        out.append(f'<section class="server-metric-section" id="server-{key}"><h3>{escape(title)}</h3>'
                   f'<p class="text-small text-muted">{escape(note)}</p>{content}'
                   + table(group, metrics)+"</section>")
    out.append('<p class="text-small">重计算：本轮未提供可识别的重计算 token / 请求事件。</p>')
    out.append('<p class="text-small">直方图仅有 sum/count 时展示均值，不编造 P90/P99 或逐请求明细。</p></div>')
    return "".join(out)
