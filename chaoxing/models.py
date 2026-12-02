# -*- coding: utf-8 -*-
"""题目/答案的数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

#: 题型代码
TYPE_SINGLE = "xz"       # 单选题
TYPE_MULTI = "dx"        # 多选题
TYPE_JUDGE = "pd"        # 判断题
TYPE_ESSAY = "jd"        # 简答题
TYPE_BLANK = "tk"        # 填空题(暂不支持自动作答)

TYPE_NAMES: Dict[str, str] = {
    TYPE_SINGLE: "单选题",
    TYPE_MULTI: "多选题",
    TYPE_JUDGE: "判断题",
    TYPE_ESSAY: "简答题",
    TYPE_BLANK: "填空题",
}

#: 超星 TiMu 上的 data 属性 -> 题型
TYPE_BY_DATA = {"0": TYPE_SINGLE, "1": TYPE_MULTI, "2": TYPE_BLANK, "3": TYPE_JUDGE, "4": TYPE_ESSAY}
#: 题干前缀【xx题】 -> 题型（超星不同版本写法不太一样，能认的都列上）
TYPE_BY_LABEL = {
    "单选题": TYPE_SINGLE, "单项选择题": TYPE_SINGLE, "单项选择": TYPE_SINGLE,
    "多选题": TYPE_MULTI, "多项选择题": TYPE_MULTI, "多项选择": TYPE_MULTI,
    "判断题": TYPE_JUDGE, "判断": TYPE_JUDGE,
    "简答题": TYPE_ESSAY, "简答": TYPE_ESSAY,
    "填空题": TYPE_BLANK, "填空": TYPE_BLANK, "填空题（多个空）": TYPE_BLANK,
}

CHOICE_TYPES = (TYPE_SINGLE, TYPE_MULTI, TYPE_JUDGE)


@dataclass
class Option:
    """一个选项。

    key   —— 超星写入答案用的值：选择题是 A/B/C/D，判断题是 true/false
    label —— 界面上显示的代号：A/B/...，判断题显示 A(对)/B(错)
    """

    key: str
    label: str
    text: str
    index: int

    def __str__(self) -> str:
        return "%s. %s" % (self.label, self.text)


@dataclass
class Answer:
    keys: List[str] = field(default_factory=list)   # 选中的 Option.key
    text: str = ""                                  # 简答题答案
    parts: List[str] = field(default_factory=list)   # 填空题：按空顺序的答案
    raw: str = ""                                   # AI 原始回复
    source: str = "ai"

    def __bool__(self) -> bool:
        return bool(self.keys) or bool(self.text) or bool(self.parts)


@dataclass
class Question:
    dom_index: int                  # 在 document.querySelectorAll('.TiMu') 里的下标
    index: int                      # 页面显示题号
    qid: str                        # 超星题目 id，如 405961635
    qtype: str                      # xz / dx / pd / jd / tk
    stem: str
    options: List[Option] = field(default_factory=list)
    #: 填空题的各个空：[{"index": 1, "label": "空1", "placeholder": "..."}]
    blanks: List[Dict] = field(default_factory=list)
    type_label: str = ""
    min_score: float = 1.0          # 题干+选项字体解码的最低相似度
    unsure: int = 0                 # 低置信度字符数
    answer: Optional[Answer] = None
    fill_ok: Optional[bool] = None  # 是否已经成功写回页面

    @property
    def type_name(self) -> str:
        return TYPE_NAMES.get(self.qtype, self.qtype)

    @property
    def is_choice(self) -> bool:
        return self.qtype in CHOICE_TYPES

    def option_by_key(self, key: str) -> Optional[Option]:
        for opt in self.options:
            if opt.key == key:
                return opt
        return None

    def option_by_label(self, label: str) -> Optional[Option]:
        label = (label or "").strip().upper()
        for opt in self.options:
            if opt.label.strip().upper() == label:
                return opt
        return None

    # -- 展示 ----------------------------------------------------------
    def prompt_text(self) -> str:
        """发给 AI 的纯文本。"""
        lines = ["[%d] (%s) %s" % (self.index, self.type_name, self.stem)]
        for opt in self.options:
            lines.append("    %s. %s" % (opt.label, opt.text))
        if self.qtype == TYPE_BLANK and self.blanks:
            lines.append("    （本题有 %d 个空，请按空顺序作答，多个空用「；」分隔）" % len(self.blanks))
        return "\n".join(lines)

    def answer_text(self) -> str:
        if not self.answer:
            return "(未作答)"
        if self.answer.text:
            return self.answer.text
        if self.answer.parts:
            return "；".join(self.answer.parts)
        return "".join(sorted(self.answer.keys))

    def __str__(self) -> str:
        return self.prompt_text()
