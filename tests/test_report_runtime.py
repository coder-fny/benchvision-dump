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
from benchvision_dump.dynamic.metrics import diff, parse
from benchvision_dump.report import charts, generator, panels, server


class ReportRuntime(unittest.TestCase):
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
