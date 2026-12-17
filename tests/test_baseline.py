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
