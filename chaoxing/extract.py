# -*- coding: utf-8 -*-
"""从超星答题页 HTML 里抽取题目。

只依赖 lxml，不依赖浏览器，方便离线测试：

    >>> from chaoxing.extract import parse_questions
    >>> questions = parse_questions(html, decoder)
"""
from __future__ import annotations

import re
from typing import Dict, List

from lxml import html as lxml_html

from .font import FontDecoder
from .models import (Option, Question, TYPE_BLANK, TYPE_BY_DATA, TYPE_BY_LABEL,
                     TYPE_ESSAY, TYPE_JUDGE, TYPE_MULTI, TYPE_SINGLE)

#: 题块选择器（class 里包含 TiMu 的 div）
BLOCK_XPATH = '//*[contains(concat(" ", normalize-space(@class), " "), " TiMu ")]'
OPTION_XPATH = './/ul[contains(@class,"Zy_ulTop")]/li'
TYPE_LABEL_XPATH = './/span[contains(@class,"newZy_TItle")]'
STEM_XPATH = './/div[contains(@class,"fontLabel")]'
OPTION_TEXT_XPATH = './/a[contains(@class,"after")]'
OPTION_KEY_XPATH = './/span[contains(@class,"num_option")]'
#: 填空题的输入框（超星各版本有的写 type=text，有的干脆不写 type）
BLANK_INPUT_XPATH = './/input | .//textarea'

_QID_FROM_TEXTAREA = re.compile(r"answer(\d+)")
#: 这些 input 不是填空框：隐藏域、单选/多选、按钮等
_IGNORED_INPUT_TYPES = {"hidden", "radio", "checkbox", "submit", "button", "reset", "file", "image"}
#: 这些 id/name 是题型标记或编辑器，也不是填空框
_IGNORED_INPUT_ID = re.compile(r"answertype|ueditor", re.I)


def _text(node) -> str:
    """取节点纯文本，压掉多余空白。"""
    if node is None:
        return ""
    raw = "".join(node.itertext())
    return re.sub(r"\s+", " ", raw).strip()


def _parse_type(block, label_text: str, has_blanks: bool = False) -> (str, str):
    """返回 (题型代码, 题型号)。"""
    label = ""
    m = re.search(r"【([^】]+)】", label_text or "")
    if m:
        label = m.group(1).strip()
    qtype = TYPE_BY_LABEL.get(label, "")
    if not qtype and label:
        # 【填空题（每题2分）】这种带后缀的写法，按包含关系再认一遍
        for name, code in TYPE_BY_LABEL.items():
            if name and name in label:
                qtype = code
                break
    data_type = TYPE_BY_DATA.get((block.get("data") or "").strip(), "")
    if not qtype:
        qtype = data_type
    if not qtype:
        # 兜底：有选项且 key 是 true/false 判为判断；有填空框判为填空；否则看选项/文本框
        keys = [k.strip() for k in (block.xpath(OPTION_XPATH + "/span/@data") or [])]
        if keys and set(keys) <= {"true", "false"}:
            qtype = TYPE_JUDGE
        elif has_blanks:
            qtype = TYPE_BLANK
        elif block.xpath('.//textarea'):
            qtype = TYPE_ESSAY
        elif keys:
            qtype = TYPE_SINGLE
    if not label:
        label = {TYPE_SINGLE: "单选题", TYPE_MULTI: "多选题", TYPE_JUDGE: "判断题",
                 TYPE_ESSAY: "简答题", TYPE_BLANK: "填空题"}.get(qtype, qtype)
    return qtype, label


def _blank_inputs(block, include_textarea: bool = True) -> list:
    """题块里所有可编辑的填空框（按页面顺序）。"""
    nodes = []
    for el in block.xpath(BLANK_INPUT_XPATH):
        tag = (el.tag or "").lower()
        if tag == "textarea" and not include_textarea:
            continue
        if tag == "input":
            input_type = (el.get("type") or "text").strip().lower()
            if input_type in _IGNORED_INPUT_TYPES:
                continue
        ident = " ".join((el.get("id") or "", el.get("name") or ""))
        if _IGNORED_INPUT_ID.search(ident):
            continue
        nodes.append(el)
    return nodes


def _parse_blanks(block) -> List[Dict]:
    """解析填空题的每个空：序号 + 提示文字（placeholder）。"""
    blanks: List[Dict] = []
    for i, el in enumerate(_blank_inputs(block)):
        placeholder = (el.get("placeholder") or el.get("data-placeholder") or "").strip()
        blanks.append({
            "index": i + 1,
            "label": "空%d" % (i + 1),
            "placeholder": placeholder,
        })
    return blanks


def _parse_options(block, decoder: FontDecoder):
    """返回 (选项列表, 最低相似度, 低置信度字符数)。"""
    options: List[Option] = []
    min_score = 1.0
    unsure = 0
    for i, li in enumerate(block.xpath(OPTION_XPATH)):
        span = li.xpath(OPTION_KEY_XPATH)
        key = (span[0].get("data") or "").strip() if span else ""
        label = _text(span[0]) if span else ""
        node = li.xpath(OPTION_TEXT_XPATH)
        raw_text = _text(node[0]) if node else _text(li)
        if not key:
            # 少数题型没有 data 属性，退回用 A/B/C 顺序
            key = chr(ord("A") + i)
        if raw_text:
            decoded = decoder.decode(raw_text)
            text = decoded.text
            min_score = min(min_score, decoded.min_score)
            unsure += len(decoded.unsure)
        else:
            text = ""
        options.append(Option(key=key, label=label or key.upper()[:1], text=text, index=i))
    return options, min_score, unsure


def _parse_stem(block, decoder: FontDecoder, type_label_el) -> (str, float, int):
    nodes = block.xpath(STEM_XPATH)
    node = nodes[0] if nodes else None
    if node is None:
        # 没有 fontLabel 时取 Zy_TItle 整体
        nodes = block.xpath('.//div[contains(@class,"Zy_TItle")]')
        node = nodes[0] if nodes else block

    pieces = []
    if node.text:
        pieces.append(node.text)
    for child in node.iterchildren():
        if type_label_el is not None and child is type_label_el:
            # 【单选题】这个标签要跳过，但它后面的文字(题干正文)是它的 tail
            if child.tail:
                pieces.append(child.tail)
            continue
        pieces.append("".join(child.itertext()))
        if child.tail:
            pieces.append(child.tail)
    raw = re.sub(r"\s+", " ", "".join(pieces)).strip()
    raw = re.sub(r"^【[^】]*】\s*", "", raw)

    decoded = decoder.decode(raw)
    return decoded.text, decoded.min_score, len(decoded.unsure)


def _parse_qid(block) -> str:
    qids = [q.strip() for q in block.xpath('.//li/@qid') if q and q.strip()]
    if qids:
        return qids[0]
    for el in block.xpath('.//textarea[@id]'):
        m = _QID_FROM_TEXTAREA.search(el.get("id") or "")
        if m:
            return m.group(1)
    # 填空题没有 li/textarea，靠输入框 id（answer{题号}_1）或隐藏域拿题号
    for el in block.xpath('.//input[starts-with(@id,"answer")]'):
        m = _QID_FROM_TEXTAREA.search(el.get("id") or "")
        if m:
            return m.group(1)
    for el in block.xpath('.//input[starts-with(@name,"answertype")]'):
        m = _QID_FROM_TEXTAREA.search("answer" + (el.get("name") or "").replace("answertype", ""))
        if m:
            return m.group(1)
    return ""


def parse_questions(html: str, decoder: FontDecoder) -> List[Question]:
    """解析整页 HTML 里的所有题目（按页面顺序）。"""
    doc = lxml_html.fromstring(html)
    blocks = doc.xpath(BLOCK_XPATH)
    questions: List[Question] = []
    for dom_index, block in enumerate(blocks):
        label_el = block.xpath(TYPE_LABEL_XPATH)
        label_el = label_el[0] if label_el else None
        label_text = _text(label_el)
        has_blanks = bool(_blank_inputs(block, include_textarea=False))
        qtype, type_label = _parse_type(block, label_text, has_blanks=has_blanks)

        stem, min_score, unsure = _parse_stem(block, decoder, label_el)
        blanks: List[Dict] = []
        if qtype == TYPE_BLANK:
            options = []
            blanks = _parse_blanks(block)
        else:
            options, opt_min, opt_unsure = _parse_options(block, decoder)
            min_score = min(min_score, opt_min)
            unsure += opt_unsure

        number_el = block.xpath('.//div[contains(@class,"Zy_TItle")]//i[1]')
        number = _text(number_el[0]) if number_el else ""
        index = int(number) if number.isdigit() else len(questions) + 1

        questions.append(Question(
            dom_index=dom_index,
            index=index,
            qid=_parse_qid(block),
            qtype=qtype,
            stem=stem,
            options=options,
            blanks=blanks,
            type_label=type_label,
            min_score=min_score,
            unsure=unsure,
        ))
    return questions


def summary(questions: List[Question]) -> str:
    """题目统计，便于日志输出。"""
    counts = {}
    for q in questions:
        counts[q.type_name] = counts.get(q.type_name, 0) + 1
    parts = ["%s %d 题" % (k, v) for k, v in sorted(counts.items())]
    low = [q.index for q in questions if q.unsure]
    text = "共 %d 题（%s）" % (len(questions), "，".join(parts) if parts else "无")
    if low:
        text += "；字体识别低置信度题目: %s" % ", ".join(str(i) for i in low)
    return text
