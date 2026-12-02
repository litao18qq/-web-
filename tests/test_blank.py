# -*- coding: utf-8 -*-
"""填空题的解析 / 作答 / 回填 / 落库测试（离线）。"""
import copy
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lxml import html as lxml_html

from chaoxing import answer as answer_mod
from chaoxing.ai import _mock_answers
from chaoxing.extract import parse_questions
from chaoxing.font import FontDecoder, GlyphBank, find_reference_font
from chaoxing.models import Answer, TYPE_BLANK, TYPE_ESSAY, TYPE_SINGLE
from chaoxing.page import CxSession

DATA = os.path.join(ROOT, "tests", "data")
BLANK_PAGE = os.path.join(DATA, "blank_page.html")
WORK_PAGE = os.path.join(DATA, "work_page.html")
CACHE_DIR = os.path.join(ROOT, ".cache")

_CACHE = {}


def get_decoder():
    """借用真实作业页里的内嵌字体构造 decoder（填空题样本本身是明文，不会被改）。"""
    if "decoder" in _CACHE:
        return _CACHE["decoder"]
    with open(WORK_PAGE, "r", encoding="utf-8") as fh:
        doc = lxml_html.fromstring(fh.read())
    style = doc.xpath('//style[@id="cxSecretStyle"]')[0]
    bank = GlyphBank(find_reference_font(), cache_dir=CACHE_DIR).ensure()
    _CACHE["decoder"] = FontDecoder.from_css(style.text or "", bank)
    return _CACHE["decoder"]


def get_questions():
    """每次返回一份新的题目对象，避免用例之间互相污染 answer。"""
    if "questions" not in _CACHE:
        with open(BLANK_PAGE, "r", encoding="utf-8") as fh:
            _CACHE["questions"] = parse_questions(fh.read(), get_decoder())
    return copy.deepcopy(_CACHE["questions"])


class TestParseBlanks(unittest.TestCase):
    def test_blank_questions_are_parsed(self):
        questions = get_questions()
        self.assertEqual(len(questions), 4)
        blanks = [q for q in questions if q.qtype == TYPE_BLANK]
        self.assertEqual(len(blanks), 2, "两段填空题都应该被抓到")

    def test_blank_count_placeholder_and_qid(self):
        first = get_questions()[0]
        self.assertEqual(first.qtype, TYPE_BLANK)
        self.assertEqual(first.type_name, "填空题")
        self.assertEqual(len(first.blanks), 2)
        self.assertEqual([b["label"] for b in first.blanks], ["空1", "空2"])
        self.assertEqual(first.blanks[0]["placeholder"], "第一个空")
        self.assertEqual(first.qid, "405961636", "qid 要从 answer<题号> 输入框里取")
        self.assertIn("中华人民共和国的首都是", first.stem)

    def test_blank_without_type_attribute(self):
        second = get_questions()[1]
        self.assertEqual(second.qtype, TYPE_BLANK)
        self.assertEqual(len(second.blanks), 1)
        self.assertEqual(second.qid, "405961637")

    def test_choice_and_essay_not_treated_as_blank(self):
        questions = get_questions()
        choice = questions[2]
        self.assertEqual(choice.qtype, TYPE_SINGLE)
        self.assertEqual(choice.blanks, [])
        self.assertEqual([o.key for o in choice.options], ["A", "B"])

        essay = questions[3]
        self.assertEqual(essay.qtype, TYPE_ESSAY)
        self.assertEqual(essay.blanks, [], "简答题的 textarea 不能算填空")


class TestBlankAnswer(unittest.TestCase):
    def test_split_with_semicolon(self):
        q = get_questions()[0]
        answer = answer_mod.normalize(q, "北京；上海")
        self.assertEqual(answer.parts, ["北京", "上海"])
        self.assertEqual(answer.text, "北京；上海")

    def test_split_with_numbering(self):
        q = get_questions()[0]
        for raw in ("1. 北京 2. 上海", "（1）北京（2）上海", "答案：北京;上海"):
            with self.subTest(raw=raw):
                self.assertEqual(answer_mod.normalize(q, raw).parts, ["北京", "上海"])

    def test_single_blank_keeps_text(self):
        q = get_questions()[1]
        self.assertEqual(answer_mod.normalize(q, "H2O").parts, ["H2O"])

    def test_validate_flags_missing_blank_answer(self):
        questions = get_questions()
        bad = [q.index for q in answer_mod.validate(questions)]
        self.assertEqual(bad, [1, 2, 3, 4])
        questions[0].answer = answer_mod.normalize(questions[0], "北京；上海")
        self.assertNotIn(1, [q.index for q in answer_mod.validate(questions)])

    def test_mock_answers_cover_every_blank(self):
        mock = _mock_answers(get_questions())
        self.assertEqual(len(mock[0].split("；")), 2)
        self.assertEqual(len(mock[1].split("；")), 1)


class TestFillPayload(unittest.TestCase):
    def build_session(self, captured):
        session = object.__new__(CxSession)  # 不启动浏览器

        def fake_apply(frame, payload):
            captured.extend(payload)
            return [{"dom": item["dom"], "ok": True} for item in payload]

        session._apply_payload = fake_apply
        return session

    def test_blank_questions_send_blanks_payload(self):
        questions = get_questions()
        questions[0].answer = answer_mod.normalize(questions[0], "北京；上海")
        questions[1].answer = answer_mod.normalize(questions[1], "H2O")
        captured = []
        rows = self.build_session(captured).fill_answers(None, questions)

        self.assertEqual(captured[0]["blanks"], ["北京", "上海"])
        self.assertNotIn("text", captured[0])
        self.assertEqual(captured[1]["blanks"], ["H2O"])
        self.assertTrue(all(row["ok"] for row in rows))

    def test_choice_and_essay_payload_unchanged(self):
        questions = get_questions()
        questions[2].answer = Answer(keys=["B"])
        questions[3].answer = Answer(text="我的学习方法")
        captured = []
        self.build_session(captured).fill_answers(None, questions)

        self.assertEqual(captured[0], {"dom": 2, "qid": "405961639", "want": [1]})
        self.assertEqual(captured[1], {"dom": 3, "qid": "405961640", "text": "我的学习方法"})

    def test_fill_js_is_valid(self):
        """生成的 JS 至少要通过语法检查（没装 node 就跳过）。"""
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node，跳过 JS 语法检查")
        questions = get_questions()
        questions[0].answer = answer_mod.normalize(questions[0], "北京；上海")
        scripts = []

        def fake_run_js(frame, script, retries=3, delay=1.0):
            scripts.append(script)
            return []

        session = object.__new__(CxSession)
        session._run_js = fake_run_js
        session.fill_answers(None, questions)
        for script in scripts:
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                             encoding="utf-8") as fh:
                fh.write(script)
                path = fh.name
            try:
                result = subprocess.run([node, "--check", path],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            finally:
                os.remove(path)


def run_pipeline(extra_run=None):
    """用假浏览器跑一遍 fill 流水线，返回 (result, logs, 回填时的题目)。"""
    from unittest import mock as mock_mod

    import chaoxing.page as page_mod
    from chaoxing.pipeline import Pipeline

    with open(BLANK_PAGE, "r", encoding="utf-8") as fh:
        page_html = fh.read()
    with open(WORK_PAGE, "r", encoding="utf-8") as fh:
        style_html = lxml_html.fromstring(fh.read()).xpath(
            '//style[@id="cxSecretStyle"]')[0].text or ""
    captured = {}

    class FakeFrame:
        url = "https://mooc1.chaoxing.com/mooc-ans/work/doHomeWorkNew?workId=1"

    class FakeSession:
        def __init__(self, browser_cfg, verbose=True):
            self._log = lambda *a, **k: None
            self.url = "https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1"

        def open(self, url, wait=3.0):
            self.url = url

        def ensure_login(self, username, password, timeout=40):
            return True

        def find_work_frame(self, timeout=30):
            return FakeFrame()

        def wait_questions_ready(self, frame, timeout=8.0, settle=1.2):
            return 4

        def work_finished(self, frame):
            return False

        def read_secret_style(self, frame):
            return style_html

        def read_html(self, frame):
            return page_html

        def fill_answers(self, frame, questions):
            captured["questions"] = questions
            return [{"dom": q.dom_index, "ok": True, "msg": "blanks"}
                    for q in questions if q.answer]

        def current_answers(self, frame, questions):
            return {}

        def save(self, frame):
            return True

        def close(self):
            pass

    run_cfg = {"keep_open": False, "wait_after_open": 0}
    run_cfg.update(extra_run or {})
    config = {
        "course_url": "https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=1",
        "account": {"username": "u", "password": "p"},
        "ai": {"provider": "mock"},
        "font": {"cache_dir": CACHE_DIR},
        "run": run_cfg,
    }
    logs = []
    with mock_mod.patch.object(page_mod, "CxSession", FakeSession):
        result = Pipeline(config, mode="fill",
                          log=lambda message, level="info": logs.append((level, message))).run()
    return result, logs, captured.get("questions", [])


class TestPipelineFill(unittest.TestCase):
    """整条流水线：抽到填空题 -> mock AI 作答 -> 回填 -> 计数正确。"""

    def test_pipeline_counts_blank_questions(self):
        result, _logs, questions = run_pipeline()

        self.assertEqual(result.total, 4)
        self.assertEqual(result.answered, 4)
        self.assertEqual(result.filled, 4)
        blanks = [q for q in questions if q.qtype == TYPE_BLANK]
        self.assertEqual(len(blanks), 2)
        for q in blanks:
            self.assertTrue(q.answer and q.answer.parts, "填空题要有按空的答案")
            self.assertEqual(len(q.answer.parts), len(q.blanks))

    def test_default_types_do_not_drop_blank(self):
        """默认 types 为空＝全题型；填空题不能被过滤掉。"""
        from chaoxing.config import DEFAULTS

        self.assertEqual(list(DEFAULTS["run"]["types"]), [])
        result, _logs, _q = run_pipeline()
        self.assertEqual(result.total, 4, "默认不应该过滤任何题型")

    def test_explicit_types_filter_warns(self):
        """显式配了 types 且不含 tk 时会丢填空，但必须打警告说明原因。"""
        result, logs, _q = run_pipeline({"types": ["xz"]})
        self.assertEqual(result.total, 1)
        self.assertTrue(any("过滤掉" in message for _level, message in logs),
                        "过滤掉题型时要打日志，否则很容易误以为没抓到")


class TestBlankStorage(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="cx-blank-")
        self.db_path = os.path.join(self.tmpdir, "test.db")

    def tearDown(self):
        try:
            os.remove(self.db_path)
            os.rmdir(self.tmpdir)
        except OSError:
            pass

    def test_roundtrip_and_render(self):
        from webapp import create_app

        questions = get_questions()
        questions[0].answer = answer_mod.normalize(questions[0], "北京；上海")
        questions[0].fill_ok = True

        app = create_app(self.db_path, start_worker=False)
        app.config["TESTING"] = True
        db = app.extensions["cx_db"]
        account_id = db.add_account("u", "p")
        task_id = db.create_task(account_id, "https://a.b/c", "fill")
        db.replace_questions(task_id, questions)

        row = db.get_questions(task_id)[0]
        self.assertEqual(len(json.loads(row["blanks"])), 2)
        self.assertEqual(row["answer_text"], "北京；上海")

        body = app.test_client().get("/tasks/%d" % task_id).get_data(as_text=True)
        self.assertIn("共 2 个空", body)
        self.assertIn("空1", body)
        self.assertIn("北京；上海", body)
        self.assertIn("填空题", body)

    def test_old_database_gets_blanks_column(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "CREATE TABLE task_questions (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id INTEGER,"
            " dom_index INTEGER, idx INTEGER, qtype TEXT, type_name TEXT, stem TEXT, options TEXT,"
            " answer TEXT, answer_text TEXT, unsure INTEGER DEFAULT 0, min_score REAL DEFAULT 1.0,"
            " filled INTEGER)")
        conn.commit()
        conn.close()

        from webapp.db import Database

        db = Database(self.db_path)
        columns = [row["name"] for row in db.query("PRAGMA table_info(task_questions)")]
        self.assertIn("blanks", columns, "老库要自动补上 blanks 列")
        db.execute("INSERT INTO task_questions(task_id, blanks) VALUES(1, '[]')")
        self.assertEqual(len(db.get_questions(1)), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
