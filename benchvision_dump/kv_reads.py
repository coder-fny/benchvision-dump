"""Render numeric Mooncake READ events separately from Prometheus counters."""
from collections import defaultdict
from math import isfinite


def collect(samples, roles):
    reads = []
    for sample in samples:
        target = sample.get("target_id", "")
        role = roles.get(target) or sample.get("role")
        if role not in ("D", "decode") and not (not role and target == "D_log"):
            continue
        for e in sample.get("events", []):
            if e.get("kind") != "mooncake_read":
                continue
            if all(type(e.get(k)) in (int, float) and isfinite(e[k]) and e[k] >= 0
                   for k in ("duration_ms", "bytes", "ranges")):
                reads.append(dict(e, target=target))
    return reads


def panel(reads, seconds, table, distribution, counters=False, status=()):
    html = ""
    if status:
        html += table(["D 节点", "日志采集状态"], status)
    if not reads:
        return html + '<p>未采集到 READ 事件。请检查 D 端是否保留了带传输耗时和字节数的 INFO 文件日志。</p>'
    if not counters:
        html += '<p>传输计数器无有效增量，以下统计取自 D 端 READ 日志。原始指标保持不变。</p>'
    total = sum(e["bytes"] for e in reads)
    html += table(["D 端 READ 事件", "传输 GiB", "全轮平均 MiB/s"],
                  [[len(reads), total / 2**30, total / seconds / 2**20 if seconds else None]])
    html += table(["单次 READ", "均值", "最小", "P50", "P90", "P95", "P99", "最大"],
                  [[label, *distribution([e[key] / scale for e in reads])]
                   for key, label, scale in (("duration_ms", "耗时 ms", 1),
                                              ("bytes", "数据 MiB", 2**20),
                                              ("ranges", "区间数量", 1))])
    groups = defaultdict(list)
    for e in reads:
        groups[e["target"], str(e.get("engine") if e.get("engine") is not None else "-")].append(e)
    rows = []
    for (node, rank), group in sorted(groups.items(), key=lambda pair:(pair[0][0],len(pair[0][1]),pair[0][1])):
        stats = distribution([e["duration_ms"] for e in group])
        rows.append([node, rank, len(group), sum(e["bytes"] for e in group)/2**30, stats[0], stats[2], stats[3], stats[5]])
    html += '<details><summary>各 DP 传输明细</summary>'+table(
        ["节点", "DP", "READ 次数", "传输 GiB", "平均 ms", "P50 ms", "P90 ms", "P99 ms"], rows)+'</details>'
    return html+'<p>一次 READ 可包含多个请求。全轮平均吞吐按客户端总时长计算。仅统计已捕获的事件，缺失部分不作推算。</p>'
