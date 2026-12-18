import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from benchvision_dump import config, perfmeta
from benchvision_dump.export import export_runs
from benchvision_dump.capture import envbaseline, envpolicy


class BaselineTests(unittest.TestCase):
    def test_container_delta_and_portable_export(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {
            "BMV_HOME":root, "HCCL_TIMEOUT":"100", "ATB_OLD":"x", "HF_TOKEN":"secret"
        }, clear=True):
            envbaseline.initialize(SimpleNamespace(reset=False))
            original=envbaseline.capture()
            envbaseline.compact(original)
            self.assertEqual(original["_env_baseline"]["HF_TOKEN"], "***")
            del os.environ["ATB_OLD"]
            os.environ.update(HCCL_TIMEOUT="300", VLLM_NEW="abc")
            envbaseline.initialize(SimpleNamespace(reset=False))
            meta={"role":"prefill","argv":["vllm","serve","tiny"],**envbaseline.capture()}
            with patch.dict(os.environ, BMV_HOME=root+"/client"):
                member=envbaseline.compact(perfmeta.instance_summary(meta))
                self.assertNotIn("env_snapshot",member)
                self.assertEqual(member["env_delta"],{
                    "added":{"VLLM_NEW":"abc"}, "removed":["ATB_OLD"],
                    "changed":{"HCCL_TIMEOUT":{"from":"100","to":"300"}}
                })
                ref=member["env_baseline_id"]
                self.assertEqual(envbaseline.digest(config.read_json(envbaseline.path_for(ref))),ref)
                record={"id":"abc","type":"bench_run","server":{"instances":[member,member]}}
                config.atomic_write_json(config.runs_dir()/"abc.json",record)
                output=Path(root)/"runs.zip"
                export_runs(SimpleNamespace(output=output,run_id=["abc"]))
                with ZipFile(output) as z:
                    self.assertEqual(len(z.namelist()),2)
                    self.assertEqual(json.loads(z.read("runs/abc.json")),record)
                    baseline = json.loads(z.read("env-baselines/" + envbaseline.path_for(ref).name))
                    self.assertEqual(baseline["id"], ref)
                    self.assertEqual(envbaseline.digest(baseline["env"]), ref)
                with self.assertRaises(FileExistsError):
                    export_runs(SimpleNamespace(output=output, run_id=["abc"]))
            os.environ["BMV_ENV_SKIP"]="ATB_"
            self.assertNotIn("ATB_OLD",envbaseline.capture()["_env_baseline"])
            envbaseline.initialize(SimpleNamespace(reset=True))
            self.assertEqual(envbaseline.compact(envbaseline.capture())["env_delta"]["changed"], {})
            self.assertTrue(envbaseline.path_for(ref).exists())

    def test_no_baseline_and_empty_delta(self):
        with TemporaryDirectory() as root, patch.dict(os.environ,{"BMV_HOME":root},clear=True):
            self.assertEqual(envbaseline.capture(),{"env_snapshot":envpolicy.collect()})
            envbaseline.initialize(SimpleNamespace(reset=False))
            delta=envbaseline.compact(envbaseline.capture())["env_delta"]
            self.assertEqual(delta,{"added":{},"changed":{},"removed":[]})

    def test_custom_changes_and_legacy_upgrade(self):
        with TemporaryDirectory() as root, patch.dict(os.environ,{
            "BMV_HOME":root, "ACME_CHANGE":"old", "ACME_REMOVE":"old", "ACME_KEEP":"private"
        },clear=True):
            old=envpolicy.collect()
            ref=envbaseline.digest(old)
            envbaseline.remember(ref,old)
            config.atomic_write_json(envbaseline.active_path(),ref)
            envbaseline.initialize(SimpleNamespace(reset=False))
            del os.environ["ACME_REMOVE"]
            os.environ.update(ACME_CHANGE="new",ACME_ADD="new",ACME_API_TOKEN="not-for-export")
            envbaseline.initialize(SimpleNamespace(reset=False))
            meta=envbaseline.capture()
            self.assertNotIn("ACME_KEEP",str(meta))
            self.assertNotIn("not-for-export",str(meta))
            delta=envbaseline.compact(meta)["env_delta"]
            self.assertEqual(delta["added"],{"ACME_ADD":"new","ACME_API_TOKEN":"***"})
            self.assertEqual(delta["changed"],{"ACME_CHANGE":{"from":"old","to":"new"}})
            self.assertEqual(delta["removed"],["ACME_REMOVE"])
            os.environ["BMV_ENV_SKIP"]="ACME_"
            self.assertNotIn("ACME_CHANGE",str(envbaseline.capture()))

    def test_custom_environment_round_trip(self):
        from benchvision_dump import pd_report
        with TemporaryDirectory() as root, patch.dict(os.environ, {
            "BMV_HOME":root, "TEAM_CHANGED":"old", "TEAM_REMOVE":"old",
            "DSV41_PREWARM_CANNBOTDSL":"1", "IR_AB_DIR":"/opt/dsv41",
        }, clear=True):
            envbaseline.initialize(SimpleNamespace(reset=True))
            os.environ.update(TEAM_CHANGED="new", TEAM_NEW="2", TEAM_COOKIE="sensitive")
            del os.environ["TEAM_REMOVE"]
            member = envbaseline.compact(dict(envbaseline.capture(), run_id="P1",
                role="prefill", launch_argv=["vllm","serve","demo"]))
            record = dict(schema_version=3, id="abc", type="bench_run",
                server=dict(instances=[member]), metrics=dict(completed=1, duration=1),
                server_reproduction={"P1":dict(launch_argv=["vllm","serve","demo"],
                    env_snapshot={"TEAM_CHANGED":"stale","TEAM_REMOVE":"old"})})
            config.atomic_write_json(config.runs_dir()/"abc.json",record)
            archive = Path(root)/"run.zip"
            export_runs(SimpleNamespace(output=archive,run_id=["abc"]))
            envbaseline.path_for(member["env_baseline_id"]).unlink()
            output = archive.with_suffix(".html")
            pd_report.render(SimpleNamespace(archive=archive,output=output))
            html = output.read_text()
            self.assertIn('id="env-diff"', html)
            self.assertIn("<td>TEAM_CHANGED</td><td>修改</td><td>old</td><td>new</td>", html)
            self.assertIn("<td>TEAM_REMOVE</td><td>已移除</td><td>old</td><td>-</td>", html)
            self.assertIn("<td>TEAM_NEW</td><td>新增</td><td>-</td><td>2</td>", html)
            for item in ("TEAM_NEW=2", "TEAM_CHANGED=new", "DSV41_PREWARM_CANNBOTDSL=1",
                         "IR_AB_DIR=/opt/dsv41"):
                self.assertIn("export "+item, html)
            for item in ("export TEAM_REMOVE=", "TEAM_CHANGED=stale", "sensitive"):
                self.assertNotIn(item, html)

class InstallBaselineTests(unittest.TestCase):
    def test_status_initializes_once_and_handles_exec_without_script(self):
        from benchvision_dump import cli, pd_report
        with TemporaryDirectory() as root, patch.dict(os.environ, {
            "BMV_HOME":root, "CUSTOM_CHANGE":"before", "CUSTOM_REMOVE":"x",
            "CUSTOM_STATIC":"unchanged", "CUSTOM_API_KEY":"private"
        }, clear=True):
            cli.cmd_status(None)
            path = envbaseline.active_path()
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("private", path.read_text())
            os.environ.update(CUSTOM_CHANGE="after", CUSTOM_NEW="tile 128")
            del os.environ["CUSTOM_REMOVE"]
            cli.cmd_status(None)
            data = envbaseline.capture()
            self.assertNotIn("CUSTOM_STATIC", str(data))
            self.assertIn("安装环境差异", pd_report.launch_environment_table(data))
            self.assertEqual(envbaseline.compact(data)["env_delta"], {
                "added":{"CUSTOM_NEW":"tile 128"}, "removed":["CUSTOM_REMOVE"],
                "changed":{"CUSTOM_CHANGE":{"from":"before","to":"after"}}})
            startup = {"launch_env":{"script":"serve.sh","variables":{
                "CUSTOM_STATIC":{"status":"present","lines":[4]}}}}
            full = envbaseline.capture(startup)
            self.assertEqual(full["launch_env"]["variables"]["CUSTOM_STATIC"],
                             {"status":"same","lines":[4]})
            self.assertNotIn("CUSTOM_STATIC", envbaseline.compact(full)["env_delta"]["added"])
