"""Prometheus sample decoding and interval math. No cross-rank counter subtraction."""
import math
import re

GAUGES = {"num_requests_running", "num_requests_waiting", "kv_cache_usage_perc"}
COUNTERS = {
    "spec_decode_num_drafts_total": "drafts",
    "spec_decode_num_draft_tokens_total": "draft_tokens",
    "spec_decode_num_accepted_tokens_total": "accepted_tokens",
    "request_success_total": "completed",
    "prompt_tokens_total": "prompt_tokens",
    "prompt_tokens_cached_total": "cached_tokens",
    "generation_tokens_total": "generation_tokens",
    "num_preemptions_total": "preemptions",
    "prefix_cache_queries_total": "local_queries",
    "prefix_cache_hits_total": "local_hits",
    "external_prefix_cache_queries_total": "external_queries",
    "external_prefix_cache_hits_total": "external_hits",
    "mooncake_xfer_time_seconds_sum": "transfer_seconds",
    "mooncake_xfer_time_seconds_count": "transfers",
    "mooncake_bytes_transferred_sum": "transfer_bytes",
    "mooncake_num_failed_transfers_total": "transfer_failures",
}
POOL = {
    "master_total_capacity_bytes": "capacity_bytes",
    "master_allocated_bytes": "allocated_bytes",
    "master_value_size_bytes_sum": "stored_value_bytes",
    "master_batch_put_end_items_total": "put_items",
    "master_batch_get_replica_list_items_total": "lookup_items",
    "master_batch_put_end_failed_items_total": "put_failed_items",
    "master_batch_get_replica_list_failed_items_total": "lookup_failed_items",
    "master_batch_put_start_failures_total": "put_start_failures",
    "master_batch_put_end_failures_total": "put_end_failures",
    "master_batch_get_replica_list_failures_total": "lookup_failures",
    "master_read_bytes_total": "read_bytes",
    "master_write_bytes_total": "write_bytes",
}
_LABEL = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')
_SAMPLE = re.compile(r'^([\w:]+)(?:\{(.*)\})?\s+(\S+)')
_NAMES = GAUGES | set(COUNTERS) | {"prompt_tokens_by_source_total"}


def parse(lines, pool=False):
    engines = {}
    for line in lines:
        name = line.partition("{")[0].partition(" ")[0].removeprefix("vllm:")
        if name not in (POOL if pool else _NAMES):
            continue
        match = _SAMPLE.match(line)
        if not match:
            continue
        labels = dict(_LABEL.findall(match[2] or ""))
        try:
            val = float(match[3])
        except ValueError:
            continue
        if not math.isfinite(val) or val < 0:
            continue
        rank = "master" if pool else labels.get("engine", "unknown")
        values = engines.setdefault(rank, {})
        if pool:
            key = POOL[name]
        elif name == "prompt_tokens_by_source_total":
            key = {"local_compute": "computed_tokens", "external_kv_transfer": "external_tokens",
                   "local_cache_hit": "local_tokens"}.get(labels.get("source"))
            if not key:
                continue
        elif name == "request_success_total" and labels.get("finished_reason") in ("abort", "error"):
            key = labels["finished_reason"]
        else:
            key = COUNTERS.get(name, name)
        values[key] = values.get(key, 0) + val
    return engines


def rates(delta, elapsed):
    """Weighted ratios must be computed after summing the contributing counts."""
    out = {}
    for key, metric in (("completed", "qps"), ("prompt_tokens", "prompt_tps"),
                        ("generation_tokens", "generation_tps"), ("computed_tokens", "computed_tps"),
                        ("transfer_bytes", "transfer_bytes_per_s"), ("stored_value_bytes", "stored_value_bytes_per_s"),
                        ("read_bytes", "read_bytes_per_s"), ("write_bytes", "write_bytes_per_s")):
        if key in delta and elapsed > 0:
            out[metric] = delta[key] / elapsed
    for tier in ("local", "external"):
        hits, queries = tier + "_hits", tier + "_queries"
        if delta.get(queries) and hits in delta:
            out[tier + "_hit_ratio"] = delta[hits] / delta[queries]
    if "accepted_tokens" in delta:
        if delta.get("draft_tokens"):
            out["spec_acceptance_ratio"] = delta["accepted_tokens"] / delta["draft_tokens"]
        if delta.get("drafts"):
            out["spec_acceptance_length"] = 1 + delta["accepted_tokens"] / delta["drafts"]
    if delta.get("transfers") and "transfer_seconds" in delta:
        out["mean_transfer_ms"] = 1000 * delta["transfer_seconds"] / delta["transfers"]
    if delta.get("transfer_seconds") and "transfer_bytes" in delta:
        out["active_transfer_bytes_per_s"] = delta["transfer_bytes"] / delta["transfer_seconds"]
    return out


class Series:
    def __init__(self, pool=False, expected=()):
        self.pool = pool
        self.expected = set(map(str, expected))
        self.previous = None
        self.total = {}
        self.seconds = 0
        self.resets = 0
        self.gaps = 0
        self.unverified = False
        self.peak = {}
        self.valid_seconds = {}
        self.after_gap = False
        self.bridged = 0
        self.estimated = 0
        self.last_complete = False

    def mark_gap(self):
        self.after_gap = True
        self.gaps += 1

    def update(self, lines, now, identity):
        values = parse(lines, self.pool)
        row = {"engines": values, "identity": identity}
        if not self.pool:
            self.expected.update(values)
            missing = {k: sorted(GAUGES - values.get(k, {}).keys()) for k in sorted(self.expected)}
            row["missing"] = {k: v for k, v in missing.items() if v}
            row["complete"] = bool(values) and "unknown" not in values and not row["missing"]
        else:
            row["complete"] = {"allocated_bytes", "capacity_bytes"} <= values.get("master", {}).keys()
        if not row["complete"]:
            self.gaps += 1
        for name in GAUGES:
            if values and all(name in v for v in values.values()):
                points = [v[name] for v in values.values()]
                x = max(points) if name == "kv_cache_usage_perc" else sum(points)
                self.peak[name] = max(self.peak.get(name, 0), x)
        bridge, self.after_gap = self.after_gap, False
        was_complete, self.last_complete = self.last_complete, row["complete"]
        previous = self.previous
        self.previous = (now, values, identity)
        if not previous:
            return row
        t, old, last_id = previous
        dt = now - t
        if identity != last_id or old.keys() != values.keys() or dt <= 0 or not values:
            self.resets += 1
            return dict(row, discontinuity="identity_engine_or_clock")
        if bridge and (not was_complete or not row["complete"] or
                       any(values[k].keys() != old[k].keys() for k in values)):
            return dict(row, discontinuity="incomplete_gap")
        per_rank = {}
        for k, v in values.items():
            keys = (v.keys() & old[k].keys()) - GAUGES - {"allocated_bytes", "capacity_bytes"}
            diff = {key: v[key] - old[k][key] for key in keys}
            if any(x < 0 for x in diff.values()):
                self.resets += 1
                return dict(row, discontinuity="counter_reset")
            if "computed_tokens" not in diff and {"prompt_tokens", "cached_tokens"} <= diff.keys():
                computed = diff["prompt_tokens"] - diff["cached_tokens"]
                if computed >= 0:
                    diff["computed_tokens"] = computed
            per_rank[k] = diff
        common = set.intersection(*(set(d) for d in per_rank.values()))
        delta = {key: sum(d[key] for d in per_rank.values()) for key in common}
        self.unverified |= not bool(identity)
        self.seconds += dt
        for key in delta:
            self.valid_seconds[key] = self.valid_seconds.get(key, 0) + dt
            self.total[key] = self.total.get(key, 0) + delta[key]
        if bridge:
            # Counter endpoints can recover totals, never per-second observations.
            self.bridged += 1
            self.estimated += int(not identity)
            return dict(row, interval_s=dt, delta=delta, gap_s=dt,
                        continuity="identified_gap" if identity else "estimated_gap")
        row.update(interval_s=dt, delta=delta, rates=rates(delta, dt),
                   engine_rates={k: rates(d, dt) for k, d in per_rank.items()},
                   continuity="identified" if identity else "unverified")
        return row

    def summary(self):
        covered = {k: v for k, v in self.total.items() if self.valid_seconds[k] == self.seconds}
        return dict(seconds=self.seconds, bridged=self.bridged, estimated=self.estimated, delta=self.total, rates=rates(covered, self.seconds),
                    peak=self.peak, resets=self.resets, incomplete=self.gaps,
                    identity_verified=self.seconds > 0 and not self.unverified and not self.resets and not self.gaps,
                    engine_ids=sorted(self.expected))
