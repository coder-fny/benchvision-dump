"""构建入口：元数据在 setup.cfg，这里只补一个自定义 build_py。

采集插件依赖 ``benchvision_dump_hook.pth`` 落在 site-packages 根目录，才能让
每个 Python 进程启动时自动 import ``benchvision_dump.autohook``。
setuptools 没有直接把单个文件放到 wheel 根（即 site-packages 根）的声明式能力，
因此在 build_py 结束后把它复制进 build_lib 根目录。
"""

from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

HOOK_PTH = "benchvision_dump_hook.pth"


class BuildPyWithHookPth(build_py):
    """把 .pth 钩子文件放到 wheel 根目录（安装后即 site-packages 根）。"""

    def run(self):
        super().run()
        src = Path(__file__).parent / HOOK_PTH
        if not src.is_file():
            raise SystemExit(f"缺少 {HOOK_PTH}，无法生成自动采集钩子")
        self.copy_file(str(src), str(Path(self.build_lib) / HOOK_PTH))


setup(cmdclass={"build_py": BuildPyWithHookPth})