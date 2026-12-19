"""Normalize archived benchmark data for the shared offline report."""
import math

from .auto_report import summary


def number(value):
    return isinstance(value, (int, float)) and math.isfinite(value) and value >= 0


def client_rows(data):
    if data.get("requests"):
        return data["requests"]
    metrics = data.get("metrics") or {}
    fields = dict(input_lens="prompt", output_lens="output", ttfts="ttft_s",
                  latencies="e2e_s", tpots="tpot_ms", queue_times="queue_s",
                  request_start_times="start", request_end_times="end")
    arrays = {fields[k]: v for k, v in metrics.items() if k in fields and isinstance(v, list) and v}
    n = metrics.get("completed")
    if metrics.get("failed") or not n:
        return []
    # Never zip a success-only array with an array containing failed requests.
    arrays = {k: v for k, v in arrays.items() if len(v) == n}
    duration = metrics.get("duration") or data.get("seconds")
    # vLLM uses perf_counter seconds; the benchmark clock origin is not exported.
    # Explicit relative timestamps take priority over the vLLM clock.
    starts = metrics.get("start_times")
    if ("start" not in arrays and isinstance(starts, list) and len(starts) == n
            and all(number(t) and not isinstance(t, bool) for t in starts)):
        origin = min(starts)
        arrays["start"] = [t - origin for t in starts]
    if not arrays:
        return []
    result = []
    for i in range(int(n)):
        row = {key: a[i] for key, a in arrays.items() if number(a[i])}
        row["index"] = i + 1
        if "tpot_ms" in row:
            row["tpot_ms"] *= 1000
        if row.get("output", 2) <= 1:
            row.pop("tpot_ms", None)
        if "end" not in arrays and "start" in row and "e2e_s" in row:
            row["end"] = row["start"] + row["e2e_s"]
        if "start" in row and "end" in row and row["end"] < row["start"]:
            row.pop("end")
        for key in ("start", "end"):
            if key in row and (not number(duration) or row[key] > duration):
                row.pop(key)
        result.append(row)
    return result


def normalize(data, samples):
    fields = summary(data)
    metrics = data.get("metrics") or {}
    info = data.get("metrics_timeseries") or {}
    rows = client_rows(data)
    config = dict(data.get("client") or {})
    for key in ("model", "count", "concurrency", "rr"):
        config.setdefault(key, fields[key])
    for key, label in (("prompt", "input"), ("output", "output")):
        values = [r[key] for r in rows if number(r.get(key))]
        if values:
            config.setdefault("min_"+label, min(values))
            config.setdefault("max_"+label, max(values))
    config.setdefault("seed", (data.get("config") or {}).get("seed"))
    mode = data.get("topology_mode")
    fallback = {"prefill_only": "P", "decode_only": "D"}.get(mode, "S")
    def role(value):
        return {"p":"P", "prefill":"P", "kv_producer":"P",
                "d":"D", "decode":"D", "kv_consumer":"D"}.get(str(value).lower(), fallback)
    nodes = []
    for node in (data.get("server") or {}).get("instances", []):
        nodes.append(dict(node, role=role(node.get("role")), env_snapshot=node.get("env_snapshot") or {}))
    known = {n["role"] for n in nodes}
    if len(known) == 1:
        fallback = next(iter(known))
    targets = {t["target_id"]: t for t in info.get("targets", []) if t.get("kind","vllm") == "vllm"}
    for sample in samples:
        if sample.get("kind","vllm") == "vllm" and (sample.get("rates") or sample.get("engines") or sample.get("samples")):
            targets.setdefault(sample["target_id"], sample)
    by_id = {key:role(t.get("role") or key) for key,t in targets.items()}
    for key, side in by_id.items():
        if targets[key].get("url"):
            config.setdefault(side.lower(), targets[key]["url"])
    if not nodes:
        nodes = [dict(role=side, env_snapshot={}) for side in by_id.values()]
    if not nodes and (mode or config.get("p")):
        nodes = [dict(role=s,env_snapshot={}) for s in ("PD" if config.get("d") or mode=="pd_disaggregated" else fallback)]
    # Never conflate separate instances with identical local DP indices.
    groups = {}
    for key,side in by_id.items():
        groups.setdefault(side, []).append(key)
    server = dict(data.get("server") or {}, instances=nodes)
    meta = dict(data, client=config, server=server, model_config=data.get("model_config") or {})
    return meta, fields, rows, groups
