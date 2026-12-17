"""Report-safe projections of local metadata and observed EPLB samples."""
import json
import re

from ..dynamic.metrics import dumps, number, write
from . import launch as startup

FLAGS = set("""model served-model-name dtype quantization max-model-len
tensor-parallel-size data-parallel-size pipeline-parallel-size prefill-context-parallel-size
decode-context-parallel-size enable-expert-parallel enable-prefix-caching no-enable-prefix-caching
gpu-memory-utilization block-size kv-cache-dtype kv-cache-memory-bytes max-num-seqs
max-num-batched-tokens enforce-eager enable-chunked-prefill no-enable-chunked-prefill
async-scheduling no-async-scheduling distributed-executor-backend enable-mfu-metrics
enable-pcp-indexer-sharding pcp-indexer-sharding-min-seq-len""".split())
ALIASES = dict(zip("-tp -dp -pp -pcp -dcp -ep -q".split(),
                   "tensor-parallel-size data-parallel-size pipeline-parallel-size prefill-context-parallel-size "
                   "decode-context-parallel-size enable-expert-parallel quantization".split()))
NESTED = set("""kv_connector kv_role method num_speculative_tokens cudagraph_mode
mode level enable_pcp_indexer_sharding pcp_indexer_sharding_min_seq_len indexer_kv_dtype
enable_flashcomm1 enable_shared_expert_dp enable_fused_moe enable_indexer_v2_unsharded""".split())
ENV = re.compile(r"ASCEND_(RT_)?VISIBLE_DEVICES|HCCL_BUFFSIZE|OMP_NUM_THREADS|PYTHONUNBUFFERED|"
                 r"VLLM_LOGGING_LEVEL|VLLM_USE_V1|VLLM_ASCEND_ENABLE_(FLASHCOMM1|NZ|MLAPO|PREFETCH_MLP)")


def launch(argv):
    out = {}
    if "serve" in argv:
        argv = argv[argv.index("serve")+1:]
        if argv and not argv[0].startswith("-"):
            out["model"] = argv[0]
    for i, arg in enumerate(argv):
        if not arg.startswith("-"):
            continue
        key, sep, value = arg.partition("=")
        key = ALIASES.get(key, key.removeprefix("--").replace("_", "-"))
        if not sep:
            value = argv[i+1] if i+1 < len(argv) and not argv[i+1].startswith("-") else True
        if key in FLAGS:
            out[key] = value
        elif key in ("kv-transfer-config", "speculative-config", "additional-config", "compilation-config", "-O"):
            try:
                obj = json.loads(value)
                if isinstance(obj, dict):
                    out.update({key+"."+k: v for k, v in obj.items() if k in NESTED and
                                (isinstance(v, (str, bool)) or number(v))})
            except (ValueError, TypeError):
                out[key] = "无法解析"
    return out


def versions(profile):
    p = profile or {}
    packages = {k: v for k, v in (p.get("pip_list") or {}).items()
                if re.fullmatch(r"vllm|vllm[-_]ascend|torch|torch[-_]npu|triton|numpy", k, re.I)}
    return {"设备": p.get("cards") or "未采集", "CANN": p.get("cann_version") or "未采集",
            "驱动": p.get("driver_versions") or "未采集", **packages}


def pick(obj, keys):
    return {key: obj[key] for key in keys.split() if obj.get(key) is not None}


def optional(path, default):
    return json.loads(path.read_bytes()) if path.exists() else default


def metadata(root, config, coverage, client, frames):
    folder = root/"capture"
    ids = optional(folder/"identity_before.json", [])
    pre = optional(folder/"preflight.json", {})
    result = optional(folder/"capture-result.json", {})
    b = json.loads((root/"benchvision.json").read_bytes())
    if b["id"] != config["run_id"] or any(x.get("run_id", b["id"]) != b["id"] for x in [*ids, pre, result, coverage]):
        raise ValueError("运行 ID 不一致")
    groups = [["BenchVision · 本轮记录", {"运行 ID": b["id"], "压测状态": b.get("status"), "拓扑": b.get("topology"),
               "归档条件": "满足" if b.get("eligible") else "未满足，保留本地报告", "服务检查": b.get("validity")}]]
    members = list(b.get("instances") or [])
    is_pd = config.get("scenario_kind") != "single"
    observations = {}
    for item in ids:
        runtime = (item.get("identity") or {}).get("runtime") or {}
        observations[item["target_id"]] = runtime.get("startup_observation") or {}
    if is_pd:
        # Never join multiple endpoints by their list position.
        for role in ("P", "D"):
            targets = [t for t in config["targets"] if t["role"] == role]
            known = [m for m in members if startup.ROLES.get(str(m.get("role")).lower()) == role]
            for t in targets:
                obs = observations.get(t["target_id"], {})
                args = obs.get("argv_tail")
                if not args:
                    continue
                if not known:
                    members.append(dict(role=role, launch_argv=args, env_snapshot=obs.get("environment"),
                                        source_target=t["target_id"]))
                elif len(known) == len(targets) == 1 and not known[0].get("launch_argv"):
                    known[0].update(launch_argv=args, source_target=t["target_id"])
    scripts = {}
    for i, m in enumerate(members, 1):
        fields = versions(m.get("runtime_environment"))
        fields.update(launch(m.get("launch_argv") or []))
        fields.update({k: v for k, v in (m.get("env_snapshot") or {}).items() if ENV.fullmatch(k)})
        fields.update(pick(m, "run_id model tensor_parallel_size pipeline_parallel_size data_parallel_size "
                           "kv_connector vllm_commit vllm_version"))
        role = startup.ROLES.get(str(m.get("role")).lower())
        title = f"BenchVision · {m.get('role') or '服务端'} #{i}"
        if is_pd and role:
            code = startup.script(m, role, FLAGS, ALIASES, NESTED, ENV)
            if code:
                name = f"{role}-server-{i}.sh"
                scripts[title] = dict(name=name, code=code,
                                      source="进程快照" if m.get("source_target") else "服务端元数据")
                try:
                    path = root/"report"/"launch-scripts"/name
                    path.parent.mkdir(mode=0o700, exist_ok=True)
                    path.write_text(code, encoding="utf-8")
                except OSError:
                    pass  # The embedded copy is still downloadable.
            else:
                fields["启动脚本"] = "缺少服务启动参数"
        groups.append([title, fields])
    workload = dict(b.get("workload") or {})
    workload.update(
        pick(client, "model_id date backend num_prompts max_concurrency request_rate burstiness duration"))
    manifest = optional(root/"launch-scripts/source/manifest.json", {})
    if manifest.get("run_id") == b["id"]:
        for key, source in manifest.get("sources", {}).items():
            workload["启动原文件 · "+key] = ("未采集 · "+source["error"] if source.get("error") else
                                          "launch-scripts/source/"+source["file"]+" · SHA256 "+source["sha256"])
    groups.append(["压测配置", workload])
    for t in config["targets"]:
        key = t["target_id"]
        if is_pd:
            continue
        obs = observations.get(key, {})
        args = obs.get("argv_tail") or []
        if args and not any(m.get("launch_argv") or m.get("tensor_parallel_size") for m in members):
            members = [dict(role=t["role"], launch_argv=args)]
        env = {k: v for k, v in (obs.get("environment") or {}).items() if ENV.fullmatch(k)}
        q = next(x for x in coverage["targets"] if x["target_id"] == key)
        count = sum(f["fetch_windows"][key]["status"] == "observed" for f in frames)
        gaps = [x["feature"]+" · "+x["status"] for x in pre.get("checks", [])
                if x.get("target_id") == key and not x["status"].startswith("available")]
        groups.append([t["role"]+" / "+key, {
            "实例": t["instance_id"], "Engine": ", ".join(map(str, t["engine_ids"])),
            "启动参数来源": "压测前进程快照" if args else "未采集", **launch(args), "环境变量": env or "未采集",
            "有效抓取 / 已记录时间槽": f"{count} / {len(frames)} · {100*count/len(frames):.1f}%",
            "进程连续性": q["continuity"].get("status", "未核验"), "抓取或解析失败": q.get("fetch_or_parse_failures", "未知"),
            "计数器重置": q.get("counter_resets", "未知"), "预检缺项": ("，".join(gaps) or "无") if "checks" in pre else "未提供"}])
    b["instances"] = members
    info = dict(groups=groups, scripts=scripts, status=result.get("status", "未核验"),
                interval=config.get("interval_ms", 1000))
    return info, b


def eplb(root, config, frames):
    logs = optional(root/"eplb-log.json", {})
    rid = config["run_id"]
    roles = {t["target_id"]: t["role"] for t in config["targets"]}
    if logs.get("run_id", rid) != rid:
        raise ValueError("EPLB 日志运行 ID 不一致")
    warnings = dict.fromkeys(logs.get("warnings", []))
    groups, points = {}, {}

    def add(info, point):
        groups.setdefault(dumps(info), dict(info, points=[]))["points"].append(point)
    for event in logs.get("events", []):
        info = pick(event, "target file model")
        info.update(role=roles[info["target"]], source="log")
        add(info, {k: v for k, v in event.items() if k not in info})
    slots = {(k, w["fetch_start"]): i for i, f in enumerate(frames) for k, w in f["fetch_windows"].items()
             if w["status"] == "observed" and w.get("fetch_start")}
    prefix = "eplb:expert_hotness:"
    balance = "eplb:expert_load:balancedness"
    balances = {}
    path = root/"capture/normalized/metrics.jsonl"
    if not path.exists():
        warnings["缺少归一化指标文件"] = None
    else:
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                if prefix not in line and balance not in line:
                    continue
                r = json.loads(line)
                target = r["target_id"]
                if r["run_id"] != rid or target not in roles:
                    raise ValueError("EPLB 指标来源不匹配")
                i = slots.get((target, r["fetch_start"]))
                if i is None:
                    continue
                if r["name"] == balance:
                    key = (target, i, tuple(sorted(r["labels"].items())))
                    if not number(r["value"]) or not 0 <= r["value"] <= 1:
                        warnings[target+" 已排除无效均衡度"] = None
                    elif key in balances:
                        balances[key] = None
                        warnings[target+" 重复均衡度已排除"] = None
                    else:
                        balances[key] = dict(slot=i, time=r["fetch_start"], balancedness=r["value"])
                    continue
                if not r["name"].startswith(prefix):
                    continue
                field = r["name"][len(prefix):]
                labels = dict(r["labels"])
                phase, layer = labels.pop("phase", None), labels.pop("layer", None)
                if field == "imbalance":
                    if phase not in ("current", "update") or not str(layer).isdigit():
                        continue
                elif field not in ("current_mean", "current_max", "update_mean", "update_max"):
                    continue
                if not number(r["value"]) or r["value"] < 1:
                    warnings[target+" 已排除无效峰均比"] = None
                    continue
                key = (target, i, tuple(sorted(labels.items())))
                point = points.setdefault(key, dict(slot=i, time=r["fetch_start"], layers={}))
                dest = point
                if field == "imbalance":
                    dest = point["layers"].setdefault(layer, {})
                    field = phase
                if field in dest:
                    dest[field] = None
                    warnings[target+" 重复指标已排除"] = None
                else:
                    dest[field] = r["value"]
    for (target, _, labels), point in points.items():
        for phase in ("current", "update"):
            ratios = [d[phase] for d in point["layers"].values() if number(d.get(phase))]
            if ratios:
                for k, val in (("_max", max(ratios)), ("_mean", sum(ratios)/len(ratios))):
                    if point.get(phase+k) is None:
                        point[phase+k] = val
        if number(point.get("current_mean")) or number(point.get("current_max")):
            add(dict(target=target, role=roles[target], source="metrics", labels=labels), point)
    for (target, _, labels), point in balances.items():
        if point is not None:
            add(dict(target=target, role=roles[target], source="metrics", labels=labels,
                     metric=balance), point)
    for series in groups.values():
        if series["source"] == "metrics":
            series["points"].sort(key=lambda p: p["slot"])
    data = dict(run_id=rid, warnings=list(warnings), series=list(groups.values()))
    write(root/"report/eplb.json", data)
    return data
