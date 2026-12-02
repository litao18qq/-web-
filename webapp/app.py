# -*- coding: utf-8 -*-
"""Flask Web 服务：填 AI 配置、加账号、提任务、看进度。"""
from __future__ import annotations

import json
import os
from typing import Dict, Optional

import requests
from flask import (Flask, Response, flash, jsonify, redirect, render_template,
                   request, url_for)

from chaoxing.ai import AIClient
from chaoxing.course import (CourseError, course_page_url, fetch_my_courses,
                             parse_course_url)

from .db import DEFAULT_DB, Database
from .worker import (BROWSER_LOCK, CourseSyncWorker, ProgressWorker, TaskWorker,
                     build_config)

def _course_entries(db: Database) -> list:
    """任务页「课程刷课」用：每门已同步课程的进度、章节、当前刷课任务。"""
    entries = []
    for course in db.list_courses():
        if course["status"] != "ready":
            continue
        entries.append({
            "course": course,
            "progress": db.course_progress(course["id"]),
            "chapters": db.get_course_items(course["id"], "chapter"),
            "next_chapter": db.first_unfinished_chapter(course["id"]),
            "active_task": db.active_video_task(course["id"]),
        })
    return entries


MODES = {"dry": "抓取解析", "fill": "填写", "video": "视频控制"}


def _stale_minutes(ts: str) -> float:
    """synced_at 距现在多少分钟；解析失败就当很久没同步。"""
    try:
        from datetime import datetime
        then = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
        return (datetime.now() - then).total_seconds() / 60.0
    except Exception:
        return 1e9


def _config_course_url() -> str:
    """从 config.json 读一个默认地址，省得每次手贴。"""
    try:
        from chaoxing.config import load_config
        return (load_config(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "config.json")).get("course_url") or "")
    except Exception:
        return ""


def create_app(db_path: Optional[str] = None, start_worker: bool = True) -> Flask:
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.secret_key = os.environ.get("CX_WEB_SECRET") or os.urandom(16).hex()
    db = Database(db_path or DEFAULT_DB)
    app.extensions["cx_db"] = db

    worker = None
    course_worker = None
    progress_worker = None
    if start_worker:
        interrupted = db.reset_running_tasks()
        db.reset_running_courses()
        worker = TaskWorker(db)
        worker.start()
        course_worker = CourseSyncWorker(db)
        course_worker.start()
        worker.course_sync = course_worker   # 视频任务跑完自动刷新课程进度
        progress_worker = ProgressWorker(db)
        progress_worker.start()
        if interrupted:
            print("[web] %d 个上次未完成的任务已标记为中断" % interrupted)
    app.extensions["cx_worker"] = worker
    app.extensions["cx_course_worker"] = course_worker

    # -- 模板辅助 --------------------------------------------------------
    @app.context_processor
    def inject_globals() -> Dict:
        return {"MODES": MODES}

    @app.template_filter("json_load")
    def json_load(value):
        try:
            return json.loads(value or "[]")
        except Exception:
            return []

    @app.template_filter("mask")
    def mask_key(value: str) -> str:
        value = value or ""
        if len(value) <= 8:
            return "已填写" if value else "未填写"
        return value[:4] + "****" + value[-4:]

    # -- 页面 ------------------------------------------------------------
    @app.get("/")
    def index():
        settings = db.get_settings()
        return render_template(
            "index.html",
            tasks=db.list_tasks(50),
            accounts=db.list_accounts(),
            stats=db.stats(),
            settings=settings,
            default_url=settings.get("last_url") or _config_course_url(),
            course_entries=_course_entries(db),
            live_task_id=worker.live_task_id if worker is not None else None,
        )

    @app.post("/tasks")
    def create_task():
        account_id = request.form.get("account_id", type=int)
        url = (request.form.get("url") or "").strip()
        mode = request.form.get("mode") or "dry"
        if mode not in MODES:
            mode = "dry"
        if not url.startswith("http"):
            flash("请填写完整的页面地址（http/https 开头）", "error")
            return redirect(url_for("index"))
        if not account_id or not db.get_account(account_id):
            flash("请选择一个账号（没有的话先到「设置」里添加）", "error")
            return redirect(url_for("index"))
        task_id = db.create_task(account_id, url, mode)
        db.save_settings({"last_url": url})
        if worker is not None:
            worker.submit(task_id)
        else:
            flash("后台线程未启动，任务只入库不会执行", "error")
        return redirect(url_for("task_detail", task_id=task_id))

    @app.get("/tasks/<int:task_id>")
    def task_detail(task_id: int):
        task = db.get_task(task_id)
        if not task:
            flash("任务不存在", "error")
            return redirect(url_for("index"))
        account = db.get_account(task["account_id"]) if task["account_id"] else None
        live = worker.live_task_id if worker is not None else None
        return render_template(
            "task.html",
            task=task,
            account=account,
            questions=db.get_questions(task_id),
            counts=db.question_counts(task_id),
            logs=db.get_logs(task_id, limit=1000),
            live_task_id=live,
            browser_open=(live == task_id),
        )

    @app.post("/tasks/<int:task_id>/delete")
    def delete_task(task_id: int):
        if worker is not None:
            worker.cancel(task_id)
        db.delete_task(task_id)
        flash("任务已删除", "info")
        return redirect(url_for("index"))

    @app.post("/tasks/batch")
    def batch_tasks():
        """任务列表的批量操作：删除选中 / 取消选中。"""
        action = request.form.get("action") or "delete"
        task_ids = [int(t) for t in request.form.getlist("task_id") if str(t).isdigit()]
        if not task_ids:
            flash("没有勾选任务", "error")
            return redirect(url_for("index"))
        if action == "cancel":
            for task_id in task_ids:
                if worker is not None:
                    worker.cancel(task_id)
            flash("已取消 %d 个任务" % len(task_ids), "info")
        else:
            for task_id in task_ids:
                if worker is not None:
                    worker.cancel(task_id)
                db.delete_task(task_id)
            flash("已删除 %d 个任务" % len(task_ids), "info")
        return redirect(url_for("index"))

    # -- 设置 ------------------------------------------------------------
    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            data = {
                "ai_provider": request.form.get("ai_provider") or "openai",
                "ai_base_url": (request.form.get("ai_base_url") or "").strip(),
                "ai_model": (request.form.get("ai_model") or "").strip(),
                "ai_temperature": (request.form.get("ai_temperature") or "0.2").strip(),
                "browser_path": (request.form.get("browser_path") or "").strip(),
                "browser_headless": "1" if request.form.get("browser_headless") else "0",
                "embed_view": "1" if request.form.get("embed_view") else "0",
                "wait_after_open": (request.form.get("wait_after_open") or "6").strip(),
                "keep_open": "1" if request.form.get("keep_open") else "0",
                "video_rate": (request.form.get("video_rate") or "1.5").strip(),
                "video_limit": (request.form.get("video_limit") or "5").strip(),
                "video_settle": (request.form.get("video_settle") or "3").strip(),
                "auto_submit": "1" if request.form.get("auto_submit") else "0",
                "ai_verify": "1" if request.form.get("ai_verify") else "0",
            }
            api_key = (request.form.get("ai_api_key") or "").strip()
            if api_key:
                data["ai_api_key"] = api_key
            db.save_settings(data)
            flash("设置已保存", "success")
            return redirect(url_for("settings"))
        return render_template(
            "settings.html",
            settings=db.get_settings(),
            accounts=db.list_accounts(),
            modes=MODES,
        )

    @app.get("/me")
    def me():
        """我的：账号添加/管理单独一页。"""
        counts = {row["account_id"]: row["n"] for row in db.query(
            "SELECT account_id, COUNT(*) AS n FROM tasks GROUP BY account_id")}
        return render_template("me.html", accounts=db.list_accounts(),
                               task_counts=counts)

    @app.post("/accounts")
    def add_account():
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        note = (request.form.get("note") or "").strip()
        if not username or not password:
            flash("账号和密码都要填", "error")
            return redirect(url_for("me"))
        db.add_account(username, password, note)
        flash("账号已添加: %s" % username, "success")
        return redirect(url_for("me"))

    @app.post("/accounts/<int:account_id>/delete")
    def delete_account(account_id: int):
        db.delete_account(account_id)
        flash("账号已删除", "info")
        return redirect(url_for("me"))

    # -- JSON 接口 -------------------------------------------------------
    @app.get("/api/tasks/<int:task_id>")
    def api_task(task_id: int):
        task = db.get_task(task_id)
        if not task:
            return jsonify({"error": "not found"}), 404
        after_log = request.args.get("after_log", 0, type=int)
        logs = [
            {"id": row["id"], "ts": row["ts"], "level": row["level"], "message": row["message"]}
            for row in db.get_logs(task_id, after_log)
        ]
        counts = db.question_counts(task_id)
        return jsonify({
            "id": task["id"],
            "status": task["status"],
            "stage": task["stage"],
            "percent": task["percent"],
            "total": task["total"],
            "answered": task["answered"],
            "filled": task["filled"],
            "saved": task["saved"],
            "error": task["error"],
            "counts": counts,
            "logs": logs,
        })

    @app.post("/api/tasks/<int:task_id>/cancel")
    def api_cancel(task_id: int):
        if not db.get_task(task_id):
            return jsonify({"ok": False, "error": "not found"}), 404
        if worker is not None:
            worker.cancel(task_id)
        db.add_log(task_id, "收到取消请求", "warning")
        return jsonify({"ok": True})

    @app.post("/api/browser/close")
    def api_browser_close():
        """关掉任务跑完后保留的浏览器窗口。"""
        if worker is None:
            return jsonify({"ok": False, "message": "后台线程未启动"})
        task_id = request.form.get("task_id", type=int)
        if task_id is None:
            payload = request.get_json(silent=True) or {}
            try:
                task_id = int(payload.get("task_id")) if payload.get("task_id") else None
            except (TypeError, ValueError):
                task_id = None
        closed = worker.close_browser(task_id)
        return jsonify({"ok": closed,
                        "message": "已关闭浏览器窗口" if closed else "当前没有打开的浏览器窗口"})

    @app.post("/api/ai/test")
    def api_ai_test():
        settings = db.get_settings()
        provider = settings.get("ai_provider") or "openai"
        if provider == "mock":
            return jsonify({"ok": True, "message": "mock 模式不需要联网，可直接跑通流程"})
        api_key = settings.get("ai_api_key") or ""
        if not api_key:
            return jsonify({"ok": False, "message": "还没有填写 API Key"})
        client = AIClient({
            "provider": provider,
            "base_url": settings.get("ai_base_url"),
            "api_key": api_key,
            "model": settings.get("ai_model"),
            "timeout": 30,
        })
        url = client.endpoint
        headers = {"Authorization": "Bearer %s" % api_key, "Content-Type": "application/json"}
        payload = {
            "model": client.model,
            "messages": [{"role": "user", "content": "只回复两个字：可用"}],
            "max_tokens": 16,
        }
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=30)
        except requests.RequestException as exc:
            return jsonify({"ok": False, "message": "连接失败: %s" % exc})
        if resp.status_code != 200:
            return jsonify({"ok": False, "message": "HTTP %s: %s" % (resp.status_code, resp.text[:200])})
        try:
            content = resp.json()["choices"][0]["message"]["content"]
        except Exception:
            return jsonify({"ok": False, "message": "返回格式不认识: %s" % resp.text[:200]})
        return jsonify({"ok": True, "message": "连接成功，模型回复: %s" % content.strip()[:60]})

    # -- 课程 ------------------------------------------------------------
    @app.get("/courses")
    def courses():
        rows = db.list_courses()
        progress = {row["id"]: db.course_progress(row["id"]) for row in rows}
        active_watch = {row["id"]: db.active_video_task(row["id"]) for row in rows}
        return render_template("courses.html", courses=rows, progress=progress,
                               active_watch=active_watch,
                               accounts=db.list_accounts())

    @app.post("/courses")
    def add_course():
        url = (request.form.get("url") or "").strip()
        account_id = request.form.get("account_id", type=int)
        if not account_id or not db.get_account(account_id):
            flash("先选一个账号（没有的话到「设置」里添加）", "error")
            return redirect(url_for("courses"))
        try:
            info = parse_course_url(url)
        except CourseError as exc:
            flash(str(exc), "error")
            return redirect(url_for("courses"))
        course_id = db.add_course(account_id, info, url)
        if course_worker is not None:
            course_worker.submit(course_id)
        else:
            db.update_course(course_id, status="failed", message="后台线程未启动")
        return redirect(url_for("course_detail", course_id=course_id))

    @app.post("/courses/discover")
    def discover_courses():
        """登录学习通首页，把「我学的课」全抓回来，先存成待选择。"""
        account_id = request.form.get("account_id", type=int)
        account = db.get_account(account_id) if account_id else None
        if not account:
            flash("先选一个账号（没有的话到「设置」里添加）", "error")
            return redirect(url_for("courses"))
        config = build_config(db, account, "", "dry")
        try:
            with BROWSER_LOCK:
                found = fetch_my_courses(config)
        except Exception as exc:  # noqa: BLE001
            flash("读取课程列表失败：%s" % (str(exc) or exc.__class__.__name__), "error")
            return redirect(url_for("courses"))
        if not found:
            flash("没读到课程：可能是登录态失效，或首页结构变了", "error")
            return redirect(url_for("courses"))
        added = 0
        for item in found:
            info = {k: item.get(k, "") for k in ("courseid", "clazzid", "cpi", "enc")}
            if db.add_discovered_course(account_id, item, course_page_url(info)) is not None:
                added += 1
        flash("读到 %d 门课程，新增 %d 门；勾选要保留的课程后点「保留并同步」"
              % (len(found), added), "success")
        return redirect(url_for("courses"))

    @app.post("/courses/select")
    def select_courses():
        """从待选列表里保留勾选的课程并开始同步，其余丢弃。"""
        keep = set(request.form.getlist("course_id", type=int))
        pending = db.list_courses("discovered")
        kept = 0
        for row in pending:
            if row["id"] in keep:
                db.update_course(row["id"], status="pending", message="等待同步")
                if course_worker is not None:
                    course_worker.submit(row["id"])
                kept += 1
            else:
                db.delete_course(row["id"])
        if kept:
            flash("保留 %d 门课程，已排队同步章节和任务点" % kept, "success")
        else:
            flash("没有勾选课程，待选列表已清空", "info")
        return redirect(url_for("courses"))

    @app.post("/courses/<int:course_id>/tasks")
    def create_course_tasks(course_id: int):
        """把课程里的「单元测试/检验」等作业批量加成任务，不用一个个贴地址。"""
        course = db.get_course(course_id)
        if not course:
            flash("课程不存在", "error")
            return redirect(url_for("courses"))
        if not course["account_id"]:
            flash("这门课没有绑定账号，请重新添加", "error")
            return redirect(url_for("course_detail", course_id=course_id))
        mode = request.form.get("mode") or "dry"
        if mode not in MODES:
            mode = "dry"
        wanted = set(request.form.getlist("item_id", type=int))
        items = [i for i in db.get_course_items(course_id)
                 if i["kind"] == "work" and i["url"] and (not wanted or i["id"] in wanted)]
        if not items:
            flash("没有可加入任务的作业/测验：先点「重新同步」，或勾选条目", "error")
            return redirect(url_for("course_detail", course_id=course_id))
        for item in items:
            task_id = db.create_task(course["account_id"], item["url"], mode,
                                     course_id=course_id)
            if worker is not None:
                worker.submit(task_id)
        flash("已创建 %d 个任务（%s），按顺序执行" % (len(items), MODES.get(mode, mode)), "success")
        return redirect(url_for("index"))

    @app.get("/courses/<int:course_id>")
    def course_detail(course_id: int):
        course = db.get_course(course_id)
        if not course:
            flash("课程不存在", "error")
            return redirect(url_for("courses"))
        items = db.get_course_items(course_id)
        chapters = [i for i in items if i["kind"] == "chapter"]
        works = [i for i in items if i["kind"] == "work"]
        others = [i for i in items if i["kind"] not in ("chapter", "work")]
        units: Dict[str, list] = {}
        for chapter in chapters:
            units.setdefault(chapter["unit"] or "未分组", []).append(chapter)
        account = db.get_account(course["account_id"]) if course["account_id"] else None
        stale = _stale_minutes(course["synced_at"] or "") >= 2
        embed_view = (db.get_settings().get("embed_view") or "0") == "1"
        if stale and embed_view and progress_worker is not None:
            # 内置预览下自动刷新一次进度（无头，不弹窗）
            progress_worker.submit(course_id)
        p = db.course_progress(course_id)
        return render_template("course.html", course=course, units=units, works=works,
                               chapters=chapters,
                               progress=p, stale=stale,
                               next_chapter=db.first_unfinished_chapter(course_id),
                               unfinished=db.unfinished_chapters(course_id),
                               counts=db.course_item_counts(course_id),
                               account=account)

    @app.post("/courses/<int:course_id>/video")
    def create_video_task(course_id: int):
        """从课程里选一节，开一个「视频控制」任务（静音倍速+自动下一节）。"""
        course = db.get_course(course_id)
        if not course:
            flash("课程不存在", "error")
            return redirect(url_for("courses"))
        if not course["account_id"]:
            flash("这门课没有绑定账号，请重新添加", "error")
            return redirect(url_for("course_detail", course_id=course_id))
        # 手动指定起始章节；没传就退回「第一节没完成」
        item_id = request.form.get("chapter_item_id", type=int)
        item = db.get_course_item(item_id) if item_id else None
        if not item or item["kind"] != "chapter" or not (item["url"] or "").strip():
            item = db.first_unfinished_chapter(course_id)
        if item is None:
            flash("这门课的章节都已完成，没有要刷的了", "info")
            return redirect(url_for("course_detail", course_id=course_id))
        task_id = db.create_task(course["account_id"], item["url"], "video",
                                 course_id=course_id)
        if worker is not None:
            worker.submit(task_id)
        progress = db.course_progress(course_id)
        flash("从第 %s 节 %s 开始刷（已完成 %d/%d 节，还剩 %d 节）" % (
            item["number"], item["title"], progress["done"], progress["total"],
            progress["remaining"]), "success")
        return redirect(url_for("task_detail", task_id=task_id))

    @app.post("/api/video/control")
    def video_control():
        task_id = request.form.get("task_id", type=int)
        action = request.form.get("action") or ""
        if action not in ("pause", "resume", "next"):
            return jsonify({"ok": False, "message": "未知操作"}), 400
        if not task_id or worker is None:
            return jsonify({"ok": False, "message": "没有后台线程"}), 400
        ok, message = worker.video_control(task_id, action)
        return jsonify({"ok": ok, "message": message})

    @app.post("/courses/<int:course_id>/cancel-watch")
    def cancel_watch(course_id: int):
        """取消这门课排队中的刷课任务（按钮从「取消添加」点回来）。"""
        task = db.active_video_task(course_id)
        if task is None:
            flash("这门课没有排队中的刷课任务", "info")
        else:
            if worker is not None:
                worker.cancel(task["id"])
            db.delete_task(task["id"])
            flash("已取消这门课的刷课任务", "info")
        return redirect(request.referrer or url_for("courses"))

    @app.post("/courses/<int:course_id>/refresh")
    def refresh_progress(course_id: int):
        """快速刷新进度：只读课程页章节完成状态。"""
        if not db.get_course(course_id):
            flash("课程不存在", "error")
            return redirect(url_for("courses"))
        if progress_worker is None:
            flash("后台线程未启动，无法刷新", "error")
        elif progress_worker.submit(course_id):
            flash("正在刷新进度（约 10 秒），完成后页面会自动更新", "info")
        else:
            flash("已经在刷新了，稍等", "info")
        return redirect(url_for("course_detail", course_id=course_id))

    @app.get("/api/courses/<int:course_id>/progress")
    def api_course_progress(course_id: int):
        course = db.get_course(course_id)
        if not course:
            return jsonify({"error": "not found"}), 404
        p = db.course_progress(course_id)
        return jsonify({
            "done": p["done"], "total": p["total"], "remaining": p["remaining"],
            "synced_at": course["synced_at"] or "",
            "active": bool(progress_worker and progress_worker.is_active(course_id)),
        })

    @app.post("/courses/<int:course_id>/sync")
    def resync_course(course_id: int):
        if not db.get_course(course_id):
            flash("课程不存在", "error")
            return redirect(url_for("courses"))
        if course_worker is None:
            flash("后台线程未启动，无法同步", "error")
        else:
            db.update_course(course_id, status="pending", message="等待同步")
            course_worker.submit(course_id)
        return redirect(url_for("course_detail", course_id=course_id))

    @app.post("/courses/<int:course_id>/delete")
    def delete_course(course_id: int):
        db.delete_course(course_id)
        flash("课程已删除", "info")
        return redirect(url_for("courses"))

    # -- 实况（内置预览）--------------------------------------------------
    @app.get("/live")
    def live():
        return render_template("live.html")

    @app.get("/api/live/info")
    def api_live_info():
        sources = (("task", worker), ("course", course_worker))
        for kind, source in sources:
            if source is None:
                continue
            source_id, session = source.active_session()
            if session is None:
                continue
            if kind == "task" and source_id is not None:
                task = db.get_task(source_id)
                label = "任务 #%d · %s · %s%s" % (
                    source_id,
                    task["mode"] if task else "",
                    task["status"] if task else "",
                    (" · " + (task["stage"] or "")) if task else "",
                )
                return jsonify({
                    "ok": True, "kind": "task", "task_id": source_id,
                    "label": label, "mode": task["mode"] if task else "",
                    "url": task["url"] if task else "",
                    "status": task["status"] if task else "",
                    "stage": task["stage"] if task else "",
                    "percent": task["percent"] if task else 0,
                })
            if kind == "course":
                course = db.get_course(source_id) if source_id else None
                title = course["title"] if course else "课程同步"
                return jsonify({
                    "ok": True, "kind": "course", "course_id": source_id,
                    "label": "课程同步 · %s" % title,
                    "url": course["url"] if course else "",
                    "status": "syncing",
                })
        return jsonify({"ok": False, "message": "当前没有打开的浏览器"})

    @app.get("/api/live/shot")
    def api_live_shot():
        sources = (worker, course_worker)
        for source in sources:
            if source is None:
                continue
            data = source.screenshot()
            if data:
                mime = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
                return Response(data, mimetype=mime,
                                headers={"Cache-Control": "no-store"})
        return jsonify({"ok": False, "message": "正在切换页面，稍后再试"}), 503

    # -- 错误处理 --------------------------------------------------------
    @app.errorhandler(404)
    def not_found(_):
        return render_template("base.html", not_found=True), 404

    return app
