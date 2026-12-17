"""Top-of-report workload and length cards. Only aggregate request lengths here."""
from collections import Counter, defaultdict
from html import escape
from math import ceil
from pathlib import Path

from ..dynamic.metrics import number
from .panels import launch

MISSING = "—"


def show(value):
    if not isinstance(value, str) and not number(value):
        return MISSING
    return str(value).strip() or MISSING


def heading(title):
    path = Path(__file__).resolve().parents[1]/"overview-heading.html"
    if not path.is_file():
        return f"<h1>{escape(title)}</h1>"
    return path.read_text(encoding="utf-8").replace("{{HEADING}}", escape(title))


def cards(items):
    return '<div class="canonical-kpis">' + "".join(
        f'<div><span>{escape(label)}</span><strong>{escape(show(value))}</strong>'
        f'<small>{escape(note)}</small></div>' for label, value, note in items
    ) + '</div>'


def section(key, title, body):
    return (f'<section class="bv-overview bv-{key}" aria-labelledby="bv-{key}-title">'
            f'<h2 id="bv-{key}-title">{title}</h2>{body}</section>')


def strategy(instance):
    args = launch(instance.get("launch_argv") or [])
    parts = []
    for short, name in (("TP", "tensor"), ("DP", "data"), ("PP", "pipeline"),
                        ("PCP", "prefill_context"), ("DCP", "decode_context")):
        key = name + "_parallel_size"
        size = show(instance.get(key) or args.get(key.replace("_", "-")))
        if len(size) <= 10 and size.isascii() and size.isdigit() and int(size) > 0:
            parts.append(short + size)
    if str(args.get("enable-expert-parallel", "")).lower() in ("true", "1"):
        parts.append("EP")
    return " · ".join(parts) or MISSING


def deployment(config, instances):
    targets = config.get("targets", [])
    single = config.get("scenario_kind") == "single"
    by_role = defaultdict(list)
    for instance in instances:
        role = str(instance.get("role")).lower()
        key = {"prefill": "P", "p": "P", "decode": "D", "d": "D"}.get(role)
        if key or single:
            by_role["single" if single else key].append(strategy(instance))

    def combined(role, count):
        values = by_role[role]
        if len(set(values) - {MISSING}) > 1:
            return "混合配置"
        if len(values) != count or MISSING in values:
            return MISSING
        return values[0] if values else MISSING

    if single:
        return "单实例（非 PD 分离）", combined("single", 1)
    # A target can serve several engines. Neither TP ranks nor engines are replicas.
    counts = Counter(role for role, _ in {
        (t["role"], t.get("instance_id") or t["target_id"]) for t in targets
    })
    if not counts:
        return MISSING, MISSING
    roles = [r for r in ("P", "D") if counts[r]]
    topology = "".join(f"{counts[r]}{r}" for r in roles)
    strategies = "\n".join(f"{r}：{combined(r, counts[r])}" for r in roles)
    return topology, strategies


def token_count(v):
    return number(v) and v >= 0 and int(v) == v


def lengths(raw):
    """Keep paired request indices even when timestamp or latency arrays are absent."""
    errors = raw.get("errors") or []
    if not isinstance(errors, list):
        errors = []
    result = []
    for name in ("input_lens", "output_lens"):
        data = raw.get(name)
        if not isinstance(data, list):
            data = []
        # With failures, only use identifiable successful rows or a success-only list.
        if errors and len(errors) == len(data):
            data = [v if not err else None for v, err in zip(data, errors)]
        elif (raw.get("failed") or any(errors)) and len(data) != raw.get("completed"):
            data = []
        result.append([int(v) if token_count(v) else None for v in data])
    return result


def percentile(values, q):
    x = (len(values)-1)*q
    i = int(x)
    return values[i]+(values[min(len(values)-1, i+1)]-values[i])*(x-i)


def decimal(n):
    return f"{n:,.2f}".rstrip("0").rstrip(".")


def histogram(label, values):
    if not values:
        return f'<figure><figcaption>{label}</figcaption>无有效长度样本</figure>'
    lo, hi = values[0], values[-1]
    step = max(1, ceil((hi-lo+1)/8))
    counts = Counter((v-lo)//step for v in values)
    bars = []
    for i in range((hi-lo)//step+1):
        left = lo+i*step
        right = min(hi, left+step-1)
        interval = f"{left:,}" if left == right else f"{left:,}–{right:,}"
        n = counts[i]
        share = n/len(values)*100
        bars.append(f'<div class="bv-bin"><span>{interval}</span>'
                    f'<div><i style="width:{share:.4f}%"></i></div><span>{n:,} 条 · {share:.1f}%</span></div>')
    return (f'<figure><figcaption>{label} · tokens <small>{len(values):,} 条</small></figcaption>'
            + "".join(bars) + '</figure>')


def length_card(label, values, configured):
    note = []
    if not values:
        value = MISSING
        note.append("无逐请求长度")
    elif values[0] == values[-1]:
        value = f"{values[0]:,}"
        note.append(("固定长度" if len(values) > 1 else "单条样本") + f" · {len(values):,} 条")
    else:
        value = "平均 " + decimal(sum(values)/len(values))
        note.append(" · ".join(f"P{p} {decimal(percentile(values, p/100))}" for p in (50, 90, 99)))
        note.append(f"范围 {values[0]:,}–{values[-1]:,} · {len(values):,} 条")
    if show(configured) != MISSING:
        text = show(configured)
        note[-1] += " · 配置 " + (f"{int(text):,}" if text.isdecimal() and len(text) < 16 else text)
    return label+"（tokens）", value, "\n".join(note)


def inputs(client, workload, config, instances, samples):
    topology, parallel = deployment(config, instances)
    x, y = samples
    pairs = [(a, b) for a, b in zip(x, y) if a is not None and b is not None] if len(x) == len(y) else []
    output = sum(b for _, b in pairs)
    ratio = f"{sum(a for a, _ in pairs)/output:.2f} : 1" if output else MISSING
    rate = client.get("request_rate")
    if str(rate).lower() in ("inf", "infinity"):
        rate = "Inf"
    items = [
        ("部署形态", topology, "服务实例 · 按角色统计" if topology != MISSING else "未确认服务拓扑"),
        ("并行策略", parallel, "混合配置详见静态参数" if "混合配置" in parallel else "服务端配置"),
        ("压测数据集", workload.get("dataset_name") or client.get("dataset_name"),
         "随机种子 "+show(workload["seed"]) if workload.get("seed") is not None else "数据集名称"),
        ("并发数 CC", client.get("max_concurrency"), "客户端并发上限"),
        ("请求速率 RR", rate, "不限速" if rate == "Inf" else "request/s"),
        ("请求总数", client.get("num_prompts"), "配置请求数"),
    ]
    plots = []
    for key, label, data in (("input", "输入长度", x), ("output", "输出长度", y)):
        values = sorted(v for v in data if v is not None)
        items.append(length_card(label, values, workload.get("random_"+key+"_len")))
        plots.append(histogram(label, values))
    items.append(("输入输出比", ratio, f"实测平均长度比 · {len(pairs)} 条配对样本" if pairs else "无配对样本"))
    detail = ""
    if any(v is not None for series in samples for v in series):
        detail = ('<details id="bv-lengths" class="bv-lengths"><summary>查看长度分布</summary><div>'
                  + "".join(plots) + '</div><p>按客户端记录的有效请求长度分箱，排除已知失败和缺失值。'
                  '每侧占比以该侧有效样本数为分母。输入输出比仅使用同一请求的成对数据。</p></details>')
    return section("inputs", "输入指标 · 部署与压测配置", cards(items)+detail)

