"""Convert per-target evidence to the existing offline report data contract."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone, timedelta
import hashlib
import json
import re
from pathlib import Path

from ..dynamic.metrics import diff, dumps, interval, number, samples, write
from ..dynamic.quality import SPEC

ASSETS = Path(__file__).with_name("assets")
CATALOG = json.loads((ASSETS/"catalog.json").read_bytes())
FIELDS = ("num_requests_running", "num_requests_waiting", "kv_cache_usage_perc",
          "external_prefix_cache_queries_total", "external_prefix_cache_hits_total",
          "generation_tokens_total", *SPEC)
LOCAL = timezone(timedelta(hours=8))


def percentile(values, q):
    x = (len(values)-1)*q
    i = int(x)
    return values[i]+(values[min(len(values)-1, i+1)]-values[i])*(x-i)


def client_data(raw):
    client = {k: v for k, v in raw.items() if not isinstance(v, (list, dict))}

    def at(key, pos):
        arr = raw.get(key)
        return arr[pos] if isinstance(arr, list) and pos < len(arr) else None
    requests, valid = [], []
    times = raw.get("latencies") or []
    for i, value in enumerate(times):
        latency = value if number(value) and value >= 0 else None
        start, error = at("start_times", i), at("errors", i)
        if latency is not None and not error:
            valid.append(latency)
        if len(times) == len(raw.get("start_times") or []):
            requests.append(dict(source_index=i, client_request_id=at("request_ids", i),
                                 client_start_s=start if number(start) else None, latency_s=latency,
                                 ttft_s=at("ttfts", i), input_tokens=at("input_lens", i), output_tokens=at("output_lens", i),
                                 cached_tokens=None, trace_id=None, server_request_id=None, error=error))
    if valid:
        valid.sort()
        client["mean_e2el_ms"] = sum(valid)/len(valid)*1000
        for q in (50, 90, 99):
            client[f"p{q}_e2el_ms"] = percentile(valid, q/100)*1000
    return client, requests


def _value(rows, name):
    matches = [s["value"] for s in rows if s["name"] == "vllm:"+name]
    if len(matches) == 1 and number(matches[0]) and matches[0] >= 0:
        return matches[0]
    return None


def _engine(rows, target, allow):
    completed = [s for s in rows if s["name"] == "vllm:request_success_total"
                 and s["labels"].get("finished_reason") in ("stop", "length")]
    schema = [dumps(sorted(s["labels"].items())) for s in completed]
    total = None
    if schema and len(set(schema)) == len(schema) and all(number(r["value"]) and r["value"] >= 0 for r in completed):
        total = sum(r["value"] for r in completed)
    result = dict(request_counter_schema=dumps(sorted(schema)), source_target=target,
                  counter_rates_allowed=allow, request_success_total=total)
    for key in FIELDS:
        result[key] = _value(rows, key)
    for reason in ("capacity", "deferred"):
        result["num_requests_waiting_by_reason:"+reason] = _value(
            [r for r in rows if r["labels"].get("reason") == reason], "num_requests_waiting_by_reason")
    return result


def _tag(row):
    return tuple(sorted((k, v) for k, v in row["labels"].items() if k not in ("model_name", "engine", "le")))


def _endpoint(rows, name, kind, label):
    group = [r for r in rows if _tag(r) == label]
    if kind == "counter":
        return _value(group, name)
    count, total = _value(group, name+"_count"), _value(group, name+"_sum")
    if count is None or total is None:
        return None
    buckets = {s["labels"]["le"]: s["value"] for s in group
               if s["name"] == "vllm:"+name+"_bucket" and "le" in s["labels"]}
    return dict(count=count, sum=total, **({"buckets": buckets} if buckets else {}))


def _snapshots(t, before, after, verified):
    window = interval(before, after)
    seconds = window.get("mid_seconds") if verified else None
    first, last = samples(before), samples(after)
    for engine in map(str, t["engine_ids"]):
        a, b = ([r for r in values if r["labels"].get("engine") == engine] for values in (first, last))
        for group in CATALOG:
            if group["id"] == "spec" and t["role"] != "D":
                continue
            for name, _, kind, _ in group["metrics"]:
                tags = dict.fromkeys(_tag(r) for r in a+b if r["name"] == "vllm:"+name
                                     or r["name"].startswith("vllm:"+name+"_"))
                for tag in tags or [()]:
                    x, y = (_endpoint(rows, name, kind, tag) for rows in (a, b))
                    meta = dict(role=t["role"], engine=t["target_id"]+"/engine"+engine, metric=name)
                    record = dict(meta, before=x, after=y, window_seconds=seconds)
                    if tag:
                        record["labels"] = dict(tag)
                    if name.startswith("prefix_cache_"):
                        flag = next((r["labels"].get("enable_prefix_caching") for r in b
                                     if r["name"] == "vllm:cache_config_info"), None)
                        record["enabled"] = {"True": True, "False": False}.get(flag)
                    if x is None or y is None:
                        state = "missing"
                    elif kind == "histogram":
                        state = ("counter_reset" if y["count"] < x["count"] or y["sum"] < x["sum"] else
                                 "no_new_samples" if x["count"] == y["count"] else "observed")
                    else:
                        state = "counter_reset" if y < x else "observed_zero_delta" if y == x else "observed"
                    yield record, dict(meta, labels=dict(tag), status=state)


def _frames(slots, config):
    times = sorted(slots)
    if len(times) < 2:
        raise ValueError("至少需要两次真实采样")
    frames = []
    for i, at in enumerate(times):
        current = slots[at]
        f = dict(run_id=config["run_id"], t=round((at-times[0]).total_seconds()*1000)/60000,
                 time=at.astimezone(LOCAL).isoformat(timespec="milliseconds"), P={}, D={}, fetch_windows={})
        for t in config["targets"]:
            key = t["target_id"]
            record, engines = current.get(key, ({}, {}))
            window = {"status": "missing_scheduled_sample"}
            if record:
                x, y = record.get("monotonic_start_ms"), record.get("monotonic_end_ms")
                window = dict(status=record["status"], fetch_start=record["fetch_start"],
                              fetch_end=record["fetch_end"], monotonic_mid_ms=(x+y)/2 if number(x) and number(y) else None)
            f["fetch_windows"][key] = window
            prev = slots[times[i-1]].get(key, ({}, {}))[0] if i else {}
            valid = bool(prev and record and prev["status"] == record["status"] == "observed"
                         and interval(prev, record)["rate_allowed"]
                         and (at-times[i-1]).total_seconds()*1000 <= config["interval_ms"]*1.5)
            for eid in map(str, t["engine_ids"]):
                entry = engines.get(eid) or _engine([], key, False)
                entry["counter_rates_allowed"] &= valid
                f[t["role"]][key+"/engine"+eid] = entry
        frames.append(f)
    return frames


def _position_proof(records, bound):
    proofs = []
    k = bound.get("maximum_tokens")
    if not (type(k) is int and k > 0 and re.fullmatch("[a-fA-F0-9]{64}", bound.get("source_sha256") or "")
            and bound.get("source_contract") == "positions_cover_maximum_draft_length"):
        return proofs
    for engine in dict.fromkeys(r["engine"] for r in records if r["role"] == "D"):
        rows = [r for r in records if r["engine"] == engine and r["role"] == "D"]
        positions = [r.get("labels", {}).get("position")
                     for r in rows if r["metric"] == "spec_decode_num_accepted_tokens_per_pos_total"]
        totals = {r["metric"]: diff(r["before"], r["after"]) for r in rows
                  if not r.get("labels") and r["metric"] in SPEC}
        drafts, proposed = totals.get(SPEC[0]), totals.get(SPEC[1])
        valid = (len(positions) == k and set(positions) == set(map(str, range(k)))
                 and (drafts or 0) > 0 and proposed == drafts*k)
        proofs.append(dict(engine=engine, maximum_tokens=k, drafts=drafts, proposed=proposed,
                           derived_position_denominator=drafts if valid else None, source_sha256=bound["source_sha256"],
                           status="verified_full_length_every_round" if valid else "not_derived"))
        if valid:
            for p in range(k):
                records.append(dict(role="D", engine=engine, metric=SPEC[1], labels={"position": str(p)},
                                    before=0, after=drafts, derived=True,
                                    derivation="verified maximum K and total proposed equals K*drafts; see position-proposal-proof.json"))
    return proofs


def normalize(root, config, coverage):
    rid = config["run_id"]
    dest = root/"report"
    dest.mkdir(exist_ok=True)
    evidence, records, audit, repairs = [], [], [], []
    slots = defaultdict(dict)

    def read(path):
        data = path.read_bytes()
        evidence.append(dict(path=str(path), sha256=hashlib.sha256(data).hexdigest()))
        return data

    def optional(name):
        path = root/name
        return json.loads(read(path)) if path.exists() else {}

    def check(r, t=None):
        if r.get("run_id") != rid or (t and any(r.get(k) != t[k] for k in ("target_id", "role", "instance_id"))):
            raise ValueError("采样来源或运行 ID 不匹配")
    check(coverage)
    read(root/"collector-input.json")
    raw = json.loads(read(root/"client-result.json"), parse_constant=lambda v: repairs.append(v))
    client, requests = client_data(raw)
    settings = optional("report-settings.json")
    quality = {x["target_id"]: x for x in coverage["targets"]}
    for t in config["targets"]:
        key = t["target_id"]
        folder = root/"capture/raw/metrics"/key
        item = quality[key]
        verified = item["continuity"]["verified"] is True and not item.get("unexpected_engine_ids")
        first, last = [json.loads(read(folder/(part+".json"))) for part in ("before", "after")]
        check(first, t)
        check(last, t)
        for record, detail in _snapshots(t, first, last, verified):
            records.append(record)
            audit.append(detail)
        path = folder/"samples.jsonl"
        sha = hashlib.sha256()
        with path.open("rb") as lines:
            for line in lines:
                sha.update(line)
                if not line.strip():
                    continue
                r = json.loads(line)
                check(r, t)
                at = datetime.fromisoformat(r["scheduled_at"].replace("Z", "+00:00"))
                if key in slots[at] or not at.tzinfo:
                    raise ValueError("重复或无时区的计划采样点")
                grouped = defaultdict(list)
                for row in samples(r):
                    grouped[row["labels"].get("engine")].append(row)
                engines = {eid: _engine(grouped[eid], key, verified) for eid in map(str, t["engine_ids"])}
                slots[at][key] = ({k: v for k, v in r.items() if k not in (
                    "raw_text", "parse_errors")}, engines)
        evidence.append(dict(path=str(path), sha256=sha.hexdigest()))
    frames = _frames(slots, config)
    proofs = _position_proof(records, settings.get("spec_position_bound") or {})
    events, worker_audit, seen = [], [], set()
    for path in sorted((root/"capture/raw/worker_logs").glob("*.events.jsonl")) + [root/"recovered-mooncake.events.jsonl"]:
        if not path.is_file():
            continue
        good = bad = 0
        for line in read(path).splitlines():
            if not line.strip():
                continue
            e = json.loads(line)
            check(e)
            if e["status"] != "success_api_event":
                bad += 1
                continue
            good += 1
            token = dumps(e)
            if token not in seen:
                events.append(e)
                seen.add(token)
        worker_audit.append(dict(path=str(path), recognized=good, unparsed=bad))
    runtime = optional("runtime-audit.json")
    if runtime.get("estimates", {}).get("enabled") is False:
        for r in records:
            if r["metric"].startswith("estimated_"):
                r["enabled"] = False
    summary = dict(run_id=rid, spec_acceptance_definition=settings.get("spec_acceptance_definition"),
                   spec_position_proposal_proof=proofs, data_kind=settings.get("data_kind", "real"),
                   scenario_kind=config.get("scenario_kind", "captured"), title=settings.get("title", "vLLM benchmark · 采集报告"),
                   subtitle="wheel 自动采集与归一化", client_summary=client, cards=settings.get("cards"),
                   requests=requests, facts=[], source=str(root), evidence_manifest=evidence,
                   acceptance_policy=settings.get("acceptance_policy") or {"mode": "unknown"},
                   coverage=dict(metrics=f"{len(frames)} 个实际采样槽；指标可用性见 metric-audit.json"),
                   context="来自本轮采集原始 Prometheus 与客户端摘要。各端点按原计划采样槽对齐，实际HTTP时间单独保留；缺测不插值。",
                   evidence_note="快照窗口与正式客户端测量窗口分开；无进程/速率证明时不生成external KV速率。",
                   validity_note=f"报告生成不代表容量验收通过；已导入 {len(requests)} 条客户端记录，跨端时钟未关联。")
    server = dict(run_id=rid, source="wheel同轮完整before/after Prometheus", window_seconds=None,
                  records=records, worker_log_events=events, runtime_audit=runtime)
    for name, content in (("data", frames), ("server-metrics", server), ("summary", summary), ("metric-audit", audit),
                          ("worker-log-audit", worker_audit), ("position-proposal-proof", proofs),
                          ("client-json-repairs", [{"file": "client-result.json", "non_finite_values_preserved_as_missing": len(repairs)}] if repairs else [])):
        path = dest/(name+".json")
        write(path, content)
        if path.stat().st_size > 32*1024*1024:
            raise ValueError("报告展示输入超过 32 MiB")
    return summary, frames, server
