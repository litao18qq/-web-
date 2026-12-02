# -*- coding: utf-8 -*-
"""流水线里"浏览器留不留"的行为测试（不需要真浏览器）。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from chaoxing.pipeline import Pipeline


class FakeSession:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def make_pipeline(keep_open=True):
    return Pipeline({"run": {"keep_open": keep_open}}, mode="dry")


class TestKeepOpen(unittest.TestCase):
    def test_keep_open_by_default(self):
        pipeline = make_pipeline()
        session = FakeSession()
        pipeline._session = session
        pipeline._release()
        self.assertFalse(session.closed, "默认不应该关掉浏览器")
        self.assertIs(pipeline.kept_session, session)
        self.assertIsNone(pipeline._session)

    def test_close_browser_explicitly(self):
        pipeline = make_pipeline()
        session = FakeSession()
        pipeline._session = session
        pipeline._release()
        pipeline.close_browser()
        self.assertTrue(session.closed)
        self.assertIsNone(pipeline.kept_session)

    def test_keep_open_disabled(self):
        pipeline = make_pipeline(keep_open=False)
        session = FakeSession()
        pipeline._session = session
        pipeline._release()
        self.assertTrue(session.closed)
        self.assertIsNone(pipeline.kept_session)

    def test_cancelled_task_closes_browser(self):
        pipeline = make_pipeline()
        session = FakeSession()
        pipeline._session = session
        pipeline._cancelled = True
        pipeline._release()
        self.assertTrue(session.closed, "被取消的任务不该留下浏览器")
        self.assertIsNone(pipeline.kept_session)

    def test_release_is_idempotent(self):
        pipeline = make_pipeline()
        session = FakeSession()
        pipeline._session = session
        pipeline._release()
        pipeline._release()  # 第二次不应报错
        self.assertIs(pipeline.kept_session, session)


if __name__ == "__main__":
    unittest.main(verbosity=2)
