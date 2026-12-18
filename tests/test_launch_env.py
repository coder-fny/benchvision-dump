import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from benchvision_dump import pd_report, perfmeta
from benchvision_dump.capture import launch_env


class LaunchEnvironment(unittest.TestCase):
    @unittest.skipUnless(sys.platform in ("linux","darwin"), "requires process environment access")
    def test_normal_shell(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path/"extra.sh").write_text("export VIA_SOURCE=ok\n")
            (path/"run.sh").write_text("""export CUSTOM_A="$1" CUSTOM_B=42
export UNCHANGED=keep
unset OLD_FLAG
source ./extra.sh
if false; then
 export NEVER_ACTIVE=bad
fi
LOCAL_ONLY=abc
export HIDDEN_SKIP=skip CUSTOM_TOKEN=secret
"$2" -BS probe.py
exit $?
""")
            (path/"probe.py").write_text(
                "import json\nfrom benchvision_dump.capture.launch_env import capture\n"
                "print(json.dumps(capture()))\n")
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                       CUSTOM_B="old", OLD_FLAG="x", UNCHANGED="keep", BMV_ENV_SKIP="HIDDEN_")
            cmd = ["bash", "run.sh", "a b", sys.executable]
            # Give the test Python entry point the same argv as the real service.
            (path/"vllm").write_text("#!" + sys.executable + " -S\n" + (path/"probe.py").read_text())
            (path/"vllm").chmod(0o700)
            script = path/"run.sh"
            script.write_text(script.read_text().replace('"$2" -BS probe.py','./vllm serve demo'))
            raw = subprocess.check_output(cmd, env=env, cwd=d, text=True)
            data = json.loads(raw)
            self.assertNotIn("secret", raw)
            self.assertNotIn("HIDDEN_SKIP", raw)
            self.assertEqual(data["env_snapshot"]["VIA_SOURCE"], "ok")
            changes = data["launch_env"]["variables"]
            self.assertEqual(changes["CUSTOM_A"]["lines"], [1])
            self.assertEqual(changes["VIA_SOURCE"]["lines"], ["extra.sh:1"])
            if data["launch_env"]["compared"]:
                self.assertEqual(changes["CUSTOM_A"]["status"], "added")
                self.assertEqual(changes["CUSTOM_B"]["status"], "changed")
                self.assertEqual(changes["UNCHANGED"]["status"], "same")
            else:
                self.assertEqual(changes["CUSTOM_A"]["status"], "present")
            self.assertEqual(changes["NEVER_ACTIVE"]["status"], "absent")
            self.assertEqual(changes["LOCAL_ONLY"]["status"], "absent")
            node = perfmeta.instance_summary(dict(data, argv=["vllm","serve","model"]))
            html, _ = pd_report.command_details({"server":{"instances":[node]}})
            self.assertIn("启动脚本环境变量 · run.sh",html)
            self.assertIn("export CUSTOM_A=&#x27;a b&#x27;",html)
            self.assertEqual("unset OLD_FLAG" in html, data["launch_env"]["compared"])
            self.assertNotIn("export NEVER_ACTIVE",html)
            self.assertNotIn("export LOCAL_ONLY",html)

            script = path / "run.sh"
            script.write_text(script.read_text().replace("./vllm serve", "exec ./vllm serve"))
            raw = subprocess.check_output(["bash", "-c", 'bash "$@"; exit $?', "outer", *cmd[1:]],
                                          env=env, cwd=d, text=True)
            data = json.loads(raw)
            if not data:
                self.assertEqual(sys.platform, "darwin")
                return
            self.assertIsNone(data["launch_env"]["script"])
            self.assertEqual(data["env_snapshot"]["CUSTOM_A"], "a b")
            self.assertIn("父 Shell 环境差异", pd_report.launch_environment_table(data))

    def test_linux_shell_environment(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "start.sh"
            path.write_text("export SAME=keep CUSTOM=42\nunset OLD\nvllm serve demo\n")
            initial = b"SAME=keep\0CUSTOM=old\0OLD=1\0"
            def read(p, *args):
                return {"cmdline":b"bash\0"+os.fsencode(path)+b"\0",
                        "environ":initial, "start.sh":path.read_bytes()}[p.name]
            with patch.object(sys, "platform", "linux"), patch.object(Path,"stat") as stat, \
                    patch("benchvision_dump.capture.reproduction.read_small",side_effect=read):
                stat.return_value.st_uid = os.getuid()
                result = launch_env.capture({"CUSTOM":"42","SAME":"keep","ADDED":"yes"})
            variables = result["launch_env"]["variables"]
            self.assertEqual({k:v["status"] for k,v in variables.items()},
                             dict(SAME="same",CUSTOM="changed",OLD="removed",ADDED="added"))
            self.assertIn("unset OLD", pd_report.launch_block(dict(result, launch_argv=["serve"])))

    def test_exec_without_script(self):
        with patch.object(launch_env,"parent_shell",return_value=(None,{"PATH":"x"},Path.cwd())):
            data = launch_env.capture({"CUSTOM":"yes","PATH":"x"})
        self.assertEqual(data["env_snapshot"], {"CUSTOM":"yes"})
        self.assertIn("父 Shell 环境差异", pd_report.launch_environment_table(data))

    def test_exec_child_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as d:
            cwd = Path(d)
            parent = cwd / "outer.sh"
            parent.write_text("export CHANGE=old SAME=x OLD=1\nfor mode in normal exec;do\n"
                              ' bash "$mode.sh" >"$mode.log" 2>&1 || rc=$?\ndone\n')
            (cwd/"normal.sh").write_text("vllm serve --help\n")
            child = cwd/"exec.sh"
            child.write_text("export CHANGE=new SAME=x CUSTOM=42\nunset OLD\n"
                             "source ./flags.sh\nexec vllm serve --help\n")
            (cwd/"flags.sh").write_text("export FLAG=on\n")
            env = dict(CHANGE="new", SAME="x", CUSTOM="42", FLAG="on")
            with patch.object(launch_env, "parent_shell", return_value=(parent, {"PATH":"x"}, cwd)), \
                    patch.object(sys, "argv", ["vllm","serve","--help"]):
                data = launch_env.capture(env)
                info = data["launch_env"]
                self.assertEqual(info["script"], "exec.sh")
                self.assertEqual(info["origin"], "inferred")
                self.assertEqual(info["variables"]["CHANGE"]["status"], "changed")
                self.assertEqual(info["variables"]["SAME"]["status"], "same")
                self.assertEqual(info["variables"]["FLAG"]["lines"], ["flags.sh:1"])
                self.assertEqual(info["variables"]["OLD"], dict(status="removed",lines=[2]))
                self.assertIn("推断",pd_report.launch_environment_table(data))
                self.assertIn("unset OLD",pd_report.launch_block(dict(data,launch_argv=sys.argv)))
                (cwd/"normal.sh").write_text(child.read_text())
                fallback = launch_env.capture(env)
                self.assertIsNone(fallback["launch_env"]["script"])
                self.assertEqual(fallback["env_snapshot"]["CUSTOM"],"42")
                self.assertNotIn("unset OLD",pd_report.launch_block(dict(fallback,launch_argv=sys.argv)))

    def test_inaccessible_parent(self):
        with patch.object(launch_env, "parent_shell", side_effect=PermissionError):
            self.assertEqual(launch_env.capture(), {})

    def test_direct_exec_without_wrapper(self):
        with tempfile.TemporaryDirectory() as d, patch.object(sys, "platform", "linux"), \
                patch.object(launch_env, "parent_shell", return_value=None), \
                patch.object(Path, "cwd", return_value=Path(d)), \
                patch.object(sys, "argv", ["vllm","serve","tiny","--port","8543"]):
            path = Path(d)/"serve.sh"
            path.write_text('export TEAM_TILE="tile 128" TEAM_TOKEN=test-only\n'
                            'unset DISABLED\nsource ./flags.sh\nLOCAL=abc\n'
                            'exec vllm serve tiny --port "$PORT"\n')
            (Path(d)/"flags.sh").write_text("export SIDE=left\n")
            env = dict(TEAM_TILE="tile 128", TEAM_TOKEN="test-only", PORT="8543",
                       SIDE="left", UNRELATED="private")
            data = launch_env.capture(env)
            self.assertEqual(data["env_snapshot"], dict(TEAM_TILE="tile 128", TEAM_TOKEN="***", SIDE="left"))
            info = data["launch_env"]
            self.assertEqual(info["origin"], "direct_exec")
            self.assertEqual(info["script"], "serve.sh")
            self.assertFalse(info["compared"])
            self.assertEqual(info["variables"]["SIDE"]["lines"], ["flags.sh:1"])
            self.assertEqual(info["variables"]["DISABLED"]["status"], "unset_declared")
            self.assertEqual(info["variables"]["LOCAL"]["status"], "absent")
            html = pd_report.launch_environment_table(data)
            self.assertIn("推断", html)
            self.assertNotIn("test-only", html)
            self.assertNotIn("unset DISABLED", pd_report.launch_block(dict(data,launch_argv=sys.argv)))
            self.assertEqual(launch_env.capture(dict(env, PORT="123")), {})
            self.assertEqual(launch_env.capture(dict(env, TEAM_TILE="wrong")), {})
            with patch.object(os, "getuid", return_value=path.stat().st_uid + 1):
                self.assertEqual(launch_env.capture(env), {})
            path.chmod(0o666)
            self.assertEqual(launch_env.capture(env), {})
            path.chmod(0o644)
            (Path(d)/"second.sh").write_text(path.read_text())
            self.assertEqual(launch_env.capture(env), {})
