import json
import os
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from benchvision_dump.capture import launch_scripts, serversession
from benchvision_dump.report import panels, launch


class TestLaunchScripts(unittest.TestCase):
    def test_quoted_script_filters_options_environment_and_nested_secrets(self):
        member = dict(launch_argv=["/bin/vllm", "serve", "A model's $(test)", "-tp", "4",
                                   "--api-key", "SECRET_1", "--password=SECRET_2",
                                   "--unknown", "SECRET_3",
                                   "--kv-transfer-config", '{"kv_role":"kv_producer",'
                                   '"kv_connector_extra_config":{"token":"SECRET_4","prefill":{"tp_size":4}}}'],
                      env_snapshot={"HCCL_BUFFSIZE": "200", "HF_TOKEN": "SECRET_5"})
        script = launch.script(member, "P", panels.FLAGS, panels.ALIASES, panels.NESTED, panels.ENV)
        self.assertNotIn("SECRET", script)
        self.assertIn("export HCCL_BUFFSIZE=200", script)
        args = shlex.split(script[script.index("vllm serve"):].replace("\\\n", ""))
        self.assertEqual(args[:5], ["vllm", "serve", "A model's $(test)", "-tp", "4"])
        self.assertEqual(json.loads(args[-1])["kv_connector_extra_config"], {"prefill": {"tp_size": 4}})

    def test_explicit_sources_and_missing_file(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            original = root/"start P.sh"
            original.write_text("touch should-not-run\n")
            cfg = dict(run_id="bench", targets=[dict(target_id=k) for k in ("P0", "D0", "../X")])
            copies = launch_scripts.capture_sources(root, cfg, json.dumps(
                {"P0": str(original), "D0": "missing.sh", "../X": str(original)}))
            path = root/"launch-scripts/source/P0.sh"
            self.assertEqual(path.read_bytes(), original.read_bytes())
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertIn("error", copies["D0"])
            self.assertNotIn("../X", copies)

    def test_server_copy_on_ready_only(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"BMV_HOME": d}), \
                patch.object(serversession, "_state", {}), \
                patch("benchvision_dump.perfmeta.start_readiness_probe"), \
                patch("benchvision_dump.perfmeta.on_ready") as on_ready, \
                patch.object(serversession.envinfo, "host_summary", return_value={}), \
                patch.object(serversession, "_get_pod_ip", return_value="127.0.0.1"), \
                patch("benchvision_dump.capture.vcsinfo.collect_all", return_value={}):
            path = Path(d)/"server.sh"
            path.write_text("# PRIVATE_SHELL_CONTENT\n")
            os.environ["BMV_OBS_LAUNCH_SCRIPT"] = str(path)
            serversession.start(["vllm", "serve", "test"], {"role": "prefill"})
            dest = Path(d)/"launch-scripts"/(serversession._state["session"]["id"]+".sh")
            self.assertFalse(dest.exists())
            on_ready.call_args[0][0]()
            self.assertEqual(dest.read_bytes(), path.read_bytes())
            self.assertNotIn("PRIVATE_SHELL_CONTENT", Path(serversession._state["path"]).read_text())
