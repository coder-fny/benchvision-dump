"""Seeded token-ID PD workload. Run from a dedicated scratch directory."""
import argparse
import concurrent.futures as futures
import http.client
import json
import random
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit



def post(url, payload, rid):
    addr = urlsplit(url)
    conn = http.client.HTTPConnection(addr.hostname, addr.port, timeout=180)
    conn.request("POST", "/v1/completions", json.dumps(payload).encode(),
                 {"Content-Type": "application/json", "X-Request-Id": rid})
    response = conn.getresponse()
    if response.status != 200:
        raise RuntimeError((response.status, response.read(400)))
    return response


def measure(opts, i, epoch):
    rng = random.Random(opts.seed + i)
    length = rng.randint(opts.min_input, opts.max_input)
    output = rng.randint(opts.min_output, opts.max_output)
    rid = uuid.uuid4().hex
    base = dict(model=opts.model, prompt=rng.choices(range(10, 32000), k=length),
                cache_salt=opts.salt, temperature=0, ignore_eos=True,
                return_token_ids=True)
    start = time.monotonic()
    row = dict(index=i, id=rid, start=start-epoch, requested_input=length, requested_output=output)
    try:
        params = dict(do_remote_decode=True, do_remote_prefill=False, remote_engine_id=None,
                      remote_block_ids=None, remote_host=None, remote_port=None)
        with post(opts.p, dict(base, max_tokens=1, kv_transfer_params=params), rid) as r:
            result = json.load(r)
        row["p_s"] = time.monotonic()-start
        kv = result["kv_transfer_params"]
        if not kv.get("do_remote_prefill") or not kv.get("remote_block_ids"):
            raise ValueError("missing remote blocks")
        if kv.get("remote_host") != urlsplit(opts.p).hostname:
            raise ValueError("unexpected KV host")
        row.update(blocks=len(kv["remote_block_ids"]), kv_port=kv.get("remote_port"))
        first = last = usage = None
        done = False
        count = 0
        with post(opts.d, dict(base, max_tokens=output, stream=True,
                               stream_options={"include_usage": True}, kv_transfer_params=kv), rid) as r:
            for line in r:
                if not line.startswith(b"data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == b"[DONE]":
                    done = True
                    break
                data = json.loads(chunk)
                for choice in data.get("choices", []):
                    if choice.get("token_ids"):
                        last = time.monotonic()
                        first = first or last
                        count += len(choice["token_ids"])
                usage = data.get("usage") or usage
        if not done or not first or not usage or count != output or usage["completion_tokens"] != output:
            raise ValueError(("incomplete stream", count, usage))
        if usage["prompt_tokens"] != length or result["usage"]["prompt_tokens"] != length:
            raise ValueError("prompt token mismatch")
        row.update(prompt=length, output=count, ttft_s=first-start,
                   tpot_ms=1000*(last-first)/(count-1), last_s=last-epoch)
    except Exception as exc:
        row["error"] = str(exc)[:500]
    row.update(end=time.monotonic()-epoch)
    row["e2e_s"] = row["end"]-row["start"]
    return row


def main():
    parser = argparse.ArgumentParser()
    for key, value in dict(p="http://127.0.0.1:29441", d="http://127.0.0.1:39241", model="bvfake",
                           count=8000, concurrency=800, rr=40, seed=42, min_input=256, max_input=2048,
                           min_output=16, max_output=96, salt=uuid.uuid4().hex).items():
        parser.add_argument("--"+key, type=type(value), default=value)
    parser.add_argument("--smoke", action="store_true")
    opts = parser.parse_args()
    if not (1 <= opts.count and opts.rr > 0 and opts.concurrency > 0 and
            1 <= opts.min_input <= opts.max_input and 2 <= opts.min_output <= opts.max_output):
        parser.error("Invalid request count, rate, concurrency or token lengths")
    if opts.smoke:
        row = measure(opts, 0, time.monotonic())
        print(json.dumps(row))
        return int("error" in row)
    rng = random.Random(opts.seed)
    pending, rows = set(), []
    def drain():
        done, _ = futures.wait(pending,return_when=futures.FIRST_COMPLETED)
        pending.difference_update(done)
        rows.extend(task.result() for task in done)
    meta = dict(client=vars(opts))
    meta["start_unix"] = time.time()
    start = deadline = time.monotonic()
    with futures.ThreadPoolExecutor(max_workers=opts.concurrency) as pool:
        for i in range(opts.count):
            if len(pending) >= opts.concurrency:
                drain()
            if deadline > time.monotonic():
                time.sleep(max(0, deadline-time.monotonic()))
            if any(task.done() for task in pending):
                drain()
            if sum("error" in r for r in rows[-20:]) >= 10:
                break
            pending.add(pool.submit(measure,opts,i,start))
            deadline += rng.expovariate(opts.rr)
            if i % 400 == 0:
                print(i, len(rows), len(pending), flush=True)
        while pending:
            drain()
    meta.update(seconds=time.monotonic()-start, requests=sorted(rows,key=lambda r:r["end"]))
    Path("result.json").write_text(json.dumps(meta))
    print("finished",len(rows),sum("error" in r for r in rows))
    return int(len(rows)!=opts.count or any("error" in r for r in rows))

if __name__ == "__main__":
    sys.exit(main())
