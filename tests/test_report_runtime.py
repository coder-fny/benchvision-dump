"""Regression tests for the installed Python sampler and report contract."""
from argparse import Namespace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchvision_dump import report_runtime
from benchvision_dump.dynamic.collector import validate
from benchvision_dump.dynamic.workers import transfer
from benchvision_dump.dynamic.metrics import diff, parse
from benchvision_dump.report import charts, generator, panels, server


class ReportRuntime(unittest.TestCase):
    def test_mooncake_worker_parallel_ranks(self):
        for worker, ranks in [("Worker_PCP3_TP2_EP14", (0, 2, 14)), ("Worker_DP1_TP0_EP8", (1, 0, 8))]:
            event = transfer(f"({worker} pid=42) INFO 12-17 09:54:35 [pull_worker.py:1421] "
                             "KV cache transfer for requests ['req-1'] took 225.31 ms (63 ranges, 111181824 bytes). "
                             "local_ip 127.0.0.1 local_device_id 2 remote_session_id host:15375", {})
            self.assertEqual((event["dp"], event["tp"], event["ep"]), ranks)
            self.assertEqual(event["duration_ms"], 225.31)

    def test_no_external_runtime(self):
        with patch.dict(os.environ, {"PATH": ""}), patch.dict("sys.modules", {"vllm_bench_observer": None}), \
                patch("subprocess.Popen", side_effect=AssertionError("external program")):
            self.assertEqual(report_runtime.doctor(None), 0)

    def test_export(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)/"assets"
            report_runtime.export_assets(Namespace(directory=root))
            self.assertTrue((root/"scripts/capture-kit/capture/capture_identity.py").is_file())

    def test_verify_targets(self):
        target = dict(target_id="D0", instance_id="D0", role="D",
                      engine_ids=[0], url="http://localhost/metrics")
        cfg = dict(targets=[target], run_id="abc", duration_ms=5000)
        validate(cfg)
        self.assertEqual(target["engine_ids"], ["0"])
        for bad in ("../other", "", "x/y"):
            with self.assertRaises(ValueError):
                validate(dict(cfg, targets=[dict(target, target_id=bad)]))
        with self.assertRaises(ValueError):
            validate(dict(cfg, targets=[target, target]))

    def test_labels_and_nonfinite(self):
        rows, errors = parse(
            '# TYPE metric gauge\nmetric{key="a,\\"b",id="1"} 2.4e-2\nmetric NaN\nmetric{a="bad} 1')
        self.assertEqual(rows[0]["labels"], dict(key='a,"b', id="1"))
        self.assertEqual(rows[0]["value"], .024)
        self.assertIsNone(rows[1]["value"])
        self.assertEqual(len(errors), 1)
        self.assertIsNone(diff(2, 1))
        self.assertIsNone(diff(None, 1))
        self.assertEqual(diff(0, 0), 0)

    def test_escaping_and_allowlists(self):
        value = {"input": "</script><script>alert(1)</script>\u2028"}
        self.assertNotIn("<", charts.inline(value))
        self.assertEqual(json.loads(charts.inline(value)), value)
        args = panels.launch(["serve", "demo", "-tp", "8", "--api-key=SECRET",
                              "--kv-transfer-config", '{"kv_role":"kv_both","key":"SECRET"}'])
        self.assertEqual(args, {"model": "demo", "tensor-parallel-size": "8",
                         "kv-transfer-config.kv_role": "kv_both"})

    def test_peak_half_open_intervals(self):
        rows = [dict(client_start_s=i, latency_s=1) for i in range(2)]
        summary = dict(requests=rows, client_summary=dict(num_prompts=2))
        self.assertEqual(generator.peak(summary), 1)
        rows[0]["latency_s"] = None
        self.assertEqual(generator.peak(summary), "未验证")

    def test_window_rate_recovery(self):
        frames = [dict(t=i/60, fetch_windows={"d": dict(monotonic_mid_ms=i*1005)},
                       D={"engine": dict(counter_rates_allowed=True, request_success_total=i,
                                         request_counter_schema="a", source_target="d")}) for i in range(25)]
        frames[4]["D"]["engine"]["counter_rates_allowed"] = False
        frames[9]["D"]["engine"]["request_success_total"] = None
        s = charts.completions(frames, ["D"])
        view = json.loads(s.split("data-viz-chart>")[1].split("</script>")[0])["views"]
        self.assertIsNone(view["qps"]["rows"][11][1])
        self.assertAlmostEqual(view["qps"]["rows"][-1][1], 1000/1005)
        self.assertIsNone(view["completed"]["rows"][-1][1])
        for f in frames:
            f["D"]["engine"]["counter_rates_allowed"] = False
        self.assertNotIn("QPS", charts.completions(frames, ["D"]))

    def test_histogram(self):
        row = dict(before=dict(count=0, sum=0, buckets={"1": 0, "+Inf": 0}),
                   after=dict(count=10, sum=6, buckets={"1": 8, "+Inf": 10}))
        self.assertAlmostEqual(server.quantile(row, .5), .625)
        self.assertIsNone(server.quantile(row, .99))
        row["after"]["buckets"]["1"] = 12
        self.assertIsNone(server.quantile(row, .5))

    def test_missing_engine_excludes_ratio(self):
        rows = [dict(role="D", metric=k, engine=str(i), before=0, after=n) for i in (0, 1)
                for k, n in (("hits", 3), ("queries", 5))]
        self.assertEqual(generator.ratio(rows, "D", "hits", "queries"), .6)
        rows.pop()
        self.assertIsNone(generator.ratio(rows, "D", "hits", "queries"))

    def test_missing_proof(self):
        with self.assertRaises(ValueError):
            generator.notice({"mode": "natural"})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"eplb-log.json").write_text('{"run_id":"stale"}')
            with self.assertRaises(ValueError):
                panels.eplb(root, {"run_id": "new", "targets": []}, [])

    def test_external_cache_has_its_own_denominator(self):
        def counter(name, before, after):
            return dict(role="D", engine="D0", metric=name, before=before, after=after)
        rows = [counter(server.QUERIES, 0, 100), counter(server.HITS, 0, 0),
                counter("external_"+server.QUERIES, 10, 90), counter("external_"+server.HITS, 5, 85)]
        def render():
            return server.sections(dict(source="test", records=rows, worker_log_events=[]),
                                   [], {"spec_position_proposal_proof": []}, "")
        html = render()
        self.assertIn('data-metric-value="100.0"', html)
        self.assertIn("命中 80 / 查询 80", html)
        self.assertIn("命中 0 / 查询 100（未命中）", html)
        rows[-2]["after"] = 10
        self.assertNotIn('data-name="外部 KV 命中率"', render())

    def test_comparison_preserves_engines_and_unit_scales(self):
        rows = [(dict(role=role, engine=engine), value, "") for role, engine, value in
                [("D", "D0/engine0", 100), ("P", "P0/engine0", 0), ("P", "P1/engine0", None)]]
        html = server.comparison([("总数", "次", rows), ("均值", "次/请求", [(rows[0][0], 2, "")])])
        self.assertEqual(html.count('class="pd-compare"'), 1)
        self.assertEqual(html.count('class="pd-group"'), 2)
        self.assertEqual(html.count('--fill:100.00000%'), 2)
        self.assertIn('data-engine="P0/engine0" data-metric-value="0"', html)
        self.assertIn('data-engine="P1/engine0" data-metric-value=""', html)
        self.assertLess(html.index("P1/engine0"), html.index("D0/engine0"))

    def test_eplb_status_without_samples(self):
        data = dict(series=[], warnings=["<warning>"])
        unknown = generator.eplb_section(data, {}, {}, [])
        self.assertIn("启用状态未知", unknown)
        self.assertIn("&lt;warning&gt;", unknown)
        enabled = generator.eplb_section(data, {}, {}, [dict(launch_argv=["--enable-eplb"])])
        self.assertIn("已启用，未采集到有效样本", enabled)
        disabled = generator.eplb_section(data, {}, {"eplb": {"enabled": False}}, [])
        self.assertIn("未启用", disabled)
        self.assertIn("--enable-eplb", disabled)
        self.assertNotIn("<canvas", disabled)

    def test_ascend_expert_load_metric(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"report").mkdir()
            path = root/"capture/normalized/metrics.jsonl"
            path.parent.mkdir(parents=True)
            config = dict(run_id="run", targets=[dict(target_id="D0", role="D")])
            frames = [dict(fetch_windows={"D0":dict(status="observed", fetch_start=str(i))})
                      for i in range(5)]
            rows = [dict(name="eplb:expert_load:balancedness", target_id="D0", run_id="run",
                         labels={"rank":"0"}, fetch_start=str(i), value=v)
                    for i, v in [(1, .85), (0, 0), (2, 1.5), (3, .7), (3, .6), (4, 1)]]
            path.write_text("".join(json.dumps(r)+"\n" for r in rows))
            result = panels.eplb(root, config, frames)
            self.assertEqual(len(result["warnings"]), 2)
            self.assertEqual([(p["slot"],p["balancedness"]) for p in result["series"][0]["points"]],
                             [(0, 0), (1, .85), (4, 1)])

    def test_server_missing_and_disabled_are_distinct(self):
        payload = dict(source="test", worker_log_events=[], records=[
            dict(metric=server.SPEC[0], role="D", engine="D0", before=None, after=None),
            dict(metric="request_decode_time_seconds", role="D", engine="D0",
                 before=dict(count=2, sum=1), after=dict(count=4, sum=1))])
        def render():
            return server.sections(payload, [], {"spec_position_proposal_proof": []}, "")
        html = render()
        self.assertIn("推测解码专项 · 缺少计数", html)
        self.assertIn("0.00<br><small>2 样本", html)
        self.assertIn('class="server-raw"', html)
        payload["runtime_audit"] = dict(spec=dict(enabled=False), estimates=dict(enabled=False))
        self.assertIn("推测解码专项 · 未启用", render())
        self.assertIn("估算 FLOPs 与内存读写 · 未启用", render())

    def test_specialty_notes_and_estimate_spacing(self):
        payload = dict(source="test", records=[], worker_log_events=[])
        html = server.sections(payload, [], {"spec_position_proposal_proof": []}, "")
        self.assertIn("重计算：本轮未提供可识别的重计算 token / 请求事件。", html)
        self.assertIn("不以总draft轮数代替分母", html)
        section = html.split('id="server-estimates">')[1].split("</section>")[0]
        self.assertIn("本轮 FLOPs 与读写计数均未见有效增长。", section)
        self.assertNotIn("metric-plot-grid", section)
        payload["records"].append(dict(role="D", engine="D0", metric=server.ESTIMATES[0],
                                       before=0, after=100, window_seconds=2))
        html = server.sections(payload, [], {"spec_position_proposal_proof": []}, "")
        section = html.split('id="server-estimates">')[1].split("</section>")[0]
        self.assertEqual(section.count('class="metric-plot-grid"'), 1)
        self.assertIn("每卡估算计算速率", section)

    def test_no_samples_note_requires_observed_histogram(self):
        empty = dict(count=0, sum=0)
        rows = [dict(before=empty, after=empty), dict(before=None, after=None)]
        measured = server.measure({"metric": rows}, "metric", "mean")
        self.assertEqual(measured[0][2], "Δcount=0；Δsum=0；无新增样本")
        self.assertEqual(measured[1][2], "")
