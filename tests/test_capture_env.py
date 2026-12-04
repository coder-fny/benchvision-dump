"""A3 真机验证中发现的采集缺陷回归测试。

1. ``envinfo.npus()`` 在 npu-smi 3 列布局（NPU 序号与名字同格）下返回空列表；
2. ``serversession.finish()`` 的 pid 守卫读了从未写入的 state key，
   导致 server 会话永远不写 ``ended_at``。

运行：python3 -m unittest discover -s tests -v
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchvision_dump import config
from benchvision_dump import perfmeta
from benchvision_dump.capture import envinfo, serversession, vcsinfo

FIXTURES = Path(__file__).parent / "fixtures"

# 旧版 4 列布局（NPU 名字独占一格）
_LEGACY_4COL = """
+-------------------------------------------+
| npu-smi 23.0.3                Version: 23.0.3 |
+-------------------+---------------+-------+
| NPU   Name        | Health        | Power |
| Chip              | Bus-Id        | Mem   |
+===================+===============+=======+
| 0     Ascend910B  | OK            | 100.0 |
| 0     0           | 0000:9D:00.0  | 1000 / 65536 |
+===================+===============+=======+
"""


class TestNpuParsing(unittest.TestCase):
    def test_a3_three_column_layout(self):
        """A3 合成样本：8 个封装 × 2 chip = 16 卡，此前被解析成空列表。"""
        sample = (FIXTURES / "npu_smi_a3_3col.txt").read_text(encoding="utf-8")
        with mock.patch.object(envinfo, "_run", return_value=sample):
            devices = envinfo.npus()

        self.assertEqual(len(devices), 8)
        self.assertEqual([d["index"] for d in devices], list(range(8)))
        for dev in devices:
            self.assertEqual(dev["name"], "Ascend910")
            self.assertEqual(dev["chips"], 2, "每个封装应有 2 个 chip")
            self.assertEqual(dev["memory_total_mb"], 65536)
            self.assertIsNotNone(dev["memory_used_mb"])

    def test_legacy_four_column_layout(self):
        with mock.patch.object(envinfo, "_run", return_value=_LEGACY_4COL):
            devices = envinfo.npus()

        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["name"], "Ascend910B")
        self.assertEqual(devices[0]["memory_total_mb"], 65536)

    def test_missing_npu_smi_returns_empty(self):
        with mock.patch.object(envinfo, "_run", return_value=None):
            self.assertEqual(envinfo.npus(), [])

    def test_chip_rows_are_not_reported_as_npus(self):
        sample = (FIXTURES / "npu_smi_a3_3col.txt").read_text(encoding="utf-8")
        with mock.patch.object(envinfo, "_run", return_value=sample):
            devices = envinfo.npus()
        self.assertFalse(any(str(d["name"]).isdigit() for d in devices))


class TestServerSessionFinish(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {"BMV_HOME": self.tmp.name}, clear=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        config._settings_cache = None
        self.addCleanup(lambda: setattr(config, "_settings_cache", None))
        serversession._state.clear()
        self.addCleanup(serversession._state.clear)
        perfmeta.reset_state()
        self.addCleanup(perfmeta.reset_state)

    def _start(self):
        host = {"hostname": "pod-1", "user": "root", "gpus": [], "npus": []}
        with mock.patch.object(serversession.envinfo, "host_summary", return_value=host), \
                mock.patch.object(serversession.modelinfo, "read_config", return_value=None), \
                mock.patch.object(vcsinfo, "collect_all", return_value={}), \
                mock.patch.object(perfmeta, "start_readiness_probe"):
            serversession.start(["vllm", "serve", "/models/demo"], {"port": 8000})

    def _make_ready(self):
        """引擎就绪后会话才落盘（2026-12-02 决策）。"""
        perfmeta.set_ready(True)

    def test_start_records_owner_pid(self):
        self._start()
        self.assertEqual(serversession._state.get("pid"), os.getpid())

    def test_session_not_written_before_ready(self):
        """启动阶段只在内存中，未就绪不落盘。"""
        self._start()
        path = Path(serversession._state["path"])
        self.assertFalse(path.exists(), "未就绪时不应写 servers/*.json")

    def test_session_written_after_ready(self):
        self._start()
        self._make_ready()
        path = Path(serversession._state["path"])
        self.assertTrue(path.exists(), "就绪后应落盘")
        self.assertTrue(serversession._state["persisted"])

    def test_finish_stamps_ended_at(self):
        """回归：pid 守卫此前读到 None，finish() 直接返回，会话永远没有 ended_at。"""
        self._start()
        self._make_ready()
        path = Path(serversession._state["path"])
        before = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(before["ended_at"])

        serversession.finish()

        after = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNotNone(after["ended_at"], "finish() 应写入 ended_at")
        self.assertIsNotNone(after.get("duration_s"))

    def test_forked_child_does_not_close_session(self):
        """fork 出的子进程（pid 不同）不得替父进程收尾。"""
        self._start()
        self._make_ready()
        path = Path(serversession._state["path"])
        serversession._state["pid"] = os.getpid() + 1  # 模拟子进程视角
        serversession.finish()
        after = json.loads(path.read_text(encoding="utf-8"))
        self.assertIsNone(after["ended_at"])


if __name__ == "__main__":
    unittest.main()