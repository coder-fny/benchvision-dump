"""Run from repo root: python -m examples.build_demo. No servers or hardware needed."""
import gzip
import hashlib
import json
import math
import random
import shlex
import zipfile
from collections import Counter
from pathlib import Path

from benchvision_dump.report_data import client_rows
from benchvision_dump.capture import DEFAULT_INTERVAL_MS, DEFAULT_TIMEOUT_MS
from benchvision_dump.capture.envbaseline import digest
from benchvision_dump.capture.metric_values import COUNTERS, Series

BASELINE = dict(OMP_NUM_THREADS="2", DEMO_DEBUG="1", PYTHONHASHSEED="0")
START = 1735689600
PORTS = {"P": 25411, "D": 25421}
URL = {side: f"http://127.0.0.1:{port}" for side, port in PORTS.items()}
MODEL = "demo-model"
SALT = "demo-round-01"
SPEC = {"method": "ngram", "num_speculative_tokens": 3, "prompt_lookup_max": 5}
WARNING = "BenchVision v0.6.13 · 合成示例 · bvd capture 默认每秒采样一次 · 仅供参考，需适配本地模型、NPU、vLLM Ascend 和 Mooncake 版本。"


def script(name, text):
    return dict(path=name, text=text, sha256=hashlib.sha256(text.encode()).hexdigest())


def command(name, env, argv):
    text = "#!/usr/bin/env bash\n# " + WARNING + "\nset -euo pipefail\n"
    text += "".join(f"export {k}={shlex.quote(v)}\n" for k, v in sorted(env.items()))
    parts = []
    for arg in argv:
        if not parts or arg.startswith("--"):
            parts.append([])
        parts[-1].append(arg)
    if "serve" in argv:
        text += "unset DEMO_DEBUG\n"
    text += ("" if name == "prefill.sh" else "exec ") + (" " + chr(92) + "\n  ").join(map(shlex.join, parts)) + "\n"
    return dict(launch_argv=argv, env_snapshot=env, scripts=[script(name, text)], provenance=WARNING)


def server(side):
    prefill = side == "P"
    env = dict(ASCEND_RT_VISIBLE_DEVICES="0,1,2,3" if prefill else "4,5,6,7",
               VLLM_HOST_IP="127.0.0.1", OMP_NUM_THREADS="4" if prefill else "8", PYTHONHASHSEED="0")
    kv = dict(kv_connector="MooncakeConnectorV2", kv_role="kv_producer" if prefill else "kv_consumer",
              kv_port=23270 if prefill else 39440,
              kv_connector_extra_config={k: dict(dp_size=4, tp_size=1) for k in ("prefill","decode")})
    argv = ["vllm", "serve", "/path/to/model", "--served-model-name", MODEL,
            "--host", "127.0.0.1", "--port", str(PORTS[side]),
            "--data-parallel-size", "4", "--tensor-parallel-size", "1",
            "--data-parallel-rpc-port", "33361" if prefill else "39560",
            "--enable-expert-parallel", "--enable-eplb",
            "--eplb-config", json.dumps(dict(log_balancedness=True, log_balancedness_interval=50,
                                           step_interval=1000, num_redundant_experts=4)),
            "--dtype", "bfloat16", "--max-model-len", "4096", "--block-size", "128",
            "--max-num-seqs", "48", "--max-num-batched-tokens", "8192" if prefill else "4096",
            "--gpu-memory-utilization", "0.85", "--enable-prefix-caching",
            "--kv-transfer-config", json.dumps(kv, separators=(",", ":"))]
    if not prefill:
        argv += ["--speculative-config", json.dumps(SPEC, separators=(",", ":"))]
    name = "prefill.sh" if prefill else "decode.sh"
    env["DEMO_STAGE"] = "prefill" if prefill else "decode"
    node = command(name, env, argv)
    if not prefill:
        node["scripts"].append(script("start-decode.sh", """#!/usr/bin/env bash
set -euo pipefail
export OMP_NUM_THREADS=2 DEMO_DEBUG=1 PYTHONHASHSEED=0
bash decode.sh
"""))
    after = node.pop("env_snapshot")
    delta = dict(added={k:v for k,v in after.items() if k not in BASELINE},
                 changed={k:{"from":BASELINE[k],"to":v} for k,v in after.items()
                          if k in BASELINE and v != BASELINE[k]},
                 removed=sorted(BASELINE.keys() - after.keys()))
    variables = {}
    for line_no, line in enumerate(node["scripts"][0]["text"].splitlines(), 1):
        if line.startswith(("export ", "unset ")):
            key = line.split()[1].partition("=")[0]
            status = next((kind for kind, items in delta.items() if key in items), "same")
            variables[key] = dict(status=status, lines=[line_no])
    return dict(role=side, run_id="demo-"+side, **node,
                env_baseline_id=digest(BASELINE), env_delta=delta,
                launch_env=dict(script=name, baseline="install", compared=True,
                                origin="parent" if prefill else "inferred", variables=variables))


def client():
    options = dict(p=URL["P"], d=URL["D"], model=MODEL, count=1200, concurrency=96,
                   rr=20, seed=42, min_input=256, max_input=2048, min_output=16, max_output=96, salt=SALT)
    argv = ["python3", "-m", "benchvision_dump.capture.pd_trial"]
    for key, val in options.items():
        argv.extend(["--"+key, str(val)])
    worker = command("benchmark.sh", dict(NO_PROXY="127.0.0.1,localhost", PYTHONHASHSEED="0"), argv)
    worker["pid"] = 12001
    entry = dict(launch_argv=["bash", "benchmark.sh"], provenance="合成示例 · 压测入口",
                 env_snapshot=worker["env_snapshot"], pid=12001)
    capture = ["bvd", "capture", "--p", URL["P"], "--d", URL["D"], "--engines", "4",
               "--npu", "--d-log", "decode.log", "--scripts", "--include-script", "prefill.sh",
               "--include-script", "decode.sh", "--include-script", "start-decode.sh",
               "--result", "result.json", "--", "bash", "benchmark.sh"]
    wrapper = command("capture.sh", {"NO_PROXY": "127.0.0.1,localhost"}, capture)
    entry["scripts"] = wrapper["scripts"] + [script("README.md", """# 1P1D 命令模板

模拟归档中的耗时、NPU、KV、进程和依赖均为合成数据，不代表实际测试结果。
这组命令面向同机 8 卡、DP4 × TP1 的示例部署，不会自动安装依赖或启动服务。

1. 在独立目录中检查设备空闲情况，并确认 vLLM Ascend 支持示例中的连接器和投机参数。
   替换两个脚本中的 /path/to/model，选择支持至少 32000 个 token ID 的兼容模型。
   根据环境调整设备、网络、端口和 KV 配置。回环地址仅用于展示。
2. 先安装 BenchVision 并初始化基线。示例基线为 OMP_NUM_THREADS=2、DEMO_DEBUG=1、PYTHONHASHSEED=0。
   在独立终端执行 bash prefill.sh 和 bash start-decode.sh >decode.log 2>&1，等待服务就绪。
3. 先用 benchmark.sh 中的客户端命令加 --smoke 做单请求验证。
4. 确认 result.json 不存在后，执行 bash capture.sh，它会调用 benchmark.sh。bvd capture 默认每秒采样一次，超时错过的周期不补发。
   只想直接运行客户端时执行 bash benchmark.sh。两种入口任选一种。
   每轮更换 --salt 的值。展示的合成请求不用于复现真实吞吐或缓存命中率。
""")]
    return options, entry, dict(processes=[worker], cpu_seconds=.004, helper_cpu_seconds=.009)


def requests():
    rows = []
    for i in range(1200):
        rng = random.Random(42+i)
        n, out = rng.randint(256, 2048), rng.randint(16, 96)
        t = i/20
        queue = .005 + .23*math.exp(-((t-33)/3.8)**2) + rng.random()*.01
        p = queue + .02 + n*.00004
        first = p + .02 + rng.random()*.04
        tpot = rng.uniform(10, 17)
        elapsed = first + (out-1)*tpot/1000
        rows.append(dict(index=i+1, id=f"demo-{i+1}", prompt=n, output=out,
                         ttft_s=first, tpot_ms=tpot, e2e_s=elapsed,
                         p_s=p, queue_s=queue, blocks=math.ceil(n/128), kv_port=23270))
    # Exercise the same monotonic clock conversion as vLLM benchmark archives.
    starts = [1024 + i/20 for i in range(len(rows))]
    latencies = [r["e2e_s"] for r in rows]
    metrics = dict(completed=len(rows), start_times=starts, latencies=latencies,
                   duration=starts[-1] - starts[0] + max(latencies))
    for row, timing in zip(rows, client_rows(dict(metrics=metrics))):
        row.update(timing)
    return rows


def stream_intervals(row):
    """Synthetic chunk coalescing and jitter, preserving each request's duration."""
    rng = random.Random(12000 + row["index"])
    remaining = row["output"] - 1
    weights = []
    while remaining:
        chunk = min(remaining, rng.choice((1, 1, 1, 2, 2, 3, 5)))
        weights.append(chunk * rng.uniform(.6, 1.4))
        remaining -= chunk
    scale = (row["e2e_s"] - row["ttft_s"]) / sum(weights)
    return [weight * scale for weight in weights]


def expert_events(side, t):
    """Synthetic MoE load dip near the waiting peak, followed by a recovery."""
    if not 1 <= t <= 60:
        return []
    peak = 33 if side == "P" else 39
    distance = t - peak
    base = 0.92 if side == "P" else 0.87
    depth = 0.34 if side == "P" else 0.12
    ratio = base - depth * math.exp(-(distance / 5) ** 2) + .018 * math.sin(distance)
    maximum = (16000 if side == "P" else 1600) + 12 * t
    events = [dict(kind="eplb", timestamp_unix=START+t, step=(t*50) % 1000,
                   avg_tokens=round(maximum*ratio, 2), max_tokens=maximum,
                   balancedness=round(ratio, 4))]
    if t == 40:
        events.extend([dict(kind="rebalance", current_mean=1.25, current_max=1.62,
                            updated_mean=1.09, updated_max=1.18),
                       dict(kind="rearranged", duration_s=.15)])
    return events


def sample_side(side, rows, samples):
    series = Series()
    counts = [Counter() for _ in range(4)]
    stages = [Counter() for _ in counts]
    ranks = [[] for _ in counts]
    rng = random.Random(21 if side=="P" else 22)
    for row in rows:
        ranks[rng.choices(range(4), weights=[28,26,24,22] if side=="P" else [22,24,26,28])[0]].append(row)
    for t in range(64):
        raw, events = [], []
        for k, group in enumerate(ranks):
            c = counts[k]
            part = [r for r in group if t-1 < (r["start"]+r["p_s"] if side=="P" else r["end"]) <= t]
            running = sum(r["start"] <= t < r["end"] for r in group)
            wait = (rng.randrange(3) if 0<t<61 else 0)
            if side=="P":
                wait += round((15-k*2)*math.exp(-((t-33)/3.8)**2))
            if t==33:
                wait = ([16,14,12,10] if side=="P" else [1,2,2,1])[k]
            for r in part:
                n, out = r["prompt"], r["output"]
                hits = round(n*(.44+.19*math.sin(t/7+k))) if side=="P" else 0
                external = round((n-hits)*(.15+.1*math.cos(t/6+k))) if side=="P" else max(0,n-1)
                size = r["blocks"]*128*16384
                ms = 1.1+size/5e6
                c.update(completed=1, prompt_tokens=n, generation_tokens=1 if side=="P" else out,
                         local_hits=hits, local_queries=n, external_queries=n-hits,
                         external_hits=external, cached_tokens=hits+external,
                         transfers=1, transfer_seconds=ms/1000, transfer_bytes=size)
                if side=="D":
                    rounds = max(1, out//3)
                    accepted = min(out-rounds, round(rounds*(1.7+.45*math.sin(t/5+k))))
                    c.update(drafts=rounds, draft_tokens=3*rounds, accepted_tokens=accepted)
                    events.append(dict(kind="mooncake_read", bytes=size, duration_ms=ms, ranges=r["blocks"]))
                first = r["p_s"] if side=="P" else r["ttft_s"]-r["p_s"]
                queue = r["queue_s"] if side=="P" else .002
                decode = 0 if side=="P" else r["e2e_s"]-r["ttft_s"]
                # Split the existing TTFT budget without changing the client timeline.
                render = .002 + n*.000006 if side=="P" else .001 + n*.000002
                stages[k].update(request_queue_time=queue, request_prefill_time=first-queue-render,
                                 request_render_duration=render,
                                 request_decode_time=decode, time_to_first_token=first,
                                 e2e_request_latency=first+decode)
            if k==0 and t in (31,35):
                c["preemptions"] += 1
            label = '{engine="%d"}' % k
            gauges = dict(num_requests_running=running, num_requests_waiting=wait,
                          kv_cache_usage_perc=min(.98, .12+running*.046+wait*.015))
            for name, value in gauges.items():
                raw.append(f"vllm:{name}{label} {value}")
            if side == "D":
                # Partition the same queue twice without advancing the workload RNG.
                slots = ("waiting_to_start", "in_progress", "in_progress", "completed_waiting")
                queue = Counter(slots[(t - 33 + k + i) % len(slots)] for i in range(wait))
                for stage in dict.fromkeys(slots):
                    raw.append(f'vllm:num_requests_kv_fetch_by_stage{{engine="{k}",stage="{stage}"}} {queue[stage]}')
                capacity = queue["waiting_to_start"]
                for reason, value in (("capacity", capacity), ("deferred", wait - capacity)):
                    raw.append(f'vllm:num_requests_waiting_by_reason{{engine="{k}",reason="{reason}"}} {value}')
            for name, key in COUNTERS.items():
                if key in ("drafts","draft_tokens","accepted_tokens") and side=="P":
                    continue
                raw.append(f"vllm:{name}{label} {c[key]}")
            for name in ("request_queue_time","request_prefill_time","request_decode_time",
                         "time_to_first_token","e2e_request_latency"):
                raw.append(f"vllm:{name}_seconds_sum{label} {stages[k][name]}")
                raw.append(f'vllm:{name}_seconds_count{label} {c["completed"]}')
        # API-server histograms are per request type, not per engine.
        label = '{request_type="completion"}'
        raw.append(f"vllm:request_render_duration_seconds_sum{label} {sum(s['request_render_duration'] for s in stages)}")
        raw.append(f"vllm:request_render_duration_seconds_count{label} {sum(c['completed'] for c in counts)}")
        # A slow D scrape misses five ticks. The simulated engines and logs keep running.
        if side == "D" and 21 <= t < 27:
            if t == 21:
                samples.append(dict(timestamp_unix=START+t, target_id=side, role=side,
                                    kind="vllm", error="TimeoutError"))
                series.mark_gap()
        else:
            samples.append(dict(timestamp_unix=START+t,target_id=side,role=side,kind="vllm",samples=raw,
                                **series.update(raw,t,{"run_id":"demo-"+side})))
        if side == "P" and t == 63:
            samples[-1]["events"] = [e for i in range(1, 61) for e in expert_events(side, i)]
            for e in samples[-1]["events"]:
                e.setdefault("timestamp_unix", START+40)
        if side=="D":
            events.extend(expert_events(side, t))
            samples.append(dict(timestamp_unix=START+t,target_id="D_log",role="D",kind="log",events=events))
    return series.summary()


# Stable synthetic run ID for reproducible example builds.
DEMO_ID = "20250101-080000_69ab33cb2e584c69bdf052c945d76c97"


def main():
    rows = requests()
    options,entry,observation = client()
    samples = []
    summary = {s:sample_side(s,rows,samples) for s in "PD"}
    for t in range(64):
        devices = []
        for k in range(8):
            load = (62+20*math.sin(t/6+k)+k) if 0<t<61 else 2
            devices.append(dict(index=k,power_w=round(80+load*3,1),utilization_pct=round(load),
                                hbm_used_mb=round(48000+load*212),hbm_total_mb=98304))
        samples.append(dict(kind="npu",target_id="npu",timestamp_unix=START+t,devices=devices))
    samples.sort(key=lambda s:s["timestamp_unix"])
    targets = [dict(kind="vllm",role=s,target_id=s,url=URL[s]) for s in "PD"]
    targets.extend([dict(kind="npu",target_id="npu"),dict(kind="log",role="D",target_id="D_log")])
    seconds = max(r["end"] for r in rows)
    info = dict(path=f"metrics/{DEMO_ID}.jsonl.gz", targets=targets, summary=summary, interval_s=DEFAULT_INTERVAL_MS/1000,
                timeout_s=DEFAULT_TIMEOUT_MS/1000, missed={"P":0,"D":5},
                snapshots=len(samples)-1, errors=1, collector=dict(cpu_seconds=.31,child_cpu_seconds=.09,
                peak_rss_kib=27300,nice=10))
    record = dict(schema="bvd.pd.1", run_id=DEMO_ID, simulation=True, client=options, config=options,
                  server=dict(instances=[server(s) for s in "PD"]), start_unix=START, seconds=seconds,
                  requests=[{k: v for k, v in row.items() if k != "tpot_ms"} for row in rows],
                  metrics_timeseries=info, reproduction=entry, process_observation=observation,
                  model_config=dict(architectures=["MixtralForCausalLM"]), runtime=WARNING,
                  image="示例镜像 · demo/vllm-ascend:local", pins="BenchVision 0.6.13",
                  environments=[dict(example=True,python="3.11",accelerators="8 × NPU",speculative_config=SPEC)],
                  metrics=dict(completed=len(rows),failed=0,duration=seconds,request_throughput=len(rows)/seconds,
                               itls=[stream_intervals(r) for r in rows],
                               total_input_tokens=sum(r["prompt"] for r in rows),total_output_tokens=sum(r["output"] for r in rows)))
    with zipfile.ZipFile(Path(__file__).with_name("demo-1p1d.zip"),"w") as z:
        def add(name,content):
            z.writestr(zipfile.ZipInfo(name),content,compress_type=zipfile.ZIP_DEFLATED)
        ref = digest(BASELINE)
        add("env-baselines/"+ref[7:]+".json", json.dumps(dict(id=ref, env=BASELINE), sort_keys=True))
        add(f"runs/{DEMO_ID}.json",json.dumps(record,ensure_ascii=False,sort_keys=True))
        add("runs/"+info["path"],gzip.compress("\n".join(json.dumps(s,sort_keys=True) for s in samples).encode(),mtime=0))


if __name__ == "__main__":
    main()
