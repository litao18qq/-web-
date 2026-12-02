# -*- coding: utf-8 -*-
"""启动入口的测试：不带参数进网页版、带命令行参数进 CLI、URL 拼接。"""
import importlib.util
import os
import sys
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import run_web


def load_entry():
    """加载入口脚本 run.py（用 importlib 按路径加载，避免中文文件名问题）。"""
    path = os.path.join(ROOT, "run.py")
    spec = importlib.util.spec_from_file_location("cx_entry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestRunWebUrls(unittest.TestCase):
    def test_default_page_is_tasks(self):
        self.assertEqual(run_web.home_url("127.0.0.1", 8000),
                         "http://127.0.0.1:8000/")

    def test_wildcard_host_uses_localhost(self):
        self.assertEqual(run_web.site_url("0.0.0.0", 8080), "http://127.0.0.1:8080/")

    def test_path_without_leading_slash(self):
        self.assertEqual(run_web.site_url("127.0.0.1", 8000, "settings"),
                         "http://127.0.0.1:8000/settings")


class TestEntry(unittest.TestCase):
    def setUp(self):
        self.entry = load_entry()

    def test_help_returns_zero(self):
        self.assertEqual(self.entry.main(["--help"]), 0)

    def test_no_args_starts_web_version(self):
        calls = []
        fake = types.ModuleType("run_web")
        fake.main = lambda argv=None: calls.append(list(argv or [])) or 0
        with mock.patch.dict(sys.modules, {"run_web": fake}):
            self.assertEqual(self.entry.main([]), 0)
        self.assertEqual(calls, [[]])

    def test_web_flags_go_to_web_version(self):
        calls = []
        fake = types.ModuleType("run_web")
        fake.main = lambda argv=None: calls.append(list(argv or [])) or 0
        with mock.patch.dict(sys.modules, {"run_web": fake}):
            self.entry.main(["--port", "8123", "--no-browser"])
        self.assertEqual(calls, [["--port", "8123", "--no-browser"]])

    def test_cli_flags_go_to_command_line(self):
        import chaoxing.runner as runner

        with mock.patch.object(runner, "main", return_value=7) as fake_main:
            self.assertEqual(self.entry.main(["--mode", "dry"]), 7)
        fake_main.assert_called_once_with(["--mode", "dry"])

    def test_init_stays_command_line(self):
        import chaoxing.runner as runner

        with mock.patch.object(runner, "main", return_value=0) as fake_main:
            self.assertEqual(self.entry.main(["--init"]), 0)
        fake_main.assert_called_once_with(["--init"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
