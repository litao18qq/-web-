# -*- coding: utf-8 -*-
"""抽题逻辑的离线测试：用真实抓取的作业页 HTML(已裁剪)做样本。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lxml import html as lxml_html

from chaoxing.extract import parse_questions, summary
from chaoxing.font import GlyphBank, FontDecoder, find_reference_font
from chaoxing.models import TYPE_ESSAY, TYPE_JUDGE, TYPE_SINGLE

FIXTURE = os.path.join(ROOT, "tests", "data", "work_page.html")
CACHE_DIR = os.path.join(ROOT, ".cache")

_CACHE = {}


def get_questions():
    if "questions" in _CACHE:
        return _CACHE["questions"]
    with open(FIXTURE, "r", encoding="utf-8") as fh:
        page_html = fh.read()
    doc = lxml_html.fromstring(page_html)
    style = doc.xpath('//style[@id="cxSecretStyle"]')[0]
    bank = GlyphBank(find_reference_font(), cache_dir=CACHE_DIR).ensure()
    decoder = FontDecoder.from_css(style.text or "", bank)
    questions = parse_questions(page_html, decoder)
    _CACHE["questions"] = questions
    return questions


class TestParse(unittest.TestCase):
    def test_count_and_types(self):
        questions = get_questions()
        self.assertEqual(len(questions), 13)
        types = [q.qtype for q in questions]
        self.assertEqual(types.count(TYPE_SINGLE), 5)
        self.assertEqual(types.count(TYPE_JUDGE), 5)
        self.assertEqual(types.count(TYPE_ESSAY), 3)
        self.assertIn("共 13 题", summary(questions))

    def test_stem_is_decoded(self):
        first = get_questions()[0]
        self.assertIn("人的本质不是单个人所固有的抽象物", first.stem)
        self.assertIn("社会关系的总和", first.stem)
        self.assertNotIn("【单选题】", first.stem)
        self.assertGreater(first.min_score, 0.90)
        self.assertEqual(first.unsure, 0)

    def test_options(self):
        first = get_questions()[0]
        self.assertEqual([o.label for o in first.options], ["A", "B", "C", "D"])
        self.assertEqual([o.key for o in first.options], ["A", "B", "C", "D"])
        self.assertIn("社会属性是人的本质属性", [o.text for o in first.options])
        self.assertEqual([o.index for o in first.options], [0, 1, 2, 3])

    def test_judge_uses_true_false_keys(self):
        judge = [q for q in get_questions() if q.qtype == TYPE_JUDGE][0]
        self.assertEqual([o.key for o in judge.options], ["true", "false"])
        self.assertEqual([o.text for o in judge.options], ["对", "错"])
        self.assertEqual([o.label for o in judge.options], ["A", "B"])

    def test_essay_has_qid(self):
        essay = [q for q in get_questions() if q.qtype == TYPE_ESSAY][0]
        self.assertTrue(essay.qid.isdigit())
        self.assertTrue(essay.stem.endswith("?") or essay.stem.endswith("？"))
        self.assertEqual(essay.options, [])

    def test_numbers_and_qids(self):
        questions = get_questions()
        self.assertEqual([q.index for q in questions], list(range(1, 14)))
        self.assertEqual([q.dom_index for q in questions], list(range(13)))
        for q in questions:
            self.assertTrue(q.qid.isdigit(), "题 %s 没有解析到 qid" % q.index)


if __name__ == "__main__":
    unittest.main(verbosity=2)
