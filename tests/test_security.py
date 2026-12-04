"""安全与配置回归测试。"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchvision_dump import config
from benchvision_dump.capture import envpolicy


class TestEnvPolicyMasksCredentials(unittest.TestCase):
    def test_oss_credentials_are_masked(self):
        env = {
            "BMV_OBS_AK": "AKID_PLAINTEXT",
            "BMV_OBS_SK": "SECRET_PLAINTEXT",
            "BMV_UPLOAD_TOKEN": "token_plaintext",
        }
        snap = envpolicy.collect(env)
        self.assertNotIn("BMV_OBS_AK", snap)
        self.assertNotIn("BMV_OBS_SK", snap)
        self.assertEqual(snap["BMV_UPLOAD_TOKEN"], envpolicy.MASK)

    def test_generic_ak_sk_names_are_masked(self):
        for name in ("MY_SERVICE_AK", "MY_SERVICE_SK", "OSS_ACCESS_KEY_ID"):
            self.assertTrue(envpolicy.is_sensitive(name), name)

    def test_benign_names_are_not_over_masked(self):
        # "DISK"/"TASK" 以 SK 结尾，不应被误判为凭证
        for name in ("VLLM_CACHE_DISK", "RAY_TASK_INDEX", "NCCL_DEBUG"):
            self.assertFalse(envpolicy.is_sensitive(name), name)

    def test_perf_variables_still_captured_in_clear(self):
        snap = envpolicy.collect({"VLLM_USE_V1": "1", "NCCL_DEBUG": "INFO"})
        self.assertEqual(snap["VLLM_USE_V1"], "1")
        self.assertEqual(snap["NCCL_DEBUG"], "INFO")

    def test_whitelist_still_drops_unrelated_vars(self):
        snap = envpolicy.collect({"PATH": "/usr/bin", "RANDOM_THING": "x"})
        self.assertNotIn("PATH", snap)
        self.assertNotIn("RANDOM_THING", snap)


class _IsolatedSettingsCase(unittest.TestCase):
    """临时 HOME + 屏蔽 legacy 路径，保证不受宿主环境影响。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"HOME": self.tmp.name}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("BMV_HOME", None)
        legacy = mock.patch.object(config, "_LEGACY_SETTINGS", Path(self.tmp.name) / "nope.json")
        legacy.start()
        self.addCleanup(legacy.stop)
        config._settings_cache = None
        self.addCleanup(lambda: setattr(config, "_settings_cache", None))


class TestSettingsLocation(_IsolatedSettingsCase):
    def test_default_path_is_under_home_not_site_packages(self):
        path = config._settings_file_path()
        self.assertEqual(path, Path(self.tmp.name) / ".benchmark_vision" / "settings.json")

    def test_bmv_home_overrides_settings_path(self):
        custom = Path(self.tmp.name) / "custom_home"
        with mock.patch.dict(os.environ, {"BMV_HOME": str(custom)}):
            self.assertEqual(config._settings_file_path(), custom / "settings.json")

    def test_settings_path_does_not_recurse_through_home_dir(self):
        # home_dir() 会读 settings；settings 路径解析必须独立于它，否则无限递归
        config.home_dir()
        self.assertTrue(config._settings_file_path().name == "settings.json")

    def test_ensure_default_settings_writes_to_user_dir(self):
        self.assertTrue(config.ensure_default_settings())
        expected = Path(self.tmp.name) / ".benchmark_vision" / "settings.json"
        self.assertTrue(expected.exists())


class TestImportCost(unittest.TestCase):
    def test_version_is_lazy(self):
        """导入包本身不应触发 importlib.metadata（每次解释器启动都要付这个代价）。"""
        code = (
            "import sys, benchvision_dump;"
            "print('importlib.metadata' in sys.modules)"
        )
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, timeout=60,
            cwd=str(Path(config.__file__).parent.parent),
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), "False")

    def test_version_still_available_on_demand(self):
        self.assertIsInstance(benchvision_dump_version(), str)

    def test_import_does_not_create_settings_file(self):
        """settings.json 不应在 import 阶段写入（可能是只读的 site-packages）。"""
        pkg_dir = Path(config.__file__).parent
        self.assertFalse((pkg_dir / "settings.json").exists())


def benchvision_dump_version():
    import benchvision_dump

    return benchvision_dump.__version__


if __name__ == "__main__":
    unittest.main()