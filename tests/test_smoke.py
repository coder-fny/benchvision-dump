"""冒烟测试：不依赖 vLLM，只验证包可导入、配置默认值、进程判定与 CLI 入口。

运行：python3 -m unittest discover -s tests -v
"""

import unittest

import benchvision_dump
from benchvision_dump import config
from benchvision_dump.autohook import _quick_classify


class TestPackage(unittest.TestCase):
    def test_version_present(self):
        self.assertIsInstance(benchvision_dump.__version__, str)
        self.assertTrue(benchvision_dump.__version__)

    def test_default_settings_cover_expected_keys(self):
        for key in ("home_dir", "debug", "disable", "stale_hours",
                    "upload_url", "upload_headers"):
            self.assertIn(key, config._DEFAULT_SETTINGS)

    def test_home_dir_defaults_to_dot_benchmark_vision(self):
        self.assertTrue(str(config.home_dir()).endswith(".benchmark_vision"))

    def test_runs_dir_under_home(self):
        home = config.home_dir()
        self.assertEqual(config.runs_dir(home), home / "runs")


class TestClassifier(unittest.TestCase):
    def test_vllm_bench_serve(self):
        self.assertEqual(_quick_classify(["vllm", "bench", "serve"]), "bench_serve")

    def test_vllm_bench_throughput(self):
        self.assertEqual(
            _quick_classify(["vllm", "bench", "throughput"]), "bench_throughput"
        )

    def test_vllm_serve_is_server(self):
        self.assertEqual(_quick_classify(["vllm", "serve", "model"]), "server")

    def test_old_benchmark_script(self):
        self.assertEqual(
            _quick_classify(["python3", "benchmark_serving.py"]), "old_script"
        )

    def test_unrelated_process_ignored(self):
        self.assertIsNone(_quick_classify(["python3", "-c", "print(1)"]))

    def test_empty_argv(self):
        self.assertIsNone(_quick_classify([]))


class TestCli(unittest.TestCase):
    def test_version_flag(self):
        from benchvision_dump.cli import main

        with self.assertRaises(SystemExit) as ctx:
            main(["--version"])
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()