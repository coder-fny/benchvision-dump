import gzip
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace

from benchvision_dump import pd_report, report_data


def fixture(directory, mode):
    roles = {"prefill_only": ["prefill"], "decode_only": ["decode"],
             "pd_disaggregated": ["prefill", "decode"], "single": [None]}[mode]
    targets, samples, instances = [], [], []
    for i, role in enumerate(roles):
        side = {"prefill": "P", "decode": "D", None: "single"}[role]
        target = dict(target_id=side+str(i), role=side, kind="vllm")
        targets.append(target)
        instances.append(dict(role=role, launch_argv=["vllm", "serve", "demo", "-dp", "2"]))
        for j in range(3):
            samples.append(dict(target, timestamp_unix=100+j,
                rates=dict(prompt_tps=20+j, qps=1, generation_tps=1),
                engines={str(k): dict(completed=j*(1-k), prompt_tokens=j*20, num_requests_running=k)
                         for k in range(2)},
                samples=["vllm:test_total "+str(j)],
                engine_rates={"0":dict(prompt_tps=20), "1":dict(prompt_tps=1)}))
    data = dict(schema_version=3, id=mode, topology_mode=mode,
                server=dict(instances=instances), config=dict(model_id="demo", max_concurrency=96, request_rate="inf"),
                metrics=dict(completed=2, duration=2, input_lens=[20, 22], output_lens=[1, 1],
                             ttfts=[.3, .6], latencies=[.4, .7], mean_tpot_ms=0),
                metrics_timeseries=dict(interval_s=1, path="metrics/"+mode+".jsonl.gz", targets=targets))
    archive = directory/(mode+".zip")
    output = archive.with_suffix(".html")
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("runs/"+mode+".json", json.dumps(data))
        z.writestr("runs/metrics/"+mode+".jsonl.gz",
                   gzip.compress("\n".join(map(json.dumps, samples)).encode()))
    pd_report.render(SimpleNamespace(archive=archive, output=output))
    return output


class UnifiedReport(unittest.TestCase):
    def test_external_cache_recovery(self):
        samples = [dict(target_id="P",timestamp_unix=i, samples=[
            f'vllm:external_prefix_cache_hits_total{{engine="0"}} {i*3}',
            f'vllm:external_prefix_cache_queries_total{{engine="0"}} {i*4}',
            f'vllm:prefix_cache_hits_total{{engine="0"}} {i*6}',
            f'vllm:prefix_cache_queries_total{{engine="0"}} {i*10}']) for i in (1,2)]
        pd_report.restore_ratios(samples)
        self.assertEqual(samples[1]["rates"]["external_hit_ratio"], .75)
        self.assertEqual(samples[1]["rates"]["local_hit_ratio"], .6)

    def test_all_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for mode, title in [("prefill_only","单 P"), ("decode_only","单 D"),
                                ("pd_disaggregated","PD 分离"), ("single","普通部署")]:
                with self.subTest(mode=mode):
                    h = fixture(Path(tmp), mode).read_text()
                    self.assertIn(f'<meta name="benchvision-run-id" content="{mode}">', h)
                    self.assertEqual(h.count('id="copy-run-id"'), 1)
                    head = h.split("<header>", 1)[0]
                    self.assertEqual(head.rsplit("</style>", 1)[-1].strip(), "")
                    self.assertRegex(head, r"<style>[^<]*#itl rect:hover[^<]*</style>")
                    for value in ["<h1>"+title, "<b>-</b>", "不限速 (inf)", "DP 负载均衡分析",
                                  "逐请求明细", "450.00", "请求与吞吐趋势", "复现配置"]:
                        self.assertIn(value,h)
                    payload = json.JSONDecoder().raw_decode(h.split("const payload=",1)[1])[0]
                    self.assertEqual(len(payload[0]),2)
                    self.assertFalse(payload[-1]["timed"])
                    self.assertEqual(payload[-1]["interval"], 1)
                    self.assertIn('id="serverWindow"', h)
                    for control in ("rawSearch", "rawFilters", "rawMode", "rawLegend", "rawRows"):
                        self.assertIn('id="'+control+'"', h)
                    for series in payload[3].values():
                        self.assertEqual(list(series.values()), [[[0, 0], [1, 1], [2, 2]]])
                    self.assertEqual(list(payload[1]),dict(prefill_only=["P"], decode_only=["D"],
                                                          pd_disaggregated=["P","D"],single=["S"])[mode])

    def test_tpot_fallback_and_summary_priority(self):
        metrics = dict(completed=3, output_lens=[3, 2, 1], ttfts=[1, 1, 1],
                       latencies=[1.5, 2, 1], tpots=[None, .125, 0],
                       mean_tpot_ms=0, median_tpot_ms=140, p50_tpot_ms=141,
                       p95_tpot_ms=310, p99_tpot_ms=330)
        rows = report_data.client_rows(dict(metrics=metrics))
        self.assertEqual([r.get("tpot_ms") for r in rows], [250, 125, None])
        self.assertEqual(pd_report.latency_stats(rows, metrics, "tpot"),
                         [0, 125, 141, 250, 310, 330, 250])
        self.assertIn(">250.00<", pd_report.latency_cards(rows, metrics))
        metrics["p90_tpot_ms"] = 240
        self.assertIn(">240.00<", pd_report.latency_cards(rows, metrics))

    def test_external_tpot_and_invalid_requests(self):
        good = dict(output=5, e2e_s=1.5, ttft_s=1)
        requests = [good, dict(good, tpot_ms=0), dict(good, output=1),
                    dict(good, error="failed"), dict(good, ttft_s=2),
                    dict(good, e2e_s=None), dict(good, output=None)]
        rows = report_data.client_rows(dict(requests=requests))
        self.assertEqual([r.get("tpot_ms") for r in rows],
                         [125, 0, None, None, None, None, None])
        self.assertNotIn("tpot_ms", good)
        self.assertEqual(pd_report.latency_stats([rows[2]], {"mean_tpot_ms":0}, "tpot"), ["-"]*7)

    def test_render_duration(self):
        series = {}
        for target, kind, seconds, count in [("P0", "completion", 1, 2), ("P1", "chat", 2, 8)]:
            for suffix, delta in [("sum", seconds), ("count", count)]:
                key = target + " / vllm:request_render_duration_seconds_" + suffix
                series[key + '{request_type="' + kind + '"}'] = [[0, 20], [5, 20 + delta]]
        html, visible = pd_report.stage_section({"P": series, "D": {}})
        self.assertTrue(visible)
        self.assertIn("Render 预处理 ms", html)
        self.assertIn("<td>P</td><td>300</td>", html)
        self.assertIn("<td>D</td><td>-</td>", html)
        for points in series.values():
            points[-1][1] = 20
        self.assertFalse(pd_report.stage_section({"P": series})[1])

    def test_vllm_perf_counter_timeline(self):
        metrics = dict(completed=2, duration=4, start_times=[840293.5,840292.5],
                       latencies=[.5,2], queue_times=[.25,.25])
        rows = report_data.client_rows(dict(metrics=metrics))
        self.assertEqual([(r["start"],r["end"]) for r in rows], [(1,1.5),(0,2)])
        for bad in ([1], [None,2], [1,float("nan")], [1,200]):
            rows = report_data.client_rows(dict(metrics=dict(metrics,start_times=bad)))
            self.assertFalse(all("end" in r for r in rows))
        self.assertFalse(report_data.client_rows(dict(metrics=dict(metrics,failed=1))))
        metrics.update(request_start_times=[.25,.5],request_end_times=[1,3])
        rows = report_data.client_rows(dict(metrics=metrics))
        self.assertEqual([(r["start"],r["end"]) for r in rows], [(.25,1),(.5,3)])

    def test_no_fake_times(self):
        rows = report_data.client_rows(dict(metrics=dict(completed=2, duration=3, ttfts=[1,2],
             request_end_times=[100001,100002],output_lens=[1,3],tpots=[0,.1],latencies=[3])))
        self.assertNotIn("end",rows[0])
        self.assertNotIn("tpot_ms",rows[0])
        self.assertNotIn("e2e_s",rows[0])
        self.assertEqual(rows[1]["tpot_ms"],100)

    def test_read_legacy_report(self):
        from benchvision_dump.legacy_report import read_summary
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/"legacy.html"
            src.write_text('''<div class="logo">BenchVision</div>20261219-031305_aff0e2ac</div>
<summary>采集覆盖与开销</summary><pre>{}</pre>
<summary>客户端原始结果</summary><pre>{"completed":2}</pre>
<div class="recorded-command"><div class="row"><h3>prefill</h3></div><small>argv</small><pre>vllm serve test -dp 8</pre></div>
<script>const $=id=>document.getElementById(id),duration=5,groups={"P0 / 前缀缓存命中率 %":[[5,90]]};throw 1</script>''')
            data,samples=read_summary(src)
            out = src.with_name("rebuilt.html")
            pd_report.render(SimpleNamespace(archive=src, output=out))
            self.assertIn('<meta name="benchvision-run-id" content="20261219-031305_aff0e2ac">', out.read_text())
            self.assertEqual(samples[0]["rates"]["local_hit_ratio"],.9)
            self.assertEqual(data["server"]["instances"][0]["launch_argv"][-1],"8")
