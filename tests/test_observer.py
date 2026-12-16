import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchvision_dump.observer import Session, start


class TestObserver(unittest.TestCase):
    def test_only_read_exact_fresh_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            a, b = (Session(folder, {"output_dir": tmp}, key) for key in ("a", "b"))
            a.path, b.path = folder/"a.json", folder/"b.json"
            a.path.write_text('{"request_throughput":1}')
            a.previous = a.signature()
            b.previous = b.signature()
            b.path.write_text('{"request_throughput":2}')
            self.assertIsNone(a.result()[1])
            a.path.write_text('{"request_throughput":333}')
            self.assertEqual(a.result()[1]["request_throughput"], 333)
            self.assertEqual(b.result()[1]["request_throughput"], 2)

    def test_missing_dependency_does_not_change_command(self):
        with patch.dict("sys.modules", {"vllm_bench_observer": None}):
            args = ["vllm", "bench", "serve"]
            self.assertIsNone(start(args, "test"))
            self.assertEqual(args, ["vllm", "bench", "serve"])

    @patch("benchvision_dump.observer.subprocess.Popen")
    def test_no_double_capture(self, popen):
        for option in ("--help", "--observer=evidence", "--observer-config"):
            self.assertIsNone(start(["vllm", "bench", "serve", option], "test"))
        with patch.dict(os.environ, {"BMV_AUTO_SAVE": "0"}):
            self.assertIsNone(start(["vllm", "bench", "serve"], "test"))
        popen.assert_not_called()
