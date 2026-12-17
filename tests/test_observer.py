import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchvision_dump.observer import Session, start, enabled


class TestObserver(unittest.TestCase):
    def test_only_read_exact_fresh_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            a, b = (Session({"output_dir": tmp}, key) for key in ("a", "b"))
            a.path, b.path = folder/"a.json", folder/"b.json"
            a.path.write_text('{"request_throughput":1}')
            a.previous = a.signature()
            b.previous = b.signature()
            b.path.write_text('{"request_throughput":2}')
            self.assertIsNone(a.result()[1])
            a.path.write_text('{"request_throughput":333}')
            self.assertEqual(a.result()[1]["request_throughput"], 333)
            self.assertEqual(b.result()[1]["request_throughput"], 2)

    def test_missing_metrics_still_renders_safe_client_result(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True), \
                patch("benchvision_dump.discovery.discover", side_effect=ValueError("无可用指标")):
            here = os.getcwd()
            self.addCleanup(os.chdir, here)
            os.chdir(tmp)
            args = ["vllm", "bench", "serve", "--save-result", "--result-filename", "test.json"]
            session = start(args, "test")
            self.assertNotIn("--save-detailed", args)
            self.assertEqual(session.result(), (None, None, None))
            session.path.write_text('{"request_throughput":1.25,"model_id":"<script>","output":"SECRET"}')
            session.render(dict(id="test", status="ok"), session.result()[1], False)
            html = (session.root / "report/report.html").read_text()
            self.assertIn("1.25", html)
            self.assertIn("客户端压测报告", html)
            self.assertIn("&lt;script&gt;", html)
            self.assertNotIn("SECRET", html)
            self.assertNotIn("<script>", html)
            os.chdir(here)

    def test_renderer_failure_falls_back_without_server_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Session({"output_dir": tmp}, "run")
            session.root.mkdir()
            with patch.object(session, "render_full", side_effect=RuntimeError("private detail")):
                session.render({"id": "run", "status": "ok"}, {"request_throughput": 1.2}, True)
            html = (session.root / "report/report.html").read_text()
            self.assertIn("服务端报告构建失败", html)
            self.assertNotIn("private detail", html)

    def test_default_on_explicit_opt_out(self):
        args = ["vllm", "bench", "serve"]
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(enabled(args))
            os.environ["BMV_AUTO_SAVE"] = "0"
            self.assertFalse(enabled(args))
            self.assertTrue(enabled(args + ["--save-result"]))
            os.environ["BMV_OBSERVER_ENABLE"] = "0"
            self.assertFalse(enabled(args + ["--save-result"]))

    @patch("benchvision_dump.observer.subprocess.Popen")
    def test_no_double_capture(self, popen):
        for option in ("--help", "--observer=evidence", "--observer-config"):
            self.assertIsNone(start(["vllm", "bench", "serve", option], "test"))
        with patch.dict(os.environ, {"BMV_AUTO_SAVE": "0"}):
            self.assertIsNone(start(["vllm", "bench", "serve"], "test"))
        popen.assert_not_called()
