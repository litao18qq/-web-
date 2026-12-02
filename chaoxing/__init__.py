# -*- coding: utf-8 -*-
"""超星(学习通)作业自动答题工具包。

模块划分：
    font    —— 字体反混淆（把乱码还原成正常文字）
    extract —— 从页面 HTML 抽题
    ai      —— 调用大模型作答
    answer  —— 把 AI 回复规整成选项
    page    —— DrissionPage 浏览器操作
    runner  —— 命令行主流程
"""

__version__ = "1.0.0"

__all__ = ["font", "models", "extract", "answer", "ai", "page", "runner", "config"]
