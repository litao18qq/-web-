# -*- coding: utf-8 -*-
"""浏览器层：用 DrissionPage 打开学习通页面、登录、定位作业 frame、填写答案。

这一层是唯一跟页面/DOM 打交道的部分，其余模块都可以离线测试。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional

from .models import Question

DEFAULT_BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]



class PageError(RuntimeError):
    pass


class LoginError(PageError):
    pass


def find_browser(explicit: str = "") -> Optional[str]:
    if explicit:
        if not os.path.exists(explicit):
            raise FileNotFoundError("配置里的浏览器路径不存在: %s" % explicit)
        return explicit
    for path in DEFAULT_BROWSERS:
        if os.path.exists(path):
            return path
    return None


def _launch(browser_cfg: Dict[str, Any]):
    from DrissionPage import ChromiumOptions, ChromiumPage

    co = ChromiumOptions()
    path = find_browser(browser_cfg.get("path") or "")
    if path:
        co.set_browser_path(path)
    # 防自动化检测
    co.set_argument("--disable-blink-features=AutomationControlled")
    co.set_argument("--no-first-run")
    co.set_argument("--no-default-browser-check")
    co.set_argument("--disable-infobars")
    for extra in browser_cfg.get("arguments") or []:
        co.set_argument(extra)
    if browser_cfg.get("user_agent"):
        co.set_user_agent(browser_cfg["user_agent"])
    if browser_cfg.get("headless"):
        co.headless(True)
    user_data_dir = browser_cfg.get("user_data_dir")
    if user_data_dir:
        os.makedirs(user_data_dir, exist_ok=True)
        co.set_user_data_path(user_data_dir)
    else:
        co.auto_port()
    page = ChromiumPage(co)
    try:
        page.set.timeouts(base=15, page_load=40)
    except TypeError:
        page.set.timeouts(15)
    return page


class CxSession:
    """一次运行对应一个会话。"""

    def __init__(self, browser_cfg: Dict[str, Any], verbose: bool = True):
        self.verbose = verbose
        self.page = _launch(browser_cfg)
        self._log("浏览器已启动，使用的浏览器: %s" % (find_browser(browser_cfg.get("path") or "") or "自动"))

    # -- 日志 ------------------------------------------------------------
    def _log(self, message: str) -> None:
        if self.verbose:
            print(message, flush=True)

    # -- 基础操作 --------------------------------------------------------
    def open(self, url: str, wait: float = 3.0) -> None:
        if not url:
            raise PageError("config.json 里没有配置 course_url")
        self.page.get(url)
        try:
            self.page.wait.doc_loaded()
        except Exception:
            pass
        time.sleep(wait)

    @property
    def url(self) -> str:
        return self.page.url or ""

    # -- 登录 ------------------------------------------------------------
    def _login_inputs(self):
        phone = (self.page.ele('css:input[placeholder="手机号/超星号"]', timeout=1)
                 or self.page.ele("#phone", timeout=1))
        pwd = (self.page.ele('css:input[placeholder="学习通密码"]', timeout=1)
               or self.page.ele("#pwd", timeout=1))
        return phone, pwd

    def ensure_login(self, username: str, password: str, timeout: float = 40) -> bool:
        """需要登录就登录；返回是否真的执行了登录动作。"""
        phone, pwd = self._login_inputs()
        if not phone or not pwd:
            self._log("当前已是登录状态，跳过登录")
            return False
        if not username or not password:
            raise LoginError(
                "页面要求登录，但 config.json 的 account.username / account.password 为空。"
            )
        self._log("检测到登录框，开始登录...")
        phone.input(username, clear=True)
        pwd.input(password, clear=True)
        time.sleep(0.4)
        button = self.page.ele("#loginBtn", timeout=3) or self.page.ele('css:.login-btn', timeout=1)
        if not button:
            raise LoginError("找不到登录按钮(#loginBtn)，页面可能改版了")
        button.click()

        deadline = time.time() + timeout
        while time.time() < deadline:
            time.sleep(1)
            if "passport" not in self.url:
                self._log("登录成功")
                return True
            # 出现滑块验证时提示用户手动完成
            if self.page.ele('css:.handler_bg', timeout=0.2):
                self._log("出现滑块验证，请在浏览器里手动拖动完成（等待中）...")
        raise LoginError(
            "登录后仍停留在 passport 页面。常见原因：\n"
            "  1) 账号或密码错误；\n"
            "  2) 需要拖动滑块验证 —— 请在打开的浏览器里手动完成后再按回车；\n"
            "  3) 需要手机验证码。"
        )

    # -- 定位作业 frame --------------------------------------------------
    def _frame_url(self, frame) -> str:
        try:
            return frame.url or ""
        except Exception:
            return ""

    def _has_questions(self, frame) -> bool:
        try:
            return bool(frame.run_js("return document.querySelectorAll('.TiMu').length"))
        except Exception:
            return False

    # -- 章节任务点（视频 / 章节测验 …）--------------------------------
    QUIZ_WORDS = ("测验", "作业", "考试", "测试")

    def chapter_progress(self, knowledgeid: str) -> Dict[str, object]:
        """本节任务点进度。

        章节页侧边目录里每个 ``div#cur<knowledgeid>`` 带一个
        ``input.jobUnfinishCount``：没这个 input＝0 个未完成，value=N＝还剩 N 个。
        """
        if not knowledgeid:
            return {"exists": False, "unfinished": None, "tabs": 0}
        try:
            data = self.page.run_js(r"""
var box = document.getElementById('cur' + '%s');
var input = box ? box.querySelector('input.jobUnfinishCount') : null;
return {exists: !!box,
        unfinished: input ? parseInt(input.value || '0', 10) : null,
        tabs: document.querySelectorAll('li[id^=dct]').length};
""" % knowledgeid) or {}
        except Exception:
            data = {}
        unfinished = data.get("unfinished")
        if unfinished is None and data.get("exists"):
            unfinished = 0          # 没有徽标＝没有未完成任务点
        return {"exists": bool(data.get("exists")), "unfinished": unfinished,
                "tabs": int(data.get("tabs") or 0)}

    def answered_count(self, frame) -> int:
        """作业页里已经有值的答案条数（#answer<qid> 隐藏域）。"""
        try:
            return int(frame.run_js(r"""
var ns = document.querySelectorAll('input[id^=answer]');
var n = 0;
for (var i = 0; i < ns.length; i++) { if ((ns[i].value || '').trim()) { n++; } }
return n;
""") or 0)
        except Exception:
            return 0

    def cards_frame(self):
        """章节页里装任务点的 cards iframe。"""
        try:
            for frame in self.page.get_frames():
                if "knowledge/cards" in (frame.url or ""):
                    return frame
        except Exception:
            pass
        return None

    def video_finished(self) -> Optional[bool]:
        """视频任务点是否已完成。

        超星给做完的任务点容器加上 ``ans-job-finished``（实测在 cards iframe 里：
        ``div.ans-attach-ct.videoContainer.ans-job-finished``），比看播放进度可靠。
        """
        cards = self.cards_frame()
        if cards is None:
            return None
        try:
            return bool(cards.run_js(r"""
var fs = document.querySelectorAll('iframe');
for (var i = 0; i < fs.length; i++) {
  if ((fs[i].src || '').indexOf('modules/video') < 0) { continue; }
  var p = fs[i].parentElement;
  while (p) {
    if ((' ' + (p.className || '') + ' ').indexOf(' ans-job-finished ') >= 0) { return true; }
    p = p.parentElement;
  }
  return false;
}
return false;
"""))
        except Exception:
            return None

    def work_finished(self, frame) -> bool:
        """作业/测验页是不是已经完成（页面上写着 已完成 / 待批阅 / 已提交）。"""
        try:
            text = frame.run_js("return document.body ? document.body.innerText : ''") or ""
        except Exception:
            return False
        return any(word in text for word in ("已完成", "待批阅", "已提交"))

    def submit_work(self, frame) -> bool:
        """点「提交」并自动确认弹窗（批量刷课用，不再人工点确定）。

        超星的流程：作业页点 ``a.btnSubmit`` → 顶层页面弹出「确认提交？」
        （按钮 ``#popok``）→ 点它才真正提交。
        """
        # 先把 alert/confirm 拦掉，免得原生弹窗卡住浏览器
        try:
            frame.run_js(r"""
window.__cxAlerts = [];
window.alert = function (m) { window.__cxAlerts.push(m); };
window.confirm = function (m) { window.__cxAlerts.push(m); return true; };
return true;
""")
        except Exception:
            pass
        clicked = False
        for selector in ("a.btnSubmit", "#answerSubmit", "a.workBtnIndex.btnSubmit"):
            try:
                if frame.run_js(
                        "var el=document.querySelector('%s');"
                        "if(!el){return false;} el.click(); return true;" % selector):
                    clicked = True
                    break
            except Exception:
                continue
        if not clicked:
            return False
        time.sleep(2.0)
        # 顶层页面的确认弹窗（workPop）：优先 #popok，再按「提交」文案找
        try:
            self.page.run_js(r"""
window.alert = function () {};
window.confirm = function () { return true; };
var el = document.getElementById('popok');
if (el && el.offsetParent !== null) { el.click(); return true; }
var ns = document.querySelectorAll('a,button,span,div');
for (var i = 0; i < ns.length; i++) {
  var t = ((ns[i].innerText || '') + '').replace(/\s+/g, '').trim();
  if (t === '提交' && ns[i].offsetParent !== null) { ns[i].click(); return true; }
}
return false;
""")
        except Exception:
            pass
        time.sleep(3.0)
        # 提交成功后作业 iframe 会被移除，页面跳回章节页
        try:
            frame.run_js("return 1")
        except Exception:
            return True
        return self.work_finished(frame)


    def task_tabs(self) -> List[Dict[str, str]]:
        """章节页顶部的任务点页签：1视频 / 2章节测验 …"""
        tabs = self.page.run_js(r"""
var out = [];
var lis = document.querySelectorAll('li[id^=dct]');
for (var i = 0; i < lis.length; i++) {
  out.push({id: lis[i].id, text: (lis[i].innerText || '').replace(/\s+/g, '')});
}
return out;
""") or []
        return [{"id": t.get("id", ""), "text": t.get("text", "")} for t in tabs if t.get("id")]

    def quiz_tabs(self) -> List[Dict[str, str]]:
        """只留测验/作业类的任务点页签。"""
        return [t for t in self.task_tabs()
                if any(word in t["text"] for word in self.QUIZ_WORDS)]

    def open_task_point(self, tab_id: str) -> bool:
        """点某个任务点页签（切到章节测验）。"""
        if not tab_id:
            return False
        try:
            return bool(self.page.run_js(
                "var el=document.getElementById('%s');"
                "if(!el){return false;} el.click(); return true;" % tab_id))
        except Exception:
            return False

    def wait_work_frame(self, timeout: float = 15.0):
        """等作业 frame 出现；没有就返回 None（不抛异常）。"""
        try:
            return self.find_work_frame(timeout=timeout)
        except PageError:
            return None

    def find_work_frame(self, timeout: float = 30):
        """在章节页里找到装着题目的 iframe。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                frames = list(self.page.get_frames())
            except Exception:
                time.sleep(1)
                continue
            # 先按 URL 找作业/考试 frame
            for frame in frames:
                url = self._frame_url(frame)
                if "doHomeWorkNew" in url or "api/work" in url or "doExamNew" in url:
                    if self._has_questions(frame):
                        return frame
            # 再按 DOM 特征找
            for frame in frames:
                if self._has_questions(frame):
                    return frame
            time.sleep(1)
        raise PageError(
            "没有找到包含题目的 frame。可能原因：\n"
            "  1) 这个章节没有作业/测验，需要先在页面上切换到作业标签；\n"
            "  2) 页面还在加载，可以调大 run.wait_after_open；\n"
            "  3) 超星改版。"
        )

    # -- 读取页面内容 ----------------------------------------------------
    def wait_questions_ready(self, frame, timeout: float = 8.0, settle: float = 1.2) -> int:
        """等题目渲染稳定再读页面。

        超星的题目（尤其填空题）是分批插进来的，读太早会只拿到前几题。
        返回稳定时的题目块数量。
        """
        last = -1
        changed_at = time.time()
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                count = int(frame.run_js("return document.querySelectorAll('.TiMu').length") or 0)
            except Exception:
                count = last
            now = time.time()
            if count != last:
                last, changed_at = count, now
            elif count > 0 and now - changed_at >= settle:
                return count
            time.sleep(0.3)
        return max(last, 0)

    def _run_js(self, frame, script: str, retries: int = 3, delay: float = 1.0):
        """页面偶发刷新时重试，避免 ContextLost/ElementLost 直接崩掉。"""
        last = None
        for _ in range(retries):
            try:
                return frame.run_js(script)
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(delay)
        raise PageError("执行页面脚本失败: %s" % last)

    def read_html(self, frame) -> str:
        return self._run_js(frame, "return document.documentElement.outerHTML") or ""

    def read_secret_style(self, frame) -> str:
        css = self._run_js(
            frame,
            "var e=document.getElementById('cxSecretStyle');"
            "return e ? (e.innerHTML || e.textContent || '') : '';",
        )
        # 有些测验页没有字体混淆，返回空串由上层决定要不要解码
        return css or ""

    # -- 填写答案 --------------------------------------------------------
    def _apply_payload(self, frame, payload: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        # 注意：DrissionPage 的 run_js 是把脚本当函数体执行的，必须用 return 返回值，
        # 不能写成 IIFE。
        script = (
            "var payload = %s;\n"
            "var blocks = document.querySelectorAll('.TiMu');\n"
            "var result = [];\n"
            "payload.forEach(function(item){\n"
            "  var rec = {dom: item.dom, ok: false, msg: ''};\n"
            "  var block = blocks[item.dom];\n"
            "  if (!block) { rec.msg = '找不到题块'; result.push(rec); return; }\n"
            "  if (item.blanks && item.blanks.length) {\n"
            "    var inputs = [];\n"
            "    var nodes = block.querySelectorAll('input,textarea');\n"
            "    for (var n = 0; n < nodes.length; n++) {\n"
            "      var el = nodes[n];\n"
            "      var tag = (el.tagName || '').toLowerCase();\n"
            "      var ty = (el.getAttribute('type') || 'text').toLowerCase();\n"
            "      if (tag === 'input' && ['hidden','radio','checkbox','submit','button','reset','file','image'].indexOf(ty) >= 0) { continue; }\n"
            "      if (/answertype|ueditor/i.test((el.id || '') + ' ' + (el.name || ''))) { continue; }\n"
            "      inputs.push(el);\n"
            "    }\n"
            "    var got = 0;\n"
            "    for (var b = 0; b < inputs.length && b < item.blanks.length; b++) {\n"
            "      var val = item.blanks[b];\n"
            "      if (val === undefined || val === null || val === '') { continue; }\n"
            "      var el = inputs[b];\n"
            "      var editor = null;\n"
            "      var key = el.id || el.name || '';\n"
            "      try {\n"
            "        if (window.UE && UE.instants && key) {\n"
            "          for (var k in UE.instants) {\n"
            "            if (UE.instants[k] && UE.instants[k].key === key) { editor = UE.instants[k]; break; }\n"
            "          }\n"
            "        }\n"
            "      } catch (e) { editor = null; }\n"
            "      if (editor && editor.setContent) {\n"
            "        try { editor.setContent(val); if (editor.sync) { editor.sync(); } } catch (e) {}\n"
            "      }\n"
            "      el.value = val;\n"
            "      try {\n"
            "        var box = el.closest ? el.closest('.blankItemDiv') : null;\n"
            "        var shown = box ? box.querySelector('.InpDIV') : null;\n"
            "        if (shown) { shown.textContent = val; }\n"
            "      } catch (e) {}\n"
            "      try {\n"
            "        el.dispatchEvent(new Event('input', {bubbles: true}));\n"
            "        el.dispatchEvent(new Event('change', {bubbles: true}));\n"
            "        el.dispatchEvent(new KeyboardEvent('keyup', {bubbles: true}));\n"
            "        el.dispatchEvent(new Event('blur', {bubbles: true}));\n"
            "      } catch (e) {}\n"
            "      got++;\n"
            "    }\n"
            "    rec.ok = got > 0;\n"
            "    rec.changed = got;\n"
            "    rec.msg = '填空 ' + got + '/' + item.blanks.length;\n"
            "    result.push(rec);\n"
            "    return;\n"
            "  }\n"
            "  if (item.text !== undefined && item.text !== null && item.text !== '') {\n"
            "    var taId = item.qid ? ('answer' + item.qid) : '';\n"
            "    var editor = null;\n"
            "    try {\n"
            "      if (window.UE && UE.instants) {\n"
            "        for (var k in UE.instants) {\n"
            "          if (UE.instants[k] && UE.instants[k].key === taId) { editor = UE.instants[k]; break; }\n"
            "        }\n"
            "      }\n"
            "    } catch (e) { editor = null; }\n"
            "    if (editor) {\n"
            "      editor.setContent(item.text);\n"
            "      try { editor.sync(); } catch (e) {}\n"
            "      rec.msg = 'ueditor';\n"
            "    } else {\n"
            "      var ta = taId ? document.getElementById(taId) : block.querySelector('textarea');\n"
            "      if (!ta) { rec.msg = '找不到答题框'; result.push(rec); return; }\n"
            "      ta.value = item.text;\n"
            "      rec.msg = 'textarea';\n"
            "    }\n"
            "    rec.ok = true;\n"
            "    result.push(rec);\n"
            "    return;\n"
            "  }\n"
            "  var lis = block.querySelectorAll('ul.Zy_ulTop > li');\n"
            "  var want = item.want || [];\n"
            "  var changed = 0;\n"
            "  Array.prototype.forEach.call(lis, function(li, idx){\n"
            "    var span = li.querySelector('.num_option');\n"
            "    var selected = !!(span && span.classList.contains('check_answer'));\n"
            "    var should = want.indexOf(idx) >= 0;\n"
            "    if (selected !== should) { li.click(); changed++; }\n"
            "  });\n"
            "  var inp = item.qid ? document.getElementById('answer' + item.qid) : null;\n"
            "  rec.ok = true;\n"
            "  rec.changed = changed;\n"
            "  rec.value = inp ? inp.value : null;\n"
            "  result.push(rec);\n"
            "});\n"
            "return result;\n"
        ) % json.dumps(payload, ensure_ascii=False)
        return self._run_js(frame, script) or []

    def fill_answers(self, frame, questions: List[Question]) -> List[Dict[str, Any]]:
        """把 question.answer 写回页面，返回每题的填写结果。"""
        payload: List[Dict[str, Any]] = []
        for q in questions:
            if not q.answer:
                continue
            # 填空题：按空顺序逐个写输入框
            if q.blanks and q.answer.parts:
                payload.append({"dom": q.dom_index, "qid": q.qid,
                                "blanks": list(q.answer.parts)})
                continue
            if q.answer.text:
                payload.append({"dom": q.dom_index, "qid": q.qid, "text": q.answer.text})
                continue
            want = []
            for key in q.answer.keys:
                opt = q.option_by_key(key)
                if opt is not None:
                    want.append(opt.index)
            if want:
                payload.append({"dom": q.dom_index, "qid": q.qid, "want": sorted(want)})
        if not payload:
            if os.environ.get("CX_DEBUG"):
                print("[debug] fill payload 为空，answer 状态: %r" %
                      [(q.dom_index, q.answer) for q in questions])
            return []
        if os.environ.get("CX_DEBUG"):
            print("[debug] fill payload: %s" % json.dumps(payload, ensure_ascii=False))
        return self._apply_payload(frame, payload)

    def current_answers(self, frame, questions: List[Question]) -> Dict[str, str]:
        """读取页面当前保存的答案值（隐藏域；填空题读各空的输入框）。"""
        qids = [q.qid for q in questions if q.qid]
        blank_pairs = [[q.dom_index, q.qid] for q in questions if q.qid and q.blanks]
        if not qids:
            return {}
        script = (
            "var ids = %s;\n"
            "var blanks = %s;\n"
            "var out = {};\n"
            "var blocks = document.querySelectorAll('.TiMu');\n"
            "ids.forEach(function(id){\n"
            "  var el = document.getElementById('answer' + id);\n"
            "  out[id] = el ? el.value : null;\n"
            "});\n"
            "blanks.forEach(function(pair){\n"
            "  var block = blocks[pair[0]];\n"
            "  if (!block) { return; }\n"
            "  var vals = [];\n"
            "  var nodes = block.querySelectorAll('input,textarea');\n"
            "  for (var i = 0; i < nodes.length; i++) {\n"
            "    var el = nodes[i];\n"
            "    var tag = (el.tagName || '').toLowerCase();\n"
            "    var ty = (el.getAttribute('type') || 'text').toLowerCase();\n"
            "    if (tag === 'input' && ['hidden','radio','checkbox','submit','button','reset','file','image'].indexOf(ty) >= 0) { continue; }\n"
            "    if (/answertype|ueditor/i.test((el.id || '') + ' ' + (el.name || ''))) { continue; }\n"
            "    vals.push(el.value || '');\n"
            "  }\n"
            "  out[pair[1]] = vals.join('；');\n"
            "});\n"
            "return out;\n"
        ) % (json.dumps(qids), json.dumps(blank_pairs))
        return self._run_js(frame, script) or {}

    def save(self, frame) -> bool:
        """点击"暂时保存"。"""
        try:
            button = frame.ele("#tempsave", timeout=3)
            if not button:
                return False
            button.click()
        except Exception:
            return False
        time.sleep(2)
        self._dismiss_alert()
        return True

    def _dismiss_alert(self) -> None:
        try:
            self.page.handle_alert(accept=True, timeout=1)
        except Exception:
            pass

    # -- 收尾 ------------------------------------------------------------
    def dump_html(self, frame, directory: str) -> Optional[str]:
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, "work_page.html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.read_html(frame))
        return path

    def close(self) -> None:
        try:
            self.page.quit()
        except Exception:
            pass

