# -*- coding: utf-8 -*-
"""命令行入口：dry 看题、fill 填答案、save 填完暂存。"""
from __future__ import annotations

import argparse
import os
import sys
import traceback
from typing import List

from .ai import AIError
from .config import DEFAULTS, load_config, save_config
from .models import Question
from .pipeline import Cancelled, Pipeline


def _console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def _short(text: str, limit: int = 90) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit] + "..."


def print_questions(questions: List[Question], show_answer: bool = False) -> None:
    for q in questions:
        mark = ""
        if q.unsure:
            mark = "  [字体低置信度 %d 字]" % q.unsure
        print("[%d] %s %s%s" % (q.index, q.type_name, _short(q.stem), mark))
        for opt in q.options:
            print("      %s. %s" % (opt.label, _short(opt.text, 80)))
        if show_answer and q.answer:
            if q.answer.text:
                print("      => 答案: %s" % _short(q.answer.text, 120))
            else:
                labels = []
                for key in q.answer.keys:
                    opt = q.option_by_key(key)
                    labels.append(opt.label if opt else key)
                print("      => 答案: %s" % "".join(labels))
        print("")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="学习通作业/测验自动答题（字体反混淆 + AI 作答）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--config", default="config.json", help="配置文件路径")
    parser.add_argument("--mode", choices=["dry", "fill", "save"], default=None,
                        help="dry=只解析不填, fill=填写答案, save=填写并点暂时保存")
    parser.add_argument("--url", default=None, help="覆盖配置里的页面地址")
    parser.add_argument("--provider", default=None, help="覆盖 ai.provider（openai/mock）")
    parser.add_argument("--model", default=None, help="覆盖 ai.model")
    parser.add_argument("--types", default=None, help="只处理指定题型，如 xz,pd,jd")
    parser.add_argument("--limit", type=int, default=0, help="最多处理几道题（0=全部）")
    parser.add_argument("--login-only", action="store_true", help="只登录并打开页面，不处理题目")
    parser.add_argument("--close", action="store_true",
                        help="任务结束后关闭浏览器（默认保留窗口，方便手动检查/提交）")
    parser.add_argument("--quiet", action="store_true", help="少打印一些过程信息")
    parser.add_argument("--init", action="store_true", help="生成一份 config.json 模板后退出")
    return parser


def main(argv=None) -> int:
    _console_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.init:
        path = args.config or "config.json"
        if os.path.exists(path):
            print("%s 已存在，未覆盖。" % path)
            return 0
        save_config(DEFAULTS, path)
        print("已生成配置模板: %s ，请填写账号、AI Key 与页面地址。" % path)
        return 0

    if not os.path.exists(args.config):
        print("提示：没有找到 %s，使用默认配置。可以先运行 python 学习通.py --init" % args.config)
    config = load_config(args.config)

    if args.provider:
        config["ai"]["provider"] = args.provider
    if args.model:
        config["ai"]["model"] = args.model
    if args.types:
        config["run"]["types"] = [t.strip() for t in args.types.split(",") if t.strip()]
    if args.limit:
        config["run"]["limit"] = args.limit
    if args.close:
        config["run"]["keep_open"] = False
    if args.login_only:
        config["run"]["stop_after_login"] = True
    mode = args.mode or config.get("run", {}).get("mode") or "dry"

    print("运行模式: %s（dry=只看不填, fill=填写, save=填写并暂存）" % mode)
    print("AI: provider=%s model=%s" % (config["ai"]["provider"], config["ai"]["model"]))
    print("")

    def on_log(message, level="info"):
        print(message, flush=True)

    def on_questions(questions):
        if args.quiet:
            return
        print("")
        print_questions(questions, show_answer=any(q.answer for q in questions))
        print("-" * 70)

    pipeline = Pipeline(config, mode=mode, log=on_log, questions=on_questions)

    try:
        result = pipeline.run(url=args.url or "")
        print("")
        print("完成：%d 题，已填写 %d 题%s" % (
            result.total, result.filled, "，已保存" if result.saved else ""))
        if pipeline.kept_session is not None:
            print("浏览器窗口保持打开，可手动检查、改答案或点提交；关掉窗口即可结束。")
        return 0
    except Cancelled:
        print("已取消")
        return 130
    except AIError as exc:
        print("调用 AI 失败: %s" % exc)
        return 2
    except FileNotFoundError as exc:
        print("运行失败: %s" % exc)
        return 1
    except Exception as exc:  # noqa: BLE001
        from .page import LoginError, PageError
        if isinstance(exc, LoginError):
            print("登录失败: %s" % exc)
            return 4
        if isinstance(exc, PageError):
            print("运行失败: %s" % exc)
            return 1
        print("发生未预期的错误：")
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
