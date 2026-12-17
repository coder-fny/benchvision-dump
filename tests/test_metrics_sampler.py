import gzip
import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchvision_dump import config
from benchvision_dump.capture.metrics_sampler import start


class MetricsTests(unittest.TestCase):
    def test_one_second_http_sampling_and_failed_response(self):
        arrivals = []
        third = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                arrivals.append(time.monotonic())
                self.send_response(503 if len(arrivals) == 2 else 200)
                self.send_header("Content-Length", str(len(b'vllm:num_requests_running{model_name="tiny"} 2\n')))
                self.end_headers()
                self.wfile.write(b'vllm:num_requests_running{model_name="tiny"} 2\n')
                if len(arrivals) == 3:
                    third.set()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, TemporaryDirectory() as tmp:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with patch.dict(os.environ, {"no_proxy": "127.0.0.1", "BMV_HOME": tmp, "VLLM_PERF_PD_ENDPOINTS": "", "BMV_METRICS": "1"}):
                    sampler = start("http://127.0.0.1:%d/v1" % server.server_port, None)
                    self.assertTrue(third.wait(5))
                    time.sleep(0.1)
                    info = sampler.finish("test")
                    with gzip.open(config.runs_dir() / info["path"], "rt") as f:
                        rows = [json.loads(line) for line in f]
                    self.assertEqual((info["snapshots"], info["errors"]), (2, 1), (rows, arrivals))
                    self.assertIn("error", rows[1])
                    self.assertIn("model_name", rows[2]["samples"][0])
                    for left, right in zip(arrivals, arrivals[1:]):
                        self.assertAlmostEqual(right-left, 1, delta=0.25)
            finally:
                server.shutdown()

    def test_final_snapshot_captures_tail_from_both_roles(self):
        from io import BytesIO
        from pathlib import Path
        from benchvision_dump import autohook
        from benchvision_dump.capture import recorder
        from benchvision_dump.capture.metrics_sampler import Sampler

        endpoints = ["http://prefill:8000", "http://decode:8000"]
        counts = dict.fromkeys(endpoints, 0)

        def metrics(request, timeout):
            url = request.full_url.removesuffix("/metrics")
            return BytesIO(f'vllm:generation_tokens_total {counts[url]}\n'.encode())

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"BMV_HOME": tmp}), \
                patch("urllib.request.OpenerDirector.open", side_effect=metrics):
            sampler = Sampler(endpoints)
            for endpoint in endpoints:
                sampler._sample(endpoint)
            result = Path(tmp) / "original.json"
            result.write_text(json.dumps({"request_throughput": 1, "completed": 24,
                                         "total_output_tokens": 384}))
            counts.update(zip(endpoints, [24, 384]))
            with patch("sys.argv", ["vllm", "bench", "serve", "--result-dir", tmp,
                                    "--result-filename", result.name]), \
                    patch.object(autohook, "_fetch_perf_meta", return_value={"ready": True}), \
                    patch.object(autohook, "_should_archive", return_value=True), \
                    patch.object(autohook, "_append_history"), \
                    patch("benchvision_dump.capture.envinfo.host_summary", return_value={}), \
                    patch.object(recorder, "save") as save:
                autohook._on_bench_exit("bench_serve", False, time.time() - 1, sampler)
            record = save.call_args.args[0]
            self.assertEqual(record["metrics"]["total_output_tokens"], 384)
            info = record["metrics_timeseries"]
            with gzip.open(config.runs_dir() / info["path"], "rt") as stream:
                rows = [json.loads(line) for line in stream]
            self.assertEqual(info["snapshots"], 4)
            self.assertEqual(info["errors"], 0)
            self.assertEqual([r["endpoint"] for r in rows[2:]], endpoints)
            self.assertEqual([r.get("phase") for r in rows], [None, None, "final", "final"])
            self.assertEqual([r["samples"][0].split()[-1] for r in rows], ["0", "0", "24", "384"])
