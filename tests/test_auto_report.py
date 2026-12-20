import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from benchvision_dump import auto_report, config
from benchvision_dump.capture import recorder


class AutoReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"BMV_HOME": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.record = dict(id="capture-abcdef123456", schema_version=3,
            started_at="2026-12-17T19:46:17+08:00",
            config=dict(model_id="/models/example name", num_prompts=8000,
                        max_concurrency=800, request_rate=40),
            metrics=dict(completed=8000,request_throughput=40.1306,mean_ttft_ms=32.1),
            server=dict(instances=[dict(role='prefill',launch_argv=['-dp','4','-tp','1']),
                                   dict(role='decode',launch_argv=['-dp','2','-tp','2'])]))

    def test_filename(self):
        name = auto_report.filename(self.record)
        self.assertEqual(name,'20261217-194617_example-name_1P1D_P-DP4-TP1_D-DP2-TP2_N8000_C800_RR40_QPS40.131_abcdef123456.html')
        self.record['config']['model_id']='../'+'模型'*120
        self.assertLess(len(auto_report.filename(self.record).encode()),256)

    def test_republish_preserves_run_id(self):
        suffix = "0123456789ab4def89abcdef01234567"
        for rid in ("20261219-031305_aff0e2ac", "capture-abcdef123456",
                    "20261219-031305_"+suffix, "capture-"+suffix):
            self.record["id"] = rid
            recorder.save(self.record)
            for _ in range(2):
                path = auto_report.publish(self.record)
                self.assertIn(f'<meta name="benchvision-run-id" content="{rid}">', path.read_text())
                self.assertTrue(path.name.endswith(rid.split("_")[-1].removeprefix("capture-")+".html"))

    def test_without_timeseries(self):
        recorder.save(self.record)
        path=auto_report.publish(self.record)
        self.assertEqual(path.parent,config.home_dir()/'reports')
        self.assertIn('32.10',path.read_text())
        self.assertIn('并发上限</small><strong>800</strong>',path.read_text())
        self.assertIn('目标 Request Rate</small><strong>40 req/s</strong>',path.read_text())
        self.assertIn('40.131',path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(list(path.parent.iterdir()),[path])

    def test_workload(self):
        from benchvision_dump.pd_report import workload
        self.assertEqual(workload({"client": {"concurrency": 800, "rr": 40}}),
                         [("并发上限", "800"), ("目标 Request Rate", "40 req/s")])
        self.assertEqual(workload({"argv": ["--max-concurrency=96", "--request-rate", "inf"]})[1][1],
                         "不限速 (inf)")
        self.assertEqual(workload({"metrics": {"request_throughput": 20}})[1][1], "未采集")

    def test_client_only(self):
        self.record['client_only']=True
        path=auto_report.publish(self.record,archived=False)
        self.assertIn("未验证",path.read_text())
        self.assertFalse(config.runs_dir().exists())

    def test_nonfatal_render_failure(self):
        recorder.save(self.record)
        with patch('benchvision_dump.pd_report.render',side_effect=ValueError('test')):
            self.assertIsNone(auto_report.publish(self.record))
        self.assertFalse(list((config.home_dir()/'reports').glob('*.html')))
        self.assertTrue((config.runs_dir()/(self.record['id']+'.json')).exists())

    def test_hook_report(self):
        from benchvision_dump import autohook
        from benchvision_dump.capture import result_scan, runstate, envinfo, serverinfo
        from contextlib import ExitStack
        for ready in (True, False):
            meta = dict(ready=True, role=None, run_id='x', argv=['vllm','serve','demo'],
                        env_snapshot={'VLLM_TEST':'1'}, topology_mode='single') if ready else None
            with ExitStack() as stack:
                for obj, name, result in [
                    (autohook,'_fetch_perf_meta',meta), (serverinfo,'fetch',None),
                    (result_scan,'find_result',(None,dict(completed=4,request_throughput=2.6,model_id='demo'),'serve')),
                    (envinfo,'host_summary',{}), (runstate,'state',dict(argv=['vllm','bench','serve'])),
                    (runstate,'delete_marker',None),(runstate,'record_exit_status',None)]:
                    stack.enter_context(patch.object(obj,name,return_value=result))
                autohook._on_bench_exit('bench_serve', False, 0)
        reports=list((config.home_dir()/'reports').glob('*demo*QPS2.600*.html'))
        self.assertEqual(len(reports),2)
        self.assertEqual(len(list(config.runs_dir().glob('*.json'))),1)
