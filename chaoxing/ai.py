# -*- coding: utf-8 -*-
"""AI 客户端：把题目丢给大模型，要回结构化的答案。

支持任何 OpenAI 兼容接口（DeepSeek / 通义 / 智谱 / vLLM / Ollama 等），
另外内置 ``mock`` provider，方便在没有 API Key 时跑通整条流程。
"""
from __future__ import annotations

import json
import re
import time
from typing import Dict, List, Optional

import requests

from .models import (Question, TYPE_BLANK, TYPE_ESSAY, TYPE_JUDGE, TYPE_MULTI,
                     TYPE_SINGLE)

SYSTEM_PROMPT = (
    "你是一个严谨的课程助教。用户会给出若干道中国高校思想政治/通识类课程的客观题、填空题与简答题，"
    "你必须直接给出答案，不要解释推理过程。\n"
    "输出必须是 JSON，格式为：\n"
    '{"answers": [{"id": 1, "answer": "C"}, {"id": 2, "answer": "AB"}, '
    '{"id": 3, "answer": "对"}, {"id": 4, "answer": "北京；上海"}, '
    '{"id": 5, "answer": "简答题的作答文字"}]}\n'
    "规则：\n"
    '1. id 必须是题目开头方括号里的编号，且每道题都要给出答案；\n'
    '2. 单选题只给一个选项字母，多选题给出全部正确字母（如 "AC"）；\n'
    '3. 判断题只回答 "对" 或 "错"；\n'
    "4. 填空题按空的顺序作答，多个空之间用中文分号「；」分隔，只写答案内容，"
    "不要写「第1空」这类编号；\n"
    "5. 简答题用中文给出 100~200 字的完整作答，不要分点编号以外的多余说明；\n"
    "6. 只输出 JSON，不要 markdown 代码块，不要任何额外文字。"
)


VERIFY_PROMPT = (
    "你是答案复核员。用户会给出题目和一份待提交的答案，请逐题检查。\n"
    "只输出需要修改的题目，格式 JSON：\n"
    '{"answers": [{"id": 1, "answer": "C"}]}\n'
    "如果全部正确，输出 {\"answers\": []}。不要解释。"
)


def build_verify_prompt(questions: List[Question]) -> str:
    lines = ["下面是题目和当前答案，请复核：", ""]
    for q in questions:
        lines.append(q.prompt_text())
        lines.append("当前答案：%s" % (q.answer_text() or "（空）"))
        lines.append("")
    return "\n".join(lines).strip()


class AIError(RuntimeError):
    pass


def build_user_prompt(questions: List[Question]) -> str:
    lines = ["下面是试题，请按 system 要求返回 JSON：", ""]
    for q in questions:
        lines.append(q.prompt_text())
        lines.append("")
    return "\n".join(lines).strip()


def build_payload(questions: List[Question], model: str, temperature: float) -> dict:
    return {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(questions)},
        ],
    }


_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def extract_json(text: str) -> dict:
    """从模型回复里挖出第一个 JSON 对象，容忍代码块/前后废话。"""
    if not text:
        raise AIError("模型没有返回内容")
    candidates = []
    fence = _CODE_FENCE_RE.search(text)
    if fence:
        candidates.append(fence.group(1))
    candidates.append(text)
    start = text.find("{")
    if start >= 0:
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    candidates.append(text[start:i + 1])
                    break
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except Exception:
            continue
        if isinstance(data, dict):
            return data
    raise AIError("无法从模型回复中解析 JSON: %s" % text[:200])


def parse_answers(data: dict, questions: List[Question]) -> Dict[int, str]:
    """把 {"answers":[{"id":1,"answer":"C"}]} 映射成 {dom_index: "C"}。"""
    by_number = {q.index: q for q in questions}
    by_order = {i + 1: q for i, q in enumerate(questions)}

    items = data.get("answers")
    if items is None:
        # 容忍 {"1": "C", "2": "AB"} 这种简写
        items = [{"id": k, "answer": v} for k, v in data.items() if str(k).isdigit()]
    if not isinstance(items, list):
        raise AIError("JSON 里缺少 answers 列表")

    result: Dict[int, str] = {}
    for pos, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        raw_id = item.get("id", item.get("index", item.get("qid")))
        question: Optional[Question] = None
        if raw_id is not None:
            try:
                num = int(str(raw_id).strip())
            except ValueError:
                num = None
            if num is not None:
                question = by_number.get(num) or by_order.get(num)
        if question is None and pos < len(questions):
            question = questions[pos]
        if question is None:
            continue
        value = item.get("answer", item.get("answers", item.get("value", "")))
        if isinstance(value, (list, tuple)):
            value = "".join(str(v) for v in value)
        result[question.dom_index] = str(value).strip()
    return result


def _mock_answers(questions: List[Question]) -> Dict[int, str]:
    """离线占位答案，用于验证流程（不要拿它当真实答案）。"""
    out: Dict[int, str] = {}
    for q in questions:
        if q.qtype == TYPE_SINGLE:
            out[q.dom_index] = q.options[0].label if q.options else "A"
        elif q.qtype == TYPE_MULTI:
            out[q.dom_index] = "".join(o.label for o in q.options[:2]) or "AB"
        elif q.qtype == TYPE_JUDGE:
            out[q.dom_index] = "对"
        elif q.qtype == TYPE_BLANK:
            count = len(q.blanks) or 1
            out[q.dom_index] = "；".join("（mock）空%d" % i for i in range(1, count + 1))
        elif q.qtype == TYPE_ESSAY:
            out[q.dom_index] = "（mock）这里会是一段由模型生成的中文简答内容。"
    return out


class AIClient:
    def __init__(self, config: dict):
        self.provider = (config.get("provider") or "openai").lower()
        self.base_url = (config.get("base_url") or "https://api.deepseek.com/v1").rstrip("/")
        self.api_key = config.get("api_key") or ""
        self.model = config.get("model") or "deepseek-chat"
        self.temperature = float(config.get("temperature", 0.2))
        self.timeout = float(config.get("timeout", 90))
        self.retries = int(config.get("retries", 2))

    @property
    def endpoint(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return self.base_url + "/chat/completions"

    def _chat(self, system_prompt: str, user_prompt: str) -> dict:
        if not self.api_key:
            raise AIError(
                "没有配置 API Key。请在 config.json 的 ai.api_key 里填写，"
                "或设置环境变量 CX_AI_API_KEY；也可以先用 --provider mock 跑通流程。"
            )
        payload = {
            "model": self.model,
            "temperature": self.temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer %s" % self.api_key,
        }
        last_error = None
        for attempt in range(self.retries + 1):
            try:
                resp = requests.post(self.endpoint, headers=headers, json=payload,
                                     timeout=self.timeout)
            except requests.RequestException as exc:
                last_error = AIError("请求 AI 接口失败: %s" % exc)
                time.sleep(1.5 * (attempt + 1))
                continue
            if resp.status_code != 200:
                last_error = AIError("AI 接口返回 %s: %s" % (resp.status_code, resp.text[:300]))
                if resp.status_code in (401, 403):
                    break
                time.sleep(1.5 * (attempt + 1))
                continue
            try:
                body = resp.json()
                content = body["choices"][0]["message"]["content"]
            except Exception as exc:
                last_error = AIError("AI 返回格式异常: %s" % exc)
                break
            return extract_json(content)
        raise last_error or AIError("调用 AI 失败")

    def answer(self, questions: List[Question]) -> Dict[int, str]:
        if not questions:
            return {}
        if self.provider == "mock":
            return _mock_answers(questions)
        data = self._chat(SYSTEM_PROMPT, build_user_prompt(questions))
        return parse_answers(data, questions)

    def verify(self, questions: List[Question]) -> Dict[int, str]:
        """复核已给出的答案，只返回需要修改的题目（全对返回空）。"""
        if not questions or self.provider == "mock":
            return {}
        data = self._chat(VERIFY_PROMPT, build_verify_prompt(questions))
        return parse_answers(data, questions)
