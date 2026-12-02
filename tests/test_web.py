# -*- coding: utf-8 -*-
"""Web 服务层的离线测试：不启动后台线程，也不碰真实浏览器。"""
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from webapp import create_app


class WebTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="cx-web-test-")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self.app = create_app(self.db_path, start_worker=False)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.db = self.app.extensions["cx_db"]

    def tearDown(self):
        try:
            os.remove(self.db_path)
            os.rmdir(self.tmpdir)
        except OSError:
            pass

    # -- 页面 ------------------------------------------------------------
    def test_index_empty_state(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("新建任务", body)
        self.assertIn("还没有账号", body)

    def test_settings_page(self):
        resp = self.client.get("/settings")
        body = resp.get_data(as_text=True)
        self.assertIn("AI 配置", body)
        self.assertIn("API Key", body)
        self.assertIn("我的", body)
        self.assertIn("刷课设置", body)
        self.assertIn("自动提交", body)
        self.assertIn("opt-switch", body)
        self.assertIn("opt-detail", body)
        self.assertIn("opt-info", body)

    def test_modes(self):
        """模式：抓取解析 / 填写 / 视频控制（没有 save）。"""
        from webapp.app import MODES

        self.assertEqual(sorted(MODES), ["dry", "fill", "video"])
        self.db.add_account("u", "p")
        body = self.client.get("/").get_data(as_text=True)
        self.assertEqual(body.count('<option value="dry"'), 1)
        self.assertEqual(body.count('<option value="fill"'), 1)
        self.assertEqual(body.count('<option value="video"'), 1)
        self.assertNotIn('value="save"', body)

    def test_404(self):
        resp = self.client.get("/nope")
        self.assertEqual(resp.status_code, 404)

    # -- 账号 / 设置 -----------------------------------------------------
    def test_me_page_lists_and_adds_account(self):
        """「我的」页面：账号列表 + 添加 + 删除。"""
        body = self.client.get("/me").get_data(as_text=True)
        self.assertIn("我的账号", body)
        self.assertIn("还没有账号", body)

        resp = self.client.post("/accounts",
                                data={"username": "15985212517", "password": "pw", "note": "党史课"},
                                follow_redirects=True)
        text = resp.get_data(as_text=True)
        self.assertIn("账号已添加", text)
        self.assertIn("15985212517", text)
        self.assertIn("党史课", text)
        self.assertIn("我的账号", text)

        account = self.db.list_accounts()[0]
        resp = self.client.post("/accounts/%d/delete" % account["id"], follow_redirects=True)
        self.assertIn("账号已删除", resp.get_data(as_text=True))
        self.assertEqual(self.db.list_accounts(), [])

    def test_nav_has_me(self):
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="/me"', body)

    def test_live_page_and_api_without_browser(self):
        body = self.client.get("/live").get_data(as_text=True)
        self.assertIn("实况", body)
        self.assertIn("当前没有打开的浏览器", body)

        info = self.client.get("/api/live/info").get_json()
        self.assertFalse(info["ok"])
        shot = self.client.get("/api/live/shot")
        self.assertEqual(shot.status_code, 503)

    def test_worker_screenshot_and_active_session(self):
        from webapp.worker import TaskWorker

        class FakePage:
            def get_screenshot(self, as_bytes=False):
                return b"\xff\xd8fakejpeg" if as_bytes else "x"

        class FakeSession:
            page = FakePage()

        worker = TaskWorker(self.db)
        self.assertIsNone(worker.screenshot())
        worker._live = (7, FakeSession())
        task_id, session = worker.active_session()
        self.assertEqual(task_id, 7)
        self.assertIs(session, worker._live[1])
        self.assertEqual(worker.screenshot(), b"\xff\xd8fakejpeg")

    def test_embed_view_makes_video_headless(self):
        from webapp.worker import build_config

        account_id = self.db.add_account("u", "p")
        account = self.db.get_account(account_id)

        self.client.post("/settings", data={"ai_provider": "mock", "embed_view": "1"})
        video = build_config(self.db, account, "https://x", "video")
        self.assertTrue(video["browser"]["headless"], "内置查看时刷课也不弹窗口")

        self.client.post("/settings", data={"ai_provider": "mock"})
        video = build_config(self.db, account, "https://x", "video")
        self.assertFalse(video["browser"]["headless"])

    def test_video_mode_forces_headed_browser(self):
        """无头开关只对普通任务生效，刷课（video）固定有头。"""
        from webapp.worker import build_config

        account_id = self.db.add_account("u", "p")
        account = self.db.get_account(account_id)
        self.client.post("/settings", data={"ai_provider": "mock", "browser_headless": "1"})

        dry = build_config(self.db, account, "https://x", "dry")
        video = build_config(self.db, account, "https://x", "video")
        self.assertTrue(dry["browser"]["headless"])
        self.assertFalse(video["browser"]["headless"], "刷课必须用有头浏览器")

    def test_settings_save_auto_submit(self):
        """刷课设置：自动提交开关要能存进库。"""
        self.client.post("/settings", data={
            "ai_provider": "mock", "auto_submit": "1",
            "video_rate": "2", "video_limit": "3",
        })
        settings = self.db.get_settings()
        self.assertEqual(settings["auto_submit"], "1")
        self.assertEqual(settings["video_rate"], "2")
        self.assertEqual(settings["video_limit"], "3")

        body = self.client.get("/settings").get_data(as_text=True)
        self.assertIn("刷课设置", body)
        self.assertRegex(body, r'name="auto_submit"[^>]*checked')

        # 等待秒数要能存进库并传给流水线
        self.client.post("/settings", data={"ai_provider": "mock", "video_settle": "5"})
        self.assertEqual(self.db.get_settings()["video_settle"], "5")
        from webapp.worker import build_config
        account_id = self.db.add_account("u", "p")
        account = self.db.get_account(account_id)
        config = build_config(self.db, account, "https://x", "video")
        self.assertEqual(config["run"]["video_settle"], 5.0)

        self.client.post("/settings", data={"ai_provider": "mock"})
        self.assertEqual(self.db.get_settings()["auto_submit"], "0")

    def test_settings_save_and_mask(self):
        resp = self.client.post("/settings", data={
            "ai_provider": "mock",
            "ai_base_url": "https://api.deepseek.com/v1",
            "ai_api_key": "sk-1234567890abcdef",
            "ai_model": "deepseek-chat",
            "ai_temperature": "0.3",
            "wait_after_open": "5",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        settings = self.db.get_settings()
        self.assertEqual(settings["ai_provider"], "mock")
        self.assertEqual(settings["ai_api_key"], "sk-1234567890abcdef")
        self.assertIn("sk-1****cdef", resp.get_data(as_text=True))
        self.assertNotIn("sk-1234567890abcdef", resp.get_data(as_text=True))

    def test_empty_key_keeps_old(self):
        self.db.save_settings({"ai_api_key": "old-key-value"})
        self.client.post("/settings", data={
            "ai_provider": "openai",
            "ai_base_url": "https://api.deepseek.com/v1",
            "ai_api_key": "",
            "ai_model": "deepseek-chat",
        })
        self.assertEqual(self.db.get_settings()["ai_api_key"], "old-key-value")

    def test_keep_open_setting(self):
        """默认保留浏览器；取消勾选后存 0。"""
        self.client.post("/settings", data={
            "ai_provider": "mock", "ai_base_url": "x", "ai_model": "m",
            "keep_open": "1",
        })
        self.assertEqual(self.db.get_settings()["keep_open"], "1")
        self.client.post("/settings", data={
            "ai_provider": "mock", "ai_base_url": "x", "ai_model": "m",
        })
        self.assertEqual(self.db.get_settings()["keep_open"], "0")

    def test_browser_close_without_worker(self):
        resp = self.client.post("/api/browser/close")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertFalse(data["ok"])
        self.assertIn("后台线程", data["message"])

    def test_add_and_delete_account(self):
        resp = self.client.post("/accounts", data={
            "username": "13800000000", "password": "secret", "note": "测试",
        }, follow_redirects=True)
        self.assertIn("账号已添加", resp.get_data(as_text=True))
        accounts = self.db.list_accounts()
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0]["username"], "13800000000")

        self.client.post("/accounts/%d/delete" % accounts[0]["id"], follow_redirects=True)
        self.assertEqual(len(self.db.list_accounts()), 0)

    def test_add_account_requires_password(self):
        resp = self.client.post("/accounts", data={"username": "a", "password": ""},
                                follow_redirects=True)
        self.assertIn("都要填", resp.get_data(as_text=True))
        self.assertEqual(len(self.db.list_accounts()), 0)

    # -- 任务 ------------------------------------------------------------
    def test_create_task_validation(self):
        account_id = self.db.add_account("u", "p")
        resp = self.client.post("/tasks", data={"account_id": account_id,
                                                "url": "ftp://x", "mode": "dry"},
                                follow_redirects=True)
        self.assertIn("完整的页面地址", resp.get_data(as_text=True))
        resp = self.client.post("/tasks", data={"account_id": 999,
                                                "url": "https://a.b/c", "mode": "dry"},
                                follow_redirects=True)
        self.assertIn("请选择一个账号", resp.get_data(as_text=True))
        self.assertEqual(len(self.db.list_tasks()), 0)

    def test_create_task_without_worker_queues_only(self):
        account_id = self.db.add_account("u", "p")
        resp = self.client.post("/tasks", data={
            "account_id": account_id, "url": "https://mooc1.chaoxing.com/x", "mode": "dry",
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        tasks = self.db.list_tasks()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "queued")
        self.assertIn("后台线程未启动", resp.get_data(as_text=True))

    def test_task_detail_page(self):
        account_id = self.db.add_account("u", "p", "备注")
        task_id = self.db.create_task(account_id, "https://mooc1.chaoxing.com/x", "dry")
        resp = self.client.get("/tasks/%d" % task_id)
        self.assertEqual(resp.status_code, 200)
        body = resp.get_data(as_text=True)
        self.assertIn("题目与答案", body)
        self.assertIn("过程日志", body)

    def test_delete_task(self):
        account_id = self.db.add_account("u", "p")
        task_id = self.db.create_task(account_id, "https://a.b/c", "dry")
        self.client.post("/tasks/%d/delete" % task_id, follow_redirects=True)
        self.assertEqual(self.db.list_tasks(), [])

    # -- API -------------------------------------------------------------
    def test_api_task_payload_and_logs(self):
        account_id = self.db.add_account("u", "p")
        task_id = self.db.create_task(account_id, "https://a.b/c", "dry")
        self.db.update_task(task_id, total=3, answered=2, filled=1, percent=50, stage="填写")
        self.db.add_log(task_id, "第一条", "info")
        self.db.add_log(task_id, "第二条", "warning")

        data = self.client.get("/api/tasks/%d" % task_id).get_json()
        self.assertEqual(data["status"], "queued")
        self.assertEqual(data["total"], 3)
        self.assertEqual(len(data["logs"]), 2)

        last = data["logs"][-1]["id"]
        later = self.client.get("/api/tasks/%d?after_log=%d" % (task_id, last)).get_json()
        self.assertEqual(later["logs"], [])

    def test_api_task_not_found(self):
        self.assertEqual(self.client.get("/api/tasks/999").status_code, 404)

    def test_api_cancel_marks_queued_task(self):
        account_id = self.db.add_account("u", "p")
        task_id = self.db.create_task(account_id, "https://a.b/c", "dry")
        resp = self.client.post("/api/tasks/%d/cancel" % task_id)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.get_json()["ok"])

    def test_questions_roundtrip(self):
        """题目落库 -> 页面渲染出选项与答案。"""
        from chaoxing.models import Answer, Option, Question

        account_id = self.db.add_account("u", "p")
        task_id = self.db.create_task(account_id, "https://a.b/c", "fill")
        q = Question(dom_index=0, index=1, qid="1", qtype="xz", stem="测试题干",
                     options=[Option("A", "A", "选项甲", 0), Option("B", "B", "选项乙", 1)],
                     type_label="单选题")
        q.answer = Answer(keys=["B"])
        q.fill_ok = True
        self.db.replace_questions(task_id, [q])

        rows = self.db.get_questions(task_id)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["answer"], "B")
        self.assertEqual(self.db.question_counts(task_id), {"单选题": 1})

        body = self.client.get("/tasks/%d" % task_id).get_data(as_text=True)
        self.assertIn("测试题干", body)
        self.assertIn("选项甲", body)
        self.assertIn("chosen", body)

    # -- 课程 ------------------------------------------------------------
    def test_courses_page(self):
        account_id = self.db.add_account("u", "p")
        body = self.client.get("/courses").get_data(as_text=True)
        self.assertIn("导入课程", body)
        self.assertIn("还没有课程", body)

    def test_add_course_bad_url(self):
        account_id = self.db.add_account("u", "p")
        resp = self.client.post("/courses", data={"account_id": account_id,
                                                  "url": "https://x.com/a"},
                                follow_redirects=True)
        self.assertIn("链接里缺少参数", resp.get_data(as_text=True))
        self.assertEqual(self.db.list_courses(), [])

    def test_add_course_and_detail(self):
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=267351263"
               "&clazzid=155372169&cpi=572459834&enc=abc&pageHeader=0")
        resp = self.client.post("/courses", data={"account_id": account_id, "url": url},
                                follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        courses = self.db.list_courses()
        self.assertEqual(len(courses), 1)
        course = courses[0]
        self.assertEqual(course["courseid"], "267351263")
        self.assertIn("后台线程未启动", course["message"])

        # 塞几条同步结果，检查卡片渲染
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "number": "1.1", "title": "什么是大数据",
             "unit": "单元1", "jobs": 1, "state": "已完成", "url": "https://a.b/c1"},
        ], [
            {"kind": "work", "title": "初识大数据", "chapter_id": "1", "chapter_title": "1.3 单元测试",
             "workid": "abc", "jobid": "work-abc", "state": "", "url": "https://a.b/c2"},
        ])
        self.db.update_course(course["id"], status="ready", title="大数据基础",
                              chapters=1, tasks=1, synced_at="2026-01-01 00:00:00")
        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("大数据基础", body)
        self.assertIn("单元测试 / 作业", body)
        self.assertIn("初识大数据", body)
        self.assertIn("什么是大数据", body)
        self.assertIn("把勾选的加入任务", body)

    def test_course_import_form(self):
        self.db.add_account("u", "p")
        body = self.client.get("/courses").get_data(as_text=True)
        self.assertIn("读取我的课程", body)
        self.assertIn("添加并同步", body)

    def test_discover_requires_account(self):
        resp = self.client.post("/courses/discover", data={}, follow_redirects=True)
        self.assertIn("先选一个账号", resp.get_data(as_text=True))

    def test_select_courses_keeps_one_and_drops_rest(self):
        account_id = self.db.add_account("u", "p")
        keep = self.db.add_discovered_course(
            account_id, {"courseid": "1", "clazzid": "2", "cpi": "3", "title": "大数据基础"},
            "https://x/course/1")
        drop = self.db.add_discovered_course(
            account_id, {"courseid": "4", "clazzid": "5", "cpi": "6", "title": "不用的课"},
            "https://x/course/2")
        body = self.client.get("/courses").get_data(as_text=True)
        self.assertIn("待选择", body)
        self.assertIn("大数据基础", body)

        resp = self.client.post("/courses/select", data={"course_id": [str(keep)]},
                                follow_redirects=True)
        self.assertIn("保留 1 门课程", resp.get_data(as_text=True))
        self.assertIsNone(self.db.get_course(drop))
        self.assertEqual(self.db.get_course(keep)["status"], "pending")

    def test_batch_create_tasks_from_course_items(self):
        """课程里勾选「单元测试」批量建任务，不再一个个贴 URL。"""
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.replace_course_items(course["id"], [], [
            {"kind": "work", "title": "1.3 单元测试", "chapter_id": "1",
             "workid": "w1", "jobid": "j1", "url": "https://a/1"},
            {"kind": "work", "title": "2.4 单元测试", "chapter_id": "2",
             "workid": "w2", "jobid": "j2", "url": "https://a/2"},
            {"kind": "document", "title": "课件", "url": "https://a/doc"},
        ])
        resp = self.client.post("/courses/%d/tasks" % course["id"],
                                data={"mode": "fill"}, follow_redirects=True)
        self.assertIn("已创建 2 个任务", resp.get_data(as_text=True))
        tasks = self.db.list_tasks()
        self.assertEqual(len(tasks), 2, "只给作业/测验建任务，文档不算")
        self.assertEqual({t["url"] for t in tasks}, {"https://a/1", "https://a/2"})
        self.assertTrue(all(t["mode"] == "fill" for t in tasks))

    def test_create_video_task_from_chapter(self):
        """课程里选一节 → 生成「视频控制」任务。"""
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        chapter_url = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=555"
                       "&courseId=1&clazzid=2&cpi=3&mooc2=1")
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "555", "unit": "单元1", "number": "1.1", "title": "视频节",
             "state": "", "url": chapter_url},
        ], [])
        chapter = self.db.get_course_items(course["id"], "chapter")[0]

        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("视频控制", body)
        self.assertIn("从这一节开始刷课", body)
        self.assertIn('name="chapter_item_id"', body)
        self.assertIn("推荐从", body)

        resp = self.client.post("/courses/%d/video" % course["id"],
                                data={"chapter_item_id": chapter["id"]},
                                follow_redirects=True)
        self.assertIn("开始刷", resp.get_data(as_text=True))
        task = self.db.list_tasks()[0]
        self.assertEqual(task["mode"], "video")
        self.assertEqual(task["url"], chapter_url)

        page = self.client.get("/tasks/%d" % task["id"]).get_data(as_text=True)
        self.assertIn('data-action="pause"', page)
        self.assertIn('data-action="resume"', page)
        self.assertIn('data-action="next"', page)

    def test_tasks_page_has_course_watch_card(self):
        """任务页也展示课程刷课入口。"""
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.update_course(course["id"], status="ready", title="测试课程")
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "unit": "单元1", "number": "1.1", "title": "一",
             "state": "", "url": "https://x/1"},
        ], [])
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn("课程刷课", body)
        self.assertIn("添加刷课任务", body)
        self.assertIn("测试课程", body)

    def test_courses_page_has_add_watch_button(self):
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.update_course(course["id"], status="ready", title="测试课程")
        body = self.client.get("/courses").get_data(as_text=True)
        self.assertIn("添加刷课任务", body)

    def test_course_page_hides_other_taskpoints(self):
        """有章节后就不再单独展示「其他任务点」。"""
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "unit": "单元1", "number": "1.1", "title": "一",
             "state": "", "url": "https://x/1"},
        ], [
            {"kind": "video", "title": "1.1.mp4", "chapter_id": "1",
             "chapter_title": "1.1 一", "workid": "", "jobid": "j1", "url": "https://x/1"},
        ])
        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertNotIn("其他任务点", body)
        self.assertIn("视频控制", body)

    def test_video_starts_from_first_unfinished(self):
        """不许跳着刷：点刷课永远从第一节没完成的开始。"""
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]

        def chapter(kid, number, title, state):
            return {"knowledgeid": kid, "unit": "单元1", "number": number, "title": title,
                    "state": state,
                    "url": ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=%s"
                            "&courseId=1&clazzid=2&cpi=3&mooc2=1" % kid)}

        self.db.replace_course_items(course["id"], [
            chapter("1", "1.1", "已完成节", "已完成"),
            chapter("2", "1.2", "要刷的节", ""),
            chapter("3", "1.3", "后面的节", ""),
        ], [])
        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("1/3 节", body)
        self.assertIn("2</b> 节没刷", body)
        self.assertIn("1.2 要刷的节", body)

        # 手动选了 1.3，就必须从 1.3 开始（不再自动从 1.2 开始）
        last = self.db.get_course_items(course["id"], "chapter")[-1]
        self.client.post("/courses/%d/video" % course["id"],
                         data={"chapter_item_id": last["id"]}, follow_redirects=True)
        task = self.db.list_tasks()[0]
        self.assertEqual(task["mode"], "video")
        self.assertIn("chapterId=3", task["url"], "要尊重手动选择的 1.3")

    def test_refresh_progress_without_worker(self):
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "unit": "单元1", "number": "1.1", "title": "一",
             "state": "已完成", "url": "https://x/1"},
            {"knowledgeid": "2", "unit": "单元1", "number": "1.2", "title": "二",
             "state": "", "url": "https://x/2"},
        ], [])
        resp = self.client.post("/courses/%d/refresh" % course["id"], follow_redirects=True)
        self.assertIn("后台线程未启动", resp.get_data(as_text=True))

        data = self.client.get("/api/courses/%d/progress" % course["id"]).get_json()
        self.assertEqual(data["done"], 1)
        self.assertEqual(data["total"], 2)
        self.assertFalse(data["active"])

        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("刷新进度", body)

    def test_progress_worker_dedup(self):
        from webapp.worker import ProgressWorker

        worker = ProgressWorker(self.db)
        self.assertTrue(worker.submit(5))
        self.assertFalse(worker.submit(5))
        self.assertTrue(worker.is_active(5))
        self.assertFalse(worker.is_active(6))

    def test_courses_page_shows_progress(self):
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "unit": "单元1", "number": "1.1", "title": "完成节",
             "state": "已完成", "url": "https://x/1"},
            {"knowledgeid": "2", "unit": "单元1", "number": "1.2", "title": "没刷节",
             "state": "", "url": "https://x/2"},
        ], [])
        body = self.client.get("/courses").get_data(as_text=True)
        self.assertIn("进度 1/2 节（还剩 1）", body)

    def test_unfinished_plan_fills_gaps(self):
        """前面有没完成的、后面已完成：计划要按顺序列出空档，不能只记位置。"""
        from webapp.worker import build_chapter_plan

        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]

        def chapter(kid, number, state):
            return {"knowledgeid": kid, "unit": "单元1", "number": number,
                    "title": "第%s节" % number, "state": state,
                    "url": ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId=%s"
                            "&courseId=1&clazzid=2&cpi=3&mooc2=1" % kid)}

        # 1.1 没完成、1.2 完成、1.3 没完成、1.4 完成
        items = [chapter("1", "1.1", ""), chapter("2", "1.2", "已完成"),
                 chapter("3", "1.3", ""), chapter("4", "1.4", "已完成")]
        self.db.replace_course_items(course["id"], items, [])

        plan = build_chapter_plan(self.db, course["id"])
        self.assertEqual(len(plan), 2, "只补没完成的 1.1、1.3")
        self.assertIn("chapterId=1", plan[0])
        self.assertIn("chapterId=3", plan[1])

        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("待补清单", body)
        self.assertIn("1.1", body)
        self.assertIn("1.3", body)

        resp = self.client.post("/courses/%d/video" % course["id"], follow_redirects=True)
        self.assertIn("开始刷", resp.get_data(as_text=True))
        task = self.db.list_tasks()[0]
        self.assertIn("chapterId=1", task["url"], "没选起始节时退回第一节没完成的")

    def test_update_states_from_live_page(self):
        """课程页实时状态可以回写进度，避免数据库过期。"""
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "unit": "单元1", "number": "1.1", "title": "一",
             "state": "", "url": "https://x/1"},
            {"knowledgeid": "2", "unit": "单元1", "number": "1.2", "title": "二",
             "state": "", "url": "https://x/2"},
        ], [])
        changed = self.db.update_chapter_states(course["id"], {"1": "已完成", "2": ""})
        self.assertEqual(changed, 2)
        self.assertEqual(self.db.course_progress(course["id"])["done"], 1)
        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("1/2 节", body)

    def test_all_done_course_refuses_to_start(self):
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course = self.db.list_courses()[0]
        self.db.replace_course_items(course["id"], [
            {"knowledgeid": "1", "unit": "单元1", "number": "1.1", "title": "完成节",
             "state": "已完成", "url": "https://x/1"},
        ], [])
        body = self.client.get("/courses/%d" % course["id"]).get_data(as_text=True)
        self.assertIn("已经全部完成", body)
        self.client.post("/courses/%d/video" % course["id"], follow_redirects=True)
        self.assertEqual(self.db.list_tasks(), [])

    def test_batch_delete_tasks(self):
        """任务列表「全选当前任务」后的批量删除。"""
        self.db.add_account("u", "p")
        ids = [self.db.create_task(1, "https://x/%d" % i, "dry") for i in range(3)]
        body = self.client.get("/").get_data(as_text=True)
        self.assertIn("全选当前任务", body)
        self.assertEqual(body.count('name="task_id"'), 3)

        resp = self.client.post("/tasks/batch",
                                data={"action": "delete",
                                      "task_id": [str(ids[0]), str(ids[1])]},
                                follow_redirects=True)
        self.assertIn("已删除 2 个任务", resp.get_data(as_text=True))
        self.assertEqual([t["id"] for t in self.db.list_tasks()], [ids[2]])

    def test_video_control_api_validation(self):
        self.db.add_account("u", "p")
        task_id = self.db.create_task(1, "https://x/y", "video")
        bad = self.client.post("/api/video/control",
                               data={"task_id": task_id, "action": "boom"})
        self.assertEqual(bad.status_code, 400)

        resp = self.client.post("/api/video/control",
                                data={"task_id": task_id, "action": "pause"})
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(resp.get_json()["ok"])

    def test_resync_and_delete_course(self):
        account_id = self.db.add_account("u", "p")
        url = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu?courseid=1"
               "&clazzid=2&cpi=3&enc=x&pageHeader=1")
        self.client.post("/courses", data={"account_id": account_id, "url": url})
        course_id = self.db.list_courses()[0]["id"]

        resp = self.client.post("/courses/%d/sync" % course_id, follow_redirects=True)
        self.assertIn("后台线程未启动", resp.get_data(as_text=True))

        self.client.post("/courses/%d/delete" % course_id, follow_redirects=True)
        self.assertEqual(self.db.list_courses(), [])
        self.assertEqual(self.db.get_course_items(course_id), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
