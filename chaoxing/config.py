# -*- coding: utf-8 -*-
"""配置加载：把 config.json 和默认值合并成一个 dict。"""
from __future__ import annotations

import copy
import json
import os
from typing import Any, Dict

DEFAULTS: Dict[str, Any] = {
    "account": {"username": "", "password": ""},
    "course_url": "",
    "browser": {
        "path": "",
        "headless": False,
        "user_data_dir": "",
        "arguments": [],
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36 Edg/120.0.0.0"
        ),
    },
    "ai": {
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "",
        "model": "deepseek-chat",
        "temperature": 0.2,
        "verify": False,          # 答题前让 AI 复核一遍答案
        "timeout": 90,
        "retries": 2,
    },
    "font": {
        "reference_font": "",
        "charset": "common",
        "threshold": 0.88,
        "min_margin": 0.02,
        "cache_dir": ".cache",
    },
    "run": {
        "mode": "dry",           # dry / fill / save
        # 只处理哪些题型；留空 = 全部（单选 xz / 多选 dx / 判断 pd / 填空 tk / 简答 jd）
        "types": [],
        "limit": 0,
        "wait_after_open": 6,
        "keep_open": True,       # 跑完后保留浏览器窗口，方便人工检查/提交
        "video_rate": 1.5,       # 视频倍速
        "video_limit": 5,        # 视频模式连续处理多少节；0 = 一直连播到没有视频/测验
        "auto_submit": False,    # 批量刷课时答完自动提交（不用手动点确定）
        "video_settle": 3,       # 任务点完成后等几秒再往下走（让超星先把进度存上）
    },
}

ENV_API_KEY = ("CX_AI_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str = "config.json") -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    if path and os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    config = _deep_merge(DEFAULTS, data)

    ai = config["ai"]
    if not ai.get("api_key"):
        for env in ENV_API_KEY:
            if os.environ.get(env):
                ai["api_key"] = os.environ[env]
                break

    browser = config["browser"]
    if browser.get("user_data_dir"):
        browser["user_data_dir"] = os.path.abspath(os.path.expanduser(browser["user_data_dir"]))

    font = config["font"]
    if font.get("reference_font"):
        font["reference_font"] = os.path.abspath(os.path.expanduser(font["reference_font"]))
    if font.get("cache_dir"):
        font["cache_dir"] = os.path.abspath(os.path.expanduser(font["cache_dir"]))

    return config


def save_config(config: Dict[str, Any], path: str = "config.json") -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(config, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
