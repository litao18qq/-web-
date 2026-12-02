# -*- coding: utf-8 -*-
"""启动 Web 服务（网页版）：python run_web.py [--port 8000] [--db data/app.db] [--no-browser]

启动后会自动用默认浏览器打开「设置页」：
  1. 设置页填 AI 地址/Key/模型，添加学习通账号；
  2. 首页选账号、贴要答题的页面地址、选模式，提交任务；
  3. 任务页实时看进度、题目、答案和日志。
"""
from __future__ import annotations

import argparse
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from webapp import create_app  # noqa: E402

SITE_NAME = "学习通答题台"


def _browser_host(host: str) -> str:
    """监听地址 -> 浏览器能访问的地址（0.0.0.0 / :: 这种换成 127.0.0.1）。"""
    host = (host or "").strip()
    if host in ("", "0.0.0.0", "::", "[::]"):
        return "127.0.0.1"
    return host


def site_url(host: str, port: int, path: str = "/") -> str:
    """拼出给浏览器用的地址。"""
    if not path.startswith("/"):
        path = "/" + path
    return "http://%s:%d%s" % (_browser_host(host), port, path)


def home_url(host: str, port: int) -> str:
    """首页地址：启动后默认打开任务页。"""
    return site_url(host, port, "/")


def open_browser(url: str) -> bool:
    """用系统默认浏览器打开 url；失败只提示，不影响服务。"""
    try:
        import webbrowser
        return bool(webbrowser.open_new_tab(url))
    except Exception as exc:  # noqa: BLE001
        print("[web] 自动打开浏览器失败，请手动访问 %s（%s）" % (url, exc))
        return False


def _should_open_browser(args) -> bool:
    if args.no_browser or os.environ.get("CX_NO_BROWSER"):
        return False
    # debug 模式会重载进程：父进程不打开，等子进程（WERKZEUG_RUN_MAIN）再打开
    if args.debug and not os.environ.get("WERKZEUG_RUN_MAIN"):
        return False
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="学习通答题 Web 服务（网页版）")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认只监听本机")
    parser.add_argument("--port", type=int, default=8000, help="端口")
    parser.add_argument("--db", default=None, help="SQLite 文件路径，默认 data/app.db")
    parser.add_argument("--debug", action="store_true", help="Flask 调试模式（会重载进程）")
    parser.add_argument("--no-browser", action="store_true",
                        help="启动后不自动打开浏览器（也可以设置环境变量 CX_NO_BROWSER=1）")
    args = parser.parse_args(argv)

    app = create_app(args.db)
    page_url = home_url(args.host, args.port)
    print("=" * 56)
    print("%s 已启动: %s" % (SITE_NAME, site_url(args.host, args.port)))
    print("默认打开: %s（任务页）" % page_url)
    print("=" * 56)

    if _should_open_browser(args):
        # Flask 还没开始监听，稍等一下再开浏览器，避免打开是“无法访问”
        timer = threading.Timer(1.0, open_browser, args=(page_url,))
        timer.daemon = True
        timer.start()

    try:
        app.run(host=args.host, port=args.port, debug=args.debug, threaded=True,
                use_reloader=args.debug)
    except OSError as exc:
        print("[web] 启动失败：%s" % exc)
        print("[web] 端口 %d 可能被占用，换一个：python run_web.py --port 8001" % args.port)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
