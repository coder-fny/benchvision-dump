"""Offline PD report. Inputs are restricted to the selected bvd export."""
import base64
import io
import gzip
import hashlib
import json
import math
import os
import re
import shlex
import zipfile
from html import escape
from pathlib import Path

from .run_id_button import BUTTON as RUN_ID_BUTTON
from . import kv_reads, kv_wait, raw_metrics, report_storage, ep_report, itl_report


def read_export(filename):
    with zipfile.ZipFile(filename) as z:
        names = [x for x in z.namelist() if re.fullmatch(r"runs/[\w.-]+\.json", x)]
        if len(names) != 1:
            raise ValueError("需要仅含一轮压测 的 bvd export ZIP")
        data = json.loads(z.read(names[0]))
        if data.get("schema_version")==3:
            data["run_id"]=data["id"]
        elif data.get("schema") not in ("bvd.pd.1", "bvd.external.1"):
            raise ValueError("未知 BenchVision 记录")
        if names[0] != "runs/"+data["run_id"]+".json":
            raise ValueError("缺少 bvd.pd.1 逐请求采集记录或 ID 不一致")
        restore_environments(data, z)
        ref = data.get("metrics_timeseries",{}).get("path")
        if not ref:
            return data, []
        if ref != "metrics/"+data["run_id"]+".jsonl.gz":
            raise ValueError("缺少本轮时序引用")
        with z.open("runs/"+ref) as f, gzip.GzipFile(fileobj=f) as stream:
            samples = [json.loads(line) for line in stream]
    restore_ratios(samples)
    restore_intervals(samples)
    return data, samples


def restore_environments(data, archive):
    """Rebuild compact server snapshots from this export alone."""
    from .capture import envbaseline, envpolicy
    for node in (data.get("server") or {}).get("instances") or []:
        ref = node.get("env_baseline_id")
        if not ref or "env_delta" not in node:
            continue
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", ref):
            raise ValueError("无效的环境基线 ID")
        item = json.loads(archive.read("env-baselines/" + ref[7:] + ".json"))
        if item.get("id") != ref:
            raise ValueError("环境基线引用不匹配")
        env = dict(envbaseline.validate(ref, item.get("env")))
        node["_env_baseline"] = {k: envpolicy.mask_value(k, v) for k, v in env.items()}
        delta = node["env_delta"]
        env.update(delta.get("added", {}))
        env.update({k: v["to"] for k, v in delta.get("changed", {}).items()})
        for key in delta.get("removed", []):
            env.pop(key, None)
        node["env_snapshot"] = {k: envpolicy.mask_value(k, v) for k, v in env.items()
                                if isinstance(v, str) and not k.startswith("BMV_OBS_")}


def restore_intervals(samples):
    """Replay only validated gap endpoints, offline. Keep real elapsed time."""
    from .capture.metric_values import Series, rates
    previous = {}
    for sample in samples:
        key = sample.get("target_id")
        if not key or sample.get("kind", "vllm") != "vllm" or sample.get("error"):
            continue
        before = previous.get(key)
        previous[key] = sample
        dt = sample.get("interval_s")
        if (not before or not sample.get("gap_s") or sample.get("discontinuity")
                or sample.get("continuity") not in ("identified_gap", "estimated_gap")
                or not dt or not math.isfinite(dt) or dt <= 0
                or not before.get("samples") or not sample.get("samples")
                or sample["timestamp_unix"] <= before["timestamp_unix"]):
            continue
        # Reuse the sampler's per-engine reset and completeness checks. Replay
        # without mark_gap only after the original sampler accepted the delta.
        replay = Series()
        first = replay.update(before["samples"], 0, before.get("identity"))
        last = replay.update(sample["samples"], dt, sample.get("identity"))
        if (not first["complete"] or not last["complete"] or not last.get("delta")
                or last["delta"] != sample.get("delta")):
            continue
        sample["rates"] = rates(last["delta"], dt)
        sample["engine_rates"] = last["engine_rates"]
        sample["interval_average"] = True


def restore_ratios(samples):
    """Older archives retained raw counters but did not compute all rate fields."""
    from .capture.metric_values import Series
    series = {}
    prefixes = tuple("vllm:"+name for name in (
        "prefix_cache_hits_total", "prefix_cache_queries_total",
        "external_prefix_cache_hits_total", "external_prefix_cache_queries_total",
        "spec_decode_num_accepted_tokens_total", "spec_decode_num_draft_tokens_total",
        "spec_decode_num_drafts_total"))
    for sample in samples:
        key = sample.get("target_id")
        if not key or sample.get("error") or sample.get("discontinuity") or sample.get("gap_s"):
            series.pop(key, None)
            if sample.get("error") or not key:
                continue
        if not sample.get("samples") or sample.get("kind","vllm") != "vllm":
            series.pop(key, None)
            continue
        counters = [line for line in sample["samples"] if line.startswith(prefixes)]
        if not counters:
            series.pop(key, None)
            continue
        if key not in series:
            series[key] = Series()
        derived = series[key].update(counters, sample["timestamp_unix"], sample.get("identity"))
        for metric,value in derived.get("rates",{}).items():
            sample.setdefault("rates",{}).setdefault(metric,value)
        for rank,metrics in derived.get("engine_rates",{}).items():
            target = sample.setdefault("engine_rates",{}).setdefault(rank,{})
            for metric,value in metrics.items():
                target.setdefault(metric,value)


def fmt(x):
    if x is None:
        return "缺失"
    if isinstance(x, (float,int)):
        return f"{x:,.3f}".rstrip("0").rstrip(".") if isinstance(x,float) else f"{x:,}"
    return escape(str(x))


def table(headers, rows):
    def tr(row, tag):
        return "<tr>"+"".join(f"<{tag}>{fmt(x)}</{tag}>" for x in row)+"</tr>"
    return '<div class="scroll"><table>'+tr(headers,"th")+"".join(tr(r,"td") for r in rows)+"</table></div>"


STAGE_METRICS = (
    ("request_render_duration", "Render 预处理 ms"),
    ("request_queue_time", "排队 ms"),
    ("request_prefill_time", "预填充 ms"),
    ("request_decode_time", "解码 ms"),
    ("time_to_first_token", "首 token ms"),
    ("e2e_request_latency", "端内 E2E ms"),
)


def stage_mean(series, metric):
    """Weight per-target, engine and request-type means by observation count."""
    prefix = "vllm:" + metric + "_seconds_"
    seconds = count = 0
    for key, sums in series.items():
        target, _, label = key.partition(" / ")
        if label.partition("{")[0] != prefix + "sum":
            continue
        counts = series.get(target + " / " + prefix + "count" + label[len(prefix + "sum"):], [])
        if len(sums) < 2 or len(counts) < 2:
            continue
        if sums[0][0] != counts[0][0] or sums[-1][0] != counts[-1][0]:
            continue
        elapsed = sums[-1][1] - sums[0][1]
        observations = counts[-1][1] - counts[0][1]
        if elapsed >= 0 and observations > 0:
            seconds += elapsed
            count += observations
    return seconds * 1000 / count if count else None


def stage_section(raw):
    rows = [[role] + [stage_mean(series, metric) for metric, _ in STAGE_METRICS]
            for role, series in raw.items()]
    h = '<section id="stages">' + role_heading("stages", "服务端各阶段平均耗时", "both")
    h += table(["角色"] + [title for _, title in STAGE_METRICS],
               [[value if value is not None else "-" for value in row] for row in rows])
    h += ('<p>Render 为 API 服务端的请求预处理耗时，包括按需执行的模板处理、分词和输入构造。'
          '各项按 Prometheus 直方图首尾增量加权平均，计时边界和样本数可能不同，不能直接相加。'
          '没有有效观测时显示 -。</p></div></section>')
    return h, any(value is not None for row in rows for value in row[1:])


def role_heading(key, title, default="P", compare=True):
    options = [("P","P · Prefill"), ("D","D · Decode")]
    if compare:
        options.append(("both","双端对比"))
    buttons = "".join(
        f'<button type="button" role="tab" id="{key}-{role}" aria-controls="{key}-panel" '
        f'data-role="{role}" aria-selected="{str(role==default).lower()}" '
        f'tabindex="{0 if role==default else -1}" class="{"active" if role==default else ""}">{name}</button>'
        for role,name in options)
    return (f'<div class="row"><h2>{title}</h2><div class="switch roles" role="tablist" '
            f'aria-label="{title}" data-group="{key}">{buttons}</div></div>'
            f'<div id="{key}-panel" role="tabpanel" aria-labelledby="{key}-{default}">')


def distribution(values):
    v = sorted(values)
    return [sum(v)/len(v), v[0], *[v[math.ceil(len(v)*p/100)-1] for p in (50,90,95,99)], v[-1]]


BALANCE_FIELDS = ("completed", "prompt_tokens", "generation_tokens", "computed_tokens",
                  "kv_cache_usage_perc", "preemptions")
BALANCE_LABELS = ("成功请求", "输入 Token", "输出 Token", "未命中 Token", "KV 占用峰值 (%)", "抢占次数")


def deployment_nodes(data):
    nodes = {"P": [], "D": []}
    for node in (data.get("server") or {}).get("instances", []):
        role = str(node.get("role", "")).lower()
        key = {"p":"P", "prefill":"P", "kv_producer":"P",
               "d":"D", "decode":"D", "kv_consumer":"D"}.get(role)
        if key:
            nodes[key].append(node)

    return nodes


def parallel_strategy(node):
    args = node.get("launch_argv") or []
    parts = []
    for name, long in (("DP","data"), ("TP","tensor"), ("PP","pipeline")):
        flag = "--"+long+"-parallel-size"
        value = node.get(long+"_parallel_size")
        for i, arg in enumerate(args):
            key, sep, opt = arg.partition("=")
            if key in (flag, "-"+name.lower()):
                value = opt if sep else next(iter(args[i+1:]), None)
        if str(value).isdigit():
            parts.append(name+str(value))
    if "--enable-expert-parallel" in args or "-ep" in args or node.get("enable_expert_parallel") is True:
        parts.append("EP 已开启")
    return " × ".join(parts)


def workload(data):
    from .auto_report import summary
    fields = summary(data)
    concurrency, rate = fields["concurrency"], fields["rr"]
    if rate is None:
        rate_text = "未采集"
    elif str(rate).lower() in ("inf", "+inf", "infinity", "+infinity"):
        rate_text = "不限速 (inf)"
    else:
        rate_text = f"{rate} req/s"
    return [("并发上限", str(concurrency) if concurrency is not None else "未采集"),
            ("目标 Request Rate", rate_text)]


def deployment(data):
    nodes = deployment_nodes(data)
    sim = data.get("simulation")
    topology = "".join(f"{len(group)}{role}" for role,group in nodes.items() if group)
    if not topology:
        topology = "普通部署" if (data.get("server") or {}).get("instances") else "客户端结果"
    if sim:
        topology += " · 模拟"
    items = [("部署形态",topology)]
    for role, title in (("P","P · Prefill"),("D","D · Decode")):
        if not nodes[role]:
            continue
        strategies = list(dict.fromkeys(parallel_strategy(node) or "未采集并行参数" for node in nodes[role]))
        if sim:
            ids = data.get("metrics_timeseries",{}).get("summary",{}).get(role,{}).get("engine_ids",[])
            value = f"模拟进程 · {len(ids)} 组逻辑计数器" if ids else "模拟进程"
        else:
            value = " / ".join(strategies) or "未采集"
        items.append((title,value))
    if not any(nodes.values()):
        instances = (data.get("server") or {}).get("instances", [])
        if instances:
            items.append(("并行策略", " / ".join(parallel_strategy(n) or "未采集" for n in instances)))
    items.extend(workload(data))
    panel = '<div class="deployment">'+''.join(
        f'<div><small>{k}</small><strong>{escape(v)}</strong></div>' for k,v in items)+'</div>'
    return topology, panel


def latency_stats(rows, metrics, token):
    """Use each published statistic independently, then fill gaps from requests."""
    from .report_data import number
    tpot = token == "tpot"
    key, scale = ("tpot_ms", 1) if tpot else ("ttft_s", 1000)
    successful = [r for r in rows if "error" not in r]
    if tpot and successful and all(r.get("output") == 1 for r in successful):
        return ["-"] * 7
    values = [r[key] * scale for r in successful if number(r.get(key))
              and (not tpot or r.get("output") is None or number(r["output"]) and r["output"] > 1)]
    if not values and not rows and not metrics.get("failed"):
        values = [v * 1000 for v in metrics.get(token+"s") or [] if number(v)]
    stats = distribution(values) if values else [None] * 7
    for i, prefixes in enumerate((("mean",), ("min",), ("p50", "median"), ("p90",),
                                  ("p95",), ("p99",), ("max",))):
        for prefix in prefixes:
            raw = metrics.get(prefix + "_" + token + "_ms")
            if number(raw) and not isinstance(raw, bool):
                stats[i] = raw
                break
    return stats


def cache_card(groups, summary):
    """Use ratios of sums across nodes. Don't mix decode KV reads into prefill hits."""
    from .report_data import number
    cache = next((r for r in ("P", "S", "D") if groups.get(r)), None)
    spec = next((r for r in ("D", "S", "P") if groups.get(r)), None)

    def cell(role, label, num, den, length=False):
        items = [summary.get(k, {}).get("delta", {}) for k in groups.get(role, [])]
        text, detail = "-", "未采集完整计数或分母为零"
        if items and all(number(d.get(num)) and number(d.get(den)) for d in items):
            a, b = sum(d[num] for d in items), sum(d[den] for d in items)
            if b and (length or a <= b):
                if length:
                    text = f"{1+a/b:.3f}"
                    detail = f"1 + 接收草稿 {a:,} tokens ÷ {b:,} 轮"
                else:
                    text = f"{100*a/b:.2f}%"
                    detail = f"命中 {a:,} ÷ 查询 {b:,} tokens"
        prefix = role+" · " if role in ("P", "D") else ""
        return f'<div title="{detail}"><small>{prefix}{label}</small><b>{text}</b></div>'

    cells = [cell(cache, "本地命中率", "local_hits", "local_queries"),
             cell(cache, "外部命中率", "external_hits", "external_queries"),
             cell(spec, "平均接收长度", "accepted_tokens", "drafts", True)]
    return ('<article id="cache-summary"><strong>Prefix Cache · 投机解码</strong>'
            '<small>% / tokens</small><div>' + "".join(cells) + '</div></article>')


def latency_cards(rows, metrics=None, itl=None, overview=""):
    if itl is None:
        itl = itl_report.summarize(metrics or {})[0]
    panels = []
    for label, token in (("TTFT · 首 Token 延迟", "ttft"), ("TPOT · 每输出 Token 耗时", "tpot"), ("ITL · 流式输出间隔", "itl")):
        stats = itl if token == "itl" else latency_stats(rows, metrics or {}, token)
        cells = []
        for name, idx in (("平均", 0), ("P50", 2), ("P90", 3)):
            value = stats[idx]
            text = "-" if value == "-" else "—" if value is None else (f"{value:.6f}" if 0<value<0.01 else f"{value:,.2f}")
            if token == "itl" and value is not None:
                text = f"{value:,.3f}"
            cells.append(f'<div><small>{name}</small><b>{text}</b></div>')
        panels.append(f'<article><strong>{label}</strong><small>ms</small><div>{"".join(cells)}</div></article>')
    return '<div class="latency-cards">'+''.join(panels)+overview+'</div>'


def rank_balance(group, summary):
    ids = set(map(str, summary.get("engine_ids", [])))
    for sample in group:
        ids.update(sample["engines"])
    result = {}
    for rank in sorted(ids, key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else x)):
        history = [s["engines"].get(rank, {}) for s in group]

        def delta(key):
            if len(history) < 2 or summary.get("resets"):
                return None
            series = [e.get(key) for e in history]
            if None in series or any(b < a for a, b in zip(series, series[1:])):
                return None
            return series[-1] - series[0]

        values = [delta(key) for key in BALANCE_FIELDS]
        if values[3] is None and all("computed_tokens" not in e for e in history):
            cached = delta("cached_tokens")
            if cached is not None and values[1] is not None and cached <= values[1]:
                values[3] = values[1] - cached
        values[4] = max((100 * e["kv_cache_usage_perc"] for e in history
                         if e.get("kv_cache_usage_perc") is not None), default=None)
        result[rank] = values
    return result


def launch_environment_table(node):
    from .capture import envpolicy
    info = node.get("launch_env") or {}
    if not info:
        return ""
    labels = {"unset_declared":"声明 unset，进程中未见", "added":"新增", "changed":"修改", "removed":"已移除",
              "same":"声明，未观测到变化", "absent":"声明，进程中未见", "present":"声明，进程中可见"}
    env = node.get("env_snapshot") or {}
    baseline = node.get("_env_baseline") if info.get("baseline") else None
    rows = []
    if baseline is not None:
        labels["same"] = "未变化"
    for key, entry in sorted(info["variables"].items()):
        status = entry["status"]
        value = env.get(key) if status not in ("removed", "absent", "unset_declared") else None
        if value is not None:
            value = envpolicy.mask_value(key, value) if value else "（空字符串）"
        where = ", ".join(map(str, entry["lines"])) or "-"
        row = [key, labels[status]]
        if baseline is not None:
            old = baseline.get(key)
            row.append("-" if old is None else envpolicy.mask_value(key, old) if old else "（空字符串）")
        rows.append(row + [value if value is not None else "-", where])
    note = ("对比启动脚本执行前和服务进程入口的环境。变化也可能来自子脚本或解释器。"
            if info.get("compared") else "仅匹配启动脚本的声明与进程环境，未采集启动前基线。")
    title = "启动脚本环境变量 · " + info["script"] if info.get("script") else "父 Shell 环境差异"
    if info.get("origin") == "direct_exec":
        title += "（推断）"
        note = "根据工作目录中唯一匹配的 exec 命令和导出值推断脚本。仅列出声明和进程值，无法确定启动前的值。"
    if info.get("origin") == "inferred":
        title += "（推断）"
        note = "根据父脚本调用和 exec 命令推断入口。状态相对父 Shell 初始环境及可识别的静态导出，进程值来自实际快照。"
    if not info.get("script"):
        note = "未识别到入口脚本。相对父 Shell 初始环境的变化可能来自终端设置或脚本，无法确认来源。"
    if info.get("baseline"):
        title = "安装环境差异" if info["baseline"] == "install" else "环境基线差异"
        if info.get("script"):
            title += " · " + info["script"] + ("（推断）" if info.get("origin") in ("direct_exec","inferred") else "")
        note = "差异可能来自终端设置、环境激活或启动脚本。"
        if baseline is not None and node.get("env_baseline_id"):
            ref = node["env_baseline_id"].removeprefix("sha256:")[:12]
            note = f"基线 SHA-256 前 12 位 {escape(ref)}。"+note
    columns = ["变量", "状态"]
    if baseline is not None:
        columns.append("安装基线" if info["baseline"] == "install" else "基线值")
    columns.extend(["服务启动值", "脚本行号"])
    return ('<h3>'+escape(title)+' · '+escape(node.get('role') or '服务端')+'</h3><small>'+note+
            '行号仅表示脚本中出现该声明，无法确认分支是否执行。</small>'+
            (table(columns, rows) if rows else "<p>未发现环境变更。</p>"))


def launch_block(node):
    """Render the environment and argv as a pasteable shell command."""
    from .capture import envpolicy
    env = node.get("env_snapshot") or {}
    lines = []
    if node.get("cwd"):
        lines.append("cd -- " + shlex.quote(node["cwd"]) + " || exit 1")
    for key, entry in sorted((node.get("launch_env") or {}).get("variables", {}).items()):
        if node["launch_env"].get("script") and entry["status"] == "removed" and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            lines.append("unset " + key)
    if not env and not lines:
        lines.append("# 没有可展示的环境变量")
    for key, value in sorted(env.items()):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or not isinstance(value, str):
            continue
        if envpolicy.is_sensitive(key) or value == envpolicy.MASK:
            lines.append('export '+key+'="${'+key+':?已脱敏，请先设置 '+key+'}"')
        else:
            lines.append("export " + key + "=" + shlex.quote(value))
    argv = envpolicy.launch_argv(node["launch_argv"])
    if any(envpolicy.MASK in arg for arg in argv):
        lines.append("# 命令含脱敏参数，请先补填")
    parts = []
    for arg in argv:
        if not parts or arg.startswith("--"):
            parts.append([])
        parts[-1].append(arg)
    lines.extend(["", " \\\n    ".join(shlex.join(part) for part in parts)])
    return "\n".join(lines).lstrip("\n")


def command_details(meta):
    """Only format recorded argv. Never derive a process from a script or result."""
    client = meta.get("reproduction") or {}
    if not client.get("launch_argv") and meta.get("argv"):
        client = dict(launch_argv=meta["argv"], provenance="归档入口参数")
    observed = (meta.get("process_observation") or {}).get("processes", [])
    nodes = (meta.get("server") or {}).get("instances", [])
    servers = meta.get("server_reproduction") or {}
    sources = []
    entries = []
    comparisons = []

    def add(title, node, label):
        sources.append(node)
        saved = node.get("recorded_text") if meta.get("recovered") else None
        if not saved and not node.get("launch_argv"):
            return
        provenance = node.get("provenance") or "归档 argv"
        provenance = {"submitted argv":"由采集器提交的参数", "procfs":"Linux 进程快照 · /proc",
                      "KERN_PROCARGS2":"macOS 进程快照 · KERN_PROCARGS2",
                      "python argv":"Python 运行时参数"}.get(provenance, provenance)
        entries.append('<div class="recorded-command"><div class="row"><h3>'+escape(title)+'</h3>'
                       '<button type="button" class="copy-launch" aria-live="polite">'+
                       escape(label)+'</button></div><small>'+escape(provenance)+
                       '</small><pre>'+escape(saved or launch_block(node))+'</pre></div>')

    for node in nodes:
        role = node.get("target_id") or node.get("role") or "服务端"
        if role=="S": role="服务端"
        local = servers.get(node.get("run_id")) or {}
        source = {**node, **local, "role": role}
        env = {**(local.get("env_snapshot") or {}), **(node.get("env_snapshot") or {})}
        for key in node.get("env_delta", {}).get("removed", []):
            env.pop(key, None)
        for key, entry in (source.get("launch_env") or {}).get("variables", {}).items():
            if entry["status"] in ("removed", "absent", "unset_declared"):
                env.pop(key, None)
        source["env_snapshot"] = env
        if (source.get("launch_env") or {}).get("baseline") and "_env_baseline" in source:
            comparisons.append(launch_environment_table(source))
        else:
            entries.append(launch_environment_table(source))
        if not source.get("launch_argv") and not source.get("recorded_text"):
            target = role + " " + str(node.get("url") or "")
            note = node.get("metadata_note") or "指标采样不包含进程参数"
            entries.append("<p>"+escape(target)+" 未记录服务启动命令。"+escape(note)+"。</p>")
        elif node.get("metadata_note"):
            entries.append("<p>"+escape(role+" · "+node["metadata_note"])+"</p>")
        add(role, source, f"复制 {role} 命令及环境变量")
    if client.get("launch_argv") or client.get("recorded_text"):
        if client.get("provenance") in ("procfs", "KERN_PROCARGS2", "python argv", "历史 HTML 命令快照"):
            add("压测进程", client, "复制压测命令")
        else:
            add("压测入口", client, "复制入口命令")
    for node in observed:
        main = node.get("pid") == client.get("pid")
        title = ("实际进程" if main else "子进程") + " · PID " + str(node.get("pid"))
        add(title, node, "复制压测命令" if len(observed)==1 else "复制进程命令")
    if not observed and client.get("provenance") not in ("procfs","KERN_PROCARGS2","python argv","历史 HTML 命令快照"):
        entries.append('<p>未采集到实际压测进程的 argv。仅展示已有记录，不从脚本或结果参数推算。</p>')
    h = ""
    if comparisons:
        h += '<details open id="env-diff"><summary>环境变量基线与差异</summary>'
        h += "".join(comparisons) + "</details>"
    h += '<details><summary>启动与压测命令及环境变量</summary>'
    h += '<small>按采集到的参数边界进行 Shell 转义。环境变量包含进程快照和已记录的启动变更，敏感值需补填。入口和进程是同一次执行的不同视图，请勿重复启动。</small>'
    h += "".join(entries) + "</details>"
    files = {}
    for source in sources:
        for item in source.get("scripts", []):
            key = (os.path.normpath(item["path"]),item.get("sha256"))
            files.setdefault(key,item)
    return h, files


def replay(meta):
    opt = meta["client"]
    nodes = meta["server"]["instances"]
    model = meta.get("model_config") or {}

    def option(node, key):
        argv = node.get("launch_argv") or []
        for i, arg in enumerate(argv):
            if arg.startswith(key+"="):
                return arg.split("=", 1)[1]
            if arg == key and i+1 < len(argv):
                return argv[i+1]

    def values(key):
        vals = [option(node, key) for node in nodes]
        if not any(vals):
            return None
        if len(set(vals)) == 1:
            return vals[0]
        return " / ".join((n.get("target_id") or n["role"])+" "+(v or "—") for n,v in zip(nodes,vals))

    def block(title, rows):
        pairs = "".join(f"<dt>{escape(k)}</dt><dd>{fmt(v)}</dd>" for k,v in rows if v is not None)
        return f'<div class="spec"><h3>{title}</h3><dl>{pairs}</dl></div>'

    def span(key):
        if opt.get("min_"+key) is None or opt.get("max_"+key) is None:
            return None
        if opt["min_"+key] == opt["max_"+key]:
            return f'{opt["min_"+key]:,} tokens'
        return f'{opt["min_"+key]:,}–{opt["max_"+key]:,} tokens'

    h = '<section id="replay"><h2>复现配置</h2><div class="specs">'
    h += block("模型与推理", [
        ("服务模型",opt["model"]), ("架构",(model.get("architectures") or [None])[0]),
        ("加载方式","本机模拟 · 无推理" if meta.get("simulation") else values("--load-format")),
        ("精度",values("--dtype")), ("上下文上限",values("--max-model-len"))])
    h += block("压测负载", [
        ("请求总数",opt["count"]),*workload(meta),
        ("输入长度",span("input")),("输出长度",span("output")),
        ("随机种子",opt.get("seed"))])
    service = []
    for node in nodes:
        role = node["role"]
        label = node.get("target_id") or role
        service.append(("服务端" if role=="S" else label+" 端",node.get("url") or opt.get(role.lower())))
        if label != role and parallel_strategy(node):
            service.append((label+" 并行策略",parallel_strategy(node)))
        devices = node.get("env_snapshot",{}).get("ASCEND_RT_VISIBLE_DEVICES")
        if devices:
            service.append((label+" 端 NPU",devices))
    dp,tp = values("--data-parallel-size"),values("--tensor-parallel-size")
    if dp and tp:
        service.append(("并行配置",f"DP {dp} × TP {tp}"))
    connectors = []
    for node in nodes:
        try:
            connector = json.loads(option(node,"--kv-transfer-config") or "{}").get("kv_connector")
            if connector and connector not in connectors:
                connectors.append(connector)
        except (ValueError,AttributeError):
            pass
    if connectors:
        service.append(("KV 传输"," / ".join(connectors)))
    h += block("服务部署",service)+'</div>'

    def detail(title, body, *, expanded=False):
        return ('<details open>' if expanded else '<details>')+'<summary>'+escape(title)+'</summary>'+body+'</details>'

    runtime = [("轮内盐值",opt.get("salt")),("Block 大小",values("--block-size")),
               ("最大序列数",values("--max-num-seqs")),("批次 Token 上限",values("--max-num-batched-tokens")),
               ("显存利用率配置",values("--gpu-memory-utilization")),("镜像",meta.get("image")),
               ("运行环境",meta.get("runtime")),("源码版本",meta.get("pins"))]
    runtime_html = block("环境快照",runtime)
    for name,value in [("软硬件与依赖",meta.get("environments")),("客户端配置",meta.get("config"))]:
        if value:
            runtime_html += detail(name, "<pre>"+escape(json.dumps(value,ensure_ascii=False,indent=2))+"</pre>")
    h += detail("运行环境与精确参数",runtime_html, expanded=True)
    commands, files = command_details(meta)
    h += commands
    return h + script_details(meta, files) + '<small>完整采集记录见原始 ZIP。复用盐值前请隔离历史缓存。</small></section>'


def script_details(meta, files):
    def detail(title, body):
        return '<details><summary>'+escape(title)+'</summary>'+body+'</details>'

    def code(text):
        return '<pre>'+escape(text)+'</pre>'

    h = ""
    scripts = ""
    snapshots = {}
    for (path,_),item in files.items():
        name = re.sub(r'[^\w. -]', '_', Path(path).name).lstrip(". ") or "script"
        if name in snapshots:
            name = f"{len(snapshots)}-{name}"
            while name in snapshots:
                name = "_"+name
        if isinstance(item.get("text"),str):
            snapshots[name] = item["text"]
        scripts += detail(name,code(item.get("text",item.get("omitted","读取失败"))))
    # Legacy exports only stored contents, without verified filenames.
    for key in ("orchestration", "launch_script", "benchmark_script", "generator"):
        name = key + ".txt"
        if meta.get(key):
            scripts += detail(name,code(meta[key]))
            snapshots.setdefault(name,meta[key])
    if snapshots:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf,"w",compression=zipfile.ZIP_DEFLATED) as archive:
            for name,body in snapshots.items():
                archive.writestr(name,body)
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        filename = "scripts-"+re.sub(r"[^\w.-]", "_", meta["run_id"])+".zip"
        h += (f'<div class="row snapshot-row"><strong>脚本快照 · {len(snapshots)} 个文件</strong>'
              f'<a id="scriptsZip" download="{filename}" href="data:application/zip;base64,{encoded}">下载脚本 ZIP</a></div>'
              '<small>仅包含本轮采集到的脚本，不含运行依赖、模型和服务状态文件。</small>')
    if scripts:
        h += detail("查看脚本快照",scripts)
    return h


def render(args):
    if Path(args.archive).suffix.lower() in (".html",".htm"):
        from .legacy_report import read_summary
        data, samples = read_summary(args.archive)
    else:
        data, samples = read_export(args.archive)
    from .report_data import normalize, number
    data, fields, records, groups_by_role = normalize(data, samples)
    rows = [r for r in records if "error" not in r]
    metrics = data.get("metrics") or {}
    info = data.get("metrics_timeseries") or {}
    opt = data["client"]
    n, seconds = fields["done"], fields["seconds"]
    def values(key):
        return [r[key] for r in rows if number(r.get(key))]
    def total(k):
        amount = metrics.get("total_"+("input" if k=="prompt" else "output")+"_tokens")
        if amount is not None:
            return amount
        return sum(values(k)) if rows and len(values(k))==len(rows) else None
    def throughput(key, amount):
        rate = metrics.get(key+"_throughput")
        return rate if rate is not None else amount/seconds if seconds and amount is not None else None
    timed = bool(rows and seconds and all(number(r.get("end")) and r["end"]<=seconds for r in rows))
    start = data.get("start_unix")
    if start is None:
        start = min((s["timestamp_unix"] for s in samples),default=0)
    duration = max([1]+[s["timestamp_unix"]-start for s in samples]) if samples else max(1,seconds or 0)
    meta = data
    sim = data.get("simulation",False)
    missing = []
    if data.get("client_only"):
        missing.append("客户端结果 · 服务端身份或就绪状态未验证")
    if metrics.get("failed") or len(rows)!=len(records):
        missing.append("存在失败请求")
    if not timed:
        missing.append("缺少逐请求完成时间，未生成客户端时间曲线")
    if timed and metrics.get("start_times") and not metrics.get("request_start_times") and not metrics.get("request_end_times"):
        missing.append("客户端以首个请求发出为 0 秒，完成时间由相对开始时间加请求耗时得到。窗口使用原压测总时长。")
    if not records:
        missing.append("无可对齐的逐请求明细")
    if data.get("metrics_collection_error"):
        missing.append("采样异常："+str(data["metrics_collection_error"]))
    if data.get("recovered"):
        missing.append("从历史 HTML 恢复，未保存每个 DP 的原始计数和独立曲线")
    points = {}
    balance = {}
    cards = ""
    target_roles = {key:side for side,keys in groups_by_role.items() for key in keys}
    for role,keys in groups_by_role.items():
        points[role]=[]
        balance[role]={}
        for target in keys:
            summary = info.get("summary",{}).get(target,{})
            delta = summary.get("delta",{})
            group = [s for s in samples if s["target_id"]==target and (s.get("engines") or s.get("rates"))]
            if summary.get("estimated"):
                missing.append(f"{target} 跨缺口累计值为估算，服务身份未核实")
            if not summary.get("identity_verified") or summary.get("incomplete"):
                missing.append(target+" 引擎或采样连续性未完全验证")
            if len(keys)==1 and n is not None and delta.get("completed")!=n:
                missing.append(target+" 完成计数与客户端成功数不一致或缺失")
            prefix = target+"/" if len(keys)>1 else ""
            ranks = rank_balance([s for s in group if s.get("engines")], summary)
            balance[role].update({prefix+k:v for k,v in ranks.items() if any(x is not None for x in v)})
            cards += '<article data-node="'+role+'"><h3>'+escape(target)+'</h3>'
            if balance[role]:
                cards += table(["DP", *BALANCE_LABELS], [[k,*v] for k,v in ranks.items()])
            cards += table(["观测指标","数值"],list(summary.get("peak",{}).items())+list(delta.items()))+'</article>'
            for s in group:
                point = dict(t=s["timestamp_unix"]-start,**s.get("rates",{}))
                for key in ("num_requests_running","num_requests_waiting","kv_cache_usage_perc"):
                    vals = [e.get(key) for e in s.get("engines",{}).values()]
                    if vals and None not in vals:
                        point[key] = max(vals)*100 if key.startswith("kv_") else sum(vals)
                point["dp"] = {
                    prefix+rank: {**s.get("engine_rates", {}).get(rank, {}),
                           "kv_cache_usage_perc": values["kv_cache_usage_perc"]*100 if values.get("kv_cache_usage_perc") is not None else None,
                           **{k: values.get(k) for k in ("num_requests_running", "num_requests_waiting")}}
                    for rank, values in s.get("engines",{}).items()
                }
                if "completed" in s.get("delta", {}):
                    point["cumulativeDelta"] = s["delta"]["completed"]
                if s.get("interval_s"):
                    point["elapsed"] = s["interval_s"]
                if s.get("interval_average"):
                    point["bridge"] = "估算" if s["continuity"] == "estimated_gap" else "区间"
                point["target"]=target
                points[role].append(point)
    if not any(balance.values()) and not data.get("recovered"):
        missing.append("无可用的逐 DP 增量，不计算负载不均衡率")
    log_samples = data.get("saved_events") or samples
    transfers = kv_reads.collect(log_samples, target_roles)
    log_status = [(s["target_id"], s["kv_log_status"]) for s in log_samples if s.get("kv_log_status")]
    if "P" in groups_by_role and "D" in groups_by_role and not transfers and not any("transfer_bytes" in v.get("delta",{}) for v in info.get("summary",{}).values()):
        missing.append("缺少 KV 传输字节计数，不能根据块数推断带宽")
    devices = [s for s in samples if s.get("devices")]
    if not devices and any(t.get("kind")=="npu" for t in info.get("targets",[])):
        missing.append("缺少 NPU 硬件采样")
    if any(s.get("error") for s in samples):
        missing.append("存在采集错误，见采样详情")
    digest = hashlib.sha256(Path(args.archive).read_bytes()).hexdigest()
    from datetime import datetime, timezone, timedelta
    date = datetime.fromtimestamp(start,timezone(timedelta(hours=8))).strftime("%Y.%m.%d") if start else str(data.get("started_at") or (data.get("config") or {}).get("date") or "")[:10]
    if re.match(r"^\d{8}-",date):
        date = date[:4]+"."+date[4:6]+"."+date[6:8]
    topology, deployment_panel = deployment(data)
    nodes = deployment_nodes(data)
    title = "PD 分离" if all(nodes.values()) else "单 P" if nodes["P"] else "单 D" if nodes["D"] else topology
    host = "历史 HTML 恢复" if data.get("recovered") else "本机模拟" if sim else "Benchmark"
    run_meta = f'<meta name="benchvision-run-id" content="{escape(data["run_id"])}">'
    h = STYLE.replace('<title>', run_meta+'<title>', 1)+f'<header><div class="top"><div class="logo"><i></i>BenchVision　<small>Benchmark Report</small></div><span class="tag">{topology}　/　{host}</span></div></header><main>'
    h += f'<div class="row hero"><div><div class="over">{escape(date)}　 /　 SINGLE RUN　 /　 {escape(data["run_id"])}{RUN_ID_BUTTON}</div><h1>{title} · {escape(Path(str(opt.get("model") or "模型未采集")).name)} <span class="label">{topology}</span></h1></div>'
    if records:
        h += f'<button id="csv" class="outline">↓　导出 {len(records):,} 条请求</button>'
    h += '</div>'
    h += deployment_panel
    h += '<div class="jump">'+''.join(f'<a href="#{key}">{label} ↓</a>' for key,label in [('tokens','请求与吞吐趋势'),('lengths','长度分布'),('loads','DP 负载均衡分析'),('ep','EP 负载均衡分析'),('kv','KV 传输'),('npu','NPU 采样'),('requests','逐请求明细'),('allmetrics','全部原始指标'),('replay','复现配置')])+'</div>'
    kpis=[("吞吐 · QPS",fmt(fields["qps"]),"实测完成请求数 / 秒"),
          ("成功请求",fmt(n),f'总用时 {seconds:.3f} s' if seconds else "时长未采集"),
          ("输入 TPS",fmt(throughput("input",total("prompt"))),fmt(total("prompt"))+" tokens"),
          ("输出 TPS",fmt(throughput("output",total("output"))),fmt(total("output"))+" tokens")]
    h += '<div class="grid">'+''.join(f'<article class="kpi">{label}<b>{v}</b><small>{sub}</small></article>' for label,v,sub in kpis)+'</div>'
    itl, bins, step = itl_report.summarize(metrics)
    h = h.replace('<title>',itl_report.metadata(itl)+'<title>',1)
    if any(x is not None for x in itl):
        h = h.replace('<a href="#lengths">','<a href="#itl">ITL 分布 ↓</a><a href="#lengths">',1)
    h += latency_cards(rows,metrics,itl,cache_card(groups_by_role,info.get("summary",{})))
    h += '''<section class="card" id="tokens">
    <div class="row"><h2>请求与吞吐趋势</h2><div class="switch" id="source">
    <button data-side="client">客户端</button><button data-side="P">P · Prefill</button><button data-side="D">D · Decode</button><button data-side="both">双端对比</button></div></div>
    <div class="switch" id="tabs"></div><select id="series" aria-label="趋势指标"></select>
    <div class="row"><small id="basis"></small>
    <label id="windowLabel">窗口　<select id="windowSize"><option>5</option><option>1</option><option>10</option><option>30</option></select> 秒</label>
    <label id="serverWindowLabel">展示窗口　<select id="serverWindow" aria-label="服务端展示窗口"></select></label>
    <div class="switch" id="scope"><button data-mode="total">全部 DP 合计</button><button data-mode="ranks">各 DP 多线</button></div></div>
    <div id="chart"></div><div id="rankLegend"></div><small id="hint"></small></section>'''

    if values("e2e_s"):
        latency=distribution(values("e2e_s"))
        h += f'<section class="card"><h2>端到端延迟分布</h2><small>横轴为请求耗时（秒）</small><div id="histogram"></div><div class="row sub"><small>P50　{latency[2]:.3f} s</small><strong class="em">P95　{latency[4]:.3f} s</strong><small>P99　{latency[5]:.3f} s</small></div></section>'
    h += itl_report.panel(itl,bins,step)
    peak_active = metrics.get("max_concurrent_requests")
    peak_label = "请求峰值并发"
    if timed and all(number(r.get("start")) for r in records) and all(number(r.get("end")) for r in records):
        peak_label = "瞬时峰值并发"
        active = peak_active = 0
        for _,diff in sorted((r[k],v) for r in records for k,v in (("start",1),("end",-1))):
            active += diff
            peak_active = max(peak_active,active)
    h += '<section><h2>实测负载与链路</h2>'
    h += table([peak_label,"输入总量","输出总量"],[[peak_active,total("prompt"),total("output")]])
    if peak_label == "瞬时峰值并发" and number(metrics.get("max_concurrent_requests")):
        h += "<p>瞬时峰值按请求起止时间计算。客户端原始 max_concurrent_requests 为 " + fmt(metrics["max_concurrent_requests"]) + "，统计口径可能不同。</p>"
    if values("blocks"):
        h+=f'<p>P 返回的 KV 列表项数　{fmt(sum(values("blocks")))}</p>'
    if groups_by_role:
        summary_rows=[]
        for target in target_roles:
            d=info.get("summary",{}).get(target,{}).get("delta",{})
            def hit_cell(tier):
                hits, queries = d.get(tier+"_hits"), d.get(tier+"_queries")
                if not number(queries) or not number(hits):
                    return "未采集"
                if not queries:
                    return "无查询"
                percent = 100 * hits / queries
                rate = "<0.001%" if 0 < percent < 0.001 else fmt(percent)+"%"
                return f"{rate} · {fmt(hits)} / {fmt(queries)}"
            summary_rows.append([target,d.get("completed"),hit_cell("local"),hit_cell("external"),
                                 d.get("computed_tokens"),d.get("preemptions")])
        h+=table(["节点","完成","本地前缀命中","外部前缀命中","未命中 Token","抢占"],summary_rows)
        h+='<p>Prefix Cache 分别展示命中率及命中 / 查询 token 数。本地和外部各用本层查询量作分母，命中率不能直接相加。外部命中不能单独证明 KV Pool 命中。</p>'
    if rows and all(r.get("output")==1 for r in rows):
        h+='<p>每条请求仅输出 1 个 token，无后续 token 可计算 TPOT。</p>'
    h+='</section><section><h2>数据核验</h2>'+escape("　·　".join(missing) or "未发现采样断点。")
    h+='<p>服务端按采样时间统计，采样窗口可能长于客户端压测。峰值并发沿用客户端记录或按请求起止时间统计。</p></section>'
    h += '<section id="lengths"><h2>客户端延迟与长度分布</h2>'
    stats = [(k,label,values(k)) for k,label in [
        ("prompt","输入 tokens"),("output","输出 tokens"),("p_s","P 返回 s"),
        ("queue_s","排队 s"),("ttft_s","TTFT s"),("tpot_ms","TPOT ms"),("e2e_s","端到端 s")]]
    tpot_stats = latency_stats(rows, metrics, "tpot")
    h += table(["指标","均值","最小","P50","P90","P95","P99","最大"],
               [[label] + (tpot_stats if k == "tpot_ms" else distribution(v))
                for k,label,v in stats if v or (k == "tpot_ms" and any(x is not None for x in tpot_stats))]
               + ([["ITL ms"] + itl] if any(x is not None for x in itl) else []))
    if values("tpot_ms"):
        h += "<p>TPOT 优先采用客户端原始统计。缺少逐请求 TPOT 时，按（端到端耗时 − TTFT）÷（输出 Token 数 − 1）计算，排除单 Token 请求。</p>"
    h += '<div class="pair"><div id="input"></div><div id="output"></div></div></section>'
    if rows and all(number(r.get("start")) and number(r.get("ttft_s")) for r in rows):
        h += '<section><h2>首 token 长尾 · 按发出时间分组</h2>'
        groups=[]
        for label,subset in [("前 10 秒",[r for r in rows if r["start"]<10]),("10 秒后",[r for r in rows if r["start"]>=10])]:
            if subset:
                vs=[1000*r["ttft_s"] for r in subset]
                stats=distribution(vs)
                groups.append([label,len(vs),sum(v>500 for v in vs),stats[2],stats[4],stats[5]])
        h+=table(["时段","成功数","超过 500 ms","P50 ms","P95 ms","P99 ms"],groups)+'</section>'
    h += '<section id="loads">'+role_heading("load","DP 负载均衡分析","both")
    h += '<label>对比指标　<select id="balanceMetric">'+''.join(
        f'<option value="{i}">{label}</option>' for i,label in enumerate(BALANCE_LABELS))+'</select></label>'
    h += '''<div id="balanceSummary"></div><div class="scroll"><div id="balancePlot"></div></div>
    <p>不均衡率 =（本端最大值 ÷ 本端平均值 − 1）× 100%。两端使用相同纵轴，按各自的 DP 编号分组。</p>
    <p>请求、Token 和抢占次数取首尾计数差。KV 占用取采样峰值。未命中 Token 优先取本地计算量，缺少分来源计数时用输入量减去缓存命中量估算。</p>
    <details><summary>查看各 DP 明细与服务端原始指标</summary>'''+cards+'</details></div></section>'
    ep_html, ep_traces = ep_report.panel(data.get("saved_events") or samples, target_roles, start,
                                          table, distribution, role_heading)
    h += ep_html
    h += '<section id="kv"><h2>KV 传输观测</h2>' + kv_wait.PANEL
    counters = [(k,v["delta"]) for k,v in info.get("summary",{}).items() if v.get("delta",{}).get("transfer_bytes")]
    if counters:
        h += table(["节点","传输次数","传输 GiB","失败次数"],[
            (k,d.get("transfers"),d["transfer_bytes"]/2**30,d.get("transfer_failures")) for k,d in counters])
    has_d_bytes = any(target_roles.get(k, k) == "D" for k, _ in counters)
    h += kv_reads.panel(transfers, seconds, table, distribution, has_d_bytes, log_status)
    h+='</section>'
    raw = {r:{} for r in groups_by_role}
    for item in samples:
        key=target_roles.get(item["target_id"])
        if key in raw:
            for line in item.get("samples",[]):
                try:
                    label,value=line.rsplit(None,1)
                    v=float(value)
                    if math.isfinite(v):
                        raw[key].setdefault(item["target_id"]+" / "+label,[]).append([round(item["timestamp_unix"]-start,3),v])
                except ValueError:
                    continue
    stages_html, has_stages = stage_section(raw)
    h += stages_html
    h += '<section id="npu"><h2>NPU 采样 · '+str(len(devices))+' 次</h2>'
    hardware = {}
    for sample in devices:
        for gpu in sample["devices"]:
            hardware.setdefault(gpu["index"],[]).append(gpu)
    def peak(items,k):
        return max((x[k] for x in items if x.get(k) is not None),default=None)
    h+=table(["NPU","样本","峰值功耗 W","峰值利用率 %","峰值 HBM MiB"],[[idx,len(items),peak(items,"power_w"),peak(items,"utilization_pct"),peak(items,"hbm_used_mb")] for idx,items in sorted(hardware.items())])
    h+='<select id="hw"><option value="power_w">功耗 W</option><option value="hbm_used_mb">HBM MiB</option><option value="utilization_pct">利用率 %</option></select><select id="card"></select><div id="hwplot"></div></section>'
    h+='<section id="allmetrics">'+role_heading("raw","原始服务指标")+raw_metrics.PANEL
    h += '<section id="requests"><h2>逐请求明细</h2><select id="field"></select><div class="legend"><span><i class="dot" style="background:#008a73"></i>常规请求</span><span><i class="dot" style="background:#d18428"></i>超过 P95</span><span id="p95"></span></div><canvas id="scatter"></canvas><p id="pick">点击散点定位请求，横轴为完成时间。</p><button id="prev">上一页</button> <button id="next">下一页</button> <span id="page"></span><div id="details" class="scroll"></div></section>'
    h += '<section id="coverage"><h2>采集覆盖与开销</h2>'
    coverage=[]
    timing=[]
    modes=[]
    for target in info.get("targets",[]):
        key=target["target_id"]
        g=[s for s in samples if s["target_id"]==key]
        mode = info.get("sampling_modes", {}).get(key)
        if mode:
            costs = [s["snapshot_ms"] for s in g if "snapshot_ms" in s]
            stats = distribution(costs) if costs else [None]*7
            modes.append([key, {"server":"服务端定时快照", "http":"HTTP 轮询",
                                "incomplete":"快照不完整"}.get(mode, mode),
                          len(costs), stats[2], stats[4], stats[-1]])
        measured = [s for s in g if "fetch_ms" in s and "parse_ms" in s and "error" not in s]
        if measured:
            fetch = distribution([s["fetch_ms"] for s in measured])
            parse = distribution([s["parse_ms"] for s in measured])
            timing.append([key,len(measured),fetch[2],fetch[4],fetch[-1],parse[4],
                           sum(bool(s.get("interval_average")) for s in measured)])
        errs=sum("error" in s for s in g)
        timeouts=sum("timeout" in str(s.get("error","")).lower() for s in g)
        ok=[s["timestamp_unix"] for s in g if "error" not in s]
        longest=max((b-a for a,b in zip(ok,ok[1:])),default=None)
        legacy=data.get("recovered")
        coverage.append([key,len(g) if not legacy else None,
                         f"{(len(g)-errs)*100/len(g):.2f}%" if g and not legacy else "-",
                         errs if not legacy else None,timeouts if not legacy else None,
                         info.get("missed",{}).get(key),longest,
                         sum(s.get("complete")==False for s in g),sum(len(s.get("events",[])) for s in g)])
    h+=table(["来源","尝试","成功率","错误","超时","跳过","最长有效采样间隔 s","不完整","事件"],coverage)
    if modes:
        h+=table(["节点","采集方式","快照数","快照 P50 ms","快照 P95 ms","快照最大 ms"],modes)
        h+='<p>服务端快照耗时包括读取、汇总和压缩。压测结束后批量读取，耗时不代表推理延迟。快照不完整时仅展示可取回的数据。</p>'
    if any(row[4] or row[5] for row in coverage):
        h+='<p>采样告警 · 成功率按实际尝试计算，跳过的周期不计入分母。可核对的跨周期计数按实际间隔计算，未补造逐秒数据。</p>'
    if timing:
        h+=table(["节点","有效采样","抓取 P50 ms","抓取 P95 ms","抓取最大 ms","解析 P95 ms","跨周期均速区间"],timing)
        h+='<p>抓取包括 HTTP 请求、响应读取与文本解码。解析包括指标处理，不含写盘。按实际计数差恢复的区间均速不能还原瞬时排队。</p>'
    if info.get("timeout_s"):
        h+=f'<small>HTTP 超时 {fmt(info["timeout_s"])} 秒</small>'
    usage=info.get("collector",{})
    h+=table(["采样间隔 s","采集 CPU s","子进程 CPU s","峰值 RSS MiB","nice"],[[info.get("interval_s"),usage.get("cpu_seconds"),usage.get("child_cpu_seconds"),usage.get("peak_rss_kib",0)/1024,usage.get("nice")]])
    observation = meta.get("process_observation") or {}
    if observation:
        h += table(["记录的进程快照数","启动观察线程 CPU ms","辅助进程 CPU ms"],[[
            len(observation.get("processes", [])),
            observation["cpu_seconds"]*1000 if "cpu_seconds" in observation else None,
            observation["helper_cpu_seconds"]*1000 if "helper_cpu_seconds" in observation else None]])
    h+='<p>采集器独立运行。单轮资源读数不能用于推断性能损耗比例。</p></section>'
    if not any(balance.values()) and cards:
        h += '<section><h2>服务端汇总</h2><details><summary>查看各节点计数与峰值</summary>'+cards+'</details></section>'
    h += replay(meta)
    if data.get("recovered"):
        h=h.replace("完整采集记录见原始 ZIP。复用盐值前请隔离历史缓存。","已保留旧版报告中的命令文本，缺失的采样和请求时间无法从汇总值还原。")
    h += '<section><h2>原始记录</h2>'
    if metrics:
        h+= '<details><summary>压测结果</summary>'+table(["指标","数值"],[(k,v) for k,v in metrics.items() if isinstance(v,(float,int))])+'</details>'
    for name,obj in [("运行参数",data.get("config")),("客户端原始结果",metrics),("采集覆盖与开销",info),
                     ("采样异常与事件",data.get("saved_events") or [s for s in samples if s.get("events") or s.get("error") or s.get("kv_log_status")])]:
        if obj:
            h+=report_storage.record(name,obj)
    h+='</section>'
    h = h.replace("</style>", "[hidden]{display:none!important}h1,pre{overflow-wrap:anywhere;white-space:pre-wrap}.deployment{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}#loads .S{--ink:#008a73}</style>")
    h = h.replace("</style>", """[role=tabpanel]{margin-top:14px}
    [role=tabpanel] [hidden]{display:none!important}
    [role=tabpanel] .pair.single{grid-template-columns:minmax(0,1fr)}
    [data-node]{min-width:0}[data-node=D] .bin i{background:#617698}
    .specs{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;margin:16px 0}
    .spec{background:#f5f8f9;border-radius:10px;padding:16px 18px;min-width:0}
    .spec h3{margin:0 0 12px;color:#086f60;font-size:15px}
    .spec dl{display:grid;grid-template-columns:max-content minmax(0,1fr);margin:0;gap:8px 12px;font-size:13px}
    .spec dt{color:#627781}.spec dd{margin:0;text-align:right;overflow-wrap:anywhere;white-space:pre-line;font-weight:500}
    #replay details .spec dd{text-align:left}#replay details details{margin-left:18px}
    .snapshot-row{margin:14px 0 5px}#scriptsZip{padding:7px 12px;border-radius:6px;text-decoration:none}
    #scriptsZip,.copy-launch{background:#e5f5ef;color:#006b59;font-size:13px;font-weight:600}
    .copy-launch:hover{background:#ccece1}
    #env-diff h3{margin:18px 0 3px;color:#086f60}
    #env-diff table{margin-top:8px;min-width:580px}
    #env-diff td,#env-diff th{text-align:left;white-space:normal;overflow-wrap:anywhere}
    #env-diff td:first-child{width:31%;font-family:monospace}
    #env-diff td:nth-child(2){width:12%;color:#086f60}
    #env-diff td:nth-child(3),#env-diff td:nth-child(4){width:22%}
    #env-diff td:nth-child(4){font-weight:600;background:#f2faf8}
    #replay pre{white-space:pre-wrap;overflow-wrap:anywhere}
    @media(max-width:1020px){.specs{grid-template-columns:1fr}}
    #balanceSummary{display:flex;flex-wrap:wrap;gap:14px;margin:14px 0}
    #loads .P{--ink:#008a73}#loads .D{--ink:#617698}
    .balanceCard{flex:1 1 290px;border-left:4px solid var(--ink);padding:12px 16px;background:#f5f8f9;border-radius:5px}
    .balanceCard strong,.balanceCard b{color:var(--ink)}.balanceCard b{margin-left:18px}
    .balanceCard span{display:block;margin-top:5px;font-size:13px}
    #balancePlot{display:flex;height:180px;margin:34px 0 44px;background:repeating-linear-gradient(to top,#e3eaee 0 1px,transparent 1px 25%)}
    .dpGroup{position:relative;display:flex;flex:1;justify-content:center;gap:4%;padding:0 5px}
    .dpName{position:absolute;bottom:-30px;font-size:13px}
    .dpSlot{position:relative;width:46%;max-width:98px;display:flex;align-items:end}
    .dpColumn{position:relative;background:var(--ink);width:100%;border-radius:5px 5px 0 0}
    .dpColumn span{position:absolute;bottom:100%;width:100%;text-align:center;font-size:12px;white-space:nowrap;color:var(--ink);font-weight:600}
    .dpSlot:hover .dpColumn{opacity:.8}
    #tokens [hidden]{display:none!important}
    #tokens .switch,#rankLegend{flex-wrap:wrap}
    #tokens #tabs{margin:14px 0 10px;display:grid;grid-template-columns:repeat(3,minmax(0,1fr))}
    @media(min-width:960px){#tokens #tabs{grid-template-columns:repeat(6,minmax(0,1fr))}}
    #tokens #tabs button{white-space:nowrap}
    @media(max-width:540px){#tokens #tabs{grid-template-columns:repeat(3,1fr)}#tokens #tabs button{font-size:12px;padding:6px 1px}}
    #tokens button{padding:6px 9px}
    #rankLegend{display:flex;gap:6px;margin-bottom:6px}
    #rankLegend button{display:flex;align-items:center;gap:6px;font-size:12px}
    #rankLegend i{height:3px;width:18px}
    #rankLegend [aria-pressed=false]{opacity:.5;text-decoration:line-through}
    .length-bin{cursor:crosshair;outline:none}
    .length-bin:is(:hover,:focus) rect.bar-fill{opacity:.76;stroke:#143944;stroke-width:2}
    .length-bin:is(:hover,:focus) .hit{fill:#edf4f5}
    .roles button{white-space:nowrap}.roles button:focus-visible{outline:2px solid #09816d}
    @media(max-width:540px){.roles button{font-size:12px;padding:7px 8px}}
    </style>""")
    h = h.replace('<section>', '<section class="card">').replace('<section id=', '<section class="card" id=')
    context = dict(ep=ep_traces,previewCumulative=bool(sim),timed=timed,clientSeconds=seconds,interval=info.get("interval_s"),stages=has_stages,
                   transfers=bool(transfers or log_status or any(d.get("delta",{}).get("transfer_bytes") for d in info.get("summary",{}).values())))
    first = data.get("first_request_unix")
    if number(first) and 0 <= first-start < duration:
        context["requestOffset"] = first-start
    elif data.get("start_unix") is not None:
        context["requestOffset"] = 0
    context["completed"] = n
    source_kind = "HTML" if data.get("recovered") else "ZIP"
    h+='<footer>BenchVision '+source_kind+' · SHA-256 '+digest+'</footer></main>'
    hardware = [[s["timestamp_unix"]-start,s["devices"]] for s in devices]
    h+=report_storage.scripts(balance,[records,points,duration,raw,hardware,context],JS)
    with Path(args.output).open("x",encoding="utf-8") as f:
        f.write(h)
    return 0


STYLE = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>BenchVision · 单次压测</title>\n<style>\n*{box-sizing:border-box}body{margin:0;background:#f3f6f7;color:#172f39;font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;font-variant-numeric:tabular-nums}header{background:#102e36;color:white}main,.top{max-width:1210px;margin:auto;padding:0 30px}.top,.row,.legend{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.top{height:66px;font-weight:600}.logo{font-size:19px;letter-spacing:-.6px}.logo i{background:#54ddbc;display:inline-block;width:6px;height:21px;transform:skew(-16deg);margin:0 20px 0 6px;box-shadow:9px 0 #83aaf9;vertical-align:-3px}.top small{color:#b9d0d4;font-weight:400}.tag{color:#a9f6d9;border:1px solid #416067;border-radius:22px;padding:4px 13px;font:12px monospace}h1{font-size:31px;margin:3px 0;letter-spacing:-1px}h2{font-size:18px;margin:0 0 4px}p{margin:3px 0}.muted,small{color:#637880;font-size:13px}.over{color:#057862;font-size:11px;letter-spacing:1.8px;font-weight:700}.hero{margin:30px 0 20px}nav{display:flex;gap:26px;border-bottom:1px solid #d6e0e3;margin-bottom:20px}button{cursor:pointer;border:0;background:none;color:#566d77;padding:7px 12px;font:inherit;border-radius:6px}nav button{padding:12px 0;border-radius:0;border-bottom:3px solid transparent}button.active{background:white;color:#087664;font-weight:600;box-shadow:0 1px 4px #193b4215}nav button.active{border-color:#09816d;background:none;box-shadow:none}.switch{display:inline-flex;background:#e9eff1;padding:3px;border-radius:9px;font-size:13px}button:hover{color:#006952;background:#e2f3ef}.card,.kpi{background:white;border:1px solid #dce5e8;border-radius:14px;padding:21px 23px;min-width:0}.card{margin:16px 0}.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}.kpi b{font-size:30px;display:block;letter-spacing:-1px;margin:4px 0}.kpi:first-child{background:#103d42;color:white;border-color:transparent}.kpi:first-child small{color:#abdbd4}.kpi:first-child b{color:#84efcc}.legend{justify-content:flex-start;font-size:12px;margin:17px 0 3px;gap:18px}.dot{width:9px;height:9px;border-radius:50%;display:inline-block;margin-right:6px}.plot{width:100%;position:relative}svg{display:block;width:100%;overflow:visible}svg text{font:12px -apple-system,sans-serif;fill:#617781}.hint{background:#edf7f4;color:#176755;border-radius:8px;padding:10px 14px;margin-top:12px;font-size:13px}.bar{height:9px;background:#edf2f4;border-radius:6px;margin:8px 0 20px}.bar div{height:100%;border-radius:6px}.scroll{overflow:auto}table{border-collapse:collapse;text-align:right;white-space:nowrap;width:100%;font-size:13px}td,th{padding:11px 10px;border-bottom:1px solid #e6edef}th{font-weight:500;color:#687c84}td:first-child,th:first-child{text-align:left}tr.sel{background:#eff9f6}select{border:1px solid #d3e1e3;border-radius:7px;padding:7px;color:inherit;background:#fff;font:inherit}#tip{position:fixed;pointer-events:none;background:#102e36;color:white;padding:11px 14px;font-size:12px;border-radius:8px;box-shadow:0 4px 12px #122b3533;z-index:2}footer{margin:24px 0 40px;font-size:12px;color:#688087;overflow-wrap:anywhere}details{margin:12px 0}summary{cursor:pointer}code{overflow-wrap:anywhere}a{color:#087664}.outline{border:1px solid #d3dfe2;background:white;font-size:13px}strong{font-weight:650}.number{font-size:17px;font-weight:650}.cards8{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:18px}.device{border:1px solid #dfe9eb;border-radius:10px;padding:14px}.device b{font-size:21px}.device .bar{margin-bottom:7px} @media(max-width:900px){.grid,.cards8{grid-template-columns:repeat(2,1fr)}.top,main{padding:0 15px}.card,.kpi{padding:15px}.top small{display:none}nav{gap:16px}h1{font-size:25px}.kpi b{font-size:24px}.plot{min-width:525px}}@media print{button,.switch,nav{display:none}.card,.kpi{break-inside:avoid}body{background:white}*{print-color-adjust:exact}}\n</style>\n<style>.hero{margin-bottom:16px}.spark{display:flex;align-items:center;gap:8px;font-size:12px}.label{background:#def3ed;color:#086c58;border-radius:6px;padding:4px 9px;font-size:12px}.kpi b{margin:2px 0 0}.kpi{padding:17px 21px}.em{color:#027761}.mini{display:flex;margin:16px 0;gap:4px;height:13px;border-radius:4px;overflow:hidden}.mini div{min-width:2px}.numb{font-size:22px;font-weight:650}.space{margin:18px 0 10px}td{font-family:ui-monospace,monospace}td:first-child{font-family:inherit}.sub{border-top:1px solid #e5ebef;margin-top:12px;padding-top:10px}.chip{background:#e9eff1;padding:3px 9px;border-radius:5px;color:#46616e}.plot svg{cursor:crosshair}.hist svg{min-width:300px}.hist{margin:13px 0 7px}.hist rect:hover{fill:#d69136}#plot{min-width:470px}.smallrow{padding:7px 0;border-bottom:1px solid #eef2f4}.smallrow:last-child{border:0}.smallrow span{color:#607782}#detail td{padding:7px 10px}#tip{max-width:240px}.kpi small{display:block;margin-top:3px} @media(max-width:650px){.hero{margin:16px 0}.top{height:55px}.kpi{padding:14px}.kpi b{font-size:22px}.kpi small{font-size:11px}.hero h1{font-size:22px}.switch{font-size:12px}button{padding:6px 9px}.over{font-size:10px}}@media print{.card{break-inside:avoid}.top{color:black}.kpi:first-child b{color:#00846b}}#browse td:nth-child(2){text-align:left;white-space:normal;overflow-wrap:anywhere;min-width:220px;max-width:440px}#browse td{font-size:12px;vertical-align:top}#browse small{font-size:11px}html{scroll-behavior:smooth}.jump{display:flex;gap:18px;flex-wrap:wrap;margin:16px 0}.jump a{text-decoration:none;font-size:13px}</style><style>\n.pair{display:grid;grid-template-columns:minmax(0,1fr);gap:16px}\n.pair article{margin:0}.pair article:first-child{border-top:3px solid #008a73}.pair article:last-child{border-top:3px solid #617698}\nsection p{color:#637880;font-size:13px;margin-top:10px}.scroll{margin:10px 0}select,input{max-width:100%;margin:4px 0}input{border:1px solid #d3e1e3;border-radius:7px;padding:8px;font:inherit}\npre{background:#f4f8f9;overflow:auto;padding:15px;border-radius:9px;font-size:12px;max-height:450px}\nsummary{color:#087664}details{border-top:1px solid #e6edef;padding-top:12px}\n.bin{display:grid;grid-template-columns:105px 1fr 50px;gap:10px;align-items:center;font-size:13px;margin:9px 0;text-align:right}.bin i{height:8px;background:#008a73;border-radius:6px}.pair>:last-child .bin i{background:#617698}\n#scatter{display:block;cursor:crosshair;width:100%;height:270px;margin:18px 0}tr.mark{background:#def3ed}\n#details tr:first-child{color:#687c84}#prev,#next{border:1px solid #d3dfe2}#page{font-size:13px;color:#637880}\n#pick,#rawvalues{background:#edf7f4;padding:10px 14px;border-radius:8px;margin:12px 0;color:#176755}\n#chart svg,#histogram svg{height:auto}#chart svg text{font-size:12px}#histogram svg{cursor:crosshair}\n#chart,#servers,#rawplot,#hwplot{margin:12px 0;overflow:auto}#servers svg,#rawplot svg,#hwplot svg{min-width:735px}\n#chart svg{min-width:0}#histogram rect:hover{fill:#d18428}h3{font-size:15px}\n.card{scroll-margin-top:15px}.switch{flex-wrap:wrap}.chip{font-size:12px}#series{display:none}\n@media(max-width:900px){.pair{grid-template-columns:1fr}.kpi{padding:14px;overflow-wrap:anywhere}.top .tag{font-size:10px}.grid{gap:9px}.kpi b{font-size:clamp(17px,5vw,24px)}#chart svg,#histogram svg{height:auto}.bin{grid-template-columns:90px 1fr 42px}}\n</style>'
STYLE += """<style>
.deployment,.latency-cards{display:grid;gap:14px}
.deployment{grid-template-columns:1fr 1.25fr 1.25fr 1fr 1.35fr;padding:14px 22px;background:#fff;border:1px solid #dce5e8;border-radius:12px}
.deployment div{display:flex;align-items:baseline;gap:14px;flex-wrap:wrap}
.deployment div+div{padding-left:20px;border-left:1px solid #dce5e8}
.deployment div:first-child:nth-last-child(2){grid-column:span 2}
.deployment div:first-child:nth-last-child(2)+div{grid-column:span 3}
.deployment div:nth-child(2):not(:last-child) strong{color:#087664}.deployment div:nth-child(3) strong{color:#52698c}
.deployment div:nth-last-child(-n+2) strong{color:#103e42}
@media(max-width:950px){.deployment div:first-child:nth-last-child(2),.deployment div:first-child:nth-last-child(2)+div{grid-column:auto}}
.latency-cards{margin-top:14px;grid-template-columns:repeat(2,minmax(0,1fr))}
.latency-cards article{background:white;border:1px solid #dce5e8;border-radius:14px;padding:16px 22px}
.latency-cards article>small{float:right}
.latency-cards article>div{display:grid;grid-template-columns:repeat(3,1fr);margin-top:10px}
.latency-cards b{display:block;font-size:clamp(16px,1.7vw,23px);letter-spacing:-.4px}
.latency-cards article>div>div+div{border-left:1px solid #e0e8eb;padding-left:16px}
@media(max-width:950px){.deployment,.latency-cards{grid-template-columns:1fr}
.deployment div+div{border:none;padding:0}.deployment div{justify-content:space-between}
.latency-cards article{padding:14px}.latency-cards article>div>div+div{padding-left:7px}
.latency-cards b{font-size:clamp(13px,3.7vw,20px)}}
""" + itl_report.CSS + "</style>"
STYLE += raw_metrics.CSS
JS = r"""
const [all,points,duration,raw,hwdata,ctx]=payload,rows=all.filter(r=>!r.error),$=id=>document.getElementById(id)
"""
PLOT_JS = r"""
for(const button of document.querySelectorAll('.copy-launch')){
 const original=button.textContent
 let reset
 button.onclick=async()=>{
  const block=button.closest('.recorded-command').querySelector('pre')
  let copied=false
  try{
   await navigator.clipboard.writeText(block.textContent)
   copied=true
  }catch{
   const selection=window.getSelection(),range=document.createRange()
   range.selectNodeContents(block)
   selection.removeAllRanges()
   selection.addRange(range)
   try{copied=document.execCommand('copy')}catch{}
   if(copied)selection.removeAllRanges()
  }
  button.textContent=copied?'已复制':'已选中，请手动复制'
  clearTimeout(reset)
  reset=setTimeout(()=>button.textContent=original,2200)
 }
}
function menu(id,opts,change){for(let [k,v] of Object.entries(opts))$(id).add(new Option(v,k));$(id).onchange=change}
const tip=document.createElement('div')
tip.id='tip'
tip.hidden=true
tip.style.cssText='max-width:min(350px,90vw);overflow-wrap:anywhere;white-space:pre-line;font-variant-numeric:tabular-nums;line-height:1.8'
document.body.append(tip)
let activeGuide
function hideTip(){
 tip.hidden=true
 if(activeGuide)activeGuide.replaceChildren()
}
window.addEventListener('scroll',()=>{if(!activeGuide?.parentElement?.matches(':hover'))hideTip()},true)
window.addEventListener('resize',hideTip)
document.addEventListener('keydown',e=>{if(e.key==='Escape')hideTip()})
const timeViews=new Map(),historyRanges=[]
let timeRange=null
const fullTime=Math.max(payload[2],ctx.timed?ctx.clientSeconds:0)
const zoomStyle=document.createElement('style')
zoomStyle.textContent=`
.timeTools{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin:10px 0 5px;font-size:12px;color:#53707b}
.timeTools b{font-variant-numeric:tabular-nums;color:#006e61;background:#e6f5f1;padding:5px 9px;border-radius:6px}
.timeTools small{flex:1;font-size:12px;min-width:120px}
.timeTools button{font:inherit;background:white;color:#145b56;border:1px solid #d2e2e4;border-radius:6px;padding:5px 10px;cursor:pointer}
.timeTools button:hover{background:#edf8f5}.timeTools button:disabled{opacity:.4;cursor:default}
.timeBrush{position:fixed;z-index:9998;pointer-events:none;background:#008a7324;border-inline:1px solid #008a73}
`
document.head.append(zoomStyle)
function setTimeRange(next,record=true){
 hideTip()
 if(record&&timeRange)historyRanges.push(timeRange)
 timeRange=next
 for(const [id,view] of timeViews){
  if(id==='scatter'||$(id).querySelector('svg'))view.redraw()
  updateTimeTools(view.bar)
 }
}
function resetTime(){historyRanges.length=0;setTimeRange(null,false)}
function zoomTime(factor,center){
 const [a,b]=timeRange||[0,fullTime],span=Math.max(.01,(b-a)*factor)
 if(span>=fullTime)return resetTime()
 center??=(a+b)/2
 const left=Math.max(0,Math.min(fullTime-span,center-(center-a)*span/(b-a)))
 setTimeRange([left,left+span])
}
function updateTimeTools(bar){
 bar.firstChild.textContent=timeRange?timeRange.map(v=>v.toFixed(3)).join(' – ')+' s':'全程'
 for(const b of bar.querySelectorAll('button'))b.disabled=!timeRange&&b.textContent!=='放大'
}
function registerTime(id,redraw){
 let bar=timeViews.get(id)?.bar
 if(!bar){
  bar=document.createElement('div');bar.className='timeTools'
  bar.innerHTML='<b></b><small>横向拖选联动放大 · 双击复位 · 各端按相对秒对齐</small>'
  for(const [label,action] of [['放大',()=>zoomTime(.5)],['缩小',()=>zoomTime(2)],['上一步',()=>setTimeRange(historyRanges.pop()||null,false)],['全程',resetTime]]){
   const b=document.createElement('button');b.textContent=label;b.onclick=action;bar.append(b)
  }
  $(id).before(bar)
 }
 timeViews.set(id,{bar,redraw})
 updateTimeTools(bar)
}
function bindTime(el,a,b,left,right,top,bottom,hover){
 let drag=null
 el.style.touchAction='pan-y';el.style.userSelect='none';el.style.cursor='crosshair'
 const x=e=>Math.max(left,Math.min(right,(e.clientX-el.getBoundingClientRect().left)/el.getBoundingClientRect().width))
 const time=f=>a+(b-a)*(f-left)/(right-left)
 function show(e,text){
  tip.textContent=text;tip.hidden=false
  tip.style.left=Math.max(4,Math.min(innerWidth-tip.offsetWidth-8,e.clientX+12))+'px'
  tip.style.top=Math.max(4,Math.min(innerHeight-tip.offsetHeight-8,e.clientY+14))+'px'
 }
 function clear(){drag?.box.remove();drag=null;hideTip()}
 el.onpointerdown=e=>{
  if(e.button!==0||!e.isPrimary||x(e)<=left||x(e)>=right)return
  hideTip()
  const box=document.createElement('div');box.className='timeBrush'
  drag={x:x(e),box};el.setPointerCapture(e.pointerId)
 }
 el.onpointermove=e=>{
  if(!drag){
   if(hover)return hover(e)
   if(x(e)>left&&x(e)<right)show(e,'横轴时间 '+time(x(e)).toFixed(3)+' s')
   else hideTip()
   return
  }
  const r=el.getBoundingClientRect(),lo=Math.min(drag.x,x(e)),hi=Math.max(drag.x,x(e))
  if(!drag.box.isConnected)document.body.append(drag.box)
  Object.assign(drag.box.style,{left:r.left+lo*r.width+'px',top:r.top+top*r.height+'px',width:(hi-lo)*r.width+'px',height:(bottom-top)*r.height+'px'})
  show(e,time(lo).toFixed(3)+' – '+time(hi).toFixed(3)+' s  ·  Δ '+(time(hi)-time(lo)).toFixed(3)+' s')
 }
 el.onpointerup=e=>{
  if(!drag)return
  const lo=Math.min(drag.x,x(e)),hi=Math.max(drag.x,x(e))
  clear()
  if((hi-lo)*el.getBoundingClientRect().width<5||time(hi)-time(lo)<.01)return
  if(el.tagName==='CANVAS'){
   const stop=e=>e.stopImmediatePropagation()
   el.addEventListener('click',stop,{capture:true,once:true})
   setTimeout(()=>el.removeEventListener('click',stop,true),0)
  }
  setTimeRange([time(lo),time(hi)])
 }
 el.onpointercancel=el.onlostpointercapture=clear
 el.onpointerleave=()=>{if(!drag)hideTip()}
 el.ondblclick=resetTime
}
function addGuide(id,groups,x,y,width,labels,lo,hi){
 const svg=$(id).querySelector('svg'),ns=svg.namespaceURI
 const guide=document.createElementNS(ns,'g')
 guide.style.pointerEvents='none'
 svg.append(guide)
 svg.style.cursor='crosshair'
 const visible=groups.map(g=>g.filter(([t])=>t>=lo&&t<=hi))
 function move(e){
  const loc=new DOMPoint(e.clientX,e.clientY).matrixTransform(svg.getScreenCTM().inverse())
  if(loc.x<68||loc.x>width-34||loc.y<10||loc.y>201){hideTip();return}
  const time=lo+Math.max(0,Math.min(1,(loc.x-75)/(width-116)))*(hi-lo)
  const outside=id==='chart'&&side!=='client'&&$('series').value==='cumulative_qps'&&excludedPhase(time)
  const nearest=visible.map(g=>g.find(p=>p.length===5&&p[3]<time&&time<p[4])||g.reduce((a,b)=>!a||Math.abs(b[0]-time)<Math.abs(a[0]-time)?b:a,null))
  const anchor=[time]
  hideTip()
  activeGuide=guide
  function mark(tag,attrs){
   const el=document.createElementNS(ns,tag)
   for(const [k,v] of Object.entries(attrs))el.setAttribute(k,v)
   guide.append(el);return el
  }
  mark('line',{x1:x(anchor[0]),x2:x(anchor[0]),y1:16,y2:192,stroke:'#597983','stroke-dasharray':'4 3'})
  const name=k=>$(k).selectedOptions[0]?.textContent||''
  const title=id==='waitPlot'?name('waitRank')+' · '+name('waitMode'):id==='epPlot'?name('epMetric'):id==='chart'?name('series').split(' ·')[0]:id==='hwplot'?name('card')+' · '+name('hw'):$('rawTitle').textContent+' · '+$('rawInfo').textContent
  mark('rect',{x:x(time)-39,y:193,width:78,height:19,rx:4,fill:'#103d42'})
  mark('text',{x:x(time),y:207,'text-anchor':'middle',style:'fill:white;font-size:11px'}).textContent=time.toFixed(3)+' s'
  const lines=[title+' · 横轴 '+time.toFixed(3)+' s']
  if(outside)lines.push(outside+' · 不计入累计 QPS')
  else nearest.forEach((point,j)=>{
   const role=labels?.[j]?labels[j]+'　':''
   if(!point){lines.push(role+'无采样');return}
   const [t,v,window]=point
   const label=window||t.toFixed(3)+' s'
   const value=Number.isFinite(v)?v.toLocaleString('zh-CN',{maximumSignificantDigits:id==='rawplot'?15:7}):'缺失'
   const unit=id==='chart'&&Number.isFinite(v)?($('series').value.endsWith('_ratio')?'%':$('series').value==='spec_acceptance_length'?' tokens':''):''
   lines.push(role+label+'　'+value+unit)
  })
  tip.textContent=lines.join('\n')
  tip.hidden=false
  const w=tip.offsetWidth,h=tip.offsetHeight
  tip.style.left=Math.max(6,e.clientX+w+22>innerWidth?e.clientX-w-14:e.clientX+14)+'px'
  tip.style.top=Math.max(6,Math.min(innerHeight-h-8,e.clientY-h-12))+'px'
 }
 bindTime(svg,lo,hi,75/width,1-41/width,22/225,192/225,move)
}
function plot(id,groups,labels,colors=['#008a73','#617698'],compare=false){
 hideTip()
 const duration=id==='chart'&&side==='client'?ctx.clientSeconds:payload[2]
 const [lo,hi]=timeRange||[0,duration||1]
 const flat=groups.flat().filter(p=>p[0]>=lo&&p[0]<=hi&&Number.isFinite(p[1]))
 if(!flat.length&&!timeRange){$(id).textContent='暂无有效采样';return}
 registerTime(id,()=>plot(id,groups,labels,colors,compare))
 const width=id==="chart"||id==="epPlot"||id==="rawplot"||id==="waitPlot"?Math.max(300,$(id).clientWidth):1030
 const min=id==='rawplot'?flat.reduce((m,p)=>Math.min(m,p[1]),0):0
 let max=id==='epPlot'&&$('epMetric').value==='1'?100:id==='chart'&&$('series').value.endsWith('_ratio')?100:flat.reduce((m,p)=>Math.max(m,p[1]),0)
 if(max===min)max++
 const x=t=>75+(width-116)*(t-lo)/(hi-lo),y=v=>192-170*(v-min)/(max-min)
 const tick=v=>id==='rawplot'&&(Math.abs(v)>=1e6||Math.abs(v)>0&&Math.abs(v)<.01)?v.toExponential(1):Number(v.toFixed(2))
 let s='<svg viewBox="0 0 '+width+' 225">'
 for(let i=0;i<=4;i++){let v=min+(max-min)*i/4,t=lo+i*(hi-lo)/4;s+='<path stroke="#dfe8e8" d="M75 '+y(v)+'H'+(width-41)+'"/><text text-anchor="end" x="67" y="'+(y(v)+4)+'">'+tick(v)+'</text><text text-anchor="middle" x="'+x(t)+'" y="217">'+t.toFixed(hi-lo<1?3:hi-lo<10?2:1)+' s</text>'}
 if(id==='chart'&&side!=='client'&&$('series').value==='cumulative_qps'){
  for(const [a,b,label] of [[lo,Math.min(hi,benchWindow.start),'准备阶段'],[Math.max(lo,benchWindow.end),hi,'收尾阶段']]){
   if(b<=a)continue
   const w=x(b)-x(a)
   s+='<rect class="excluded" x="'+x(a)+'" y="22" width="'+w+'" height="170" fill="#e6edef" opacity=".8"/>'
   if(w>68)s+='<text x="'+(x(a)+w/2)+'" y="104" text-anchor="middle">'+label+'</text>'
  }
 }
 const bands=new Set()
 for(const g of groups)for(const p of g){
  if(p.length!==5||p[1]!==null||p[4]<=lo||p[3]>=hi||bands.has(p[2]))continue
  bands.add(p[2])
  s+='<rect class="gap" x="'+x(Math.max(lo,p[3]))+'" y="22" width="'+(x(Math.min(hi,p[4]))-x(Math.max(lo,p[3])))+'" height="170" fill="#e59b36" opacity=".11"/>'
 }
 groups.forEach((g,j)=>{
  let path='',command='M'
  for(const [i,[t,v]] of g.entries()){
   if(!Number.isFinite(v)||t<lo||t>hi){command='M';continue}
   if(command==='M'&&(!Number.isFinite(g[i+1]?.[1])||g[i+1][0]>hi)){
    path+='M'+(x(t)-1.5)+' '+y(v)+'h3';continue
   }
   if(id==='epPlot'&&g.length===1){path='M'+(x(t)-4)+' '+y(v)+'h8';continue}
   path+=command+x(t)+' '+y(v);command='L'
  }
  if(path)s+='<path class="trace" fill="none" stroke="'+colors[j%colors.length]+'" stroke-width="2" stroke-linejoin="round" '+(compare&&j===1?'stroke-dasharray="6 4"':'')+' d="'+path+'"/>'
 })
 if(!flat.length)s+='<text x="50%" y="105" text-anchor="middle">所选时段无有效采样</text>'
 $(id).innerHTML=s+'</svg>'
 addGuide(id,groups,x,y,width,labels,lo,hi)
}
"""
JS += report_storage.JS + PLOT_JS + r"""
const palette=['#008a73','#526da1','#ce7819','#9f5598','#348fb2','#b84349','#70832e','#6044bb']
const metrics={prompt:'输入 TPS',computed_tps:'未命中 TPS',output:'输出 TPS',qps:'完成 QPS',cumulative_qps:'累计 QPS',num_requests_running:'Running',num_requests_waiting:'Waiting',inflight:'在途并发数',
 kv_cache_usage_perc:'KV 使用率 %',transfer_bytes_per_s:'KV 传输 B/s',mean_transfer_ms:'平均传输 ms',
 local_hit_ratio:'本地前缀命中率',external_hit_ratio:'外部前缀命中率',spec_acceptance_ratio:'投机接收率',spec_acceptance_length:'投机接收长度'}
const clientKeys=['prompt','output','qps','cumulative_qps']
const roles=Object.keys(points),names={P:"P · Prefill",D:"D · Decode",S:"服务端"}
const available=roles.filter(r=>points[r].length)
const hasBoth=rs=>rs.includes("P")&&rs.includes("D")
const hasData=(r,key)=>points[r].some(p=>Number.isFinite(p[key]))
const keyFor=k=>({cumulative_qps:'qps',prompt:'prompt_tps',output:'generation_tps'})[k]||k
function hidePanel(id,hide){
 if(!hide)return
 $(id).closest('section').hidden=true
 document.querySelector('a[href="#'+id+'"]')?.remove()
}
hidePanel('tokens',!available.length&&!ctx.timed)
hidePanel('npu',!hwdata.length)
""" + kv_wait.JS + r"""
hidePanel('kv',!initWait()&&!ctx.transfers)
hidePanel('stages-panel',!ctx.stages)
hidePanel('allmetrics',!roles.some(r=>Object.keys(raw[r]).length))
hidePanel('loads',!roles.some(r=>Object.keys(balance[r]).length))
hidePanel('requests',!all.length)
hidePanel('lengths',!rows.length)
const sides=[...(ctx.timed?['client']:[]),...available,...(hasBoth(available)?['both']:[])]
$('source').replaceChildren()
for(const key of sides){
 const b=document.createElement('button');b.dataset.side=key
 b.textContent=names[key]||(key==='client'?'客户端':'双端对比')
 $('source').append(b)
}
let side=hasBoth(available)?'both':available[0]||'client',scope='total'
const muted=Object.fromEntries(roles.map(r=>[r,new Set()]))
const multi=r=>new Set(points[r].map(p=>p.target)).size>1
function pressed(btn,active){
 btn.classList.toggle('active',active)
 btn.setAttribute('aria-pressed',String(active))
}
// Preserve recorded points by default. Never interpolate a finer time series.
function nativeStep(data){
 const last=new Map(),gaps=[]
 for(const p of data){
  const dt=p.t-last.get(p.target)
  if(dt>0)gaps.push(dt)
  last.set(p.target,p.t)
 }
 gaps.sort((a,b)=>a-b)
 return gaps[gaps.length>>1]||0
}
const step=Number(ctx.interval)||Number(Math.max(0,...available.map(r=>nativeStep(points[r]))).toFixed(3))
const serverWindow=$('serverWindow')
serverWindow.add(new Option(step?'原始（'+step+' 秒）':'原始采样','0'))
const widths=new Set([1,2,5,10,15,30,60,120,300])
if(step)widths.add(Number((2*step).toFixed(3)))
for(const w of [...widths].sort((a,b)=>a-b)){
 if(w>step&&w<duration)serverWindow.add(new Option(w+' 秒',String(w)))
}
function markGaps(line,period){
 if(!period||line.length<2)return line
 const result=[]
 let previous
 for(const point of line){
  if(previous&&point.length!==5&&point[0]-previous[0]>1.5*period){
   result.push([(previous[0]+point[0])/2,null,'采样缺口 '+previous[0].toFixed(1)+'–'+point[0].toFixed(1)+' s',previous[0],point[0]])
  }
  result.push(point);previous=point
 }
 return result
}
function serverLine(data,value,w,rate,interval){
 if(!w)return markGaps(data.map((p,i)=>{
  const v=value(p)
  if(!interval||!p.bridge||!i||!Number.isFinite(v))return [p.t,v]
  const start=data[i-1].t
  return [p.t,v,start.toFixed(1)+'–'+p.t.toFixed(1)+' s · '+p.bridge+(rate?'均速':'统计')+' ('+p.elapsed.toFixed(2)+' s)',start,p.t]
 }),step)
 // Each rate represents the interval ending at its timestamp. Assign the
 // whole observation to one bin, tolerating small sampling clock jitter.
 const bins=Array.from({length:Math.ceil(duration/w)},()=>[0,0])
 for(let i=0;i<data.length;i++){
  const p=data[i],v=value(p)
  if(!Number.isFinite(v)||p.t<0||p.t>duration)continue
  const weight=rate&&i?(p.elapsed||p.t-data[i-1].t):1
  if(weight<=0)continue
  const t=rate&&i?(p.t+data[i-1].t)/2:p.t
  const index=Math.max(0,Math.min(bins.length-1,Math.ceil((t-Math.min(step*.01,.05))/w)-1))
  bins[index][0]+=v*weight
  bins[index][1]+=weight
 }
 return bins.map(([sum,n],i)=>{
  const start=i*w,end=Math.min(duration,start+w)
  return [(start+end)/2,n?sum/n:null,Number(start.toFixed(3))+'–'+Number(end.toFixed(3))+' s']
 })
}
// Group only near-simultaneous readings. No carry-forward across missed polls.
function concurrencySeries(groups,period){
 const sources=new Map(),samples=[]
 for(const role of ['P','D']){
  for(const p of groups[role]){
   const id=role+'/'+p.target
   sources.set(id,role)
   samples.push({id,p})
  }
 }
 samples.sort((a,b)=>a.p.t-b.p.t)
 const result=[]
 for(let i=0;i<samples.length;){
  const t=samples[i].p.t,seen=new Map()
  while(i<samples.length&&samples[i].p.t-t<=period/2&&!seen.has(samples[i].id)){
   const {id,p}=samples[i++]
   const r=p.num_requests_running,w=p.num_requests_waiting
   seen.set(id,Number.isFinite(r)&&Number.isFinite(w)?r+w:null)
  }
  const row={t,P:0,D:0}
  for(const [id,role] of sources){
   const v=seen.get(id)
   if(!Number.isFinite(v))row[role]=null
   else if(row[role]!==null)row[role]+=v
  }
  row.total=row.P===null||row.D===null?null:row.P+row.D
  result.push(row)
 }
 return result
}
let concurrency
function drawConcurrency(){
 concurrency??=concurrencySeries(points,step)
 const w=+serverWindow.value
 const keys=['total','P','D'],labels=['P+D 总并发','P 总并发','D 总并发']
 const colors=['#173e50','#008a73','#ce7819']
 const lines=keys.map(key=>serverLine(concurrency,p=>p[key],w,false,false))
 $('basis').textContent='在途并发数 · 各节点 Running + Waiting'
 $('hint').textContent='同一采样周期内按节点求和，时间偏差最多半个周期。缺少节点时该端与合计留空。'+(w?' 各线分别对窗口内有效读数取平均。':'')+' 交接中的请求可能在两端同时计数。'
 labels.forEach((label,i)=>{
  const tag=document.createElement('span')
  tag.textContent='━  '+label
  tag.style.color=colors[i]
  $('rankLegend').append(tag)
 })
 plot('chart',lines,labels,colors)
}
function cumulativePoint(t,count,elapsed,estimated=false){
 const caption=(estimated?'估算 · ':'')+'累计 '+count.toLocaleString('zh-CN')+' 条 / '+elapsed.toFixed(3)+' s'
 return [t,count/elapsed,caption]
}
function cumulativeClient(records,seconds,width){
 const bins=Array(Math.ceil(seconds/width)).fill(0)
 for(const r of records)bins[Math.max(0,Math.ceil(r.end/width)-1)]++
 let count=0
 return bins.map((n,i)=>{
  count+=n
  const end=Math.min(seconds,(i+1)*width)
  return cumulativePoint(end,count,end)
 })
}
// All targets and ranks share one benchmark window, even when Decode starts later.
function benchmarkWindow(points,seconds,offset,completed,duration,step){
 const span=Number.isFinite(seconds)&&seconds>0?seconds:null
 if(Number.isFinite(offset)&&offset>=0&&offset<duration&&span)
  return {start:offset,end:offset+span,source:'首请求时间'}
 let first=Infinity,last=0,total=0
 const previous=new Map()
 for(const [role,series] of Object.entries(points)){
  for(const p of series){
   const id=role+'/'+p.target
   if(p.qps>0||p.num_requests_running>0||p.num_requests_waiting>0||p.prompt_tps>0||p.generation_tps>0)
    first=Math.min(first,previous.get(id)??p.t)
   previous.set(id,p.t)
   if(points.D?.length&&role!=='D')continue
   if(p.qps>0){
    last=Math.max(last,p.t)
    total+=p.cumulativeDelta??Math.round(p.qps*(p.elapsed||p.cumulativeElapsed))
   }
  }
 }
 // Older HTML has relative clocks only. Check the inferred start against activity.
 if(span&&completed>0&&total===completed&&last>=span&&
    Math.abs(last-span-first)<=Math.max(2*step,2))
  return {start:last-span,end:last,source:'估算 · 末次完成采样与客户端时长'}
 if(Number.isFinite(first))return {start:first,end:span?first+span:last>first?last:duration,source:'估算 · 首次活动前的采样'}
 return {start:0,end:duration,source:'未识别正式区间，沿用采样时间'}
}
const benchWindow=benchmarkWindow(points,ctx.clientSeconds,ctx.requestOffset,ctx.completed??rows.length,duration,step)
function excludedPhase(t){
 return t<benchWindow.start?'准备阶段':t>benchWindow.end?'收尾阶段':''
}
function cumulativeServer(data,get,rank){
 const {start,end,source}=benchWindow
 let count=0,estimated=source.startsWith('估算')
 const line=[]
 for(let i=1;i<data.length;i++){
  const p=data[i],prev=data[i-1].t
  if(p.t<=start)continue
  if(prev>=end)break
  const rate=get(p),dt=p.elapsed||p.cumulativeElapsed
  const delta=(rank==null?p:p.dp[rank])?.cumulativeDelta??Math.round(rate*dt)
  if(!(dt>0)||!Number.isFinite(rate)||rate<0||p.t<=prev)break
  // Never split a counter delta by interpolation across a boundary.
  if(p.t>end&&p.t-end>step*1.5)break
  estimated=estimated||p.bridge==='估算'||!!p.cumulativeElapsed||prev<start&&delta>0||p.t>end&&delta>0
  count+=delta
  const t=Math.min(p.t,end)
  line.push(cumulativePoint(t,count,t-start,estimated))
 }
 return markGaps(line,step)
}
function trend(){
 if(!sides.length)return
 const client=side==='client'
 const enabled=k=>k==='inflight'?side==='both'&&['P','D'].every(r=>points[r].some(p=>Number.isFinite(p.num_requests_running)&&Number.isFinite(p.num_requests_waiting))):client?clientKeys.includes(k)&&(k==='qps'||k==='cumulative_qps'||rows.every(r=>Number.isFinite(r[k]))):
  (side==='both'?available:[side]).some(r=>hasData(r,keyFor(k)))
 const first=Object.keys(metrics).find(enabled)
 if(!enabled($('series').value))$('series').value=first||'prompt'
 const k=$('series').value,cumulative=k==='cumulative_qps'
 $('windowLabel').hidden=!client
 $('serverWindowLabel').hidden=client||cumulative
 const both=side==='both',peak=k==='kv_cache_usage_perc',mean=k==='mean_transfer_ms'
 const ratio=k.endsWith('_ratio'),length=k==='spec_acceptance_length'
 $('scope').hidden=client||both||!points[side].some(p=>Object.values(p.dp).some(v=>Number.isFinite(v[keyFor(k)])))
 $('scope').firstElementChild.textContent=ratio||length?'全部 DP 汇总':peak?'DP 最大值':mean?'全部 DP 均值':'全部 DP 合计'
 $('rankLegend').replaceChildren()
 for(const b of $('source').children)pressed(b,b.dataset.side===side)
 for(const b of $('scope').children)pressed(b,b.dataset.mode===scope)
 for(const b of $('tabs').children){
  b.hidden=!enabled(b.dataset.key)
  pressed(b,b.dataset.key===k)
 }
 if(k==='inflight')return drawConcurrency()
 if(client&&cumulative){
  $('basis').textContent='累计成功请求数 ÷ 已过压测时间'
  $('hint').textContent='窗口只控制取点间隔。每个点包含截至该时刻完成的请求，末点使用实际总时长。缩放不重置累计起点。'
  plot('chart',[cumulativeClient(rows,ctx.clientSeconds,+$('windowSize').value)],['客户端'])
  return
 }
 if(client){
  $('basis').textContent='按请求完成时间统计'
  $('hint').textContent='悬停查看窗口读数，末窗按实际时长折算。'
  const duration=ctx.clientSeconds,w=+$('windowSize').value,a=Array(Math.ceil(duration/w)).fill(0)
  for(const r of rows)a[Math.min(a.length-1,Math.floor(r.end/w))]+=k==='qps'?1:r[k]
  plot('chart',[a.map((v,i)=>[i*w+Math.min(w,duration-i*w)/2,v/Math.min(w,duration-i*w),i*w+"–"+Number(Math.min(duration,(i+1)*w).toFixed(3))+" s"])])
  return
 }
 const key=keyFor(k)
 const basis=ratio?'区间命中或接收占比 · %':length?'平均接收长度 · tokens':peak?'各 DP 最大值':mean?'按传输次数加权平均':k.startsWith('num_')?'采样时刻请求数':'采样区间平均速率'
 $('basis').textContent=(both?'P 与 D 分别汇总':names[side])+' · '+(!both&&scope==='ranks'&&(peak||mean||ratio||length)?'各 DP 独立读数':basis)
 $('hint').textContent=({local_hit_ratio:'本地 Prefix Cache 命中 token 数 ÷ 本地查询 token 数。',external_hit_ratio:'外部 Prefix Cache 命中 token 数 ÷ 外部查询 token 数。无查询时留空，两层命中率不能相加。',spec_acceptance_ratio:'接收的草稿 token 数 ÷ 提出的草稿 token 数。未上报或没有草稿时留空。',spec_acceptance_length:'每轮平均接收长度 = 1 + 接收的草稿 token 数 ÷ 草稿轮数，包含奖励 token。',computed_tps:'每秒由本端计算的输入 token 数。缺少分来源计数时，用输入量减去缓存命中量估算。',num_requests_running:'Running 为正在执行的请求数。',num_requests_waiting:'Waiting 为正在排队的请求数。',kv_cache_usage_perc:'KV 使用率按百分比显示。',mean_transfer_ms:'没有传输事件的区间不计算平均耗时。'})[k]||'服务端计数器按实际采样间隔折算。'
 $('hint').textContent+=' 服务端时间轴 '+duration.toFixed(1)+' s'+(ctx.clientSeconds?'，客户端压测 '+ctx.clientSeconds.toFixed(1)+' s。':'。')
 const reading=v=>ratio&&Number.isFinite(v)?v*100:v
 const w=cumulative?0:+serverWindow.value
 const rate=key.endsWith('_tps')||key==='qps'||key==='transfer_bytes_per_s'
 const interval=rate||ratio||length||mean
 const lineFor=(data,get,rank)=>cumulative?cumulativeServer(data,get,rank):serverLine(data,p=>reading(get(p)),w,rate,interval)
 if(interval&&(both?available:[side]).some(r=>points[r].some(p=>p.bridge)))
  $('hint').textContent+=' 跨周期按两次实测计数差计算，悬停可查看原始区间。估算表示采样身份或精确时长未核实。'
 if(w){
  $('basis').textContent=(both?'P 与 D 分别汇总':names[side])+' · '+w+' 秒窗口 · '+(rate?'按采样时长加权':'有效采样点均值')
  $('hint').textContent+=(rate?' 速率按采样区间中点归窗。':' 每个窗口对有效读数取算术平均。')+' 原始采样间隔约 '+step+' 秒。'
 }
 if(cumulative){
  const {start,end,source}=benchWindow
  $('basis').textContent='累计完成数 ÷ 已过压测时间 · '+start.toFixed(2)+'–'+end.toFixed(2)+' s（'+source+'）'
  $('hint').textContent='灰色区间不计入累计 QPS。准备 '+start.toFixed(2)+' s，收尾 '+Math.max(0,duration-end).toFixed(2)+' s。各节点与 DP 共用起点，缩放不重置。边界按整段计数，缺失或重置时停止累计。'
 }
 const lines=[],labels=[],colors=[]
 if(both||scope==='total'||$('scope').hidden){
  for(const role of both?['P','D']:[side]){
   const color=palette[role==='P'?0:1]
   if(multi(role)){
    for(const id of new Set(points[role].map(p=>p.target))){
     lines.push(lineFor(points[role].filter(p=>p.target===id),p=>p[key]))
     labels.push(id);colors.push(palette[colors.length%palette.length])
     const tag=document.createElement('span');tag.textContent=id;tag.style.color=colors.at(-1);$('rankLegend').append(tag)
    }
    continue
   }
   const line=lineFor(points[role],p=>p[key])
   lines.push(line);labels.push((role==='S'?'服务端':role)+(ratio||length?' 汇总':peak?' 最大值':mean?' 均值':' 合计'));colors.push(color)
   if(both){
    const tag=document.createElement('span')
    tag.style.cssText='color:'+color+';font-size:13px;margin-right:16px;font-weight:600'
    tag.textContent=(role==='P'?'━  ':'┅  ')+(role==='P'?'P · Prefill':'D · Decode')+(line.some(([t,v])=>t>=0&&t<=duration&&Number.isFinite(v))?'':'（无有效采样）')
    $('rankLegend').append(tag)
   }
  }
 }else{
  const data=points[side],ranks=[...new Set(data.flatMap(p=>Object.keys(p.dp)))].sort((a,b)=>a-b)
  $('hint').textContent+=' 点击图例可隐藏或恢复曲线。'
  ranks.forEach((rank,i)=>{
   const color=palette[i%palette.length],btn=document.createElement('button')
   const visible=!muted[side].has(rank)
   btn.innerHTML='<i style="background:'+color+'"></i>'
   btn.append('DP '+rank);btn.setAttribute('aria-pressed',String(visible))
   btn.onclick=()=>{
    if(visible&&ranks.filter(r=>!muted[side].has(r)).length===1)return
    if(visible)muted[side].add(rank);else muted[side].delete(rank)
    trend()
   }
   $('rankLegend').append(btn)
   if(!visible)return
   const source=cumulative&&multi(side)?data.filter(p=>rank.startsWith(p.target+'/')):data
   lines.push(lineFor(source,p=>p.dp[rank]?.[key],rank))
   labels.push(side+' · DP '+rank);colors.push(color)
  })
 }
 if(lines.some(line=>line.some(p=>p.length===5&&p[1]===null)))$('hint').textContent+=' 浅橙色表示至少一条曲线有采样缺口，未插值。'
 plot('chart',lines,labels,colors,both)
}
menu('series',metrics,trend)
if(ctx.previewCumulative)$('series').value='cumulative_qps'
$('windowSize').onchange=trend
serverWindow.onchange=trend
for(const [key,label] of Object.entries(metrics)){
 const b=document.createElement('button');b.textContent=label;b.dataset.key=key
 b.onclick=()=>{$('series').value=key;trend()}
 $('tabs').append(b)
}
for(const b of $('source').children)b.onclick=()=>{
 side=b.dataset.side
 if(side==='client'&&!clientKeys.includes($('series').value))$('series').value='prompt'
 trend()
}
for(const b of $('scope').children)b.onclick=()=>{scope=b.dataset.mode;trend()}
trend()
function watchWidth(el,render){
 let previous=el.clientWidth
 new ResizeObserver(()=>{
  if(el.clientWidth && previous!==el.clientWidth){
   previous=el.clientWidth
   render()
  }
 }).observe(el)
}
watchWidth($('chart'),trend)
if($('histogram')){
const latencyRows=rows.filter(r=>Number.isFinite(r.e2e_s))
const widthSec=Math.max(.001, Math.ceil(Math.max(...latencyRows.map(r=>r.e2e_s))*1000/16)/1000)
const bins=Array(1+Math.floor(Math.max(...latencyRows.map(r=>r.e2e_s))/widthSec)).fill(0)
latencyRows.forEach(r=>bins[Math.floor(r.e2e_s/widthSec)]++)
function drawLatency(){
 const width=Math.max(300,$('histogram').clientWidth),left=54,span=width-left-32
 const high=Math.max(...bins),bw=span/bins.length,step=Math.max(1,Math.ceil(65/bw))
 let hist='<svg viewBox="0 0 '+width+' 230" role="img" aria-label="端到端延迟分布，单位秒">'
 for(let j=0;j<=4;j++){
  const v=Math.round(high*j/4),y=198-v/high*165
  hist+='<path d="M'+left+' '+y+'H'+(width-32)+'" stroke="#e2eaeb"/><text text-anchor="end" x="45" y="'+(y+4)+'">'+v+'</text>'
 }
 bins.forEach((v,j)=>{
  const hh=v/high*165,x=left+j*bw
  hist+='<rect rx="3" x="'+(x+bw*.08)+'" y="'+(198-hh)+'" width="'+(bw*.84)+'" height="'+hh+'" fill="#617698"><title>'+(j*widthSec).toFixed(3)+'–'+((j+1)*widthSec).toFixed(3)+' s · '+v+' 条</title></rect>'
  if(bw>=48)hist+='<text text-anchor="middle" x="'+(x+bw/2)+'" y="'+(191-hh)+'">'+v+'</text>'
  if(!(j%step))hist+='<text text-anchor="middle" x="'+x+'" y="219">'+Number((j*widthSec).toFixed(3))+'</text>'
 })
 $('histogram').innerHTML=hist+'</svg>'
}
drawLatency()
watchWidth($('histogram'),drawLatency)
}
function lengthChart(id,key,title,color){
 const el=$(id),values=rows.map(r=>r[key]).filter(Number.isFinite)
 if(!values.length)return
 const lo=Math.min(...values),hi=Math.max(...values)
 const span=hi-lo+1,count=Math.min(8,span),bins=Array(count).fill(0)
 for(const v of values)bins[Math.floor((v-lo)*count/span)]++
 const step=Math.max(1,Math.ceil(Math.max(...bins)/4/(values.length>=1000?50:1)))*(values.length>=1000?50:1)
 const edge=i=>lo+Math.ceil(i*span/count)
 el.innerHTML='<h3>'+title+' · tokens</h3><small>请求数</small><div></div>'
 const host=el.lastElementChild
 function draw(){
  const w=Math.max(260,host.clientWidth),left=42,base=183,slot=(w-left-5)/count,compact=slot<76
  const y=n=>base-n*156/(4*step)
  let svg='<svg role="group" aria-label="'+title+'分布" viewBox="0 0 '+w+' '+(compact?259:235)+'">'
  for(let i=0;i<=4;i++){
   const n=i*step,t=y(n)
   svg+='<path stroke="#dce6e8" d="M'+left+' '+t+'H'+(w-5)+'"/><text text-anchor="end" x="35" y="'+(t+4)+'">'+n+'</text>'
  }
  const labels=[]
  bins.forEach((n,i)=>{
   const x=left+slot*i,c=x+slot/2,low=edge(i),high=edge(i+1)-1
   const range=low===high?String(low):low+'–'+high
   const label=title+'　'+range+' tokens　'+n.toLocaleString('zh-CN')+' 条　'+(100*n/values.length).toFixed(2)+'%'
   labels.push(label)
   svg+='<g class="length-bin" tabindex="0" aria-label="'+label+'">'
   svg+='<rect class="hit" fill="transparent" x="'+x+'" y="4" width="'+slot+'" height="'+(base-4)+'"/>'
   svg+='<rect class="bar-fill" rx="3" fill="'+color+'" x="'+(x+.12*slot)+'" y="'+y(n)+'" width="'+(.76*slot)+'" height="'+(base-y(n))+'"/>'
   svg+='<text text-anchor="middle" style="font-size:'+(slot<39?10:12)+'px;fill:#183943" x="'+c+'" y="'+(y(n)-6)+'">'+n+'</text>'
   svg+='<text transform="translate('+c+' 200) rotate('+(compact?-50:0)+')" text-anchor="'+(compact?'end':'middle')+'" style="font-size:11px">'+range+'</text></g>'
  })
  host.innerHTML=svg+'</svg>'
  host.querySelectorAll('.length-bin').forEach((g,i)=>{
   function show(){
    const box=g.querySelector('.bar-fill').getBoundingClientRect()
    tip.textContent=labels[i];tip.hidden=false
    tip.style.left=Math.max(6,Math.min(innerWidth-tip.offsetWidth-6,box.left+box.width/2-tip.offsetWidth/2))+'px'
    tip.style.top=Math.max(6,box.top-tip.offsetHeight-22)+'px'
   }
   g.onpointerenter=g.onpointerdown=g.onfocus=show
   g.onpointerleave=g.onblur=hideTip
  })
 }
 let width=0
 new ResizeObserver(()=>{if(width!==host.clientWidth){width=host.clientWidth;draw()}}).observe(host)
}
lengthChart('input','prompt','输入长度','#008a73')
lengthChart('output','output','输出长度','#617698')
if(all.length){
const timed=ctx.timed
if(!timed)$('pick').textContent='按原始结果数组的请求序号排列，点击散点定位明细。'
const cvs=$('scatter'),cols=['index','id','start','end','prompt','output','p_s','ttft_s','tpot_ms','e2e_s','blocks','kv_port','queue_s','error'].filter(k=>all.some(r=>r[k]!=null))
let dots=[],pg=0,picked=null
function details(){let table=document.createElement('table');for(let row of [null,...all.slice(pg*10,pg*10+10)]){
 let tr=table.insertRow();if(row&&row===picked)tr.className='mark'
 for(let k of cols){let v=row?row[k]:({index:'请求序号',id:'请求 ID',start:'发出 s',end:'完成 s',prompt:'输入',output:'输出',p_s:'P 返回 s',ttft_s:'TTFT s',tpot_ms:'TPOT ms',e2e_s:'耗时 s',blocks:'KV 列表项',queue_s:'排队 s',kv_port:'KV 端口',error:'错误'})[k];tr.insertCell().textContent=typeof v==='number'&&!Number.isInteger(v)?v.toFixed(4):v??'—'}}
 $('details').replaceChildren(table);$('page').textContent=(pg+1)+' / '+Math.ceil(all.length/10)}
$('prev').onclick=()=>{pg=Math.max(0,pg-1);details()};$('next').onclick=()=>{pg=Math.min(Math.ceil(all.length/10)-1,pg+1);details()}
function scatter(){let k=$('field').value
 if(!k){cvs.hidden=true;return}
 const data=rows.filter(r=>Number.isFinite(r[k]))
 const extent=timed?ctx.clientSeconds:Math.max(1,...rows.map(r=>r.index))
 let w=cvs.width=cvs.clientWidth,h=cvs.height=270,c=cvs.getContext('2d'),max=Math.max(...data.map(r=>r[k]))||1
 const threshold=data.map(r=>r[k]).sort((a,b)=>a-b)[Math.ceil(data.length*.95)-1]
 const [lo,hi]=timed&&timeRange?timeRange:[0,extent]
 if(timed){
  registerTime('scatter',scatter)
  bindTime(cvs,lo,hi,50/w,1-26/w,20/h,230/h)
 }
 let x=t=>50+(w-76)*(t-lo)/(hi-lo),y=v=>230-210*v/max
 c.font='12px -apple-system,sans-serif';c.fillStyle='#617781';c.textAlign='right'
 for(let j=0;j<=5;j++){let v=max*j/5;c.fillStyle='#617781';c.fillText(Number(v.toFixed(2)),44,y(v)+4);c.fillStyle='#e2eaeb';c.fillRect(50,y(v),w-76,1)}
 c.fillStyle='#617781';c.textAlign='center'
 let steps=w<600?4:8;for(let j=0;j<=steps;j++){const t=lo+(hi-lo)*j/steps;c.fillText(t.toFixed(timed?(hi-lo<10?3:1):0),x(t),247)}
 c.fillText(timed?'完成时间 (s)':'请求序号',w/2,267)
 dots=data.filter(r=>!timed||(r.end>=lo&&r.end<=hi)).map(r=>({x:x(timed?r.end:r.index),y:y(r[k]),r}))
 for(let p of dots){c.fillStyle=p.r[k]>threshold?'#d18428aa':'#008a7360';c.beginPath();c.arc(p.x,p.y,1.65,0,7);c.fill()}
 c.strokeStyle='#617698';c.setLineDash([5,4]);c.beginPath();c.moveTo(50,y(threshold));c.lineTo(w-26,y(threshold));c.stroke();c.setLineDash([])
 if(picked&&(!timed||(picked.end>=lo&&picked.end<=hi))&&Number.isFinite(picked[k])){c.strokeStyle='#103d42';c.beginPath();c.arc(x(timed?picked.end:picked.index),y(picked[k]),7,0,7);c.stroke()}
 $('p95').textContent='P95 · '+Number(threshold.toFixed(4))}
menu('field',Object.fromEntries(Object.entries({ttft_s:'TTFT 秒',p_s:'P 返回 秒',tpot_ms:'TPOT 毫秒',e2e_s:'端到端 秒',prompt:'输入长度',output:'输出长度',queue_s:'排队秒'}).filter(([k])=>rows.some(r=>Number.isFinite(r[k])))),scatter)
cvs.onclick=e=>{let dist=100;for(let p of dots){let d=(p.x-e.offsetX)**2+(p.y-e.offsetY)**2;if(d<dist){dist=d;picked=p.r}}
 if(picked){pg=Math.floor(all.indexOf(picked)/10);$('pick').textContent='#'+picked.index+(picked.id?' · '+picked.id:'');details();scatter()}}
details();new ResizeObserver(scatter).observe(cvs)
}
function hardware(){
 const k=$('hw').value
 plot('hwplot',[hwdata.map(([t,devs])=>[t,devs.find(x=>x.index===+$('card').value)?.[k]])])
}
for(const id of new Set(hwdata.flatMap(x=>x[1].map(y=>y.index))))$('card').add(new Option('NPU '+id,id))
$('card').onchange=$('hw').onchange=hardware;hardware()
""" + raw_metrics.JS + r"""
function drawBalance(role){
 const roles=role==='both'?['P','D']:[role],index=+$('balanceMetric').value
 const ids=[...new Set(roles.flatMap(r=>Object.keys(balance[r])))].sort((a,b)=>a.localeCompare(b,undefined,{numeric:true}))
 const fmt=v=>Number.isFinite(v)?v.toLocaleString('zh-CN',{maximumFractionDigits:3})+(index===4?'%':''):'缺失'
 const chart=$('balancePlot'),summary=$('balanceSummary')
 chart.replaceChildren();summary.replaceChildren()
 const field=$('balanceMetric').selectedOptions[0].textContent
 function add(parent,tag,cls,text){
  const el=document.createElement(tag);el.className=cls;el.textContent=text||'';parent.append(el);return el
 }
 const maximum=Math.max(0,...roles.flatMap(r=>Object.values(balance[r]).map(a=>a[index]??0)))
 for(const r of roles){
  const entries=Object.entries(balance[r]),values=entries.map(([,a])=>a[index])
  const card=add(summary,'div','balanceCard '+r)
  add(card,'strong','',names[r])
  if(!values.length||values.some(v=>!Number.isFinite(v))){
   add(card,'span','','数据不完整，未计算不均衡率');continue
  }
  const mean=values.reduce((a,b)=>a+b,0)/values.length,high=Math.max(...values)
  const top=entries.filter(([,a])=>a[index]===high).map(([id])=>'DP '+id)
  add(card,'b','',mean?'不均衡率 '+((high/mean-1)*100).toFixed(2)+'%':'全部为 0')
  add(card,'span','','均值 '+fmt(mean)+'　最高 '+fmt(high)+' · '+(top.length===values.length?'所有 DP 相同':top.join('、')))
 }
 if(!ids.length){chart.textContent='本轮未采集到 DP 数据';return}
 chart.style.minWidth=(ids.length*roles.length*93)+'px'
 for(const id of ids){
  const group=add(chart,'div','dpGroup')
  add(group,'strong','dpName','DP '+id)
  for(const r of roles){
   const v=balance[r][id]?.[index],label=fmt(v)
   const slot=add(group,'div','dpSlot '+r)
   slot.tabIndex=0
   const bar=add(slot,'div','dpColumn')
   bar.style.height=(maximum&&v?100*v/maximum:0)+'%'
   add(bar,'span','',label)
   const desc=r+' · DP '+id+'　'+field+'　'+label
   slot.setAttribute('aria-label',desc)
   slot.onpointerenter=slot.onfocus=()=>{
    const box=bar.getBoundingClientRect()
    tip.textContent=desc;tip.hidden=false
    tip.style.left=Math.max(6,Math.min(innerWidth-tip.offsetWidth-6,box.left+box.width/2-tip.offsetWidth/2))+'px'
    tip.style.top=Math.max(6,box.top-tip.offsetHeight-30)+'px'
   }
   slot.onpointerleave=slot.onblur=hideTip
  }
 }
}
$('balanceMetric').onchange=()=>drawBalance(document.querySelector('[data-group="load"] .active').dataset.role)
for(const row of $('stages-panel').querySelectorAll('tr')) {
 if(row.querySelector('td'))row.dataset.node=row.cells[0].textContent
}
""" + ep_report.JS + r"""
for(const list of document.querySelectorAll('.roles')){
 const key=list.dataset.group,panel=$(key+'-panel')
 const rs=key==='ep'?[...new Set([...panel.querySelectorAll('[data-node]')].map(n=>n.dataset.node))]:roles.filter(r=>key==='load'?Object.keys(balance[r]).length:key==='raw'?Object.keys(raw[r]).length:true)
 if(!rs.length){panel.closest('section').hidden=true;continue}
 const options=hasBoth(rs)?[...rs,'both']:rs
 list.replaceChildren(...options.map(r=>{
  const b=document.createElement('button');b.id=key+'-'+r;b.dataset.role=r
  b.setAttribute('role','tab');b.setAttribute('aria-controls',key+'-panel')
  b.textContent=names[r]||'双端对比';return b
 }))
 const tabs=[...list.children]
 function select(tab){
  const role=tab.dataset.role
  for(const button of tabs){
   button.classList.toggle('active',button===tab)
   button.setAttribute('aria-selected',String(button===tab))
   button.tabIndex=button===tab?0:-1
  }
  panel.setAttribute('aria-labelledby',tab.id)
  for(const node of panel.querySelectorAll('[data-node]'))node.hidden=role!=='both'&&node.dataset.node!==role
  panel.querySelector('.pair')?.classList.toggle('single',role!=='both')
  if(key==='load')drawBalance(role)
  if(key==='ep')drawEP(role)
  if(key==='raw')exploreRaw(role)
 }
 tabs.forEach((tab,i)=>{
  tab.onclick=()=>select(tab)
  tab.onkeydown=e=>{
   const next={ArrowRight:(i+1)%tabs.length,ArrowLeft:(i+tabs.length-1)%tabs.length,Home:0,End:tabs.length-1}[e.key]
   if(next===undefined)return
   e.preventDefault();tabs[next].focus();select(tabs[next])
  }
 })
 select(tabs.find(b=>b.dataset.role==='both')||tabs[0])
}
if($('csv'))$('csv').onclick=()=>{
 const fields=[...new Set(all.flatMap(r=>Object.keys(r)))]
 const csv=[fields.join(','),...all.map(r=>fields.map(k=>{let v=String(r[k]??'');if(/^[=+@-]/.test(v))v="'"+v;return '"'+v.replaceAll('"','""')+'"'}).join(','))].join('\n')
 let a=document.createElement('a');a.download='requests.csv';a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv'}));a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000)
}
"""
