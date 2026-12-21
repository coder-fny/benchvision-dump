import gzip
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from benchvision_dump.capture import snapshots
from benchvision_dump.capture.metrics_sampler import Sampler


def body(n):
    return ('vllm:request_success_total{engine="0"} %d\n'
            'vllm:num_requests_running{engine="0"} 3\n'
            'vllm:num_requests_waiting{engine="0"} 4\n'
            'vllm:kv_cache_usage_perc{engine="0"} 0.2' % n).encode()


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.n = 0
        self.ring = snapshots.Ring(self.read)
        self.calls = []

        def call(client, op, number=0):
            self.calls.append(op)
            return self.ring.reply(op, client.token, number)
        mock = patch.object(snapshots.Client, 'call', call)
        mock.start()
        self.addCleanup(mock.stop)

    def read(self):
        self.n += 1
        return body(self.n)

    def test_batch_and_interleaved_clients(self):
        with tempfile.TemporaryDirectory() as d:
            s = Sampler([dict(role="D", url="http://localhost")], directory=Path(d))
            s.use_snapshots = True
            s.start()
            s.threads[0].join(2)
            second = snapshots.Client("", None, 5)
            second.start(100)
            for _ in range(130):
                self.ring.take()
            self.assertEqual(self.calls, ['start', 'start'])
            s.final_snapshot()
            result = s.finish("test")
            self.assertEqual(self.calls, ['start', 'start', 'read', 'read', 'close'])
            self.assertEqual(result["sampling_modes"], {"D0":"server"})
            self.assertEqual(result["summary"]["D0"]["delta"]["completed"], 132)
            with gzip.open(Path(d)/"test.jsonl.gz") as stream:
                rows = [json.loads(line) for line in stream]
            self.assertEqual(len(rows), 133)
            self.assertEqual(rows[-1]["phase"], "final")
            self.assertEqual(rows[0]["samples"][0], body(1).decode().splitlines()[0])
            frames = list(second.frames())
            self.assertEqual(frames[0][0][0], body(2).decode().splitlines()[0])
            self.assertTrue(frames[-1][-1])
            second.call('close')
            self.assertFalse(self.ring.leases)

    def test_eviction_retains_tail_and_reports_loss(self):
        with patch.object(snapshots, "CAPACITY", 300):
            client = snapshots.Client("", None, 5)
            client.start(10)
            for _ in range(20):
                self.ring.take()
            data = list(client.frames())
            self.assertGreater(client.lost, 0)
            self.assertEqual(client.lost + len(data), 22)
            self.assertTrue(data[-1][-1])

    def test_expiry(self):
        client = snapshots.Client("", None, 5)
        client.start(10)
        self.ring.expire(time.monotonic()+80)
        with self.assertRaises(KeyError):
            list(client.frames())

    def test_session_loss_and_http_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            s = Sampler(["http://localhost"], directory=Path(d))
            s.use_snapshots = True
            s.start()
            s.threads[0].join(2)
            self.ring.leases.clear()
            with patch.object(s, "_http", return_value=([body(1).decode()],time.monotonic(),None)):
                s.final_snapshot()
            result = s.finish("test")
            self.assertEqual(result["sampling_modes"]["single0"],"incomplete")
            self.assertEqual(result["errors"],1)

    def test_unsupported_or_custom_interval(self):
        with tempfile.TemporaryDirectory() as d:
            s = Sampler(["http://localhost"], directory=Path(d))
            s.use_snapshots = True
            with patch.object(snapshots.Client, "start", side_effect=ValueError):
                self.assertFalse(s._begin("single0"))
                self.assertEqual(s.modes["single0"],"http")
            s.use_snapshots = False
            s.finish()

    @unittest.skipUnless(importlib.util.find_spec("prometheus_client"), "optional server dependency")
    def test_multiprocess_matches_exporter(self):
        from prometheus_client import CollectorRegistry, generate_latest, multiprocess
        with tempfile.TemporaryDirectory() as d:
            reader = snapshots._reader(Path(d))
            registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(registry, path=d)
            for n in (1, 2):
                subprocess.run([sys.executable, "-c", """
from prometheus_client import Counter, Gauge, Histogram
import sys
value = int(sys.argv[1])
for mode in ("mostrecent", "livemostrecent", "max", "min", "sum", "all"):
    g = Gauge("vllm:queue_" + mode, "test", ["engine"], multiprocess_mode=mode)
    g.labels("0").set(value)
Counter("vllm:request_success", "test", ["engine"]).labels("0").inc(value)
Histogram("vllm:ttft", "test", ["engine", "model"]).labels("0", 'a"b').observe(value)
Counter("other", "test").inc()
""", str(n)], env=dict(os.environ, PROMETHEUS_MULTIPROC_DIR=d, BMV_DISABLE="1"), check=True)
                expected = sorted(s for s in generate_latest(registry).splitlines()
                                  if s.startswith(b"vllm:"))
                self.assertEqual(sorted(reader().splitlines()), expected)
                self.assertEqual(sorted(reader().splitlines()), expected)
