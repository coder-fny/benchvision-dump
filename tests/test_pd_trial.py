import argparse
import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

from benchvision_dump import config, pd_report
from benchvision_dump.capture import pd_trial
from benchvision_dump.export import export_runs


class TestPD(unittest.TestCase):
    def test_roundtrip(self):
        from io import BytesIO
        p = {"usage":{"prompt_tokens":256}, "kv_transfer_params":{
            "do_remote_prefill":True, "remote_block_ids":[1,2],
            "remote_host":"127.0.0.1","remote_port":23441}}
        d = b'data: {"choices":[{"token_ids":[2,3]}],"usage":{"prompt_tokens":256,"completion_tokens":2}}\n\ndata: [DONE]\n'
        opts = SimpleNamespace(p="http://127.0.0.1",d="http://127.0.0.1",model="fixture",
                 min_input=256,max_input=256,min_output=2,max_output=2,salt="test",seed=42,
                 count=1,concurrency=1,rr=1)
        with patch.object(pd_trial, "post",side_effect=[BytesIO(json.dumps(p).encode()), BytesIO(d)]):
            row=pd_trial.measure(opts,0,pd_trial.time.monotonic())
        self.assertEqual(row["output"],2)
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ",{"BMV_HOME":tmp}):
            runs=config.runs_dir()
            (runs/"metrics").mkdir(parents=True,exist_ok=True)
            name="metrics/test.jsonl.gz"
            with gzip.open(runs/name,"wt") as f:
                for role in "PD":
                    print(json.dumps(dict(timestamp_unix=1,target_id=role,engines={"0":{}})),file=f)
            record=dict(schema="bvd.pd.1",run_id="test",seconds=1,start_unix=0,client=vars(opts),
                        requests=[row],metrics_timeseries=dict(path=name,summary={}),
                        generator="</script><script>bad()</script>",launch_script="fixture")
            config.atomic_write_json(runs/"test.json",record)
            out=Path(tmp,"report.html")
            archive=Path(tmp,"test.zip")
            export_runs(argparse.Namespace(run_id=["test"],output=str(archive)))
            (runs/"test.json").unlink()
            (runs/name).unlink()
            pd_report.render(SimpleNamespace(archive=archive,output=out))
            self.assertIn("缺少 KV",out.read_text())
            self.assertNotIn("<script>bad()",out.read_text())
            self.assertIn(row["id"],out.read_text())

    def test_reject_empty(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            z=Path(tmp,"empty.zip")
            with zipfile.ZipFile(z,"w"):
                pass
            with self.assertRaises(ValueError):
                pd_report.read_export(z)


class TestLaunchBlock(unittest.TestCase):
    def test_environment(self):
        block = pd_report.launch_block(dict(
            cwd="/tmp/test path", env_snapshot={"HCCL_IF_IP":"1.2.3.4", "TEST":"a $b",
            "API_KEY":"secret-value", "BAD;NAME":"bad", "MASKED":"***"},
            launch_argv=["vllm","serve","/a b","--port","1234"]))
        self.assertIn("export TEST='a $b'",block)
        self.assertNotIn("secret-value",block)
        self.assertNotIn("BAD;NAME",block)
        self.assertIn("MASKED:?",block)
        self.assertLess(block.index("export HCCL_IF_IP"),block.index("vllm serve"))
        self.assertTrue(block.startswith("cd -- "))
        self.assertTrue(block.endswith("--port 1234"))
        self.assertTrue(pd_report.launch_block(dict(env_snapshot={"VLLM_HOST_IP":"localhost"},
                        launch_argv=["vllm","serve","model"])).startswith("export "))


class TestSummary(unittest.TestCase):
    def test_distinct_parallelism(self):
        p = dict(role='P', launch_argv=['vllm','serve','x','-dp','4','--tensor-parallel-size=2'])
        d = dict(role='decode', launch_argv=['-tp','8','--enable-expert-parallel'])
        name,html = pd_report.deployment(dict(server=dict(instances=[p,p,d])))
        self.assertEqual(name,'2P1D')
        self.assertIn('DP4 × TP2',html)
        self.assertIn('TP8 × EP 已开启',html)

    def test_summary_units(self):
        html=pd_report.latency_cards([dict(ttft_s=.01,tpot_ms=2),dict(ttft_s=.03,tpot_ms=4),
                                      dict(ttft_s=5,tpot_ms=0,error='failed')])
        for text in ['20.00','10.00','30.00','3.00','2.00','4.00']:
            self.assertIn('>'+text+'<',html)
