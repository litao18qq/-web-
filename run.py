# -*- coding: utf-8 -*-
"""学习通（超星）自动答题 —— 启动入口。

直接运行（不带参数）启动【网页版】，并自动用默认浏览器打开「设置页」：

    python run.py                      # 网页版 + 自动打开设置页
    python run.py --port 8000          # 指定端口
    python run.py --no-browser         # 只起服务，不自动开浏览器

带命令行参数时走【命令行模式】（同一套核心代码，不会打开网页）：

    python run.py --mode dry           # 只解析题目并打印（默认，不改页面）
    python run.py --mode fill          # 调用 AI 并把答案填进页面（不保存）
    python run.py --mode save          # 填完后点击"暂时保存"
    python run.py --init               # 生成 config.json 模板

流程：打开章节页 -> 登录 -> 定位作业 iframe -> 还原字体乱码 -> 抽题
-> 请求 AI -> 把答案写回页面。

代码结构见 chaoxing/ 包：pipeline(流水线) / font(字体解码) / extract(抽题)
/ ai(AI 客户端) / answer(答案解析) / page(浏览器)；Web 服务在 webapp/ 包里。
"""
import sys

#: 这些参数只属于命令行模式；出现任意一个就走命令行，否则启动网页版
CLI_FLAGS = {
    "--config", "--mode", "--url", "--provider", "--model",
    "--types", "--limit", "--login-only", "--close", "--quiet", "--init",
}


def _strip(argv, names):
    """去掉入口自己用的开关，剩下的参数原样交给真正的入口。"""
    return [item for item in argv if item not in names]


def _has_cli_flag(argv) -> bool:
    """是否带了命令行模式专用的参数（--mode / --url / --init …）。"""
    return any(item.split("=", 1)[0] in CLI_FLAGS for item in argv)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    if "--web" in argv and _has_cli_flag(argv):
        print("--web 是启动网页版的开关，不能和 --mode / --url / --init 这些命令行参数一起用")
        return 2

    if "--cli" in argv or _has_cli_flag(argv):
        from chaoxing.runner import main as cli_main
        return cli_main(_strip(argv, ("--cli",)))

    # 网页版：--web 只是显式开关，其余参数（--port/--host/--db/--debug/--no-browser）交给 run_web
    argv = _strip(argv, ("--web",))
    try:
        from run_web import main as run_web_main
    except ImportError as exc:  # 缺 Flask 等依赖时给一条能看懂的提示
        print("启动网页版失败：%s" % exc)
        print("网页版需要 Flask 等依赖，先执行：pip install -r requirements.txt")
        print("只想用命令行的话：python run.py --mode dry")
        return 1
    return run_web_main(argv)


if __name__ == "__main__":
    sys.exit(main())
