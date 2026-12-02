# -*- coding: utf-8 -*-
"""课程模块：解析课程链接、同步章节与任务点（作业/测验/视频/文档）。

数据来源（已用真实页面核对）：
  1. 课程页 pageHeader=1 的 ``studentcourse`` iframe —— 章节树，
     每章带 knowledgeid、任务点数量、完成状态；
  2. 每章的 ``knowledge/cards`` 页里的 ``mArg.attachments`` —— 该章任务点，
     ``type=workid`` 是作业/测验（带 workid），另外还有document/video 等。
"""
from __future__ import annotations

import json
import re
import time
from typing import Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import requests
from lxml import html as lxml_html

COURSE_PAGE = ("https://mooc2-ans.chaoxing.com/mooc2-ans/mycourse/stu"
               "?courseid={courseid}&clazzid={clazzid}&cpi={cpi}&enc={enc}&pageHeader=1")
CARDS_URL = ("https://mooc1.chaoxing.com/mooc-ans/knowledge/cards"
             "?clazzid={clazzid}&courseid={courseid}&knowledgeid={kid}&num={num}&ut=s&cpi={cpi}&mooc2=1")
STUDY_URL = ("https://mooc1.chaoxing.com/mycourse/studentstudy?chapterId={kid}&courseId={courseid}"
             "&clazzid={clazzid}&cpi={cpi}&enc={enc}&mooc2=1")

#: 任务点类型 -> (前台显示名, 归类)
KIND_NAMES = {
    "work": "作业/测验",
    "video": "视频",
    "document": "文档",
    "exam": "考试",
    "other": "其他",
}


class CourseError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 链接解析
# ---------------------------------------------------------------------------

def parse_course_url(url: str) -> Dict[str, str]:
    """从课程链接里取出 courseid/clazzid/cpi/enc。

    超星自己的参数大小写不统一（课程首页是小写 courseid，章节页是 courseId），
    这里按大小写不敏感匹配，两种链接都能用。
    """
    if not url or not url.startswith("http"):
        raise CourseError("课程链接不对，应该以 http 开头")
    q = parse_qs(urlparse(url).query)
    lowered = {str(k).lower(): v for k, v in q.items()}
    need = ("courseid", "clazzid", "cpi")
    info = {k: (lowered.get(k, [""])[0] or "").strip() for k in need}
    info["enc"] = (lowered.get("enc", [""])[0] or "").strip()
    info["page_header"] = (lowered.get("pageheader", ["0"])[0] or "0").strip()
    missing = [k for k in need if not info[k]]
    if missing:
        raise CourseError("链接里缺少参数: %s（请从课程首页地址栏整段复制）" % ", ".join(missing))
    return info


def course_page_url(info: Dict[str, str]) -> str:
    return COURSE_PAGE.format(**{k: info[k] for k in ("courseid", "clazzid", "cpi", "enc")})


def middle_url(info: Dict[str, str]) -> str:
    """课程中转页：会跳到课程首页，并把这次会话有效的 enc 带回来。

    直接用旧的 enc 打开课程页会被判「无效的参数」，所以同步一律从这个地址进。
    """
    return ("https://mooc1.chaoxing.com/visit/stucoursemiddle?courseid=%s&clazzid=%s&cpi=%s"
            "&ismooc2=1&pageHeader=1&v=2" % (info["courseid"], info["clazzid"], info["cpi"]))


def enc_from_url(url: str) -> str:
    """从课程页地址里取 enc。"""
    match = re.search(r"[?&]enc=([0-9a-fA-F]+)", url or "")
    return match.group(1) if match else ""


def cards_url(info: Dict[str, str], knowledgeid: str, num: int = 0) -> str:
    """cards 页：num=0 是第一个任务点，num=1 第二个……章节测验常常在 num=1。"""
    return CARDS_URL.format(courseid=info["courseid"], clazzid=info["clazzid"],
                            cpi=info["cpi"], kid=knowledgeid, num=int(num))


def study_url(info: Dict[str, str], knowledgeid: str) -> str:
    return STUDY_URL.format(courseid=info["courseid"], clazzid=info["clazzid"],
                            cpi=info["cpi"], enc=info.get("enc", ""), kid=knowledgeid)


def chapter_id_from_url(url: str) -> str:
    for key, values in parse_qs(urlparse(url).query).items():
        if str(key).lower() == "chapterid" and values:
            return values[0]
    return ""


def is_chapter_url(url: str) -> bool:
    """是不是「章节学习页」地址（带 chapterId 的那种）。"""
    if not url:
        return False
    try:
        parse_course_url(url)
    except CourseError:
        return False
    return bool(chapter_id_from_url(url))


def _find_course_frame(session):
    """课程页里装章节树的 studentcourse iframe。"""
    try:
        for fr in session.page.get_frames():
            if "studentcourse" in (fr.url or ""):
                return fr
    except Exception:
        pass
    return None


def _click_toold(session, info: Dict[str, str], knowledgeid: str, timeout: float = 20.0) -> bool:
    """等章节树的 toOld() 就绪后点进目标章节。

    刚登录/刚打开课程页时 iframe 里的脚本还没加载完，直接调用会 name 'toOld' is
    not defined（之前就是这样误判成"进不去"），所以这里轮询到函数可用为止。
    """
    script = "toOld('%s','%s','%s',0); return true;" % (
        info["courseid"], knowledgeid, info["clazzid"])
    deadline = time.time() + timeout
    while time.time() < deadline:
        frame = _find_course_frame(session)
        if frame is not None:
            try:
                if frame.run_js("return typeof toOld") == "function":
                    # 记下课程页里的实时章节状态（数据库里的可能过期）
                    try:
                        tree_html = frame.run_js("return document.documentElement.outerHTML") or ""
                        session.chapter_list = parse_chapters(tree_html)
                        session.course_info = dict(info)
                    except Exception:
                        pass
                    frame.run_js(script)
                    return True
            except Exception:
                pass
        # 兜底：有的布局 toOld 定义在顶层页面
        try:
            if session.page.run_js("return typeof toOld") == "function":
                session.page.run_js(script)
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def _wait_chapter_opened(session, knowledgeid: str, timeout: float = 25.0) -> bool:
    """等 top 地址真的变成该章节的学习页。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if knowledgeid in (session.url or ""):
            return True
        time.sleep(0.5)
    return False


def open_chapter(session, url: str, username: str = "", password: str = "",
                 wait: float = 6.0, attempts: int = 2) -> bool:
    """从课程页的章节树点进某一章。

    超星章节页地址里的 enc 会话相关、放几分钟就失效；而课程页的 ``toOld()``
    会带上当前会话有效的 enc 跳转。所以这里先到课程页，再调 ``toOld``。
    成功返回 True，失败（不是章节地址/找不到目录/脚本没加载）返回 False。
    """
    try:
        info = parse_course_url(url)
    except CourseError:
        return False
    knowledgeid = chapter_id_from_url(url)
    if not knowledgeid:
        return False

    entry = middle_url(info)
    for _attempt in range(max(1, attempts)):
        try:
            session.open(entry, wait=min(wait, 6))
            session.ensure_login(username, password)
            if "passport" in session.url:
                session.open(entry, wait=min(wait, 6))
            if not _click_toold(session, info, knowledgeid):
                continue
            if _wait_chapter_opened(session, knowledgeid):
                time.sleep(1.0)  # 再给页面里的任务点/作业 iframe 一点时间
                return True
        except Exception:
            continue
    return False


def resolve_enc(info: Dict[str, str], http) -> str:
    """课程链接里没有 enc 时，用「课程中转页」的跳转地址把它找出来。"""
    try:
        resp = http.get(middle_url(info), allow_redirects=False, timeout=20)
    except requests.RequestException:
        return ""
    return enc_from_url(resp.headers.get("Location") or "")


# ---------------------------------------------------------------------------
# 我的课程（学习通首页「我学的课」）
# ---------------------------------------------------------------------------

HOME_URL = "https://i.chaoxing.com/"
_COURSE_LINK_RE = re.compile(r"stucoursemiddle\?([^\"'\s>]+)", re.I)


def parse_course_list_html(page_html: str) -> List[Dict]:
    """从学习通首页的课程列表里取出每门课：标题 + courseid/clazzid/cpi。

    超星首页的列表放在 ``visit/interaction`` 这个 iframe 里，卡片都指向
    ``/visit/stucoursemiddle?courseid=..&clazzid=..&cpi=..``，所以按链接解析最稳。
    """
    if not page_html:
        return []
    doc = lxml_html.fromstring(page_html)
    courses: List[Dict] = []
    seen = set()
    for link in doc.xpath("//a[@href]"):
        href = link.get("href") or ""
        match = _COURSE_LINK_RE.search(href)
        if not match:
            continue
        query = match.group(1).replace("&amp;", "&")
        try:
            info = parse_course_url("https://mooc1.chaoxing.com/visit/stucoursemiddle?" + query)
        except CourseError:
            continue
        key = (info["courseid"], info["clazzid"])
        if key in seen:
            continue
        title = _text(link) or (link.get("title") or "").strip()
        title = re.sub(r"\s*置顶\s*$", "", title).strip()
        if not title:
            continue
        seen.add(key)
        courses.append({
            "title": title,
            "courseid": info["courseid"],
            "clazzid": info["clazzid"],
            "cpi": info["cpi"],
            "enc": info.get("enc", ""),
        })
    return courses


def fetch_chapters_live(config: Dict, course_url: str) -> List[Dict]:
    """只读课程页的章节树（拿最新的完成状态），不跑任务点同步。"""
    from .page import CxSession

    info = parse_course_url(course_url)
    account = config.get("account") or {}
    session = CxSession(config.get("browser", {}), verbose=False)
    try:
        session.open(middle_url(info), wait=6)
        session.ensure_login(account.get("username", ""), account.get("password", ""))
        if "passport" in session.url:
            session.open(middle_url(info), wait=8)
        frame = None
        deadline = time.time() + 25
        while time.time() < deadline:
            try:
                for fr in session.page.get_frames():
                    if "studentcourse" in (fr.url or ""):
                        frame = fr
                        break
            except Exception:
                frame = None
            if frame is not None:
                break
            time.sleep(0.5)
        if frame is None:
            return []
        html = frame.run_js("return document.documentElement.outerHTML") or ""
        return parse_chapters(html)
    finally:
        session.close()


def fetch_my_courses(config: Dict, progress=None) -> List[Dict]:
    """登录学习通首页，抓「我学的课」列表（需要浏览器，比较慢）。"""
    from .page import CxSession  # 延迟导入，避免离线测试被浏览器依赖拖累

    def step(percent: int, message: str) -> None:
        if progress:
            progress(percent, message)

    browser_cfg = dict(config.get("browser") or {})
    account = config.get("account") or {}
    step(8, "打开学习通首页")
    session = CxSession(browser_cfg, verbose=False)
    try:
        session.open(HOME_URL, wait=6)
        session.ensure_login(account.get("username", ""), account.get("password", ""))
        if "passport" in session.url:
            session.open(HOME_URL, wait=8)
        step(45, "读取课程列表")
        # 首页的课程列表是 iframe 里异步渲染的：一边等一边解析，直到读到课程或超时
        courses: List[Dict] = []
        frame = None
        deadline = time.time() + 30
        while time.time() < deadline and not courses:
            if frame is None:
                try:
                    for fr in session.page.get_frames():
                        if "visit/interaction" in (fr.url or ""):
                            frame = fr
                            break
                except Exception:
                    frame = None
            if frame is not None:
                try:
                    page_html = session._run_js(
                        frame, "return document.documentElement.outerHTML") or ""
                except Exception:
                    page_html = ""
                courses = parse_course_list_html(page_html)
            if not courses:
                # 兜底：有些账号的课程列表直接在主页文档里
                courses = parse_course_list_html(session.page.html or "")
            if not courses:
                time.sleep(1)
    finally:
        session.close()

    step(100, "读取到 %d 门课程" % len(courses))
    return courses


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------

def _text(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip() if el is not None else ""


def parse_chapters(page_html: str) -> List[Dict]:
    """解析章节树：单元 + 每节（编号/标题/knowledgeid/任务点数/状态）。"""
    doc = lxml_html.fromstring(page_html)
    chapters: List[Dict] = []
    for unit_el in doc.xpath('//div[contains(@class,"chapter_unit")]'):
        name_el = unit_el.xpath('.//div[contains(@class,"chapter_Thats_bnt")]//div[contains(@class,"catalog_name")]')
        unit = _text(name_el[0]) if name_el else ""
        unit = re.sub(r"^\d+\s*", "", unit)
        for item in unit_el.xpath('.//div[contains(@class,"chapter_item")][@onclick]'):
            onclick = item.get("onclick") or ""
            m = re.search(r"toOld\(\s*'(\d+)'\s*,\s*'(\d+)'", onclick)
            if not m:
                continue
            number = _text(item.xpath('.//span[contains(@class,"catalog_sbar")]')[0]) \
                if item.xpath('.//span[contains(@class,"catalog_sbar")]') else ""
            count = item.xpath('.//input[contains(@class,"knowledgeJobCount")]/@value')
            state = item.xpath('.//div[contains(@class,"catalog_state")]')
            chapters.append({
                "knowledgeid": m.group(2),
                "number": number,
                "title": (item.get("title") or "").strip(),
                "unit": unit,
                "jobs": int(count[0]) if count and count[0].isdigit() else 0,
                "state": _text(state[0]) if state else "",
            })
    return chapters


def extract_marg(page_html: str) -> Optional[dict]:
    """cards 页里内嵌的 mArg JSON（章节任务点数据）。"""
    idx = page_html.find("mArg = {")
    if idx < 0:
        return None
    start = page_html.find("{", idx)
    depth, in_str, esc = 0, False, False
    for i in range(start, len(page_html)):
        ch = page_html[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(page_html[start:i + 1])
                except ValueError:
                    return None
    return None


def _kind_of(type_name: str) -> str:
    t = (type_name or "").lower()
    if t in ("workid", "work"):
        return "work"
    if "video" in t:
        return "video"
    if "doc" in t:
        return "document"
    if "exam" in t:
        return "exam"
    return "other"


def parse_tasks(page_html: str, chapter: Dict, info: Dict[str, str]) -> List[Dict]:
    """解析一章里的任务点（作业/测验、视频、文档…）。"""
    data = extract_marg(page_html)
    if not data:
        return []
    tasks: List[Dict] = []
    for att in data.get("attachments") or []:
        prop = att.get("property") or {}
        kind = _kind_of(att.get("type") or "")
        name = (prop.get("name") or prop.get("title") or "").strip()
        chapter_title = "%s %s" % (chapter.get("number", ""), chapter.get("title", ""))
        if not name and kind == "work":
            name = "%s · 章节测验" % chapter_title.strip()
        task = {
            "kind": kind,
            "title": name or chapter.get("title") or "未命名任务点",
            "chapter_id": chapter.get("knowledgeid", ""),
            "chapter_title": "%s %s" % (chapter.get("number", ""), chapter.get("title", "")),
            "workid": (prop.get("workid") or "").strip(),
            "jobid": (att.get("jobid") or "").strip(),
            "state": "",
            "url": study_url(info, chapter.get("knowledgeid", "")),
        }
        if kind == "work" and not task["workid"]:
            m = re.search(r"work-([0-9a-f]{16,})", task["jobid"])
            task["workid"] = m.group(1) if m else ""
        tasks.append(task)
    return tasks


# ---------------------------------------------------------------------------
# 同步
# ---------------------------------------------------------------------------

def _cookies_from_page(page) -> Dict[str, str]:
    try:
        return {c["name"]: c["value"] for c in page.cookies(all_info=True) if c.get("name")}
    except Exception:
        return {}


def sync_course(config: Dict, url: str, progress=None, log=None, on_session=None) -> Dict:
    """打开课程页 -> 解析章节 -> 逐章取任务点。返回 {title, chapters, tasks}。"""
    from .page import CxSession  # 延迟导入，避免循环依赖

    def say(msg: str) -> None:
        if log:
            log(msg)

    def step(percent: int, msg: str) -> None:
        if progress:
            progress(percent, msg)
        say(msg)

    info = parse_course_url(url)
    account = config.get("account", {})
    step(5, "打开课程页")
    session = CxSession(config.get("browser", {}), verbose=False)
    if on_session is not None:
        try:
            on_session(session)
        except Exception:
            pass
    try:
        entry = middle_url(info)
        session.open(entry, wait=float(config.get("run", {}).get("wait_after_open", 6)))
        session.ensure_login(account.get("username", ""), account.get("password", ""))
        if "passport" in session.url:
            session.open(entry, wait=6)
        # 跳转后的课程页地址里带着这次会话有效的 enc，用它去请求 cards 页
        fresh_enc = enc_from_url(session.url)
        if fresh_enc:
            info["enc"] = fresh_enc
        step(15, "读取章节列表")
        page_html = ""
        # 章节树偶尔会短暂空白（页面还在渲染），给两次机会再报错
        for attempt in range(2):
            frame = None
            for _ in range(25):
                try:
                    frames = list(session.page.get_frames())
                except Exception:
                    frames = []
                for fr in frames:
                    try:
                        if "studentcourse" in (fr.url or ""):
                            frame = fr
                            break
                    except Exception:
                        continue
                if frame is not None:
                    break
                time.sleep(1)
            if frame is None:
                raise CourseError("没找到章节列表，可能这门课没加入或页面还没加载完")
            page_html = session._run_js(frame, "return document.documentElement.outerHTML") or ""
            if parse_chapters(page_html):
                break
            if attempt == 0:
                say("章节列表是空的，重新打开一次课程页")
                session.open(entry, wait=6)
                time.sleep(2)
        cookies = _cookies_from_page(session.page)
    finally:
        if on_session is not None:
            try:
                on_session(None)
            except Exception:
                pass
        session.close()

    chapters = parse_chapters(page_html)
    if not chapters:
        raise CourseError("章节解析为空：课程可能没有目录，或页面结构变了")
    for chapter in chapters:
        # 章节页地址：用当次有效的 enc 拼（运行时还会用 toOld 刷新，不怕过期）
        chapter["url"] = study_url(info, chapter.get("knowledgeid", ""))

    http = requests.Session()
    http.cookies.update(cookies)
    http.headers["User-Agent"] = config.get("browser", {}).get("user_agent") or "Mozilla/5.0"

    if not info.get("enc"):
        enc = resolve_enc(info, http)
        if enc:
            info["enc"] = enc
        else:
            say("没拿到 enc，章节页地址可能不完整（章节/任务点仍然可以同步）")

    title = ""
    tasks: List[Dict] = []
    pending = [c for c in chapters if c["jobs"] > 0]
    for i, chapter in enumerate(pending):
        percent = 15 + int(80 * i / max(len(pending), 1))
        step(percent, "同步任务点 %d/%d：%s %s" % (i + 1, len(pending), chapter["number"], chapter["title"]))
        try:
            resp = http.get(cards_url(info, chapter["knowledgeid"]), timeout=25)
        except requests.RequestException as exc:
            say("  跳过 %s：%s" % (chapter["title"], exc))
            continue
        if resp.status_code != 200:
            say("  跳过 %s：HTTP %s" % (chapter["title"], resp.status_code))
            continue
        if not title:
            data = extract_marg(resp.text) or {}
            title = (data.get("coursename") or "").strip()
        tasks.extend(parse_tasks(resp.text, chapter, info))
        # 一节可能有多个任务点（视频 + 章节测验…），每个任务点一个 cards 页
        for num in range(1, max(1, int(chapter.get("jobs") or 0))):
            try:
                more = http.get(cards_url(info, chapter["knowledgeid"], num), timeout=25)
            except requests.RequestException:
                continue
            if more.status_code == 200:
                tasks.extend(parse_tasks(more.text, chapter, info))

    step(100, "同步完成：%d 章，%d 个任务点" % (len(chapters), len(tasks)))
    return {"title": title or info["courseid"], "info": info,
            "chapters": chapters, "tasks": tasks}
