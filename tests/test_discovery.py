import os
import unittest
from unittest.mock import patch

from benchvision_dump.capture.detector import bench_target
from benchvision_dump.capture import pdinfo
from benchvision_dump.discovery import discover, engine_ids


def gauges(i):
    return "".join(f'vllm:{key}{{model_name="test",engine="{i}"}} 0.0\n'
                   for key in ("num_requests_running", "num_requests_waiting", "kv_cache_usage_perc"))


@patch.dict(os.environ, {"VLLM_PERF_PD_ENDPOINTS": ""})
class Discovery(unittest.TestCase):
    def test_router_loopback_is_resolved_for_both_meta_and_metrics(self):
        worker, = pdinfo._parse_instances(["127.0.0.1:8080"])
        self.assertEqual(pdinfo.instance_url(worker, "http://127.0.0.1:8000"), "http://127.0.0.1:8080")
        self.assertEqual(pdinfo.instance_url(worker, "http://router:8000"), "http://router:8080")

    def test_require_complete_gauges_per_engine(self):
        self.assertEqual(engine_ids(gauges(10) + gauges(2)), ["2", "10"])
        self.assertEqual(engine_ids(gauges(0) + gauges(1).splitlines()[0]), [])
        self.assertEqual(engine_ids(gauges(0).replace("engine=", "model=")), [])

    @patch("benchvision_dump.discovery._probe", return_value=["2", "7"])
    def test_direct_endpoint(self, probe):
        for flags in (["--host", "host", "--port=8090"], ["--base-url=http://host:8090/"]):
            base = bench_target(["vllm","bench","serve",*flags])["base_url"]
            config = discover(base, {"tensor_parallel_size": 8})
            target, = config["capture"]["targets"]
            self.assertEqual(target["url"], "http://host:8090/metrics")
            self.assertEqual(target["engine_ids"], ["2", "7"])
            self.assertEqual(config["capture"]["scenario_kind"], "single")
            self.assertNotIn("identity_command", target)

    @patch("benchvision_dump.discovery._probe", return_value=["0"])
    def test_router(self, probe):
        for p,d in ((1,1),(3,2)):
            router = {"expected": {"prefill": p,"decode": d},
                      "prefill": [dict(host="p",port=8000+i) for i in range(p)],
                      "decode": [dict(host="d",port=9000+i) for i in range(d)]}
            cfg = discover("http://router", router=router)
            self.assertIn(f"{p}P{d}D", cfg["discovery"])
            targets = cfg["capture"]["targets"]
            self.assertEqual([t["role"] for t in targets], ["P"]*p + ["D"]*d)
            self.assertEqual(len({t["target_id"] for t in targets}), p+d)
            router["prefill"].pop()
            with self.assertRaises(ValueError):
                discover("http://router", router=router)

    @patch("benchvision_dump.discovery._probe", return_value=["0"])
    def test_aggregate_and_missing_topology(self, probe):
        m = {"role":"pd_aggregate","instances":[dict(host_ip="p",port=8181,role="prefill"),
                                                dict(host_ip="d",port=8282,role="decode")]}
        cfg = discover("http://router", m)
        self.assertIn("1P1D",cfg["discovery"])
        with self.assertRaises(ValueError):
            discover("http://router", router={"source":"conductor_metrics"})
        with self.assertRaises(ValueError):
            discover("http://user:secret@host:8000")
        probe.return_value = []
        with self.assertRaisesRegex(ValueError, "metrics"):
            discover("http://host")

    @patch("benchvision_dump.discovery._probe", return_value=["0"])
    def test_explicit_urls_must_have_corresponding_metadata(self, probe):
        with patch.dict(os.environ, {"VLLM_PERF_PD_ENDPOINTS": "http://p:1,http://d:2"}):
            with self.assertRaises(ValueError):
                discover("http://router", {"instances": [{"role": "decode"}]})
            meta = {"instances": [{"role": "prefill"}, {"role": "decode"}]}
            targets = discover("http://router", meta)["capture"]["targets"]
            self.assertEqual([t["url"] for t in targets], ["http://p:1/metrics", "http://d:2/metrics"])
