# -*- coding: utf-8 -*-
"""把 AI 的自由文本回复规整成可选中的答案。"""
from __future__ import annotations

import re
from typing import List, Optional

from .models import (Answer, Question, TYPE_BLANK, TYPE_ESSAY, TYPE_JUDGE,
                     TYPE_MULTI, TYPE_SINGLE)

_LETTER_RE = re.compile(r"[A-Ha-h]")
_ANSWER_PREFIX_RE = re.compile(
    r"^(?:答案|正确答案|参考答案|应选|选项|answer)\s*[:：]?\s*", re.I)
#: 填空题常见的分隔符：分号、竖线、换行
_BLANK_SPLIT_RE = re.compile(r"[；;|\r\n]+")
#: 填空题答案前面的编号："1." "1、" "（1）" "(1)" "第1空："（数字后面紧跟数字的不算编号）
_BLANK_NUMBER_RE = re.compile(
    r"[（(]\s*\d+\s*[）)]"
    r"|第\s*[0-9一二三四五六七八九十]+\s*空\s*[:：]?"
    r"|(?<!\d)\d+\s*[.．、)）](?!\d)")


def _clean(raw: str) -> str:
    text = (raw or "").strip()
    text = text.strip("`").strip()
    text = _ANSWER_PREFIX_RE.sub("", text)
    return text.strip()


def _letters(raw: str, limit: int = 8) -> List[str]:
    """按出现顺序取出 A-H 选项字母（去重）。"""
    out: List[str] = []
    for ch in _LETTER_RE.findall(raw or ""):
        letter = ch.upper()
        if letter not in out:
            out.append(letter)
        if len(out) >= limit:
            break
    return out


def _judge_key(question: Question, raw: str) -> Optional[str]:
    """判断题：把各种写法映射到选项的 true/false。"""
    text = _clean(raw).lower()
    if not text:
        return None
    # 优先直接命中选项 key（true/false）
    for opt in question.options:
        if opt.key.lower() in ("true", "false") and text == opt.key.lower():
            return opt.key
    # 再按选项文字（对/错）匹配
    for opt in question.options:
        if opt.text and opt.text.strip() in _clean(raw):
            return opt.key
    # 按选项字母 A/B
    for opt in question.options:
        label = opt.label.strip().upper()
        if label and re.search(r"\b%s\b" % re.escape(label), _clean(raw).upper()):
            return opt.key
    # 最后按语义关键词
    cleaned = _clean(raw)
    if any(word in cleaned for word in ("对", "正确", "是", "√", "✓")):
        true_opt = next((o for o in question.options if o.key.lower() == "true"), None)
        if true_opt:
            return true_opt.key
    if any(word in cleaned for word in ("错", "错误", "否", "×", "✗")):
        false_opt = next((o for o in question.options if o.key.lower() == "false"), None)
        if false_opt:
            return false_opt.key
    tokens = set(re.findall(r"[a-z]+", text))
    if tokens & {"true", "true.", "t", "yes"}:
        true_opt = next((o for o in question.options if o.key.lower() == "true"), None)
        if true_opt:
            return true_opt.key
    if tokens & {"false", "false.", "f", "no"}:
        false_opt = next((o for o in question.options if o.key.lower() == "false"), None)
        if false_opt:
            return false_opt.key
    return None


def _blank_parts(raw: str, count: int) -> List[str]:
    """把填空题的回复拆成按空顺序的列表。

    支持 "北京；上海"、"1. 北京 2. 上海"、"（1）北京（2）上海"、多行等写法。
    """
    text = _clean(raw)
    if not text:
        return []
    parts = [p.strip() for p in _BLANK_SPLIT_RE.split(text) if p.strip()]
    if len(parts) <= 1:
        pieces = [p.strip(" ：:、，,。") for p in _BLANK_NUMBER_RE.split(text)]
        pieces = [p for p in pieces if p]
        if len(pieces) > 1:
            parts = pieces
    if not parts:
        return []
    if count > 0 and len(parts) > count:
        # 空比答案少时，多出来的答案合并到最后一个空，避免丢内容
        parts = parts[:count - 1] + ["；".join(parts[count - 1:])]
    return parts


def normalize(question: Question, raw: str) -> Answer:
    """把一段自然语言回复变成 Answer；无法解析时返回空 Answer。"""
    answer = Answer(raw=raw or "")

    if question.qtype == TYPE_ESSAY:
        text = _clean(raw)
        # 去掉整体包裹的引号
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'“”":
            text = text[1:-1]
        answer.text = text
        return answer

    if question.qtype == TYPE_BLANK:
        parts = _blank_parts(raw, len(question.blanks))
        answer.parts = parts
        answer.text = "；".join(parts)
        return answer

    if question.qtype == TYPE_JUDGE:
        key = _judge_key(question, raw)
        if key:
            answer.keys = [key]
        return answer

    if question.qtype in (TYPE_SINGLE, TYPE_MULTI):
        letters = _letters(raw)
        valid = {opt.label.strip().upper(): opt.key for opt in question.options}
        keys = [valid[l] for l in letters if l in valid]
        if question.qtype == TYPE_SINGLE and len(keys) > 1:
            keys = keys[:1]
        if question.qtype == TYPE_MULTI:
            keys = sorted(set(keys))
        answer.keys = keys
        return answer

    return answer


def apply(questions, raw_answers) -> None:
    """把 {dom_index: 原始回复} 写回 question.answer。"""
    for q in questions:
        raw = raw_answers.get(q.dom_index)
        if raw is None:
            continue
        q.answer = normalize(q, raw)


def validate(questions) -> List[Question]:
    """返回解析失败的题目，供上层提示用户。"""
    bad = []
    for q in questions:
        if q.qtype in (TYPE_SINGLE, TYPE_MULTI, TYPE_JUDGE) and not (q.answer and q.answer.keys):
            bad.append(q)
        if q.qtype == TYPE_ESSAY and not (q.answer and q.answer.text):
            bad.append(q)
        if q.qtype == TYPE_BLANK and not (q.answer and q.answer.parts):
            bad.append(q)
    return bad
