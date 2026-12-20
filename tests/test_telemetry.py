import gzip
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from benchvision_dump import config
from benchvision_dump.capture import metric_events as events
from benchvision_dump.capture.metric_values import Series, rates
from benchvision_dump.capture.metrics_sampler import Sampler, discover, start


def metrics(n, rank=0):
    vals = {"num_requests_running": 2, "num_requests_waiting": 0, "kv_cache_usage_perc": 0.4,
            "prompt_tokens_total": 100*n, "generation_tokens_total": 2*n,
            "prefix_cache_hits_total": 90*n, "prefix_cache_queries_total": 100*n,
            "external_prefix_cache_hits_total": 0, "external_prefix_cache_queries_total": 0,
            "num_preemptions_total": n}
    lines = [f'vllm:{key}{{engine="{rank}"}} {v}' for key, v in vals.items()]
    lines += [f'vllm:prompt_tokens_by_source_total{{source="local_compute",engine="{rank}"}} {10*n}',
              f'vllm:request_success_total{{engine="{rank}",finished_reason="stop"}} {n}',
              f'vllm:request_success_total{{engine="{rank}",finished_reason="abort"}} {n}']
    return lines


class Telemetry(unittest.TestCase):
    def test_counter_gap(self):
        for identity in (None, "stable"):
            s = Series()
            s.update(metrics(1), 1, identity)
            s.mark_gap()
            row = s.update(metrics(10), 10, identity)
            self.assertNotIn("rates", row)
            self.assertEqual(s.summary()["delta"]["completed"], 9)
            self.assertEqual(s.summary()["estimated"], int(not identity))
            self.assertEqual(s.update(metrics(12),11,identity)["rates"]["qps"],2)
        for after, identity in [(metrics(0),"x"), (metrics(2),"y"), (metrics(2,1),"x")]:
            s = Series()
            s.update(metrics(1), 1, "x")
            s.mark_gap()
            self.assertIn("discontinuity",s.update(after,10,identity))
            self.assertFalse(s.total)

    def test_slow_metrics_serial(self):
        import time
        from collections import Counter
        from benchvision_dump.capture.metrics_sampler import Sampler
        with tempfile.TemporaryDirectory() as tmp:
            sampler=Sampler(["http://localhost:1","http://localhost:2"],interval=.1,directory=Path(tmp))
            self.assertEqual(sampler.timeout,5)
            active=Counter()
            calls=Counter()
            peak=Counter()
            def slow(target):
                k=target["target_id"]
                active[k]+=1
                calls[k]+=1
                peak[k]=max(active[k],peak[k])
                time.sleep(.26 if k=="single0" else .005)
                active[k]-=1
                return metrics(calls[k]),time.monotonic(),"stable"
            sampler._http=slow
            sampler.start()
            time.sleep(.76)
            sampler.final_snapshot()
            result=sampler.finish("slow")
            self.assertEqual(max(peak.values()),1)
            self.assertGreater(calls["single1"],calls["single0"])
            self.assertGreater(result["missed"]["single0"],0)

    def test_rates_per_rank(self):
        s = Series()
        s.update(metrics(0)+metrics(0, 1), 1, "x")
        row = s.update(metrics(6)+metrics(4, 1), 3, "x")
        self.assertEqual(row["rates"]["qps"], 5)
        self.assertEqual(row["rates"]["computed_tps"], 50)
        self.assertEqual(row["engine_rates"]["1"]["generation_tps"], 4)
        self.assertEqual(row["rates"]["local_hit_ratio"], .9)
        self.assertNotIn("external_hit_ratio", row["rates"])
        self.assertEqual(row["delta"]["preemptions"], 10)
        self.assertTrue(s.summary()["identity_verified"])

    def test_reset_and_missing(self):
        s = Series(expected=[0, 1])
        self.assertFalse(s.update(metrics(3), 1, "x")["complete"])
        self.assertNotIn("rates", s.update(metrics(2), 2, "x"))
        self.assertNotIn("rates", s.update(metrics(9), 3, "y"))
        self.assertEqual(s.resets, 2)
        self.assertFalse(s.summary()["identity_verified"])

    def test_transfer_and_pool(self):
        self.assertEqual(rates(dict(transfer_bytes=512, transfer_seconds=.25, transfers=2), 1)
                         ["mean_transfer_ms"], 125)
        s = Series(True)
        s.update(["master_value_size_bytes_sum 100", "master_allocated_bytes 80"], 1, None)
        r = s.update(["master_value_size_bytes_sum 220", "master_allocated_bytes 60",
                      "master_total_capacity_bytes 100"], 3, None)
        self.assertEqual(r["rates"]["stored_value_bytes_per_s"], 60)
        self.assertNotIn("read_bytes_per_s", r["rates"])
        self.assertEqual(r["continuity"], "unverified")

    def test_events(self):
        with tempfile.TemporaryDirectory() as root:
            log = Path(root)/"out"
            log.write_text("old\n")
            tail = events.LogTail(log)
            with log.open("a") as f:
                f.write("(Worker_DP2_EP2 pid=3) EPLB step: 8 for model private: avg_tokens=3, max_tokens=6, balancedness=0.5\n")
                f.write("KV cache transfer for requests private took 2.50 ms (6 ranges, 100 bytes).")
            result = tail.read()["events"]
            self.assertEqual(result[0]["engine"], "2")
            self.assertNotIn("private", str(result))
            with log.open("a") as f:
                f.write("\n")
            self.assertEqual(tail.read()["events"][0]["bytes_per_s"], 40000)
            log.write_text("")
            with self.assertRaisesRegex(ValueError, "rotated"):
                tail.read()
        self.assertEqual(events.event("Expert hotness imbalance, current: mean=1.2 max=2, updated: mean=1 max=1")["kind"], "rebalance")

    def test_npu(self):
        rows = events.parse_npu((Path(__file__).parent/"fixtures/npu_smi_a3_3col.txt").read_text())
        self.assertEqual(rows[0]["power_w"], 100.0)
        self.assertEqual(rows[0]["hbm_used_mb"], 1024)
        a5 = "| 0 | Ascend950DT | OK | 395.4 52 0 / 0 |\n| | | NA | 0 0 / 0 4798 / 98304 |"
        self.assertEqual(events.parse_npu(a5)[0]["hbm_total_mb"], 98304)

    @patch.dict(os.environ, {"VLLM_PERF_PD_ENDPOINTS": ""})
    def test_topology(self):
        router = dict(prefill=[dict(host="0.0.0.0", port=9000)], expected={"prefill": 1})
        self.assertEqual(discover("http://test:8000", {}, router)[0]["url"], "http://test:9000")
        router["expected"]["decode"] = 1
        with self.assertRaises(ValueError):
            discover("http://test:8000", {}, router)
        with self.assertRaises(ValueError):
            Sampler(["http://test:80", "http://test:80/metrics"])

    def test_two_http_targets(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.server.n += 1
                self.send_response(200)
                self.end_headers()
                data = metrics(self.server.n) + ["process_start_time_seconds 123"]
                self.wfile.write(("\n".join(data)+"\n").encode())
                self.server.seen.set()

            def log_message(self, *args):
                pass

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"BMV_HOME": root,
                "BMV_METRICS_CONFIG": root+"/cfg", "BMV_METRICS": "1", "no_proxy": "127.0.0.1"}):
            targets = []
            servers = []
            for role in ("P", "D"):
                s = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
                self.addCleanup(s.server_close)
                self.addCleanup(s.shutdown)
                s.n, s.seen = 0, threading.Event()
                servers.append(s)
                threading.Thread(target=s.serve_forever, daemon=True).start()
                targets.append(dict(url=f"http://127.0.0.1:{s.server_port}", role=role, target_id=role))
            Path(root, "cfg").write_text(json.dumps(dict(targets=targets)))
            sampler = start(None, None)
            for s in servers:
                self.assertTrue(s.seen.wait(3))
            sampler.final_snapshot()
            info = sampler.finish("mock")
            self.assertEqual(info["errors"], 0)
            with gzip.open(config.runs_dir()/info["path"], "rt") as f:
                rows = [json.loads(line) for line in f]
            self.assertEqual({r["role"] for r in rows if r.get("phase") == "final"}, {"P", "D"})
            for role in ("P", "D"):
                self.assertGreaterEqual(info["summary"][role]["delta"]["completed"], 1)

    def test_capture_default_interval(self):
        import argparse
        from benchvision_dump.capture import external

        parser = argparse.ArgumentParser()
        external.register(parser.add_subparsers())
        args = parser.parse_args(["capture", "--p", "http://localhost:8000",
                                  "--d", "http://localhost:8001", "--", "true"])
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {"BMV_HOME": root}):
            with patch.object(external.metrics_process, "launch", return_value=None), \
                    patch.object(config, "atomic_write_json") as save:
                with self.assertRaisesRegex(RuntimeError, "采集未启用"):
                    external.run(args)
                settings = save.call_args.args[1]
                self.assertEqual(settings["interval_ms"], 1000)
                self.assertEqual(settings["timeout_ms"], 5000)

    def test_background_and_disable(self):
        from benchvision_dump.capture.metrics_process import launch
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {
                "BMV_HOME": root, "BMV_METRICS_CONFIG": root + "/cfg", "BMV_METRICS": "0"}):
            self.assertIsNone(launch(None, None))
            os.environ["BMV_METRICS"] = "1"
            log = Path(root) / "log"
            log.touch()
            Path(root, "cfg").write_text(json.dumps(dict(targets=[dict(kind="log", path=str(log))])))
            sampler = launch(None, None)
            self.assertNotEqual(sampler.proc.pid, os.getpid())
            sampler.stop()
            info = sampler.finish("run")
            self.assertEqual(info["interval_s"], 1)
            self.assertTrue((config.runs_dir()/info["path"]).is_file())
            self.assertFalse(sampler.root.exists())


class SpeculativeRates(unittest.TestCase):
    def test_weighting(self):
        series = Series()
        def sample(rank, counts):
            keys = ['prefix_cache_hits','prefix_cache_queries','spec_decode_num_accepted_tokens',
                    'spec_decode_num_draft_tokens','spec_decode_num_drafts']
            return ['vllm:%s_total{engine="%d"} %d' % (k,rank,v) for k,v in zip(keys,counts)]
        series.update(sample(0,[0]*5)+sample(1,[0]*5),1,{'pid':1})
        row=series.update(sample(0,[10,20,4,8,2])+sample(1,[80,80,12,12,3]),2,{'pid':1})
        self.assertEqual(row['rates']['local_hit_ratio'],.9)
        self.assertEqual(row['rates']['spec_acceptance_ratio'],.8)
        self.assertEqual(row['rates']['spec_acceptance_length'],4.2)
        self.assertEqual(row['engine_rates']['0']['spec_acceptance_length'],3)
        self.assertEqual(row['engine_rates']['1']['spec_acceptance_ratio'],1)
        self.assertEqual(series.summary()['rates']['spec_acceptance_length'],4.2)

    def test_zero_or_absent(self):
        self.assertEqual(rates(dict(accepted_tokens=0,draft_tokens=0,drafts=0),1),{})
        self.assertEqual(rates(dict(drafts=3,draft_tokens=6),1),{})
        self.assertEqual(rates(dict(accepted_tokens=0,draft_tokens=6,drafts=3),1),
                        dict(spec_acceptance_ratio=0,spec_acceptance_length=1))

    def test_old_zip_counters(self):
        from benchvision_dump.pd_report import restore_ratios
        rows=[dict(target_id='D',timestamp_unix=i,samples=[
            'vllm:spec_decode_num_accepted_tokens_total{engine="0"} %s'%(i*6),
            'vllm:spec_decode_num_draft_tokens_total{engine="0"} %s'%(i*10),
            'vllm:spec_decode_num_drafts_total{engine="0"} %s'%(i*2)]) for i in range(2)]
        restore_ratios(rows)
        self.assertEqual(rows[1]['rates']['spec_acceptance_ratio'],.6)
        self.assertEqual(rows[1]['engine_rates']['0']['spec_acceptance_length'],4)


class OfflineIntervalTests(unittest.TestCase):
    def test_validated_cross_period_rates(self):
        from benchvision_dump.pd_report import restore_intervals
        for identity in (None, 'stable'):
            series = Series()
            rows = []
            for n, t in [(1, 0), (7, 2.5)]:
                if rows:
                    series.mark_gap()
                lines = metrics(n) + metrics(n, 1)
                rows.append(dict(series.update(lines, t, identity), samples=lines,
                                 timestamp_unix=t, target_id='D'))
            self.assertNotIn('rates', rows[1])
            restore_intervals(rows)
            self.assertEqual(rows[1]['rates']['qps'], 4.8)
            self.assertEqual(rows[1]['rates']['generation_tps'], 9.6)
            self.assertEqual(rows[1]['rates']['local_hit_ratio'], .9)
            self.assertEqual(rows[1]['engine_rates']['1']['qps'], 2.4)
            self.assertNotIn('num_requests_running', rows[1]['rates'])

    def test_reject_invalid_bridge(self):
        from benchvision_dump.pd_report import restore_intervals
        series = Series()
        first = dict(series.update(metrics(2), 0, 'x'), target_id='D',
                     timestamp_unix=0, samples=metrics(2))
        series.mark_gap()
        last = dict(series.update(metrics(4), 2, 'x'), target_id='D',
                    timestamp_unix=2, samples=metrics(4))
        for change in [dict(identity='y'), dict(samples=metrics(1)), dict(delta={}),
                       dict(discontinuity='reset'), dict(samples=metrics(4, 1)),
                       dict(interval_s=0), dict(samples=[])]:
            row = dict(last, **change)
            restore_intervals([first, row])
            self.assertNotIn('rates', row)
