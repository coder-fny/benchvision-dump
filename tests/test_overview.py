"""Regression coverage for input and output cards."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchvision_dump.client_report import render
from benchvision_dump.report import generator, overview


class TestOverview(unittest.TestCase):
    def test_copy_control_has_a_safe_heading_and_manual_fallback(self):
        html = overview.heading("<script>user input</script>")
        self.assertIn("<h1>&lt;script&gt;user input&lt;/script&gt;</h1>", html)
        self.assertEqual(html.count('id="bv-copy-metrics"'), 1)
        self.assertIn('id="bv-copy-text" readonly', html)

    def test_single_and_configured_lengths(self):
        cfg = {"scenario_kind": "single", "targets": [{"role": "D"}]}
        meta = {"tensor_parallel_size": 8, "data_parallel_size": 1, "pipeline_parallel_size": 1}
        html = overview.inputs({"request_rate": "inf"}, {"random_input_len": "1024"},
                               cfg, [meta], [[1230, 1230], [500, 500]])
        for text in ("单实例", "TP8 · DP1 · PP1", "1,230", "配置 1,024", "2.46 : 1", "固定长度", "不限速"):
            self.assertIn(text, html)
        self.assertEqual(html.count("<figure>"), 2)
        self.assertNotIn("<details open", html)

    def test_parallelism_by_role_and_instance(self):
        cfg = {"targets": [dict(role=k[0], target_id=k, engine_ids=["0", "1"])
                           for k in ("P0", "P1", "P2", "D0", "D1")]}
        p = dict(role="prefill", launch_argv=["-tp", "4", "-pp", "2", "-pcp", "4", "-ep"])
        d = dict(role="decode", launch_argv=["-tp", "8", "-dcp", "2"])
        shape, labels = overview.deployment(cfg, [d, p, p, d, p])
        self.assertEqual(shape, "3P2D")
        self.assertEqual(labels, "P：TP4 · PP2 · PCP4 · EP\nD：TP8 · DCP2")
        self.assertIn("P：混合配置", overview.deployment(
            cfg, [d, p, p, d, dict(p, tensor_parallel_size=2)])[1])
        self.assertIn("P：—", overview.deployment(cfg, [d, p, d])[1])

    def test_errors_and_missing_values(self):
        result = dict(input_lens=[10, 100, 30, None], output_lens=[1, 900, 4, 0],
                      errors=["", "failed", "", ""])
        samples = overview.lengths(result)
        self.assertEqual(samples, [[10, None, 30, None], [1, None, 4, 0]])
        html = overview.inputs({}, {}, {}, [], samples)
        for text in ("平均 20", "P50 20 · P90 28 · P99 29.8", "范围 10–30", "8.00 : 1"):
            self.assertIn(text, html)
        self.assertNotIn("900", html)

    def test_missing_or_unpaired(self):
        for x, y in [([], []), ([2], [0]), ([1, 2], [1]), ([None], [2])]:
            html = overview.inputs({}, {}, {}, [], [x, y])
            self.assertIn("输入输出比</span><strong>—", html)
        self.assertEqual(overview.lengths(dict(failed=1, completed=1, input_lens=[1, 2])), [[], []])
        self.assertNotIn("查看长度分布", overview.inputs({}, {}, {}, [], [[], []]))

    def test_output_fields(self):
        client = {"completed": 3, "failed": 1, "duration": 2.5, "max_concurrency": 16}
        html = generator.kpis(dict(client_summary=client, requests=[]), [])
        self.assertIn("75.00%", html)
        self.assertIn("2.500", html)
        self.assertNotIn("并发数 CC", html)
        self.assertEqual(html.count("<strong>"), 15)
        client["completed"] = client["failed"] = 0
        self.assertIn("成功率</span><strong>—", generator.kpis(dict(client_summary=client, requests=[]), []))

    def test_client_only_safely_renders_lengths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            render(root, {"id": "test", "status": "ok", "argv": ["--dataset-name", "<script>"]},
                   {"input_lens": [12, 24], "output_lens": [2, 4]}, "无指标")
            page = (root/"report/report.html").read_text()
            self.assertIn('id="bv-copy-metrics"', page)
            self.assertIn("查看长度分布", page)
            self.assertIn("输出指标", page)
            self.assertIn("&lt;script&gt;", page)
            self.assertNotIn("<script>", page)

