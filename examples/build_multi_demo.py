"""Build a synthetic 2P2D archive with python -m examples.build_multi_demo OUTPUT.zip."""
import argparse
import gzip
import json
from pathlib import Path
import zipfile

from . import build_demo as demo

RUN = "capture-8e7856a0d5ad4f2eb2c12dc81285a560"


def build(output):
    rows = demo.requests()
    seconds = max(r["end"] for r in rows)
    options, _, _ = demo.client()
    options.pop("p")
    options.pop("d")
    nodes, targets, samples, summary = [], [], [], {}
    capture = ["bvd", "capture"]
    for side in "PD":
        for i in range(2):
            key = side + str(i)
            host = key.lower() + ".example.org"
            url = f"http://{host}:{demo.PORTS[side]}"
            capture.extend(["--" + side.lower(), url])
            node = demo.server(side)
            node.pop("scripts")
            node["launch_env"].pop("script", None)
            for var in node["launch_env"]["variables"].values():
                var["lines"] = []
            node["env_delta"]["added"].update(VLLM_HOST_IP=host, ASCEND_RT_VISIBLE_DEVICES="0,1,2,3")
            argv = node["launch_argv"]
            argv[argv.index("--host")+1] = "0.0.0.0"
            node.update(url=url, target_id=key, run_id="demo-"+key, provenance="合成示例 · /_perf_meta")
            nodes.append(node)
            targets.append(dict(kind="vllm", role=side, target_id=key, url=url))
            shard = []
            summary[key] = demo.sample_side(side, rows[i::2], shard)
            for sample in shard:
                sample["target_id"] = key if sample["kind"] == "vllm" else key+"_log"
                samples.append(sample)
            if side == "D":
                targets.append(dict(kind="log", role=side, target_id=key+"_log"))
    samples.sort(key=lambda s:s["timestamp_unix"])
    capture.extend(["--result", "result.json", "--", "bash", "benchmark.sh"])
    entry = demo.command("capture.sh", {}, capture)
    info = dict(path=f"metrics/{RUN}.jsonl.gz", targets=targets, summary=summary,
                interval_s=1, timeout_s=5, missed=dict.fromkeys(summary, 0),
                sampling_modes=dict.fromkeys(summary, "server"), snapshots=len(samples), errors=0)
    record = dict(schema="bvd.pd.1", run_id=RUN, simulation=True, client=options, config=options,
                  server=dict(instances=nodes), start_unix=demo.START, seconds=seconds,
                  requests=rows, metrics_timeseries=info, reproduction=entry, runtime=demo.WARNING,
                  metrics=dict(completed=len(rows), failed=0, duration=seconds,
                               itls=[demo.stream_intervals(r) for r in rows],
                               total_input_tokens=sum(r["prompt"] for r in rows),
                               total_output_tokens=sum(r["output"] for r in rows)))
    with zipfile.ZipFile(output, "x") as z:
        def add(name, content):
            z.writestr(zipfile.ZipInfo(name), content, compress_type=zipfile.ZIP_DEFLATED)
        ref = demo.digest(demo.BASELINE)
        add("env-baselines/"+ref[7:]+".json", json.dumps(dict(id=ref, env=demo.BASELINE)))
        add(f"runs/{RUN}.json", json.dumps(record, ensure_ascii=False, sort_keys=True))
        add("runs/"+info["path"], gzip.compress("\n".join(json.dumps(s, sort_keys=True)
                                                         for s in samples).encode(), mtime=0))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
