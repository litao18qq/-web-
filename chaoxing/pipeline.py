# -*- coding: utf-8 -*-
"""答题流水线：命令行和 Web 服务共用的核心流程。

把原来 runner 里的一大段过程抽成可回调的形式：
    log(msg, level)            —— 过程日志
    progress(percent, stage)   —— 进度
    questions(questions)       —— 题目/答案有更新（解析完、AI 答完、填完后各回调一次）

这样 Web 端可以把每一步都落到数据库里实时展示，而 CLI 只负责打印。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

from . import answer as answer_mod
from .ai import AIClient, AIError
from .extract import parse_questions, summary
from .font import make_decoder
from .models import Answer, Question

LogFn = Callable[[str, str], None]
ProgressFn = Callable[[int, str], None]
QuestionsFn = Callable[[List[Question]], None]
CancelFn = Callable[[], bool]


class Cancelled(RuntimeError):
    """用户取消。"""


@dataclass
class PipelineResult:
    mode: str = "dry"
    url: str = ""
    questions: List[Question] = field(default_factory=list)
    filled: int = 0
    saved: bool = False
    fill_results: List[Dict] = field(default_factory=list)
    chapter_states: Dict[str, str] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return len(self.questions)

    @property
    def answered(self) -> int:
        return sum(1 for q in self.questions if q.answer and (q.answer.keys or q.answer.text))


class Pipeline:
    def __init__(self, config: Dict, mode: str = "dry",
                 log: Optional[LogFn] = None,
                 progress: Optional[ProgressFn] = None,
                 questions: Optional[QuestionsFn] = None,
                 cancel: Optional[CancelFn] = None):
        self.config = config
        self.mode = mode
        self._log = log or (lambda message, level="info": None)
        self._progress = progress or (lambda percent, stage: None)
        self._questions_cb = questions or (lambda items: None)
        self._cancel = cancel or (lambda: False)
        self._session = None
        self.kept_session = None      # 跑完后保留打开的浏览器会话
        self._cancelled = False
        self._video_frame = None      # 视频模式下当前播放的 frame
        self._video_paused = False    # 网页上点了「暂停」
        self._username = ""
        self._password = ""
        self.result = PipelineResult(mode=mode)

    # -- 工具 ------------------------------------------------------------
    def log(self, message: str, level: str = "info") -> None:
        self._log(message, level)

    def stage(self, percent: int, name: str) -> None:
        self._progress(percent, name)
        self._log("[%d%%] %s" % (percent, name))

    def check(self) -> None:
        if self._cancel():
            self._cancelled = True
            raise Cancelled("任务已被取消")

    def _notify(self) -> None:
        self._questions_cb(self.result.questions)

    # -- 主流程 ----------------------------------------------------------
    def run(self, url: str = "", username: str = "", password: str = "") -> PipelineResult:
        from .page import CxSession, LoginError, PageError  # 延迟导入，方便离线测试

        cfg = self.config
        run_cfg = cfg.get("run", {})
        font_cfg = cfg.get("font", {})
        url = url or cfg.get("course_url", "")
        username = username or cfg.get("account", {}).get("username", "")
        password = password or cfg.get("account", {}).get("password", "")
        if not url:
            raise PageError("没有提供要答题的页面地址")

        self.result.url = url
        self.stage(3, "启动浏览器")
        self.check()
        self._session = CxSession(cfg.get("browser", {}), verbose=False)
        self._session._log = self.log  # 让浏览器层也走同一套日志

        try:
            self.stage(8, "打开页面")
            wait = float(run_cfg.get("wait_after_open", 6))
            # 章节地址里的 enc 会过期：优先从课程目录（toOld）点进去，系统会自己带新 enc
            from .course import is_chapter_url, open_chapter
            opened = False
            if is_chapter_url(url):
                opened = open_chapter(self._session, url, username, password, wait=wait)
                if opened:
                    self.log("已从课程目录进入章节（自动使用有效 enc）")
                else:
                    self.log("从课程目录进入失败，直接用原地址打开", "warning")
            if not opened:
                self._session.open(url, wait=wait)
            self.log("当前地址: %s" % self._session.url)
            self.check()

            self.stage(18, "检查登录状态")
            logged_in = self._session.ensure_login(username, password)
            if logged_in:
                self.log("登录成功")
            self.check()
            if "passport" in self._session.url:
                self._session.open(url, wait=wait)

            if run_cfg.get("stop_after_login"):
                self.stage(100, "登录完成（仅登录模式）")
                return self.result

            if self.mode == "video":
                return self._run_video()

            self.stage(30, "定位作业页面")
            self._answer_current_work(stage=30)
            self.stage(100, "完成")
            return self.result
        finally:
            self._release()

    # -- 答题（普通模式与视频里的章节测验共用）----------------------------
    def _answer_current_work(self, stage: int = 30, frame=None, required: bool = True) -> int:
        """定位作业/测验 → 抽题 → （按模式）作答并填写，返回本题数。"""
        from .page import PageError

        run_cfg = self.config.get("run", {})
        font_cfg = self.config.get("font", {})
        if frame is None:
            try:
                frame = self._session.find_work_frame(timeout=10)
            except PageError:
                # 章节页默认可能停在视频任务点：自动切到章节测验页签再找
                tabs = self._session.quiz_tabs() if hasattr(self._session, "quiz_tabs") else []
                if not tabs:
                    raise
                self.log("这一节默认停在别的任务点，切到：%s" % tabs[0]["text"])
                self._session.open_task_point(tabs[0]["id"])
                frame = self._session.find_work_frame()
            self.log("已找到作业 frame: %s" % (frame.url or "")[:120])
        if self._session.work_finished(frame):
            self.log("这个测验/作业已经完成，跳过")
            return 0
        wait_ready = getattr(self._session, "wait_questions_ready", None)
        if callable(wait_ready):
            count = wait_ready(frame)
            if count:
                self.log("题目已加载：%d 个题块" % count)
        self.check()

        self.stage(min(98, stage + 8), "读取字体")
        style_css = self._session.read_secret_style(frame)

        self.stage(min(98, stage + 12), "构建字形库")
        if style_css:
            decoder = make_decoder(
                style_css,
                reference_font=font_cfg.get("reference_font") or None,
                cache_dir=font_cfg.get("cache_dir") or None,
                charset=font_cfg.get("charset", "common"),
                threshold=float(font_cfg.get("threshold", 0.88)),
                min_margin=float(font_cfg.get("min_margin", 0.02)),
            )
            self.log("字体解码器就绪，页面字体含 %d 个载体字，参考字体: %s" % (
                len(decoder._codepoints), os.path.basename(decoder.bank.font_path)))
        else:
            from .font import PlainDecoder
            decoder = PlainDecoder()
            self.log("这一页没有字体混淆，按原文解析")
        self.check()

        self.stage(min(98, stage + 20), "抽取题目")
        page_html = self._session.read_html(frame)
        questions = parse_questions(page_html, decoder)
        if not questions:
            if not required:
                self.log("这一页没有题目，跳过", "warning")
                return 0
            raise PageError("这一页没有解析到题目：可能不是作业/测验页面，或页面还没加载完")
        wanted = list(run_cfg.get("types") or [])
        if wanted:
            kept = [q for q in questions if q.qtype in wanted]
            dropped = [q for q in questions if q.qtype not in wanted]
            if dropped:
                self.log("按 run.types=%s 过滤掉 %d 题（%s）；要全做就把 types 留空" % (
                    ",".join(wanted), len(dropped),
                    "、".join(sorted({q.type_name for q in dropped}))), "warning")
            questions = kept
        limit = int(run_cfg.get("limit") or 0)
        if limit > 0:
            questions = questions[:limit]
        self.result.questions.extend(questions)
        self.log(summary(questions))
        self._notify()
        self.check()

        if self.mode == "dry":
            return len(questions)

        existing = self._session.current_answers(frame, questions) or {}
        if existing and all(existing.get(qid) for qid in existing):
            self.log("这个测验已经答过（%d 题都有答案），跳过" % len(questions))
            return len(questions)

        self.stage(min(98, stage + 25), "请求 AI 作答")
        client = AIClient(self.config.get("ai", {}))
        raw_answers = client.answer(questions)
        self.check()

        self.stage(min(98, stage + 45), "解析答案")
        answer_mod.apply(questions, raw_answers)
        bad = answer_mod.validate(questions)
        if bad:
            self.log("有 %d 道题的答案无法解析: %s" % (
                len(bad), ", ".join(str(q.index) for q in bad)), "warning")
        self._notify()
        self.check()

        if self.config.get("ai", {}).get("verify"):
            self.stage(min(98, stage + 50), "AI 复核答案")
            corrections = client.verify(questions)
            if corrections:
                answer_mod.apply(questions, corrections)
                fixed = [q for q in questions if q.dom_index in corrections]
                self.log("AI 复核改了 %d 题：%s" % (
                    len(fixed), "、".join("#%d" % q.index for q in fixed)))
            else:
                self.log("AI 复核通过，答案没有改动")
            self._notify()
            self.check()

        self.stage(min(98, stage + 55), "填写答案")
        fill_results = self._session.fill_answers(frame, questions)
        self.result.fill_results.extend(fill_results)
        ok = 0
        by_dom = {rec.get("dom"): rec for rec in fill_results}
        for q in questions:
            rec = by_dom.get(q.dom_index)
            if rec and rec.get("ok"):
                ok += 1
                q.fill_ok = True
            elif rec:
                q.fill_ok = False
                self.log("第 %d 题填写失败: %s" % (q.index, rec.get("msg")), "warning")
        self.result.filled += ok
        self.log("已填写 %d/%d 题" % (ok, len(questions)))
        self._notify()

        current = self._session.current_answers(frame, questions)
        if current:
            self.log("页面回读：%d/%d 题的表单值已存在" % (
                sum(1 for v in current.values() if v), len(current)))
        self.check()

        if run_cfg.get("auto_submit"):
            missing = [q for q in questions
                       if not (q.answer and (q.answer.keys or q.answer.text or q.answer.parts))]
            unfilled = [q for q in questions if not q.fill_ok]
            if missing or unfilled:
                self.log("提交前检查：%d 题没答案、%d 题没填好，先不自动提交" % (
                    len(missing), len(unfilled)), "warning")
            else:
                self.stage(min(98, stage + 62), "提交前检查通过，自动提交")
                ok = self._session.submit_work(frame)
                self.result.saved = bool(ok)
                self.log("已自动提交" if ok else "自动提交失败（没找到提交按钮或页面没变化）",
                         "success" if ok else "warning")

        if self.mode == "save":
            self.stage(min(98, stage + 65), "点击暂时保存")
            saved = self._session.save(frame)
            self.result.saved = saved
            self.log("暂时保存: %s" % ("成功" if saved else "失败（找不到 #tempsave）"),
                     "info" if saved else "warning")
            if saved:
                after = self._session.current_answers(frame, questions)
                self.log("保存后回读：%d/%d 题已有答案" % (
                    sum(1 for v in after.values() if v), len(after)))
        return len(questions)

    # -- 视频模式 --------------------------------------------------------
    def _play_video(self, timeout: float = 20.0) -> bool:
        """播放当前节的视频到结束；没有视频返回 False。"""
        from .video import DEFAULT_RATE, configure, find_video_frame, set_paused, state

        run_cfg = self.config.get("run", {})
        rate = float(run_cfg.get("video_rate") or DEFAULT_RATE)
        settle = float(run_cfg.get("video_settle") if run_cfg.get("video_settle") is not None else 3)
        # 超星已经标记完成的任务点：不用播；但也等几秒确认进度真存上了
        if self._session.video_finished():
            if settle > 0:
                self.log("视频任务点已完成，等 %.0f 秒确认进度已保存" % settle)
                time.sleep(settle)
                if not self._session.video_finished():
                    self.log("完成标记消失了，可能有进度没保存，重新播放", "warning")
                else:
                    self.log("确认已完成，跳过播放")
                    return True
            else:
                self.log("视频任务点已完成，跳过播放")
                return True
        frame = find_video_frame(self._session, timeout=timeout)
        if frame is None:
            return False
        self._video_frame = frame
        self.log("开始播放视频（静音 %.1f 倍速）" % rate)
        configure(frame, rate=rate, mute=True)
        # 已经看完的视频会停在结尾：给播放器几秒读出时长，接近结尾就直接跳过
        for _ in range(10):
            info = state(frame)
            duration = float(info.get("duration") or 0)
            current = float(info.get("current") or 0)
            if duration > 0:
                if current >= duration - 2:
                    set_paused(frame, True)
                    self.log("视频已看完（%.0f/%.0f 秒），跳过播放" % (current, duration))
                    return True
                break
            time.sleep(0.5)
        last_percent = -1
        last_current = -1.0
        stalled = 0
        while True:
            self.check()
            # 只要超星把任务点标成完成，就不用等它真的播完
            if self._session.video_finished():
                set_paused(frame, True)
                self.log("任务点已达标（超星已标记完成），停止播放")
                if settle > 0:
                    self.log("等 %.0f 秒确认超星把进度存上（避免上一节没记完成）" % settle)
                    time.sleep(settle)
                    if not self._session.video_finished():
                        self.log("完成标记又消失了，继续播放", "warning")
                        set_paused(frame, False)
                        continue
                return True
            info = state(frame)
            if not info.get("found"):
                self.log("视频元素消失了，可能页面已切换", "warning")
                return True
            if self._video_paused:
                set_paused(frame, True)
                time.sleep(1)
                continue
            if info.get("paused"):
                set_paused(frame, False)
            duration = float(info.get("duration") or 0)
            current = float(info.get("current") or 0)
            if abs(current - last_current) > 0.05:
                last_current = current
                stalled = 0
            else:
                stalled += 1
            if duration > 0:
                percent = min(100, int(current * 100 / duration))
                if percent != last_percent:
                    last_percent = percent
                    self.stage(35 + int(50 * percent / 100), "视频播放 %d%%" % percent)
                if info.get("ended") or current >= duration - 1:
                    break
            elif stalled > 30:
                # 60 秒读不到时长/进度：多半是已经看完或播放器没就绪，别死等
                self.log("读不到视频进度，先当作已播完", "warning")
                break
            time.sleep(2)
        if settle > 0:
            self.log("等 %.0f 秒让超星保存进度再继续" % settle)
            time.sleep(settle)
        self.log("视频播放完成")
        return True

    def _goto_target(self, target_url: str) -> bool:
        """跳到计划里的目标章节；相邻就点「下一节」，隔了已完成的就从课程目录跳。"""
        from .course import chapter_id_from_url, open_chapter
        from .video import next_chapter

        target_kid = chapter_id_from_url(target_url)
        if not target_kid:
            return False
        if target_kid in (self._session.url or ""):
            return True
        # 相邻的章节点「下一节」最快
        if next_chapter(self._session):
            deadline = time.time() + 8
            while time.time() < deadline:
                if target_kid in (self._session.url or ""):
                    return True
                time.sleep(0.5)
        self.log("中间有已完成的章节，直接从课程目录跳到目标节")
        return open_chapter(self._session, target_url, self._username, self._password, wait=6)

    def _open_task(self, keyword: str) -> bool:
        """按任务点名字切页签（比如「视频」「章节测验」）。"""
        for tab in self._session.task_tabs():
            if keyword in tab["text"]:
                return self._session.open_task_point(tab["id"])
        return False

    def _answer_section_quizzes(self, stage: int = 90) -> int:
        """同一节视频后面的章节测验：逐个任务点页签点进去答完。"""
        total = 0
        tabs = self._session.quiz_tabs()
        if not tabs:
            frame = self._session.wait_work_frame(timeout=1)
            if frame is None:
                self.log("这一节没有章节测验")
                return 0
            return self._answer_current_work(stage=stage, frame=frame, required=False)
        for tab in tabs:
            self.log("打开任务点：%s" % tab["text"])
            if not self._session.open_task_point(tab["id"]):
                self.log("点不开这个任务点，跳过", "warning")
                continue
            frame = self._session.wait_work_frame(timeout=15)
            if frame is None:
                self.log("没有等到题目，跳过", "warning")
                continue
            self.stage(stage, "答本节测验")
            try:
                total += self._answer_current_work(stage=stage, frame=frame, required=False)
            except Exception as exc:  # noqa: BLE001
                self.log("答题失败：%s" % (str(exc) or exc.__class__.__name__), "warning")
        return total

    def _run_video(self) -> PipelineResult:
        """视频 + 同节章节测验：按「未完成章节清单」补齐，已完成的跳过。"""
        from .page import PageError
        from .video import next_chapter

        run_cfg = self.config.get("run", {})
        limit = int(run_cfg.get("video_limit") or 0)
        if limit <= 0:
            limit = 200          # 0 = 一直刷，留个上限防止意外跑飞
        settle = float(run_cfg.get("video_settle")
                       if run_cfg.get("video_settle") is not None else 3)
        from .course import chapter_id_from_url

        start_kid = chapter_id_from_url(self.result.url or "")
        plan = [url for url in (run_cfg.get("chapter_plan") or []) if (url or "").strip()]
        if plan:
            self.log("按未完成清单刷：共 %d 节（已完成的会自动跳过）" % len(plan))

        # 以课程页实时状态为准重建清单：数据库里的 state 往往过期（比如刚刷完还没同步）
        live = getattr(self._session, "chapter_list", None) or []
        info = getattr(self._session, "course_info", None) or {}
        if live and info.get("courseid"):
            from .course import study_url
            # 手动指定的起始节：只刷它和它后面的章节
            start_index = 0
            if start_kid:
                for index, chapter in enumerate(live):
                    if chapter.get("knowledgeid") == start_kid:
                        start_index = index
                        break
                else:
                    self.log("实时目录里找不到选中的那一节，从第一节没完成的中开始", "warning")
            live_plan = []
            states = {}
            for chapter in live[start_index:]:
                kid = chapter.get("knowledgeid")
                if not kid:
                    continue
                states[kid] = (chapter.get("state") or "").strip()
                if states[kid] != "已完成":
                    live_plan.append(study_url(info, kid))
            self.result.chapter_states = states
            if start_kid and start_index < len(live):
                if (live[start_index].get("state") or "").strip() == "已完成":
                    self.log("选中的这一节已经完成，从它后面第一节没完成的中开始")
            if live_plan:
                self.log("从第 %d 节开始往后刷：还有 %d 节没完成（以课程页为准）"
                         % (start_index + 1, len(live_plan)))
                plan = live_plan
            else:
                self.log("选中的这一节及后面都已经完成")
                plan = []
        elif plan and start_kid:
            # 没有实时数据时，就按清单里选中的那一节开始
            ids = [chapter_id_from_url(url) for url in plan]
            if start_kid in ids:
                plan = plan[ids.index(start_kid):]
                self.log("从选中的那一节开始，清单剩 %d 节" % len(plan))
        if live and not plan:
            self.stage(100, "完成（选中的这一节往后都已全部完成）")
            return self.result
        sections = 0
        for index in range(max(1, limit)):
            if plan:
                if index >= len(plan):
                    self.log("清单里的 %d 节都处理完了" % len(plan))
                    break
                if not self._goto_target(plan[index]):
                    self.log("跳不到目标章节，结束", "warning")
                    break
            from .course import chapter_id_from_url
            kid = chapter_id_from_url(self._session.url or "")
            progress = self._session.chapter_progress(kid) if kid else {}
            unfinished = progress.get("unfinished")
            skipped = False
            has_video = False
            answered = 0
            if unfinished == 0:
                # 这一节任务点全做完了：视频不用看，测验也不用答
                self.log("这一节任务点全部完成，直接下一节")
                skipped = True
            else:
                # 先视频（已完成会自动跳过），再本章测验（已完成会自动跳过）
                self.stage(35, "查找视频")
                has_video = self._play_video(timeout=20 if index == 0 else 10)
                if has_video:
                    sections += 1
                answered = self._answer_section_quizzes(stage=90)
            if not has_video and not answered and not skipped:
                if index == 0 and not plan:
                    raise PageError("这一节没有视频/测验任务点")
                self.log("这一节没有可处理的任务点，继续下一节")
            if plan:
                if settle > 0:
                    self.log("等 %.0f 秒确认这一节完成状态已保存" % settle)
                    time.sleep(settle)
                continue
            self.stage(95, "自动切换下一节")
            if settle > 0:
                self.log("等 %.0f 秒再切下一节，确认上一节完成状态已保存" % settle)
                time.sleep(settle)
            if not next_chapter(self._session):
                self.log("已经是最后一节了")
                break
            self.log("已自动切到下一节")
            time.sleep(3)
        self.stage(100, "完成（视频 %d 段，答题 %d 题）" % (sections, len(self.result.questions)))
        return self.result

    def video_control(self, action: str) -> bool:
        """网页上「暂停 / 继续 / 下一节」按钮。"""
        if self.mode != "video" or self._video_frame is None:
            return False
        from .video import next_chapter, set_paused
        if action == "pause":
            self._video_paused = True
            return set_paused(self._video_frame, True)
        if action == "resume":
            self._video_paused = False
            return set_paused(self._video_frame, False)
        if action == "next":
            self._video_paused = False
            return next_chapter(self._session)
        return False

    def _release(self) -> None:
        """结束后处理浏览器：默认保留窗口，方便人工检查/手动提交。"""
        session = self._session
        self._session = None
        if session is None:
            return
        keep = bool(self.config.get("run", {}).get("keep_open", True))
        if keep and not self._cancelled:
            self.kept_session = session
            self.log("浏览器保持打开：可以直接检查题目、手动提交或改答案；"
                     "开始下一个任务或点「关闭浏览器」时才会关掉。")
            return
        session.close()

    def close_browser(self) -> None:
        """外部主动关掉保留下来的浏览器。"""
        if self.kept_session is not None:
            try:
                self.kept_session.close()
            finally:
                self.kept_session = None
