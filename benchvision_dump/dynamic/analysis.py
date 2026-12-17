"""Streaming quality audit and per-series deltas. Never infer rates from wall time."""
from __future__ import annotations

from datetime import datetime, timedelta
import json

from .metrics import diff, dumps, interval, number, parse, series, write
from .quality import continuity, ESTIMATES, SPEC


def _records(path):
    yield json.loads((path/"before.json").read_bytes())
    with (path/"samples.jsonl").open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)
    yield json.loads((path/"after.json").read_bytes())


def _delta(first, last, name):
    a = {key: v for key, v in first.items() if key[0] == "vllm:"+name}
    b = {key: v for key, v in last.items() if key[0] == "vllm:"+name}
    if not a or a.keys() != b.keys():
        return None
    changes = [diff(v, b[k]) for k, v in a.items()]
    return None if None in changes else sum(changes)


def _supply(config, sources):
    opt = config.get("requirements", {}).get("pd_supply", {})
    seconds = opt.get("window_seconds", 10)
    data = dict(schema_version="pd.supply.v1", run_id=config["run_id"], window_seconds=seconds,
                success_finish_reasons=opt.get("success_finish_reasons", ["stop", "length"]))
    if {t["role"] for t in config["targets"]} != {"P", "D"}:
        return dict(data, status="not_applicable_without_both_roles")
    slots = sorted(set().union(*(s.keys() for s in sources.values())) - {"before", "after"})
    output = []
    terminal = {}
    j = 0
    for i, slot in enumerate(slots):
        wall = datetime.fromisoformat(slot.replace("Z", "+00:00"))
        if not i:
            origin = wall
        t = round((wall-origin).total_seconds()*1000)/60000
        row = dict(t=t, time=(wall+timedelta(hours=8)).strftime("%H:%M:%S"),
                   scheduled_at=slot, missing_targets=[], completion_gap=None)
        while j < i-1 and (t-output[j+1]["t"])*60 >= seconds:
            j += 1
        for role in ("P", "D"):
            done, rates, final = [], [], []
            for target in config["targets"]:
                if target["role"] != role:
                    continue
                name = target["target_id"]
                points = sources[name]
                v, r = points.get(slot, (None, None))
                done.append(v)
                final.append(points["after"][0])
                if v is None:
                    row["missing_targets"].append(name)
                old, a = points.get(slots[j], (None, None))
                if (i > j and old is not None and v is not None and (t-output[j]["t"])*60 >= seconds
                        and all(k in points for k in slots[j:i+1])):
                    window = interval(a, r)
                    if window["rate_allowed"]:
                        rates.append((v-old)/window["mid_seconds"])
            row[role+"_completed"] = sum(done) if None not in done else None
            row[role+"_rate"] = sum(rates) if len(rates) == len(done) else None
            terminal[role+"_completed"] = sum(final) if None not in final else None
        if None not in (row["P_completed"], row["D_completed"]):
            row["completion_gap"] = row["P_completed"]-row["D_completed"]
        output.append(row)
    return dict(data, status="observed", terminal=terminal, samples=output)


def _target(config, dest, target, proof, logs, normalized, rates, points):
    key = target["target_id"]
    meta = dict(run_id=config["run_id"], **{k: target[k] for k in ("role", "instance_id", "target_id")})
    unknown, previous, prev, initial = set(), {}, None, {}
    reasons = config.get("requirements", {}).get("pd_supply", {}).get(
        "success_finish_reasons", ["stop", "length"])
    failures = resets = recreated = invalid = count = skipped = 0
    ok = proof["verified"]
    for r in _records(dest/"raw/metrics"/key):
        if any(r.get(k) != v for k, v in meta.items()):
            raise ValueError("Mismatched capture identity")
        rows, errors = parse(r.get("raw_text") or "")
        current = {}
        for s in rows:
            engine = s["labels"].get("engine")
            if engine is not None and engine not in target["engine_ids"]:
                unknown.add(engine)
            normalized.write(
                dumps(dict(meta, fetch_start=r["fetch_start"], fetch_end=r["fetch_end"], **s))+"\n")
            k = series(s)
            current[k] = s["value"] if k not in current else None
        skipped += r.get("skipped_scheduled_points", 0)
        kind = r.get("kind")
        if kind == "before":
            initial, before = current, r
        if r["status"] != "observed" or errors:
            failures += 1
            prev, previous, ok = None, {}, False
        if prev is not None:
            window = interval(prev, r)
            invalid += not window["rate_allowed"]
            for (name, labels), value in current.items():
                if not name.startswith("vllm:") or not name.endswith(("_total", "_count")):
                    continue
                old = previous.get((name, labels))
                delta = diff(old, value)
                created = (name.removesuffix("_total")+"_created", labels)
                changed = created in current and created in previous and current[created] != previous[created]
                reset = number(old) and number(value) and value < old
                resets += reset
                recreated += changed
                if (reset or changed) and name == "vllm:request_success_total":
                    ok = False
                status = ("counter_reset" if reset else "missing" if delta is None else
                          "counter_recreated" if changed else "identity_unverified" if not proof["verified"] else
                          "engine_membership_changed" if unknown else "invalid_window" if not window["rate_allowed"]
                          else "observed" if delta else "observed_zero")
                allowed = status.startswith("observed")
                count += allowed
                rate = dict(meta, name=name, labels=dict(labels), before=old, after=value, delta=delta,
                            status=status, window=window, to=r["fetch_end"],
                            rate_per_second_estimate=delta/window["mid_seconds"] if allowed else None,
                            rate_min=delta/window["max_seconds"] if allowed else None,
                            rate_max=delta/window["min_seconds"] if allowed else None)
                rate["from"] = prev["fetch_end"]
                rates.write(dumps(rate)+"\n")

        def successes(values):
            return {k: v for k, v in values.items() if k[0] == "vllm:request_success_total"
                    and dict(k[1]).get("finished_reason") in reasons}
        d = _delta(successes(initial), successes(current), "request_success_total")
        ok = ok and d is not None and not unknown
        points[kind or r["scheduled_at"]] = (d if ok else None, {"clock": r["clock"]})
        if r["status"] == "observed" and not errors:
            prev, previous = r, current

    def delta(field):
        return _delta(initial, current, field)
    activity = any((delta(f) or 0) > 0 for f in ("generation_tokens_total",
                   "prompt_tokens_total", "request_success_total"))
    estimates = {f: delta(f) for f in ESTIMATES}
    return dict(target_id=key, role=target["role"], engine_ids=target["engine_ids"], continuity=proof,
                fetch_or_parse_failures=failures, counter_resets=resets, counter_recreations=recreated,
                invalid_windows=invalid, skipped_slots=skipped, rate_intervals_emitted=count,
                unexpected_engine_ids=sorted(unknown), activity_observed=activity, window=interval(before, r),
                after_ok=r["status"] == "observed", estimates=dict(deltas=estimates,
                                                                   status="updating" if all((v or 0) > 0 for v in estimates.values()) else "not_verified"),
                mooncake=dict(native_events=delta("mooncake_xfer_time_seconds_count"),
                              log_success_events=sum(x["events_by_target"].get(key, 0) for x in logs)),
                spec_decode=dict(drafts=delta(SPEC[0]), proposed=delta(SPEC[1]), accepted=delta(SPEC[2])),
                preemption=dict(count=delta("num_preemptions_total")),
                cache={k: delta(k) for k in ("prefix_cache_queries_total", "prefix_cache_hits_total",
                                             "external_prefix_cache_queries_total", "external_prefix_cache_hits_total")})


def analyze(config, dest, before, after, logs):
    req = config.get("requirements", {})
    folder = dest/"analysis"
    folder.mkdir()
    (dest/"normalized").mkdir()
    targets, sources = [], {}
    gaps = any(l["status"] != "captured_new_bytes" or l.get("parse_failures") for l in logs)
    with (folder/"counter-rates.jsonl").open("x", encoding="utf-8") as rates, \
            (dest/"normalized/metrics.jsonl").open("x", encoding="utf-8") as rows:
        for target, a, b in zip(config["targets"], before, after):
            proof = continuity(a["identity"], b["identity"], target["engine_ids"])
            points = sources[target["target_id"]] = {}
            t = _target(config, dest, target, proof, logs, rows, rates, points)
            targets.append(t)
            if (t["fetch_or_parse_failures"] or t["unexpected_engine_ids"] or t["skipped_slots"]
                    or not proof["verified"] and req.get("identity", {}).get("required", True)):
                gaps = True
            for feature, present in (
                ("mfu", t["estimates"]["status"] == "updating"),
                ("mooncake", not req.get("mooncake", {}).get("transfer_expected", True)
                 or not t["activity_observed"] or any((v or 0) > 0 for v in t["mooncake"].values())),
                    ("spec_decode", not t["activity_observed"] or all((t["spec_decode"][k] or 0) > 0 for k in ("drafts", "proposed")))):
                rule = req.get(feature, {})
                if rule.get("required") and t["role"] in rule.get("roles", "PD" if feature == "mfu" else "D") and not present:
                    gaps = True
    supply = _supply(config, sources)
    write(folder/"pd-supply.json", supply)
    if req.get("pd_supply", {}).get("required") and (not supply.get("terminal") or None in supply["terminal"].values()):
        gaps = True
    return dict(run_id=config["run_id"], schema_version="capture.coverage.v1", targets=targets,
                after_snapshots_complete=all(t["after_ok"] for t in targets), logs=logs,
                pd_supply=dict(status=supply["status"], path="analysis/pd-supply.json", terminal=supply.get("terminal"))), gaps
