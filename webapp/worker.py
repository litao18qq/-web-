# -*- coding: utf-8 -*-
"""后台任务线程：串行执行答题流水线，并把过程写进数据库。"""
from __future__ import annotations

import copy
import os
import queue
import threading
import time
import traceback
from typing import Dict, Optional

from chaoxing.config import DEFAULTS
from chaoxing.course import sync_course
from chaoxing.pipeline import Cancelled, Pipeline

from .db import ROOT, Database, now

#: 浏览器是重资源，任务和课程同步互斥执行
BROWSER_LOCK = threading.Lock()


def build_chapter_plan(db: Database, course_id) -> list:
    """刷课计划：按目录顺序列出所有还没完成的章节地址（含中间空档）。"""
    if not course_id:
        return []
    return [row["url"] for row in db.unfinished_chapters(int(course_id))
            if (row["url"] or "").strip()]


def build_config(db: Database, account_row, url: str, mode: str) -> Dict:
    settings = db.get_settings()
    config = copy.deepcopy(DEFAULTS)
    config["account"] = {
        "username": account_row["username"] if account_row else "",
        "password": account_row["password"] if account_row else "",
    }
    config["course_url"] = url
    config["mode"] = mode
    config["ai"].update({
        "provider": settings.get("ai_provider") or "openai",
        "base_url": settings.get("ai_base_url") or DEFAULTS["ai"]["base_url"],
        "api_key": settings.get("ai_api_key") or "",
        "model": settings.get("ai_model") or DEFAULTS["ai"]["model"],
        "temperature": float(settings.get("ai_temperature") or DEFAULTS["ai"]["temperature"]),
        "verify": (settings.get("ai_verify") or "0") == "1",
    })
    embed_view = (settings.get("embed_view") or "0") == "1"
    headless = (settings.get("browser_headless") or "0") == "1" or embed_view
    if mode == "video" and not embed_view:
        # 没开内置预览时，刷课必须用有头浏览器（方便人工接管）
        headless = False
    config["browser"].update({
        "path": settings.get("browser_path") or "",
        "headless": headless,
    })
    config["font"]["cache_dir"] = os.path.join(ROOT, ".cache")
    config["run"]["mode"] = mode
    config["run"]["keep_open"] = (settings.get("keep_open") or "1") == "1"
    config["run"]["auto_submit"] = (settings.get("auto_submit") or "0") == "1"
    try:
        config["run"]["video_rate"] = float(settings.get("video_rate") or DEFAULTS["run"]["video_rate"])
    except ValueError:
        config["run"]["video_rate"] = DEFAULTS["run"]["video_rate"]
    try:
        config["run"]["video_limit"] = int(settings.get("video_limit") or DEFAULTS["run"]["video_limit"])
    except ValueError:
        config["run"]["video_limit"] = DEFAULTS["run"]["video_limit"]
    try:
        config["run"]["video_settle"] = float(
            settings.get("video_settle") if settings.get("video_settle") is not None else 3)
    except ValueError:
        config["run"]["video_settle"] = DEFAULTS["run"]["video_settle"]
    try:
        config["run"]["wait_after_open"] = float(settings.get("wait_after_open") or 6)
    except ValueError:
        config["run"]["wait_after_open"] = 6
    return config


class _ShotCache:
    """截图限频缓存：0.8 秒内重复请求直接复用，同一时刻只截一张。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._key = None
        self._at = 0.0
        self._data = None

    def grab(self, session):
        page = getattr(session, "page", None) if session is not None else None
        if page is None:
            return None
        key = id(session)
        with self._lock:
            if self._data and self._key == key and time.time() - self._at < 0.8:
                return self._data
            try:
                data = page.get_screenshot(as_bytes=True)
            except Exception:
                return self._data if self._key == key else None
            if isinstance(data, (bytes, bytearray)) and data:
                self._data = bytes(data)
                self._key = key
                self._at = time.time()
                return self._data
            return self._data if self._key == key else None


class ProgressWorker(threading.Thread):
    """快速刷新课程进度：只读课程页章节树，更新完成状态（不拉任务点）。"""

    daemon = True

    def __init__(self, db: Database):
        super().__init__(name="cx-progress-worker")
        self.db = db
        self.queue: "queue.Queue[int]" = queue.Queue()
        self._active = set()
        self._lock = threading.Lock()

    def submit(self, course_id: int) -> bool:
        with self._lock:
            if course_id in self._active:
                return False
            self._active.add(course_id)
        self.queue.put(course_id)
        return True

    def is_active(self, course_id: int) -> bool:
        with self._lock:
            return course_id in self._active

    def run(self) -> None:  # noqa: D401
        while True:
            course_id = self.queue.get()
            try:
                self._refresh(course_id)
            except Exception as exc:  # noqa: BLE001
                self.db.update_course(
                    course_id, message="刷新进度失败: %s" % (str(exc) or exc.__class__.__name__))
            finally:
                with self._lock:
                    self._active.discard(course_id)
                self.queue.task_done()

    def _refresh(self, course_id: int) -> None:
        course = self.db.get_course(course_id)
        if not course:
            return
        account = self.db.get_account(course["account_id"]) if course["account_id"] else None
        if not account:
            return
        from chaoxing.course import fetch_chapters_live

        config = build_config(self.db, account, course["url"], "dry")
        with BROWSER_LOCK:
            chapters = fetch_chapters_live(config, course["url"])
        if not chapters:
            self.db.update_course(course_id, message="刷新进度失败：没读到章节树")
            return
        states = {c["knowledgeid"]: (c.get("state") or "") for c in chapters
                  if c.get("knowledgeid")}
        self.db.update_chapter_states(course_id, states)
        self.db.update_course(course_id, synced_at=now(), chapters=len(chapters),
                              message="进度已刷新")


class TaskWorker(threading.Thread):
    """单线程串行执行：浏览器自动化同时跑多个容易抢资源。"""

    daemon = True

    def __init__(self, db: Database):
        super().__init__(name="cx-task-worker")
        self.db = db
        self.tasks: "queue.Queue[int]" = queue.Queue()
        self._cancel_events: Dict[int, threading.Event] = {}
        self._current: Optional[int] = None
        self._pipeline = None      # 正在跑的 Pipeline（视频控制按钮要用）
        # 跑完后保留打开的浏览器：(task_id, CxSession)
        self._live: Optional[tuple] = None
        self._shots = _ShotCache()

    # -- 对外接口 --------------------------------------------------------
    def submit(self, task_id: int) -> None:
        self._cancel_events.setdefault(task_id, threading.Event())
        self.tasks.put(task_id)

    @property
    def live_task_id(self) -> Optional[int]:
        """当前保留着浏览器窗口的任务 id（没有则为 None）。"""
        return self._live[0] if self._live else None

    def active_session(self):
        """当前有画面的浏览器：优先正在跑的任务，其次任务跑完保留的窗口。"""
        pipeline = self._pipeline
        session = getattr(pipeline, "_session", None) if pipeline is not None else None
        if session is not None:
            return self._current, session
        if self._live:
            return self._live[0], self._live[1]
        return None, None

    def screenshot(self):
        """截一张当前浏览器的图；没有浏览器/正在导航时返回 None。"""
        _task_id, session = self.active_session()
        return self._shots.grab(session)

    def close_browser(self, task_id: Optional[int] = None) -> bool:
        """关掉保留下来的浏览器；给了 task_id 就只关那个任务的。"""
        if not self._live:
            return False
        live_task, session = self._live
        if task_id is not None and live_task != task_id:
            return False
        self._live = None
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass
        if self.db.get_task(live_task):
            self.db.add_log(live_task, "浏览器窗口已关闭", "info")
        return True

    def _close_live(self, note: Optional[callable] = None) -> None:
        if not self._live:
            return
        live_task = self._live[0]
        if note is not None:
            note("先关闭上一个任务 #%d 保留的浏览器窗口" % live_task)
        self.close_browser()

    def cancel(self, task_id: int) -> bool:
        event = self._cancel_events.setdefault(task_id, threading.Event())
        event.set()
        if self._current != task_id and self.db.get_task(task_id):
            # 还在排队的任务直接标记取消
            task = self.db.get_task(task_id)
            if task and task["status"] == "queued":
                self.db.update_task(task_id, status="cancelled", stage="已取消", finished_at=now())
                return True
        return True

    def is_running(self, task_id: int) -> bool:
        return self._current == task_id

    # -- 线程主体 --------------------------------------------------------
    def run(self) -> None:  # noqa: D401
        while True:
            task_id = self.tasks.get()
            try:
                self._process(task_id)
            except Exception:  # noqa: BLE001
                self.db.add_log(task_id, "线程异常:\n%s" % traceback.format_exc(), "error")
            finally:
                self._current = None
                self.tasks.task_done()

    def _process(self, task_id: int) -> None:
        task = self.db.get_task(task_id)
        if not task:
            return
        if task["status"] == "cancelled":
            return

        self._current = task_id
        event = self._cancel_events.setdefault(task_id, threading.Event())
        account = self.db.get_account(task["account_id"]) if task["account_id"] else None
        mode = task["mode"]
        config = build_config(self.db, account, task["url"], mode)
        # 自动提交只用于「课程里建的任务 / 视频刷课」，手动贴地址的任务保持只填不交
        course_id = task["course_id"] if "course_id" in task.keys() else None
        if config["run"].get("auto_submit") and not (course_id or mode == "video"):
            config["run"]["auto_submit"] = False

        self.db.update_task(task_id, status="running", started_at=now(), percent=1,
                            stage="启动", error="")
        self._close_live(note=lambda msg: self.db.add_log(task_id, msg))
        self.db.add_log(task_id, "开始任务 #%d（模式 %s）" % (task_id, mode))
        self.db.add_log(task_id, "目标页面: %s" % task["url"])
        if account:
            self.db.add_log(task_id, "使用账号: %s" % account["username"])
        else:
            self.db.add_log(task_id, "未选择账号，将尝试用已有登录态", "warning")

        def log(message: str, level: str = "info") -> None:
            self.db.add_log(task_id, message, level)

        # 刷课按「还没完成」的章节列表走：跳着补齐前面的空档，保证整门课都完成
        if course_id and mode == "video":
            plan = build_chapter_plan(self.db, course_id)
            if plan:
                config["run"]["chapter_plan"] = plan
                log("本次要补 %d 节（按目录顺序，已完成的会跳过）" % len(plan))
            else:
                log("这门课没有未完成的章节，直接跳过", "warning")

        def progress(percent: int, stage: str) -> None:
            self.db.update_task(task_id, percent=int(percent), stage=stage)

        def questions(items) -> None:
            self.db.replace_questions(task_id, items)
            answered = sum(1 for q in items if q.answer and (q.answer.keys or q.answer.text))
            filled = sum(1 for q in items if q.fill_ok)
            self.db.update_task(task_id, total=len(items), answered=answered, filled=filled)

        pipeline = Pipeline(config, mode=mode, log=log, progress=progress,
                            questions=questions, cancel=event.is_set)
        self._pipeline = pipeline
        try:
            with BROWSER_LOCK:
                result = pipeline.run(url=task["url"])
            status = "success"
            if mode == "video":
                self.db.update_task(
                    task_id, status=status, percent=100, stage="完成", finished_at=now())
                self.db.add_log(task_id, "视频控制完成", "success")
            else:
                self.db.update_task(
                    task_id, status=status, percent=100, stage="完成",
                    total=result.total, filled=result.filled, saved=1 if result.saved else 0,
                    finished_at=now(),
                )
                self.db.add_log(task_id, "任务完成：共 %d 题，已填写 %d 题%s" % (
                    result.total, result.filled, "，已保存" if result.saved else ""), "success")
            # 刷课时已按页面实时状态走过一遍，先把进度落库（比等全量同步快）
            course_id = task["course_id"] if "course_id" in task.keys() else None
            if course_id and mode == "video" and getattr(result, "chapter_states", None):
                changed = self.db.update_chapter_states(int(course_id), result.chapter_states)
                self.db.add_log(task_id, "已按页面实时进度更新 %d 节的状态" % changed, "info")
            # 刷完一节/一批，自动重新同步课程，进度就能反映到课程页
            if course_id and self.course_sync is not None:
                self.course_sync.submit(int(course_id))
                self.db.add_log(task_id, "已排队刷新课程进度（课程 #%d）" % course_id, "info")
            if pipeline.kept_session is not None:
                self._live = (task_id, pipeline.kept_session)
                self.db.add_log(
                    task_id,
                    "浏览器窗口保持打开（任务 #%d）：可手动检查、改答案或点提交；"
                    "提交新任务或点页面上的「关闭浏览器」才会关掉。" % task_id, "success")
        except Cancelled:
            self.db.update_task(task_id, status="cancelled", stage="已取消", finished_at=now())
            self.db.add_log(task_id, "任务已取消", "warning")
        except Exception as exc:  # noqa: BLE001
            from chaoxing.page import LoginError
            message = str(exc) or exc.__class__.__name__
            self.db.update_task(task_id, status="failed", stage="失败", error=message,
                                finished_at=now())
            level = "warning" if isinstance(exc, LoginError) else "error"
            self.db.add_log(task_id, "任务失败: %s" % message, level)
            if pipeline.kept_session is not None:
                # 失败时也把窗口留着，方便手动看现场/手动登录
                self._live = (task_id, pipeline.kept_session)
                self.db.add_log(task_id, "浏览器窗口保持打开，可直接查看现场或手动登录", "warning")
        finally:
            self._pipeline = None
            self.db.update_task(task_id, percent=100)

    def video_control(self, task_id: int, action: str):
        """网页上的视频控制按钮：暂停 / 继续 / 下一节。返回 (ok, 提示)。"""
        pipeline = self._pipeline
        if pipeline is None or self._current != task_id:
            return False, "这个任务当前没在运行视频"
        ok = pipeline.video_control(action)
        tips = {"pause": "已暂停", "resume": "已继续", "next": "已切换下一节"}
        if not ok:
            return False, "操作失败：视频可能还没加载出来"
        return True, tips.get(action, "已完成")


class CourseSyncWorker(threading.Thread):
    """课程同步线程：打开课程页 -> 拉章节 -> 逐章拉任务点 -> 写库。"""

    daemon = True

    def __init__(self, db: Database):
        super().__init__(name="cx-course-worker")
        self.db = db
        self.queue: "queue.Queue[int]" = queue.Queue()
        self._session = None
        self._course_id: Optional[int] = None
        self._shots = _ShotCache()

    def active_session(self):
        """同步用的浏览器（实况页面用）。"""
        if self._session is not None:
            return self._course_id, self._session
        return None, None

    def screenshot(self):
        return self._shots.grab(self._session)

    def submit(self, course_id: int) -> None:
        self.queue.put(course_id)

    def run(self) -> None:  # noqa: D401
        while True:
            course_id = self.queue.get()
            try:
                self._sync(course_id)
            except Exception as exc:  # noqa: BLE001
                self.db.update_course(course_id, status="failed",
                                      message=str(exc) or exc.__class__.__name__)
            finally:
                self.queue.task_done()

    def _sync(self, course_id: int) -> None:
        course = self.db.get_course(course_id)
        if not course:
            return
        account = self.db.get_account(course["account_id"]) if course["account_id"] else None
        if not account:
            self.db.update_course(course_id, status="failed", message="课程没有绑定账号，请重新添加")
            return

        config = build_config(self.db, account, course["url"], "dry")
        self.db.update_course(course_id, status="syncing", message="开始同步")

        def progress(_percent: int, message: str) -> None:
            self.db.update_course(course_id, message=message)

        self._course_id = course_id

        def hold_session(session) -> None:
            self._session = session

        try:
            with BROWSER_LOCK:
                data = sync_course(config, course["url"], progress=progress,
                                   on_session=hold_session)
        finally:
            self._session = None
            self._course_id = None

        self.db.replace_course_items(course_id, data["chapters"], data["tasks"])
        self.db.update_course(
            course_id, status="ready", title=data["title"] or course["title"],
            chapters=len(data["chapters"]), tasks=len(data["tasks"]),
            synced_at=now(), message="同步完成",
        )
