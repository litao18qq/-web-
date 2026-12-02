# -*- coding: utf-8 -*-
"""视频控制（连播 + 暂停 + 自动下一节）的离线测试。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from chaoxing import video
from chaoxing.pipeline import Pipeline


class FakeVideoFrame:
    """用一个 Python 字典冒充 <video> 元素。"""

    def __init__(self, duration=6.0, current=0.0):
        self.url = "https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=1"
        self.duration = duration
        self.current = current
        self.paused = True
        self.muted = False
        self.rate = 1.0
        self.scripts = []
        self.next_clicked = 0

    # -- 被注入的脚本会改这些状态 --
    def run_js(self, script):
        self.scripts.append(script)
        if "querySelector('video')" in script:
            if "found:" in script:           # 读状态
                self.current = min(self.duration, self.current + self.duration / 3.0)
                return {"found": True, "duration": self.duration, "current": self.current,
                        "paused": self.paused, "muted": self.muted, "rate": self.rate,
                        "ended": self.current >= self.duration}
            if "v.pause()" in script:
                self.paused = True
                return True
            if "v.play()" in script and "playbackRate" not in script:
                self.paused = False
                return True
            if "playbackRate" in script:
                self.muted = True
                self.rate = 1.5
                self.paused = False
                return {"ok": True, "muted": True, "rate": 1.5, "paused": False}
            return None
        if "prevNextFocusNext" in script:
            self.next_clicked += 1
            return True
        return None


class FakePage:
    def __init__(self, frames):
        self._frames = frames

    def get_frames(self):
        return list(self._frames)

    def run_js(self, script):
        # 「下一节」是在顶层页面点的：转给假 frame 处理
        for frame in self._frames:
            result = frame.run_js(script)
            if result is not None:
                return result
        return None


class FakeSession:
    def __init__(self, frames):
        self.page = FakePage(frames)
        self.url = "https://example.com/chapter"
        self.closed = False
        self._log = lambda *a, **k: None

    def open(self, url, wait=3.0):
        self.url = url

    def ensure_login(self, username, password, timeout=40):
        return True

    def close(self):
        self.closed = True

    # 视频模式会顺带处理章节测验：没有测验就返回空
    def chapter_progress(self, knowledgeid):
        return {"exists": False, "unfinished": None, "tabs": 0}

    def answered_count(self, frame):
        return 0

    def video_finished(self):
        return False

    def work_finished(self, frame):
        return False

    def task_tabs(self):
        return []

    def quiz_tabs(self):
        return []

    def open_task_point(self, tab_id):
        return False

    def wait_work_frame(self, timeout=3.0):
        return None


class TestVideoModule(unittest.TestCase):
    def test_find_video_frame_by_url(self):
        frame = FakeVideoFrame()
        session = FakeSession([frame])
        self.assertIs(video.find_video_frame(session, timeout=0.1), frame)

    def test_state_and_configure(self):
        frame = FakeVideoFrame()
        video.configure(frame, rate=1.5, mute=True)
        self.assertTrue(frame.paused is False)
        self.assertTrue(frame.muted)
        self.assertEqual(frame.rate, 1.5)
        self.assertTrue(any("playbackRate" in s for s in frame.scripts))

    def test_pause_and_resume(self):
        frame = FakeVideoFrame()
        video.set_paused(frame, True)
        self.assertTrue(frame.paused)
        video.set_paused(frame, False)
        self.assertFalse(frame.paused)

    def test_next_chapter(self):
        frame = FakeVideoFrame()
        session = FakeSession([frame])
        self.assertTrue(video.next_chapter(session))
        self.assertEqual(frame.next_clicked, 1)


class TestVideoPipeline(unittest.TestCase):
    def _run(self, limit=1):
        frame = FakeVideoFrame(duration=6.0, current=0.0)
        session = FakeSession([frame])
        config = {
            "course_url": "https://example.com/chapter",
            "account": {"username": "u", "password": "p"},
            "ai": {"provider": "mock"},
            "font": {"cache_dir": os.path.join(ROOT, ".cache")},
            "run": {"keep_open": False, "wait_after_open": 0, "video_limit": limit, "video_settle": 0},
        }
        logs = []
        pipeline = Pipeline(config, mode="video",
                            log=lambda m, l="info": logs.append((l, m)))
        pipeline._session = session
        result = pipeline._run_video()
        return result, pipeline, frame, logs

    def test_plays_then_switches_next(self):
        result, pipeline, frame, logs = self._run(limit=1)
        self.assertEqual(result.filled, 0)
        self.assertEqual(frame.next_clicked, 1, "播完要自动点下一节")
        text = "\n".join(m for _l, m in logs)
        self.assertIn("开始播放", text)
        self.assertIn("播放完成", text)
        self.assertIn("已自动切到下一节", text)

    def test_pause_and_resume_control(self):
        _result, pipeline, frame, _logs = self._run(limit=1)
        self.assertTrue(pipeline.video_control("pause"))
        self.assertTrue(frame.paused)
        self.assertTrue(pipeline.video_control("resume"))
        self.assertFalse(frame.paused)

    def test_control_ignored_for_other_modes(self):
        pipeline = Pipeline({"run": {}}, mode="dry")
        self.assertFalse(pipeline.video_control("pause"))



class TestVideoThenQuiz(unittest.TestCase):
    """视频播完 → 同一节的「章节测验」也要答完 → 再切下一节。"""

    def test_video_then_quiz_then_next(self):
        from unittest import mock

        import chaoxing.page as page_mod
        import chaoxing.video as video_mod
        from lxml import html as lxml_html

        data_dir = os.path.join(ROOT, "tests", "data")
        page_html = open(os.path.join(data_dir, "blank_page.html"), encoding="utf-8").read()
        style_html = lxml_html.fromstring(
            open(os.path.join(data_dir, "work_page.html"), encoding="utf-8").read()
        ).xpath('//style[@id="cxSecretStyle"]')[0].text or ""
        events = []

        class QuizFrame:
            url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

        class VideoFrame:
            url = "https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=1"

            def __init__(self):
                self.reads = 0

            def run_js(self, script):
                if "found:" in script:      # 第一次读到开头，之后当作播完
                    self.reads += 1
                    if self.reads <= 1:
                        return {"found": True, "duration": 10.0, "current": 0.0,
                                "paused": False, "muted": True, "rate": 1.5, "ended": False}
                    return {"found": True, "duration": 10.0, "current": 10.0,
                            "paused": False, "muted": True, "rate": 1.5, "ended": True}
                return True

        class FakeSession:
            def __init__(self, *args, **kwargs):
                self.url = "https://example.com/chapter"
                self._log = lambda *a, **k: None

            def open(self, url, wait=3.0):
                self.url = url

            def ensure_login(self, username, password, timeout=40):
                return True

            def chapter_progress(self, knowledgeid):
                return {"exists": True, "unfinished": 2, "tabs": 2}

            def answered_count(self, frame):
                return 0

            def video_finished(self):
                return False

            def work_finished(self, frame):
                return False

            def task_tabs(self):
                return [{"id": "dct1", "text": "1视频"}, {"id": "dct2", "text": "2章节测验"}]

            def quiz_tabs(self):
                return [{"id": "dct2", "text": "2章节测验"}]

            def open_task_point(self, tab_id):
                events.append(("tab", tab_id))
                return True

            def wait_work_frame(self, timeout=15):
                return QuizFrame()

            def find_work_frame(self, timeout=30):
                return QuizFrame()

            def wait_questions_ready(self, frame, timeout=8.0, settle=1.2):
                return 4

            def read_secret_style(self, frame):
                return style_html

            def read_html(self, frame):
                return page_html

            def fill_answers(self, frame, questions):
                events.append(("fill", len(questions)))
                return [{"dom": q.dom_index, "ok": True, "msg": "ok"} for q in questions]

            def current_answers(self, frame, questions):
                return {}

            def save(self, frame):
                return True

            def close(self):
                pass

        config = {
            "course_url": "https://example.com/chapter",
            "account": {"username": "u", "password": "p"},
            "ai": {"provider": "mock"},
            "font": {"cache_dir": os.path.join(ROOT, ".cache")},
            "run": {"keep_open": False, "wait_after_open": 0, "video_limit": 1, "video_settle": 0},
        }
        logs = []
        with mock.patch.object(page_mod, "CxSession", FakeSession), \
                mock.patch.object(video_mod, "find_video_frame", return_value=VideoFrame()), \
                mock.patch.object(video_mod, "configure", return_value={"ok": True}), \
                mock.patch.object(video_mod, "next_chapter",
                                  side_effect=lambda session: events.append(("next",)) or True):
            result = Pipeline(config, mode="video",
                              log=lambda m, l="info": logs.append((l, m))).run()

        self.assertEqual(result.total, 4, "章节测验的 4 题要抓到")
        self.assertEqual(result.filled, 4, "要答完并填进去")
        self.assertIn(("tab", "dct2"), events, "要先点开「2章节测验」")
        self.assertIn(("fill", 4), events)
        self.assertIn(("next",), events, "答完要继续下一节")
        text = "\n".join(m for _l, m in logs)
        self.assertIn("视频播放完成", text)
        self.assertIn("已自动切到下一节", text)
        self.assertIn("答题 4 题", text)


class TestFinishedVideo(unittest.TestCase):
    """任务点已完成：视频不要重播；整节都完成就跳到下一节。"""

    def _pipeline(self, session):
        config = {
            "ai": {"provider": "mock"},
            "font": {"cache_dir": os.path.join(ROOT, ".cache")},
            "run": {"keep_open": False, "video_limit": 1, "video_settle": 0},
        }
        pipeline = Pipeline(config, mode="video")
        pipeline._session = session
        return pipeline

    def test_finished_video_goes_straight_to_quiz(self):
        from unittest import mock

        import chaoxing.video as video_mod
        from lxml import html as lxml_html

        data_dir = os.path.join(ROOT, "tests", "data")
        page_html = open(os.path.join(data_dir, "blank_page.html"), encoding="utf-8").read()
        style_html = lxml_html.fromstring(
            open(os.path.join(data_dir, "work_page.html"), encoding="utf-8").read()
        ).xpath('//style[@id="cxSecretStyle"]')[0].text or ""
        events = []

        class QuizFrame:
            url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

        class FakeSession:
            def __init__(self):
                self.url = ("https://mooc1.chaoxing.com/mycourse/studentstudy?"
                            "chapterId=1255912971&courseId=267595428&clazzid=156012806&cpi=1")
                self._log = lambda *a, **k: None

            def chapter_progress(self, knowledgeid):
                # 一开始只剩 1 个未完成；答完测验后变 0（视频早就看完了）
                return {"exists": True, "unfinished": self.unfinished, "tabs": 2}

            def video_finished(self):
                return True

            def work_finished(self, frame):
                return False

            unfinished = 1

            def answered_count(self, frame):
                return 0

            def task_tabs(self):
                return [{"id": "dct1", "text": "1视频"}, {"id": "dct2", "text": "2章节测验"}]

            def quiz_tabs(self):
                return [{"id": "dct2", "text": "2章节测验"}]

            def open_task_point(self, tab_id):
                events.append(("tab", tab_id))
                return True

            def wait_work_frame(self, timeout=8):
                return QuizFrame()

            def find_work_frame(self, timeout=30):
                return QuizFrame()

            def wait_questions_ready(self, frame, timeout=8.0, settle=1.2):
                return 4

            def read_secret_style(self, frame):
                return style_html

            def read_html(self, frame):
                return page_html

            def fill_answers(self, frame, questions):
                events.append(("fill", len(questions)))
                self.unfinished = 0
                return [{"dom": q.dom_index, "ok": True, "msg": "ok"} for q in questions]

            def current_answers(self, frame, questions):
                return {}

            def save(self, frame):
                return True

        session = FakeSession()
        pipeline = self._pipeline(session)
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        with mock.patch.object(video_mod, "find_video_frame",
                               side_effect=AssertionError("已完成的视频不该再找视频")), \
                mock.patch.object(video_mod, "next_chapter", return_value=True):
            result = pipeline._run_video()

        text = "\n".join(m for _l, m in logs)
        self.assertIn("视频任务点已完成，跳过播放", text, "视频已完成就别播了")
        self.assertIn(("tab", "dct2"), events, "直接去答本章测验")
        self.assertIn(("fill", 4), events)
        self.assertEqual(result.filled, 4)

    def test_whole_section_done_skips_to_next(self):
        from unittest import mock

        import chaoxing.video as video_mod

        class FakeSession:
            def __init__(self):
                self.url = ("https://mooc1.chaoxing.com/mycourse/studentstudy?"
                            "chapterId=1255912890&courseId=267595428&clazzid=156012806&cpi=1")
                self._log = lambda *a, **k: None

            def chapter_progress(self, knowledgeid):
                return {"exists": True, "unfinished": 0, "tabs": 2}

            def quiz_tabs(self):
                return [{"id": "dct2", "text": "2章节测验"}]

            def open_task_point(self, tab_id):
                raise AssertionError("整节都完成了，不该再点任务点")

        session = FakeSession()
        pipeline = self._pipeline(session)
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        with mock.patch.object(video_mod, "find_video_frame",
                               side_effect=AssertionError("不该找视频")), \
                mock.patch.object(video_mod, "next_chapter", return_value=True):
            pipeline._run_video()

        text = "\n".join(m for _l, m in logs)
        self.assertIn("这一节任务点全部完成，直接下一节", text)
        self.assertIn("已自动切到下一节", text)


class TestQuizWithoutFontStyle(unittest.TestCase):
    """有些章节测验没有 #cxSecretStyle（没有字体混淆），也要能答。"""

    def test_answers_without_secret_style(self):
        data_dir = os.path.join(ROOT, "tests", "data")
        page_html = open(os.path.join(data_dir, "blank_page.html"), encoding="utf-8").read()

        class Frame:
            url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

        class FakeSession:
            def __init__(self):
                self._log = lambda *a, **k: None

            def wait_questions_ready(self, frame, timeout=8.0, settle=1.2):
                return 4

            def read_secret_style(self, frame):
                return ""          # 没有字体混淆

            def read_html(self, frame):
                return page_html

            def fill_answers(self, frame, questions):
                return [{"dom": q.dom_index, "ok": True, "msg": "ok"} for q in questions]

            def current_answers(self, frame, questions):
                return {}

            def work_finished(self, frame):
                return False

        config = {
            "ai": {"provider": "mock"},
            "font": {"cache_dir": os.path.join(ROOT, ".cache")},
            "run": {"keep_open": False, "video_settle": 0},
        }
        logs = []
        pipeline = Pipeline(config, mode="fill",
                            log=lambda m, l="info": logs.append((l, m)))
        pipeline._session = FakeSession()
        count = pipeline._answer_current_work(stage=90, frame=Frame())

        self.assertEqual(count, 4)
        self.assertEqual(pipeline.result.filled, 4)
        text = "\n".join(m for _l, m in logs)
        self.assertIn("没有字体混淆", text)


class TestCompletionChecks(unittest.TestCase):
    """完成判断：超星标记完成就停，别傻等视频播完；测验完成就跳过。"""

    def test_play_video_stops_when_marked_finished(self):
        from unittest import mock

        import chaoxing.video as video_mod

        class VideoFrame:
            url = "https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=1"

            def __init__(self):
                self.paused = False

            def run_js(self, script):
                if "found:" in script:
                    # 一直在播（10 分钟），时长读得出来
                    return {"found": True, "duration": 600.0, "current": 30.0,
                            "paused": False, "muted": True, "rate": 1.5, "ended": False}
                return True

        class FakeSession:
            def __init__(self):
                self.calls = 0
                self._log = lambda *a, **k: None

            def video_finished(self):
                self.calls += 1
                return self.calls > 2      # 第 3 次检查时超星说完成了

        config = {"run": {"video_rate": 1.5, "video_limit": 1, "video_settle": 0}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))

        with mock.patch.object(video_mod, "find_video_frame", return_value=VideoFrame()), \
                mock.patch.object(video_mod, "configure", return_value={"ok": True}), \
                mock.patch.object(video_mod, "set_paused", return_value=True), \
                mock.patch.object(video_mod, "state", side_effect=video_mod.state):
            from chaoxing import video as real_video
            # state 会读时间，直接给个固定值
            with mock.patch.object(real_video, "state", return_value={
                    "found": True, "duration": 600.0, "current": 30.0,
                    "paused": False, "muted": True, "rate": 1.5, "ended": False}):
                pipeline._play_video(timeout=0.01)

        text = "\n".join(m for _l, m in logs)
        self.assertIn("已标记完成", text)
        self.assertIn("停止播放", text)

    def test_finished_work_is_skipped(self):
        class Frame:
            url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

        class FakeSession:
            def __init__(self):
                self.filled = 0
                self._log = lambda *a, **k: None

            def work_finished(self, frame):
                return True

            def fill_answers(self, frame, questions):
                self.filled += 1
                return []

        config = {"ai": {"provider": "mock"}, "run": {"keep_open": False, "video_settle": 0}}
        session = FakeSession()
        pipeline = Pipeline(config, mode="fill")
        pipeline._session = session
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))

        count = pipeline._answer_current_work(stage=30, frame=Frame(), required=False)

        self.assertEqual(count, 0)
        self.assertEqual(session.filled, 0, "做过的测验不要再填")
        self.assertIn("已经完成，跳过", "\n".join(m for _l, m in logs))


class TestAutoSubmit(unittest.TestCase):
    """批量刷课：答完自动提交，不用手动点确定。"""

    def test_submit_work_clicks_submit_and_confirm(self):
        from unittest import mock

        import chaoxing.page as page_mod
        from chaoxing.page import CxSession

        class Frame:
            def __init__(self):
                self.done = False
                self.scripts = []

            def run_js(self, script):
                self.scripts.append(script)
                if "body ?" in script:
                    return "已完成" if self.done else "未完成"
                if "btnSubmit" in script:
                    self.done = True
                    return True
                return True

        class FakePage:
            def __init__(self):
                self.scripts = []

            def run_js(self, script):
                self.scripts.append(script)
                return True

        frame = Frame()
        session = CxSession.__new__(CxSession)
        session.page = FakePage()
        with mock.patch.object(page_mod.time, "sleep", return_value=None):
            ok = session.submit_work(frame)

        self.assertTrue(ok)
        self.assertTrue(any("btnSubmit" in s for s in frame.scripts))
        self.assertTrue(any("popok" in s for s in session.page.scripts),
                        "确认弹窗在顶层页面，要点 #popok")

    def test_pipeline_auto_submits_after_fill(self):
        data_dir = os.path.join(ROOT, "tests", "data")
        page_html = open(os.path.join(data_dir, "blank_page.html"), encoding="utf-8").read()
        calls = []

        class Frame:
            url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

        class FakeSession:
            def __init__(self):
                self._log = lambda *a, **k: None

            def work_finished(self, frame):
                return False

            def wait_questions_ready(self, frame, timeout=8.0, settle=1.2):
                return 4

            def read_secret_style(self, frame):
                return ""

            def read_html(self, frame):
                return page_html

            def fill_answers(self, frame, questions):
                return [{"dom": q.dom_index, "ok": True, "msg": "ok"} for q in questions]

            def current_answers(self, frame, questions):
                return {}

            def submit_work(self, frame):
                calls.append("submit")
                return True

        config = {
            "ai": {"provider": "mock"},
            "font": {"cache_dir": os.path.join(ROOT, ".cache")},
            "run": {"keep_open": False, "auto_submit": True, "video_settle": 0},
        }
        logs = []
        pipeline = Pipeline(config, mode="fill",
                            log=lambda m, l="info": logs.append((l, m)))
        pipeline._session = FakeSession()
        pipeline._answer_current_work(stage=30, frame=Frame())

        self.assertEqual(calls, ["submit"], "填完要自动提交一次")
        self.assertTrue(pipeline.result.saved)
        self.assertIn("已自动提交", "\n".join(m for _l, m in logs))


class TestVideoSettle(unittest.TestCase):
    """检测到完成后要停 2~3 秒再走，避免上一节没记完成。"""

    def test_waits_and_rechecks_before_finishing(self):
        from unittest import mock

        import chaoxing.pipeline as pipeline_mod
        import chaoxing.video as video_mod

        class VideoFrame:
            url = "https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=1"

            def __init__(self):
                self.reads = 0

            def run_js(self, script):
                if "found:" in script:
                    self.reads += 1
                    if self.reads < 4:
                        return {"found": True, "duration": 100.0, "current": 40.0,
                                "paused": False, "muted": True, "rate": 1.5, "ended": False}
                    return {"found": True, "duration": 100.0, "current": 100.0,
                            "paused": False, "muted": True, "rate": 1.5, "ended": True}
                return True

        class FakeSession:
            def __init__(self):
                self.calls = 0
                self._log = lambda *a, **k: None

            def video_finished(self):
                # 第 2 次检查说完成；等完 settle 再查又变回未完成
                self.calls += 1
                if self.calls == 2:
                    return True
                return False

        config = {"run": {"video_rate": 1.5, "video_settle": 3}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        sleeps = []

        with mock.patch.object(video_mod, "find_video_frame", return_value=VideoFrame()), \
                mock.patch.object(video_mod, "configure", return_value={"ok": True}), \
                mock.patch.object(video_mod, "set_paused", return_value=True), \
                mock.patch.object(pipeline_mod.time, "sleep", side_effect=lambda s: sleeps.append(s)):
            pipeline._play_video(timeout=0.01)

        text = "\n".join(m for _l, m in logs)
        self.assertIn("等 3 秒确认", text)
        self.assertIn("完成标记又消失了，继续播放", text)
        self.assertIn(3, sleeps, "要真的等 3 秒")

    def test_finished_marker_waits_and_confirms(self):
        """进来就是完成状态：也等几秒再确认，别刚标记就走。"""
        from unittest import mock

        import chaoxing.pipeline as pipeline_mod
        import chaoxing.video as video_mod

        class FakeSession:
            def __init__(self):
                self.calls = 0
                self._log = lambda *a, **k: None

            def video_finished(self):
                self.calls += 1
                return True               # 进来就是完成状态，等完再查仍是完成

        config = {"run": {"video_settle": 3}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        sleeps = []
        with mock.patch.object(video_mod, "find_video_frame",
                               side_effect=AssertionError("不该再找视频")), \
                mock.patch.object(pipeline_mod.time, "sleep", side_effect=lambda s: sleeps.append(s)):
            ok = pipeline._play_video(timeout=0.01)

        self.assertTrue(ok)
        self.assertIn(3, sleeps)
        text = "\n".join(m for _l, m in logs)
        self.assertIn("等 3 秒确认进度已保存", text)
        self.assertIn("确认已完成，跳过播放", text)



class TestChapterPlan(unittest.TestCase):
    """按「未完成清单」跳着补：已完成的章节不进去，直接跳到下一个没完成的。"""

    def test_follows_plan_and_jumps(self):
        from unittest import mock

        url1 = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1"
                "&courseId=1&clazzid=2&cpi=3&mooc2=1")
        url2 = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=3"
                "&courseId=1&clazzid=2&cpi=3&mooc2=1")

        class FakeSession:
            def __init__(self):
                self.url = url1
                self._log = lambda *a, **k: None

            def chapter_progress(self, kid):
                return {"exists": True, "unfinished": 0, "tabs": 2}

        config = {"run": {"video_limit": 3, "video_settle": 0,
                          "chapter_plan": [url1, url2]}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        jumps = []

        with mock.patch.object(Pipeline, "_goto_target",
                               side_effect=lambda url: jumps.append(url) or True), \
                mock.patch("chaoxing.video.next_chapter",
                           side_effect=AssertionError("计划模式不该用下一节")):
            pipeline._run_video()

        self.assertEqual(jumps, [url1, url2])
        text = "\n".join(m for _l, m in logs)
        self.assertIn("按未完成清单刷：共 2 节", text)
        self.assertIn("清单里的 2 节都处理完了", text)


class TestLiveChapterPlan(unittest.TestCase):
    """数据库状态过期时，以课程页实时状态为准，别从已完成的一节开始。"""

    def test_live_states_override_stale_plan(self):
        from unittest import mock

        class FakeSession:
            def __init__(self):
                self.url = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=3"
                            "&courseId=1&clazzid=2&cpi=3&mooc2=1")
                self._log = lambda *a, **k: None
                self.chapter_list = [
                    {"knowledgeid": "1", "state": "已完成"},
                    {"knowledgeid": "2", "state": "已完成"},
                    {"knowledgeid": "3", "state": ""},
                ]
                self.course_info = {"courseid": "1", "clazzid": "2", "cpi": "3", "enc": ""}

            def chapter_progress(self, kid):
                return {"exists": True, "unfinished": 0, "tabs": 2}

        config = {"run": {"video_limit": 2, "video_settle": 0,
                          "chapter_plan": ["https://x/1", "https://x/2"]}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        jumps = []

        with mock.patch.object(Pipeline, "_goto_target",
                               side_effect=lambda url: jumps.append(url) or True):
            pipeline._run_video()

        self.assertEqual(len(jumps), 1, "只该去未完成的那一节")
        self.assertIn("chapterId=3", jumps[0])
        self.assertEqual(pipeline.result.chapter_states["2"], "已完成")
        text = "\n".join(m for _l, m in logs)
        self.assertIn("往后刷", text)
        self.assertIn("还有 1 节没完成", text)

    def test_all_done_live_finishes_immediately(self):
        class FakeSession:
            def __init__(self):
                self.url = "https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1&courseId=1&clazzid=2&cpi=3"
                self._log = lambda *a, **k: None
                self.chapter_list = [{"knowledgeid": "1", "state": "已完成"}]
                self.course_info = {"courseid": "1", "clazzid": "2", "cpi": "3", "enc": ""}

        config = {"run": {"video_settle": 0, "chapter_plan": ["https://x/1"]}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        pipeline._run_video()
        text = "\n".join(m for _l, m in logs)
        self.assertIn("都已经完成", text)


class TestManualStart(unittest.TestCase):
    """手动指定起始节：只刷它和它后面的章节。"""

    def test_starts_from_selected_chapter(self):
        from unittest import mock

        class FakeSession:
            def __init__(self):
                self._log = lambda *a, **k: None
                self.chapter_list = [
                    {"knowledgeid": "1", "state": "已完成"},
                    {"knowledgeid": "2", "state": ""},
                    {"knowledgeid": "3", "state": ""},
                ]
                self.course_info = {"courseid": "1", "clazzid": "2", "cpi": "3", "enc": ""}
                self.url = "https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=2&courseId=1&clazzid=2&cpi=3"

            def chapter_progress(self, kid):
                return {"exists": True, "unfinished": 0, "tabs": 2}

        config = {"run": {"video_limit": 2, "video_settle": 0, "chapter_plan": ["https://x/1", "https://x/2"]}}
        pipeline = Pipeline(config, mode="video")
        pipeline._session = FakeSession()
        pipeline.result.url = FakeSession().url      # 手动从 2 开始
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        jumps = []
        with mock.patch.object(Pipeline, "_goto_target",
                               side_effect=lambda url: jumps.append(url) or True):
            pipeline._run_video()

        self.assertEqual(len(jumps), 2, "只该刷 2 和 3")
        self.assertIn("chapterId=2", jumps[0])
        self.assertIn("chapterId=3", jumps[1])
        text = "\n".join(m for _l, m in logs)
        self.assertIn("从第 2 节开始往后刷", text)


class TestAIReview(unittest.TestCase):
    """答题前 AI 复核 + 提交前检查。"""

    def _harness(self, fill_ok=True, auto_submit=False, verify=True):
        data_dir = os.path.join(ROOT, "tests", "data")
        page_html = open(os.path.join(data_dir, "blank_page.html"), encoding="utf-8").read()
        calls = {"submit": 0, "filled": []}

        class Frame:
            url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

        class FakeSession:
            def __init__(self):
                self._log = lambda *a, **k: None

            def work_finished(self, frame):
                return False

            def wait_questions_ready(self, frame, timeout=8.0, settle=1.2):
                return 4

            def read_secret_style(self, frame):
                return ""

            def read_html(self, frame):
                return page_html

            def fill_answers(self, frame, questions):
                calls["filled"] = questions
                return [{"dom": q.dom_index, "ok": fill_ok, "msg": "ok"} for q in questions]

            def current_answers(self, frame, questions):
                return {}

            def submit_work(self, frame):
                calls["submit"] += 1
                return True

        config = {
            "ai": {"provider": "mock", "verify": verify},
            "font": {"cache_dir": os.path.join(ROOT, ".cache")},
            "run": {"keep_open": False, "auto_submit": auto_submit, "video_settle": 0},
        }
        pipeline = Pipeline(config, mode="fill")
        pipeline._session = FakeSession()
        logs = []
        pipeline._log = lambda m, l="info": logs.append((l, m))
        return pipeline, Frame(), calls, logs

    def test_ai_verify_fixes_wrong_answer(self):
        from unittest import mock

        pipeline, frame, calls, logs = self._harness(verify=True)

        def fake_verify(self, questions):
            for q in questions:
                if q.qtype == "xz":
                    return {q.dom_index: "A"}
            return {}

        with mock.patch("chaoxing.ai.AIClient.verify", fake_verify):
            pipeline._answer_current_work(stage=30, frame=frame)

        text = "\n".join(m for _l, m in logs)
        self.assertIn("AI 复核改了 1 题", text)
        self.assertTrue(calls["filled"], "复核后仍然要填")
        choice = [q for q in calls["filled"] if q.qtype == "xz"][0]
        self.assertIn("A", choice.answer.keys)

    def test_submit_guard_blocks_unfilled(self):
        pipeline, frame, calls, logs = self._harness(fill_ok=False, auto_submit=True)
        pipeline._answer_current_work(stage=30, frame=frame)

        text = "\n".join(m for _l, m in logs)
        self.assertIn("先不自动提交", text)
        self.assertEqual(calls["submit"], 0)

    def test_verify_prompt_mentions_current_answer(self):
        from types import SimpleNamespace

        from chaoxing.ai import AIClient, build_verify_prompt

        questions = [SimpleNamespace(prompt_text=lambda: "[1] 测试题",
                                     answer_text=lambda: "A")]
        prompt = build_verify_prompt(questions)
        self.assertIn("当前答案", prompt)
        self.assertIn("[1] 测试题", prompt)

        client = AIClient({"provider": "mock"})
        self.assertEqual(client.verify(questions), {})

if __name__ == "__main__":
    unittest.main(verbosity=2)
