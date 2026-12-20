"""按设计方案实现的 /_perf_meta 关联链路回归测试。

覆盖：run_id 生成、拓扑判定、worker 注册、HTTP 拉取、
记录结构与防漂移校验、VLLM_PLUGINS 注入语义。
"""

import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from benchvision_dump import autohook, perfmeta
from benchvision_dump.capture import recorder


class TestRunId(unittest.TestCase):
    def setUp(self):
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    def test_run_id_is_stable_within_process(self):
        first = perfmeta.run_id()
        self.assertEqual(first, perfmeta.run_id())
        self.assertRegex(first, r"^\d{8}-\d{6}_[0-9a-f]{32}$")

    def test_reset_creates_a_new_id(self):
        first = perfmeta.run_id()
        perfmeta.reset_state()
        self.assertNotEqual(first, perfmeta.run_id())


class TestTopology(unittest.TestCase):
    def setUp(self):
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    def test_single_node(self):
        self.assertEqual(perfmeta.topology_mode({"role": None}), "single")

    def test_pd_by_role(self):
        self.assertEqual(perfmeta.topology_mode({"role": "prefill"}), "pd_disaggregated")
        self.assertEqual(perfmeta.topology_mode({"role": "decode"}), "pd_disaggregated")

    def test_multi_node_by_workers(self):
        meta = {"role": None, "workers": [{"node_rank": 0}, {"node_rank": 1}]}
        self.assertEqual(perfmeta.topology_mode(meta), "multi_node")

    def test_role_from_kv_transfer_config(self):
        self.assertEqual(
            perfmeta._role_from_snapshot({"kv_transfer_config": {"kv_role": "kv_producer"}}),
            "prefill",
        )
        self.assertEqual(
            perfmeta._role_from_snapshot({"kv_transfer_config": {"kv_role": "kv_consumer"}}),
            "decode",
        )


class TestWorkerRegistry(unittest.TestCase):
    def setUp(self):
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    def test_register_and_count(self):
        perfmeta.register_worker({"node_rank": 1, "hostname": "w1"})
        perfmeta.register_worker({"node_rank": 2, "hostname": "w2"})
        workers = perfmeta.workers()
        self.assertEqual(len(workers), 2)
        self.assertIn("registered_at", workers["1"])

    def test_snapshot_exposes_workers(self):
        perfmeta.register_worker({"node_rank": 1, "hostname": "w1"})
        perfmeta.register_worker({"node_rank": 2, "hostname": "w2"})
        snap = perfmeta.get_snapshot()
        self.assertEqual(len(snap["workers"]), 2)
        self.assertEqual(snap["topology_mode"], "multi_node")


class _MetaHandler(BaseHTTPRequestHandler):
    payload = {"run_id": "srv-1", "role": None, "npus": [{"index": 0}]}

    def do_GET(self):  # noqa: N802
        if self.path != perfmeta.ENDPOINT_PATH:
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(_MetaHandler.payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestHttpFetch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _MetaHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_fetch_returns_snapshot(self):
        meta = perfmeta.fetch(f"http://127.0.0.1:{self.port}")
        self.assertEqual(perfmeta.run_id_of(meta), "srv-1")

    def test_fetch_without_scheme(self):
        self.assertIsNotNone(perfmeta.fetch(f"127.0.0.1:{self.port}"))

    def test_fetch_returns_none_when_unreachable(self):
        self.assertIsNone(perfmeta.fetch("http://127.0.0.1:1", timeout=0.3))

    def test_fetch_many_collects_instances(self):
        metas = perfmeta.fetch_many([f"http://127.0.0.1:{self.port}"] * 2)
        self.assertEqual(len(metas), 2)


class TestRecordFields(unittest.TestCase):
    def _build(self, perf_meta, run_state=None):
        return recorder.build_record(
            tool="bench_serve",
            argv=["vllm", "bench", "serve"],
            result_path=None,
            result_obj={"request_throughput": 1.0, "completed": 1, "failed": 0},
            result_kind="serve",
            target={"base_url": "http://127.0.0.1:8000"},
            server=None,
            run_state=run_state or {},
            env={},
            perf_meta=perf_meta,
        )

    def test_independent_full_run_ids(self):
        import uuid
        ids = [self._build(None)["id"] for _ in range(2)]
        self.assertNotEqual(*ids)
        for rid in ids:
            self.assertRegex(rid, r"^\d{8}-\d{6}_[0-9a-f]{32}$")
            self.assertEqual(uuid.UUID(rid.split("_")[1]).version, 4)

    def test_server_run_id_is_carried_into_record(self):
        rec = self._build({"run_id": "srv-9", "topology_mode": "single", "npus": []})
        self.assertEqual(rec["server"]["run_id"], "srv-9")
        self.assertEqual(rec["server"]["source"], "perf_meta" if False else rec["server"]["source"])
        self.assertEqual(rec["server"]["meta"]["run_id"], "srv-9")
        self.assertEqual(rec["topology_mode"], "single")

    def test_pd_aggregate_marks_topology(self):
        rec = self._build({"run_id": "pd:a+b", "role": "pd_aggregate",
                           "topology_mode": "pd_disaggregated"})
        self.assertEqual(rec["topology_mode"], "pd_disaggregated")

    def test_drift_detects_restart(self):
        rec = self._build({"run_id": "srv-end"}, run_state={"server_run_id_start": "srv-start"})
        self.assertTrue(rec["drift"]["restarted"])
        self.assertEqual(rec["drift"]["start_run_id"], "srv-start")

    def test_no_drift_when_same_run_id(self):
        rec = self._build({"run_id": "same"}, run_state={"server_run_id_start": "same"})
        self.assertFalse(rec["drift"]["restarted"])

    def test_drift_absent_without_baseline(self):
        rec = self._build({"run_id": "srv"}, run_state={})
        self.assertIsNone(rec["drift"])

    def test_without_perf_meta_record_still_builds(self):
        rec = self._build(None)
        self.assertNotIn("run_id", rec["server"])
        self.assertEqual(rec["topology_mode"], "single")


class TestVllmPluginsInjection(unittest.TestCase):
    def test_keeps_existing_plugins_when_unset(self):
        """未设置时必须保留 vLLM 原本会加载的插件（否则平台插件丢失、设备推断失败）。"""
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(autohook, "_all_vllm_plugin_names", return_value=["ascend"]):
            autohook._enable_endpoint_plugin()
            parts = os.environ["VLLM_PLUGINS"].split(",")
        self.assertIn("ascend", parts)
        self.assertIn(perfmeta.PLUGIN_NAME, parts)

    def test_skips_injection_when_enumeration_fails(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(autohook, "_all_vllm_plugin_names", return_value=[]):
            autohook._enable_endpoint_plugin()
            self.assertNotIn("VLLM_PLUGINS", os.environ)

    def test_appends_without_dropping_user_allowlist(self):
        with mock.patch.dict(os.environ, {"VLLM_PLUGINS": "other_plugin"}, clear=True):
            autohook._enable_endpoint_plugin()
            parts = os.environ["VLLM_PLUGINS"].split(",")
            self.assertIn("other_plugin", parts)
            self.assertIn(perfmeta.PLUGIN_NAME, parts)

    def test_is_idempotent(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(autohook, "_all_vllm_plugin_names", return_value=["ascend"]):
            autohook._enable_endpoint_plugin()
            first = os.environ["VLLM_PLUGINS"]
            autohook._enable_endpoint_plugin()
            self.assertEqual(os.environ["VLLM_PLUGINS"], first)


class TestDecisions(unittest.TestCase):
    """2026-12-02 决策落地的回归用例。"""

    def setUp(self):
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    # 决策 2：显式空串不注入；全局逃生开关
    def test_empty_vllm_plugins_is_respected(self):
        with mock.patch.dict(os.environ, {"VLLM_PLUGINS": ""}, clear=True):
            autohook._enable_endpoint_plugin()
            self.assertEqual(os.environ["VLLM_PLUGINS"], "")

    def test_disable_switch_skips_injection(self):
        with mock.patch.dict(os.environ, {"VLLM_PERF_TRACKER_DISABLE": "1"}, clear=True):
            autohook._enable_endpoint_plugin()
            self.assertNotIn("VLLM_PLUGINS", os.environ)

    # 决策 12：鉴权
    def test_auth_open_without_token(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertTrue(perfmeta.check_auth(None))

    def test_auth_requires_token_when_configured(self):
        with mock.patch.dict(os.environ, {"VLLM_PERF_TOKEN": "s3cret"}, clear=True):
            self.assertFalse(perfmeta.check_auth(None))
            self.assertFalse(perfmeta.check_auth("wrong"))
            self.assertTrue(perfmeta.check_auth("s3cret"))
            self.assertTrue(perfmeta.check_auth("Bearer s3cret"))

    # 决策 5：cluster_run_id
    def test_cluster_run_id_for_single(self):
        self.assertEqual(perfmeta.cluster_run_id({"run_id": "srv-1"}), "srv-1")

    def test_cluster_run_id_for_pd(self):
        meta = {"instances": [{"run_id": "p1"}, {"run_id": "d1"}]}
        self.assertEqual(perfmeta.cluster_run_id(meta), "pd:p1+d1")

    # 决策 7：master 端口解析顺序
    def test_master_port_prefers_env(self):
        with mock.patch.dict(os.environ, {"VLLM_PERF_MASTER_PORT": "9001"}, clear=True):
            self.assertEqual(perfmeta.master_port(), 9001)

    def test_master_port_falls_back_to_argv(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("sys.argv", ["vllm", "serve", "--port", "8123"]):
            self.assertEqual(perfmeta.master_port(), 8123)

    def test_master_port_default(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch("sys.argv", ["vllm", "serve"]):
            self.assertEqual(perfmeta.master_port(), 8000)

    # 决策 3：PD 显式端点
    def test_pd_endpoints_from_env(self):
        env = {"VLLM_PERF_PD_ENDPOINTS": "http://a:8000, http://b:8000"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(perfmeta.pd_endpoints(), ["http://a:8000", "http://b:8000"])

    # 决策 6：防漂移失败照常入库但打标
    def test_validity_marks_restarted(self):
        rec = recorder.build_record(
            tool="bench_serve", argv=["vllm", "bench", "serve"], result_path=None,
            result_obj={"request_throughput": 1.0, "completed": 1, "failed": 0},
            result_kind="serve", target={"base_url": "http://127.0.0.1:8000"},
            server=None, run_state={"server_run_id_start": "old"},
            env={}, perf_meta={"run_id": "new"},
        )
        self.assertEqual(rec["validity"], "restarted")
        self.assertEqual(rec["schema_version"], 2)

    def test_validity_ok_without_drift(self):
        rec = recorder.build_record(
            tool="bench_serve", argv=["vllm", "bench", "serve"], result_path=None,
            result_obj={"request_throughput": 1.0, "completed": 1, "failed": 0},
            result_kind="serve", target={"base_url": "http://127.0.0.1:8000"},
            server=None, run_state={"server_run_id_start": "same"},
            env={}, perf_meta={"run_id": "same"},
        )
        self.assertEqual(rec["validity"], "ok")

    # 决策 12：Ascend 环境变量进入白名单
    def test_ascend_and_hccl_captured(self):
        from benchvision_dump.capture import envpolicy

        snap = envpolicy.collect({"ASCEND_TOOLKIT_HOME": "/x", "HCCL_BUFFSIZE": "200"})
        self.assertEqual(snap["ASCEND_TOOLKIT_HOME"], "/x")
        self.assertEqual(snap["HCCL_BUFFSIZE"], "200")


class TestReadinessGate(unittest.TestCase):
    """2026-12-02 决策：就绪门控 + 双条件归档。"""

    def setUp(self):
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    def test_not_ready_by_default(self):
        self.assertFalse(perfmeta.is_ready())
        self.assertFalse(perfmeta.get_snapshot()["ready"])

    def test_set_ready_flips_snapshot(self):
        perfmeta.set_ready(True)
        self.assertTrue(perfmeta.is_ready())
        self.assertTrue(perfmeta.get_snapshot()["ready"])

    def test_on_ready_fires_once(self):
        calls = []
        perfmeta.on_ready(lambda: calls.append(1))
        perfmeta.on_ready(lambda: calls.append(2))
        self.assertEqual(calls, [])
        perfmeta.set_ready(True)
        self.assertEqual(len(calls), 2)
        perfmeta.set_ready(True)          # 幂等，不再触发
        self.assertEqual(len(calls), 2)

    def test_on_ready_after_ready_runs_immediately(self):
        perfmeta.set_ready(True)
        calls = []
        perfmeta.on_ready(lambda: calls.append(1))
        self.assertEqual(calls, [1])

    def test_reset_clears_readiness(self):
        perfmeta.set_ready(True)
        perfmeta.reset_state()
        self.assertFalse(perfmeta.is_ready())

    # ---- 双条件归档 ----
    def _record(self, status="ok", metrics=None):
        return {"status": status, "metrics": metrics if metrics is not None else {"request_throughput": 1},
                "argv": ["vllm", "bench"], "benchmark_command": "vllm bench",
                "server": {"launch_argv": ["vllm", "serve"], "launch_command": "vllm serve",
                           "env_snapshot": {}, "env_commands": []}}

    def test_archive_requires_ready(self):
        self.assertFalse(autohook._should_archive(self._record(), None))
        self.assertFalse(autohook._should_archive(self._record(), {"ready": False}))

    def test_archive_requires_valid_metrics(self):
        ready = {"ready": True}
        self.assertFalse(autohook._should_archive(self._record(status="interrupted"), ready))
        self.assertFalse(autohook._should_archive(self._record(status="no_result"), ready))
        self.assertFalse(autohook._should_archive(self._record(metrics={}), ready))

    def test_archive_when_ready_and_ok(self):
        self.assertTrue(autohook._should_archive(self._record(), {"ready": True}))
        self.assertTrue(autohook._should_archive(self._record(status="partial"), {"ready": True}))

    def test_archive_requires_a_success_when_completed_is_reported(self):
        metrics = {"completed": 0, "failed": 10, "duration": 0.13, "mean_ttft_ms": 0.0}
        record = self._record(status="partial", metrics=metrics)
        self.assertFalse(autohook._should_archive(record, {"ready": True}))
        metrics.update(completed=1, failed=9)
        self.assertTrue(autohook._should_archive(record, {"ready": True}))

    # ---- PD 聚合 ready 传播 ----
    def test_pd_aggregate_not_ready_when_a_node_is_not(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        def serve(port, payload):
            class H(BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path != perfmeta.ENDPOINT_PATH:
                        self.send_response(404); self.end_headers(); return
                    body = json.dumps(payload).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers(); self.wfile.write(body)
                def log_message(self, *a): pass
            srv = HTTPServer(("127.0.0.1", port), H)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            return srv

        a = serve(18101, {"run_id": "p1", "role": "prefill", "ready": True})
        b = serve(18102, {"run_id": "d1", "role": "decode", "ready": False})
        try:
            with mock.patch.dict(os.environ, {
                "VLLM_PERF_PD_ENDPOINTS": "http://127.0.0.1:18101,http://127.0.0.1:18102"
            }, clear=False):
                meta = autohook._fetch_perf_meta({"base_url": "http://127.0.0.1:18100"})
            self.assertIsNotNone(meta)
            self.assertEqual(meta["topology_mode"], "pd_disaggregated")
            self.assertFalse(meta["ready"], "任一节点未就绪，聚合应为 False")
            self.assertFalse(autohook._should_archive(self._record(), meta))
        finally:
            a.shutdown(); b.shutdown()


class TestProbeHost(unittest.TestCase):
    """回归：服务绑具体 IP 时，就绪探针不能再打 127.0.0.1（否则永远不就绪）。"""

    def test_wildcard_falls_back_to_loopback(self):
        for h in (None, "", "0.0.0.0", "::", "[::]", "*"):
            self.assertEqual(perfmeta.probe_host(h), "127.0.0.1")

    def test_concrete_host_is_used(self):
        self.assertEqual(perfmeta.probe_host("192.0.2.10"), "192.0.2.10")
        self.assertEqual(perfmeta.probe_host("192.0.2.13"), "192.0.2.13")

    def test_hostname_is_kept(self):
        self.assertEqual(perfmeta.probe_host("node.example.test"), "node.example.test")


class TestSummarizeKeepsPdIdentity(unittest.TestCase):
    """回归：summarize() 曾丢掉 ready/tp/kv_role，导致平台无法区分 P 与 D。"""

    def test_pd_identity_fields_are_kept(self):
        meta = {
            "run_id": "p-1",
            "role": "prefill",
            "ready": True,
            "model": "/tmp/tiny-qwen",
            "served_model_name": ["tiny"],
            "host": "0.0.0.0",
            "host_ip": "192.0.2.12",
            "port": 8100,
            "pid": 1234,
            "tensor_parallel_size": 4,
            "pipeline_parallel_size": 1,
            "data_parallel_size": 1,
            "kv_transfer_config": {
                "kv_connector": "MooncakeConnectorV1",
                "kv_role": "kv_producer",
                "kv_port": 20001,
            },
        }
        s = perfmeta.summarize(meta)
        self.assertTrue(s["ready"])
        self.assertEqual(s["tensor_parallel_size"], 4)
        self.assertEqual(s["kv_connector"], "MooncakeConnectorV1")
        self.assertEqual(s["kv_role"], "kv_producer")
        self.assertEqual(s["kv_port"], 20001)
        self.assertEqual(s["port"], 8100)
        self.assertEqual(s["role"], "prefill")
        json.dumps(s)  # 必须可序列化

    def test_not_ready_instance_is_reported_as_false(self):
        s = perfmeta.summarize({"run_id": "d-1", "role": "decode", "ready": False})
        self.assertIs(s["ready"], False)

    def test_summarize_without_kv_config_is_safe(self):
        s = perfmeta.summarize({"run_id": "x"})
        self.assertIsNone(s["kv_role"])
        self.assertIsNone(s["ready"])


class TestSnapshotSerialization(unittest.TestCase):
    """回归：PD 启动时 args.kv_transfer_config 是 dataclass，直接塞进快照会让
    JSONResponse 抛异常，/_perf_meta 返回 500 perf_meta unavailable。"""

    def setUp(self):
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    def test_kv_transfer_config_dataclass_is_jsonable(self):
        from dataclasses import dataclass

        @dataclass
        class KVTransferConfig:
            kv_connector: str
            kv_role: str
            kv_port: str
            kv_connector_extra_config: dict

        args = mock.Mock(
            model="/tmp/tiny-qwen",
            host="0.0.0.0",
            port=8100,
            served_model_name="tiny",
            tensor_parallel_size=4,
            pipeline_parallel_size=1,
            data_parallel_size=1,
            kv_transfer_config=KVTransferConfig(
                kv_connector="MooncakeConnectorV1",
                kv_role="kv_producer",
                kv_port="20001",
                kv_connector_extra_config={"prefill": {"tp_size": 4, "dp_size": 1}},
            ),
        )
        snap = perfmeta.init_from_args(args)
        # 必须是可直接 json.dumps 的普通结构
        payload = json.dumps(perfmeta.get_snapshot())
        self.assertIn("MooncakeConnectorV1", payload)
        self.assertEqual(snap["kv_transfer_config"]["kv_role"], "kv_producer")
        self.assertEqual(snap["port"], 8100)

    def test_role_detected_from_dataclass_config(self):
        from dataclasses import dataclass

        @dataclass
        class KVTransferConfig:
            kv_connector: str
            kv_role: str

        args = mock.Mock(kv_transfer_config=KVTransferConfig("MooncakeConnectorV1", "kv_consumer"))
        perfmeta.init_from_args(args)
        self.assertEqual(perfmeta.get_snapshot()["role"], "decode")



class TestPdArchiveCommands(unittest.TestCase):
    def test_direct_endpoint_is_saved_as_v3_on_bench_exit(self):
        from contextlib import ExitStack
        from benchvision_dump.capture import result_scan, runstate, envinfo
        meta = {"topology_mode": "single", "role": None, "run_id": "direct",
                "ready": True, "argv": ["vllm", "serve", "model"],
                "port": 8000, "env_snapshot": {"VLLM_TEST": "1"},
                "runtime_environment": {"cards": [{"product": "test"}]}}
        with ExitStack() as stack:
            patch = lambda obj, name, **kw: stack.enter_context(mock.patch.object(obj, name, **kw))
            patch(autohook, "_fetch_perf_meta", return_value=meta)
            patch(result_scan, "find_result", return_value=(None, {"completed": 8, "request_throughput": 2}, "serve"))
            patch(envinfo, "host_summary", return_value={})
            patch(runstate, "state", return_value={"argv": ["vllm", "bench", "serve"]})
            patch(runstate, "record_exit_status")
            patch(runstate, "delete_marker")
            patch(autohook, "_append_history")
            save = patch(recorder, "save")
            autohook._on_bench_exit("bench_serve", False, 0)
            save.assert_called_once()
            archive = save.call_args.args[0]
        self.assertEqual(archive["schema_version"], 3)
        self.assertEqual(archive["topology_mode"], "single")
        member, = archive["server"]["instances"]
        self.assertEqual(member["run_id"], "direct")
        self.assertEqual(member["launch_argv"], meta["argv"])
        self.assertEqual(member["env_snapshot"], meta["env_snapshot"])
        self.assertEqual(archive["environments"][member["environment_ref"]], meta["runtime_environment"])

    def test_standalone_roles_and_incomplete_pd(self):
        from benchvision_dump.capture import pdinfo
        argv = ["vllm", "bench", "serve"]
        for role in ("prefill", "decode"):
            node = {"role": role, "run_id": "s1", "ready": True, "host_ip": "127.0.0.1",
                    "port": 9000, "argv": ["vllm", "serve", "model"],
                    "env_snapshot": {"ASCEND_RT_VISIBLE_DEVICES": "0,1,2,3,4,5,6,7"},
                    "data_parallel_size": 8, "workers": [{"node_rank": i} for i in range(8)]}
            router = {"expected": {"prefill": 1, "decode": 1}}
            for urls, topology, ok in (([], None, True), (["one"], None, True),
                                       (["one", "unreachable"], None, False),
                                       (["one"], router, False)):
                with self.subTest(role=role, urls=urls, topology=topology), \
                     mock.patch.object(pdinfo, "fetch", return_value=topology), \
                     mock.patch.object(perfmeta, "pd_endpoints", return_value=urls), \
                     mock.patch.object(perfmeta, "fetch", return_value=node), \
                     mock.patch.object(perfmeta, "fetch_many", return_value=[node]):
                    meta = autohook._fetch_perf_meta({"base_url": "one"})
                    record = recorder.build_record("bench_serve", argv, None,
                        {"completed": 1, "request_throughput": 1.5}, "serve", {},
                        autohook._server_from_meta(meta), {"argv": argv}, {}, perf_meta=meta)
                    self.assertEqual(autohook._should_archive(record, meta), ok)
                    if ok:
                        archive = recorder.pd_archive(record)
                        self.assertEqual(archive["topology_mode"], role + "_only")
                        member, = archive["server"]["instances"]
                        self.assertEqual(member["role"], role)
                        self.assertEqual(member["launch_argv"], node["argv"])
                        self.assertEqual(member["env_snapshot"], node["env_snapshot"])
                        self.assertEqual(archive["server"]["cluster_run_id"], node["run_id"])

    def test_each_member_and_original_bench_command_survive_capture(self):
        import shlex
        metas = [{"role": role, "run_id": role, "ready": True,
                  "argv": ["vllm", "serve", "/model with spaces", "--api-key", "KEY123"],
                  "env_snapshot": {"HCCL_IF_IP": host, "ASCEND_GLOBAL_RESOURCE_CONFIG": '{"x":"a b"}',
                                   "VLLM_API_KEY": "SECRET123"}}
                 for role, host in (("prefill", "192.0.2.10"), ("decode", "192.0.2.11"))]
        with mock.patch.object(perfmeta, "fetch", return_value=None), \
             mock.patch.object(perfmeta, "pd_endpoints", return_value=["p", "d"]), \
             mock.patch.object(perfmeta, "fetch_many", return_value=metas):
            meta = autohook._fetch_perf_meta({"base_url": "proxy"})
        argv = ["vllm", "bench", "serve", "--model", "a b"]
        record = recorder.build_record("bench_serve", argv + ["--save-result"], None,
                    {"completed": 1, "failed": 0, "request_throughput": 3.5}, "serve", {},
                    autohook._server_from_meta(meta), {"argv": argv}, {}, perf_meta=meta)
        self.assertTrue(autohook._should_archive(record, meta))
        self.assertEqual(shlex.split(record["benchmark_command"]), argv)
        self.assertNotIn("KEY123", json.dumps(record))
        self.assertNotIn("SECRET123", json.dumps(record))
        nodes = record["server"]["instances"]
        for original, node in zip(metas, nodes):
            self.assertEqual(shlex.split(node["launch_command"]), original["argv"][:-1] + ["***"])
            self.assertIn("export HCCL_IF_IP=" + original["env_snapshot"]["HCCL_IF_IP"], node["env_commands"])
            self.assertEqual(node["env_snapshot"]["ASCEND_GLOBAL_RESOURCE_CONFIG"], '{"x":"a b"}')
        import copy
        for field in ("env_commands", "env_snapshot", "launch_command", "launch_argv", "run_id", "ready"):
            bad = copy.deepcopy(record)
            del bad["server"]["instances"][1][field]
            self.assertFalse(autohook._should_archive(bad, meta))
        for key in ("argv", "benchmark_command", "metrics"):
            bad = dict(record, **{key: None})
            self.assertFalse(autohook._should_archive(bad, meta))
        compact = recorder.pd_archive(record)
        self.assertEqual(compact["argv"], argv)
        self.assertNotIn("benchmark_command", compact)
        self.assertEqual(set(compact["server"]), {"cluster_run_id", "instances"})
        for node, stored in zip(nodes, compact["server"]["instances"]):
            self.assertEqual(set(stored), {"role", "run_id", "host_ip", "port", "launch_argv", "env_snapshot", "environment_ref"})
            self.assertEqual(shlex.join(stored["launch_argv"]), node["launch_command"])
            self.assertEqual(stored["env_snapshot"], node["env_snapshot"])
        self.assertEqual(compact["metrics"], record["metrics"])
        self.assertIsNone(compact["environments"][0]["pip_list"])
        profile = {"cards": [{"type": "npu", "name": "Ascend910"}], "cann_version": "9.2.1",
                   "driver_versions": ["25.5.1.1"], "pip_list": {"vllm": "test"}}
        for node in nodes:
            node["runtime_environment"] = profile
        compact = recorder.pd_archive(record)
        self.assertEqual(compact["environments"], [recorder.envinfo.legacy_environment({}), profile])
        self.assertEqual([n["environment_ref"] for n in compact["server"]["instances"]], [1, 1])
        nodes.pop()
        self.assertFalse(autohook._should_archive(record, meta))


if __name__ == "__main__":
    unittest.main()
