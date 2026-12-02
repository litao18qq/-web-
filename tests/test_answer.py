# -*- coding: utf-8 -*-
"""答案规整 / AI 回复解析的单元测试（不需要网络）。"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from chaoxing import answer as answer_mod
from chaoxing.ai import AIClient, AIError, extract_json, parse_answers, build_user_prompt
from chaoxing.models import (Option, Question, TYPE_ESSAY, TYPE_JUDGE,
                             TYPE_MULTI, TYPE_SINGLE)


def single_question():
    return Question(dom_index=0, index=1, qid="1", qtype=TYPE_SINGLE, stem="题干", options=[
        Option("A", "A", "甲", 0), Option("B", "B", "乙", 1), Option("C", "C", "丙", 2),
    ])


def multi_question():
    return Question(dom_index=1, index=2, qid="2", qtype=TYPE_MULTI, stem="题干", options=[
        Option("A", "A", "甲", 0), Option("B", "B", "乙", 1),
        Option("C", "C", "丙", 2), Option("D", "D", "丁", 3),
    ])


def judge_question():
    return Question(dom_index=2, index=3, qid="3", qtype=TYPE_JUDGE, stem="题干", options=[
        Option("true", "A", "对", 0), Option("false", "B", "错", 1),
    ])


def essay_question():
    return Question(dom_index=3, index=4, qid="4", qtype=TYPE_ESSAY, stem="题干")


class TestNormalize(unittest.TestCase):
    def test_single(self):
        q = single_question()
        for raw, expect in [("C", ["C"]), ("答案：B", ["B"]), ("选 A 吧", ["A"]),
                            ("（C）", ["C"]), ("AC", ["A"])]:
            self.assertEqual(answer_mod.normalize(q, raw).keys, expect, raw)

    def test_multi(self):
        q = multi_question()
        self.assertEqual(answer_mod.normalize(q, "AC").keys, ["A", "C"])
        self.assertEqual(answer_mod.normalize(q, "C、A、D").keys, ["A", "C", "D"])
        self.assertEqual(answer_mod.normalize(q, "ABD").keys, ["A", "B", "D"])

    def test_judge(self):
        q = judge_question()
        for raw in ["对", "正确", "√", "T", "true", "A", "是的"]:
            self.assertEqual(answer_mod.normalize(q, raw).keys, ["true"], raw)
        for raw in ["错", "错误", "×", "F", "false", "B"]:
            self.assertEqual(answer_mod.normalize(q, raw).keys, ["false"], raw)

    def test_essay(self):
        q = essay_question()
        ans = answer_mod.normalize(q, "答案：人生目的决定人生道路。")
        self.assertEqual(ans.text, "人生目的决定人生道路。")

    def test_unparsable(self):
        q = single_question()
        self.assertEqual(answer_mod.normalize(q, "我不知道").keys, [])
        self.assertIn(q, answer_mod.validate([q]))


class TestAIResponse(unittest.TestCase):
    def test_build_prompt_contains_stem(self):
        text = build_user_prompt([single_question()])
        self.assertIn("[1]", text)
        self.assertIn("A. 甲", text)
        self.assertIn("单选题", text)

    def test_extract_json_from_fence(self):
        payload = extract_json('好的：\n```json\n{"answers": [{"id": 1, "answer": "B"}]}\n```')
        self.assertEqual(payload["answers"][0]["answer"], "B")

    def test_extract_json_bad(self):
        with self.assertRaises(AIError):
            extract_json("模型今天不想干活")

    def test_parse_answers_by_id_and_order(self):
        questions = [single_question(), multi_question()]
        payload = {"answers": [{"id": 2, "answer": "BD"}, {"id": 1, "answer": "A"}]}
        result = parse_answers(payload, questions)
        self.assertEqual(result[0], "A")
        self.assertEqual(result[1], "BD")

    def test_mock_provider(self):
        questions = [single_question(), multi_question(), judge_question(), essay_question()]
        client = AIClient({"provider": "mock"})
        raw = client.answer(questions)
        answer_mod.apply(questions, raw)
        self.assertTrue(questions[0].answer.keys)
        self.assertEqual(len(questions[1].answer.keys), 2)
        self.assertEqual(questions[2].answer.keys, ["true"])
        self.assertTrue(questions[3].answer.text)
        self.assertEqual(answer_mod.validate(questions), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
