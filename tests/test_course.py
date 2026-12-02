# -*- coding: utf-8 -*-
"""课程模块的离线测试：链接解析、章节解析、任务点解析。"""
import io
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from chaoxing.course import (CourseError, cards_url, enc_from_url, middle_url,
                             parse_chapters, parse_course_list_html, parse_course_url,
                             is_chapter_url, open_chapter, parse_tasks, study_url)

DATA = os.path.join(ROOT, "tests", "data")
URL = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=267351263"
       "&clazzid=155372169&cpi=572459834&enc=1c471182ae998bb81b5daba1107fc608"
       "&t=1793792486908&pageHeader=0")


def read(name):
    with io.open(os.path.join(DATA, name), encoding="utf-8") as fh:
        return fh.read()


class TestParseUrl(unittest.TestCase):
    def test_ok(self):
        info = parse_course_url(URL)
        self.assertEqual(info["courseid"], "267351263")
        self.assertEqual(info["clazzid"], "155372169")
        self.assertEqual(info["cpi"], "572459834")
        self.assertEqual(info["page_header"], "0")
        self.assertTrue(info["enc"])

    def test_page_header_kept(self):
        info = parse_course_url(URL.replace("pageHeader=0", "pageHeader=1"))
        self.assertEqual(info["page_header"], "1")

    def test_missing_params(self):
        with self.assertRaises(CourseError):
            parse_course_url("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1")
        with self.assertRaises(CourseError):
            parse_course_url("not-a-url")

    def test_generated_urls(self):
        info = parse_course_url(URL)
        self.assertIn("knowledgeid=1250978345", cards_url(info, "1250978345"))
        study = study_url(info, "1250978345")
        self.assertIn("chapterId=1250978345", study)
        self.assertIn("courseId=267351263", study)

    def test_chapter_url_with_camel_case(self):
        """章节页用的是 courseId（大写 I），也要能解析。"""
        info = parse_course_url(
            "https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1263220178"
            "&courseId=267351263&clazzid=155372169&cpi=572459834&enc=abc123&mooc2=1")
        self.assertEqual(info["courseid"], "267351263")
        self.assertEqual(info["enc"], "abc123")


class TestMiddleUrl(unittest.TestCase):
    def test_middle_url(self):
        info = {"courseid": "267351263", "clazzid": "155372169", "cpi": "572459834", "enc": ""}
        url = middle_url(info)
        self.assertIn("stucoursemiddle", url)
        self.assertIn("courseid=267351263", url)
        self.assertIn("pageHeader=1", url)

    def test_enc_from_url(self):
        self.assertEqual(
            enc_from_url("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1&enc=abc123&t=1"),
            "abc123")
        self.assertEqual(enc_from_url(""), "")
        self.assertEqual(enc_from_url("https://x/y?courseid=1"), "")


class TestOpenChapter(unittest.TestCase):
    KID = "1250978407"
    CHAPTER_URL = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1250978407"
                   "&courseId=267351263&clazzid=155372169&cpi=572459834&enc=OLD&mooc2=1")
    CHAPTER_RESULT = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1250978407"
                      "&courseId=267351263&enc=NEW")

    class FakeFrame:
        """toOld 前 ready_after 次查询返回 undefined，模拟脚本还没加载好。"""

        def __init__(self, on_toold=None, ready_after=0):
            self.url = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/studentcourse?courseid=1"
            self.calls = []
            self.on_toold = on_toold or (lambda: None)
            self.ready_after = ready_after
            self.typeof_calls = 0

        def run_js(self, script):
            self.calls.append(script)
            if "typeof toOld" in script:
                self.typeof_calls += 1
                return "function" if self.typeof_calls > self.ready_after else "undefined"
            if script.startswith("toOld("):
                self.on_toold()
                return True
            return True

    class FakePage:
        def __init__(self, frames):
            self._frames = frames

        def get_frames(self):
            return self._frames

        def run_js(self, script):
            return "undefined"

    class FakeSession:
        def __init__(self, frames):
            self.url = "https://passport2.chaoxing.com/login"
            self.page = TestOpenChapter.FakePage(frames)
            self.opened = []

        def open(self, url, wait=3.0):
            self.opened.append(url)
            self.url = "https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1&enc=x"

        def ensure_login(self, username, password, timeout=40):
            return True

    def _session_with(self, frame):
        session = self.FakeSession([frame])
        frame.on_toold = lambda: setattr(session, "url", self.CHAPTER_RESULT)
        return session

    def test_is_chapter_url(self):
        self.assertTrue(is_chapter_url(self.CHAPTER_URL))
        self.assertFalse(is_chapter_url("https://example.com/a?b=1"))

    def test_click_chapter_by_toold(self):
        frame = self.FakeFrame()
        session = self._session_with(frame)
        self.assertTrue(open_chapter(session, self.CHAPTER_URL, "u", "p", wait=0))
        self.assertIn("toOld('267351263','1250978407','155372169',0)", frame.calls[-1])
        self.assertTrue(any("stucoursemiddle" in u for u in session.opened))

    def test_waits_until_toold_is_loaded(self):
        """脚本来得慢时也要能点进去（之前这里直接判失败）。"""
        frame = self.FakeFrame(ready_after=3)
        session = self._session_with(frame)
        self.assertTrue(open_chapter(session, self.CHAPTER_URL, "u", "p", wait=0))
        self.assertGreaterEqual(frame.typeof_calls, 4)

    def test_not_chapter_url_returns_false(self):
        session = self.FakeSession([])
        self.assertFalse(open_chapter(session, "https://example.com/a?b=1"))
        self.assertEqual(session.opened, [], "不是章节地址就不该动浏览器")


class TestQuizTaskPoint(unittest.TestCase):
    """章节测验在 num=1 的 cards 页里，type 是 workid，不能漏。"""

    def test_workid_attachment_becomes_work_task(self):
        with open(os.path.join(DATA, "cards_work_1250978407.html"), encoding="utf-8") as fh:
            page_html = fh.read()
        chapter = {"knowledgeid": "1250978407", "number": "1.3", "title": "初识大数据"}
        info = {"courseid": "267351263", "clazzid": "155372169", "cpi": "572459834", "enc": ""}
        tasks = parse_tasks(page_html, chapter, info)
        works = [t for t in tasks if t["kind"] == "work"]
        self.assertTrue(works, "workid 类型要识别成作业/测验")
        self.assertTrue(works[0]["workid"], "要能拿到 workid")

    def test_workid_without_name_falls_back_to_quiz_title(self):
        page_html = ('<html><body><script>'
                     'mArg = {"attachments":[{"type":"workid",'
                     '"jobid":"work-abc1234567890123456",'
                     '"property":{"workid":"w1","title":""}}]};'
                     '</script></body></html>')
        chapter = {"knowledgeid": "1", "number": "2.3", "title": "北伐战争和工农运动"}
        info = {"courseid": "1", "clazzid": "2", "cpi": "3", "enc": ""}
        tasks = parse_tasks(page_html, chapter, info)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["kind"], "work")
        self.assertIn("章节测验", tasks[0]["title"])
        self.assertIn("2.3", tasks[0]["title"])


class TestCourseList(unittest.TestCase):
    HTML = """<html><body>
      <a href="https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=267351263&clazzid=155372169&cpi=572459834&ismooc2=1&pageHeader=-1&v=2">大数据基础</a>
      <a href="https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=267351263&amp;clazzid=155372169&amp;cpi=572459834">大数据基础（置顶重复）</a>
      <a href="https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=267221456&clazzid=155087493&cpi=572459834">思想道德与法治</a>
      <a href="javascript:void(0);">不是课程</a>
    </body></html>"""

    def test_parse_list(self):
        courses = parse_course_list_html(self.HTML)
        self.assertEqual(len(courses), 2, "同一门课重复出现只留一条")
        self.assertEqual(courses[0]["title"], "大数据基础")
        self.assertEqual(courses[0]["courseid"], "267351263")
        self.assertEqual(courses[0]["cpi"], "572459834")
        self.assertEqual(courses[1]["title"], "思想道德与法治")

    def test_empty_page(self):
        self.assertEqual(parse_course_list_html(""), [])
        self.assertEqual(parse_course_list_html("<html><body>没有课程</body></html>"), [])


class TestParseChapters(unittest.TestCase):
    def setUp(self):
        self.chapters = parse_chapters(read("course_chapters.html"))

    def test_count_and_fields(self):
        self.assertEqual(len(self.chapters), 48)
        first = self.chapters[0]
        self.assertEqual(first["knowledgeid"], "1250978345")
        self.assertEqual(first["number"], "1.1")
        self.assertEqual(first["title"], "什么是大数据")
        self.assertEqual(first["unit"], "单元1 初识大数据")
        self.assertEqual(first["jobs"], 1)

    def test_units_and_state(self):
        units = {c["unit"] for c in self.chapters}
        self.assertIn("单元1 初识大数据", units)
        states = {c["state"] for c in self.chapters}
        self.assertIn("已完成", states)

    def test_all_have_knowledgeid(self):
        for c in self.chapters:
            self.assertTrue(c["knowledgeid"].isdigit())


class TestParseTasks(unittest.TestCase):
    def test_work(self):
        chapter = {"knowledgeid": "1250978407", "number": "1.3", "title": "单元测试"}
        info = parse_course_url(URL)
        tasks = parse_tasks(read("cards_work_1250978407.html"), chapter, info)
        self.assertEqual(len(tasks), 1)
        task = tasks[0]
        self.assertEqual(task["kind"], "work")
        self.assertEqual(task["workid"], "d75015ea3af14c99aeec43c1d47e5670")
        self.assertEqual(task["title"], "初识大数据")
        self.assertIn("chapterId=1250978407", task["url"])

    def test_document(self):
        chapter = {"knowledgeid": "1250978345", "number": "1.1", "title": "什么是大数据"}
        info = parse_course_url(URL)
        tasks = parse_tasks(read("cards_doc_1250978345.html"), chapter, info)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["kind"], "document")
        self.assertIn("pptx", tasks[0]["title"].lower())

    def test_empty_page(self):
        self.assertEqual(parse_tasks("<html></html>", {}, {}), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
