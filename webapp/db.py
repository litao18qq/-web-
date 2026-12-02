# -*- coding: utf-8 -*-
"""SQLite 存储：设置、账号、任务、日志、题目。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DB = os.path.join(ROOT, "data", "app.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    username   TEXT NOT NULL,
    password   TEXT NOT NULL,
    note       TEXT DEFAULT '',
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id  INTEGER,
    course_id   INTEGER,
    url         TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT 'dry',
    status      TEXT NOT NULL DEFAULT 'queued',
    stage       TEXT DEFAULT '',
    percent     INTEGER DEFAULT 0,
    total       INTEGER DEFAULT 0,
    answered    INTEGER DEFAULT 0,
    filled      INTEGER DEFAULT 0,
    saved       INTEGER DEFAULT 0,
    error       TEXT DEFAULT '',
    created_at  TEXT,
    started_at  TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS task_logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    ts      TEXT,
    level   TEXT,
    message TEXT
);
CREATE TABLE IF NOT EXISTS task_questions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     INTEGER NOT NULL,
    dom_index   INTEGER,
    idx         INTEGER,
    qtype       TEXT,
    type_name   TEXT,
    stem        TEXT,
    options     TEXT,
    blanks      TEXT,
    answer      TEXT,
    answer_text TEXT,
    unsure      INTEGER DEFAULT 0,
    min_score   REAL DEFAULT 1.0,
    filled      INTEGER
);
CREATE TABLE IF NOT EXISTS courses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER,
    courseid   TEXT,
    clazzid    TEXT,
    cpi        TEXT,
    enc        TEXT,
    title      TEXT,
    url        TEXT,
    status     TEXT DEFAULT 'pending',
    message    TEXT DEFAULT '',
    chapters   INTEGER DEFAULT 0,
    tasks      INTEGER DEFAULT 0,
    created_at TEXT,
    synced_at  TEXT
);
CREATE TABLE IF NOT EXISTS course_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    course_id   INTEGER NOT NULL,
    kind        TEXT,
    unit        TEXT,
    number      TEXT,
    title       TEXT,
    knowledgeid TEXT,
    workid      TEXT,
    jobid       TEXT,
    state       TEXT,
    url         TEXT,
    chapter_title TEXT,
    sort        INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_logs_task ON task_logs(task_id, id);
CREATE INDEX IF NOT EXISTS idx_q_task ON task_questions(task_id, id);
CREATE INDEX IF NOT EXISTS idx_citem ON course_items(course_id, kind, sort);
"""


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Database:
    def __init__(self, path: str = DEFAULT_DB):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """老数据库升级：缺的列补上，已有数据不动。"""
        question_columns = {row["name"] for row in conn.execute(
            "PRAGMA table_info(task_questions)")}
        if "blanks" not in question_columns:
            conn.execute("ALTER TABLE task_questions ADD COLUMN blanks TEXT")
        item_columns = {row["name"] for row in conn.execute(
            "PRAGMA table_info(course_items)")}
        if "chapter_title" not in item_columns:
            conn.execute("ALTER TABLE course_items ADD COLUMN chapter_title TEXT")
        task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        if "course_id" not in task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN course_id INTEGER")
        conn.commit()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    # -- 通用 ------------------------------------------------------------
    def query(self, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
        with self._lock, self._conn() as conn:
            return conn.execute(sql, params).fetchall()

    def query_one(self, sql: str, params: tuple = ()) -> Optional[sqlite3.Row]:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: tuple = ()) -> int:
        with self._lock, self._conn() as conn:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.lastrowid

    # -- 设置 ------------------------------------------------------------
    def get_settings(self) -> Dict[str, str]:
        return {row["key"]: row["value"] for row in self.query("SELECT key, value FROM settings")}

    def save_settings(self, data: Dict[str, Any]) -> None:
        with self._lock, self._conn() as conn:
            for key, value in data.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, "" if value is None else str(value)),
                )
            conn.commit()

    # -- 账号 ------------------------------------------------------------
    def list_accounts(self) -> List[sqlite3.Row]:
        return self.query("SELECT * FROM accounts ORDER BY id DESC")

    def add_account(self, username: str, password: str, note: str = "") -> int:
        return self.execute(
            "INSERT INTO accounts(username, password, note, created_at) VALUES(?,?,?,?)",
            (username.strip(), password, note.strip(), now()),
        )

    def get_account(self, account_id: int) -> Optional[sqlite3.Row]:
        return self.query_one("SELECT * FROM accounts WHERE id=?", (account_id,))

    def delete_account(self, account_id: int) -> None:
        self.execute("DELETE FROM accounts WHERE id=?", (account_id,))

    # -- 任务 ------------------------------------------------------------
    def create_task(self, account_id: int, url: str, mode: str, course_id: int = None) -> int:
        return self.execute(
            "INSERT INTO tasks(account_id, course_id, url, mode, status, stage, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (account_id, course_id, url.strip(), mode, "queued", "排队中", now()),
        )

    def get_task(self, task_id: int) -> Optional[sqlite3.Row]:
        return self.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))

    def list_tasks(self, limit: int = 50) -> List[sqlite3.Row]:
        return self.query("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))

    def update_task(self, task_id: int, **fields) -> None:
        if not fields:
            return
        keys = ", ".join("%s=?" % k for k in fields)
        self.execute("UPDATE tasks SET %s WHERE id=?" % keys, tuple(fields.values()) + (task_id,))

    def delete_task(self, task_id: int) -> None:
        self.execute("DELETE FROM task_logs WHERE task_id=?", (task_id,))
        self.execute("DELETE FROM task_questions WHERE task_id=?", (task_id,))
        self.execute("DELETE FROM tasks WHERE id=?", (task_id,))

    def stats(self) -> Dict[str, int]:
        row = self.query_one(
            "SELECT COUNT(*) AS tasks, COALESCE(SUM(total),0) AS questions, "
            "COALESCE(SUM(answered),0) AS answered, COALESCE(SUM(filled),0) AS filled, "
            "COALESCE(SUM(CASE WHEN status='running' THEN 1 ELSE 0 END),0) AS running "
            "FROM tasks"
        )
        accounts = self.query_one("SELECT COUNT(*) AS n FROM accounts")
        return {
            "tasks": row["tasks"] if row else 0,
            "questions": row["questions"] if row else 0,
            "answered": row["answered"] if row else 0,
            "filled": row["filled"] if row else 0,
            "running": row["running"] if row else 0,
            "accounts": accounts["n"] if accounts else 0,
        }

    # -- 日志 ------------------------------------------------------------
    def add_log(self, task_id: int, message: str, level: str = "info") -> None:
        self.execute(
            "INSERT INTO task_logs(task_id, ts, level, message) VALUES(?,?,?,?)",
            (task_id, now(), level, message),
        )

    def get_logs(self, task_id: int, after_id: int = 0, limit: int = 500) -> List[sqlite3.Row]:
        return self.query(
            "SELECT * FROM task_logs WHERE task_id=? AND id>? ORDER BY id LIMIT ?",
            (task_id, after_id, limit),
        )

    # -- 题目 ------------------------------------------------------------
    def replace_questions(self, task_id: int, questions: List[Any]) -> None:
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM task_questions WHERE task_id=?", (task_id,))
            for q in questions:
                options = [{"key": o.key, "label": o.label, "text": o.text} for o in q.options]
                blanks = list(q.blanks or [])
                answer = "".join(q.answer.keys) if q.answer and q.answer.keys else ""
                answer_text = q.answer.text if q.answer else ""
                filled = None if q.fill_ok is None else (1 if q.fill_ok else 0)
                conn.execute(
                    "INSERT INTO task_questions(task_id, dom_index, idx, qtype, type_name, stem, "
                    "options, blanks, answer, answer_text, unsure, min_score, filled) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (task_id, q.dom_index, q.index, q.qtype, q.type_name, q.stem,
                     json.dumps(options, ensure_ascii=False),
                     json.dumps(blanks, ensure_ascii=False), answer, answer_text,
                     q.unsure, q.min_score, filled),
                )
            conn.commit()

    def get_questions(self, task_id: int) -> List[sqlite3.Row]:
        return self.query("SELECT * FROM task_questions WHERE task_id=? ORDER BY id", (task_id,))

    def question_counts(self, task_id: int) -> Dict[str, int]:
        rows = self.query(
            "SELECT type_name, COUNT(*) AS n FROM task_questions WHERE task_id=? GROUP BY type_name",
            (task_id,),
        )
        return {row["type_name"]: row["n"] for row in rows}

    def reset_running_tasks(self) -> int:
        """进程重启后，把卡在 running 的任务标记为中断。"""
        rows = self.query("SELECT id FROM tasks WHERE status IN ('running','queued')")
        for row in rows:
            self.update_task(row["id"], status="failed", stage="中断",
                             error="服务重启导致任务中断", finished_at=now())
        return len(rows)

    # -- 课程 ------------------------------------------------------------
    def add_course(self, account_id: int, info: Dict, url: str, title: str = "") -> int:
        return self.execute(
            "INSERT INTO courses(account_id, courseid, clazzid, cpi, enc, title, url, "
            "status, message, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (account_id, info["courseid"], info["clazzid"], info["cpi"], info.get("enc", ""),
             title, url, "pending", "等待同步", now()),
        )

    def list_courses(self, status: Optional[str] = None) -> List[sqlite3.Row]:
        if status:
            return self.query("SELECT * FROM courses WHERE status=? ORDER BY id DESC", (status,))
        return self.query("SELECT * FROM courses ORDER BY id DESC")

    def add_discovered_course(self, account_id: int, item: Dict, url: str = "") -> Optional[int]:
        """把首页抓到的课程存成「待选择」；同一门课已经存在就跳过（返回 None）。"""
        exists = self.query_one(
            "SELECT id FROM courses WHERE account_id=? AND courseid=? AND clazzid=?",
            (account_id, item["courseid"], item["clazzid"]))
        if exists:
            return None
        return self.execute(
            "INSERT INTO courses(account_id, courseid, clazzid, cpi, enc, title, url, status, "
            "message, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (account_id, item["courseid"], item["clazzid"], item["cpi"], item.get("enc", ""),
             item.get("title", ""), url, "discovered", "待选择", now()))

    def get_course(self, course_id: int) -> Optional[sqlite3.Row]:
        return self.query_one("SELECT * FROM courses WHERE id=?", (course_id,))

    def update_course(self, course_id: int, **fields) -> None:
        if not fields:
            return
        keys = ", ".join("%s=?" % k for k in fields)
        self.execute("UPDATE courses SET %s WHERE id=?" % keys, tuple(fields.values()) + (course_id,))

    def delete_course(self, course_id: int) -> None:
        self.execute("DELETE FROM course_items WHERE course_id=?", (course_id,))
        self.execute("DELETE FROM courses WHERE id=?", (course_id,))

    def replace_course_items(self, course_id: int, chapters: List[Dict], tasks: List[Dict]) -> None:
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM course_items WHERE course_id=?", (course_id,))
            index = 0
            for chapter in chapters:
                index += 1
                conn.execute(
                    "INSERT INTO course_items(course_id, kind, unit, number, title, knowledgeid, "
                    "workid, jobid, state, url, sort) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (course_id, "chapter", chapter.get("unit", ""), chapter.get("number", ""),
                     chapter.get("title", ""), chapter.get("knowledgeid", ""), "", "",
                     chapter.get("state", ""), chapter.get("url", ""), index),
                )
            for task in tasks:
                index += 1
                conn.execute(
                    "INSERT INTO course_items(course_id, kind, unit, number, title, knowledgeid, "
                    "workid, jobid, state, url, chapter_title, sort) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (course_id, task.get("kind", "other"), "", "",
                     task.get("title", ""), task.get("chapter_id", ""), task.get("workid", ""),
                     task.get("jobid", ""), task.get("state", ""), task.get("url", ""),
                     task.get("chapter_title", ""), index),
                )
            conn.commit()

    def get_course_item(self, item_id: int) -> Optional[sqlite3.Row]:
        return self.query_one("SELECT * FROM course_items WHERE id=?", (item_id,))

    def get_course_items(self, course_id: int, kind: Optional[str] = None) -> List[sqlite3.Row]:
        if kind:
            return self.query(
                "SELECT * FROM course_items WHERE course_id=? AND kind=? ORDER BY sort",
                (course_id, kind))
        return self.query("SELECT * FROM course_items WHERE course_id=? ORDER BY sort", (course_id,))

    def course_progress(self, course_id: int) -> Dict[str, int]:
        """已刷进度：按章节的 state 统计（同步时从目录里读的「已完成」）。"""
        chapters = self.get_course_items(course_id, "chapter")
        total = len(chapters)
        done = sum(1 for c in chapters if (c["state"] or "").strip() == "已完成")
        return {"total": total, "done": done, "remaining": max(0, total - done)}

    def unfinished_chapters(self, course_id: int) -> List[sqlite3.Row]:
        """按目录顺序列出所有没刷完、且能打开地址的章节（含中间空档）。"""
        return [row for row in self.get_course_items(course_id, "chapter")
                if (row["state"] or "").strip() != "已完成" and (row["url"] or "").strip()]

    def update_chapter_states(self, course_id: int, states: Dict[str, str]) -> int:
        """用课程页实时读到的目录状态更新进度（只改章节 state）。"""
        updated = 0
        for kid, state in (states or {}).items():
            if not kid:
                continue
            self.execute(
                "UPDATE course_items SET state=? "
                "WHERE course_id=? AND kind='chapter' AND knowledgeid=?",
                (state or "", course_id, kid))
            updated += 1
        return updated

    def first_unfinished_chapter(self, course_id: int) -> Optional[sqlite3.Row]:
        """按目录顺序找第一门没刷完的章节（不让跳着刷）。"""
        for row in self.get_course_items(course_id, "chapter"):
            if (row["state"] or "").strip() != "已完成" and row["url"]:
                return row
        return None

    def active_video_task(self, course_id: int) -> Optional[sqlite3.Row]:
        """这门课正在排队/运行的刷课任务（用于按钮变成「取消添加」）。"""
        return self.query_one(
            "SELECT * FROM tasks WHERE course_id=? AND mode='video' "
            "AND status IN ('queued','running') ORDER BY id DESC LIMIT 1", (course_id,))

    def delete_tasks(self, task_ids: List[int]) -> int:
        count = 0
        for task_id in task_ids:
            self.delete_task(task_id)
            count += 1
        return count

    def course_item_counts(self, course_id: int) -> Dict[str, int]:
        rows = self.query(
            "SELECT kind, COUNT(*) AS n FROM course_items WHERE course_id=? GROUP BY kind",
            (course_id,))
        return {row["kind"]: row["n"] for row in rows}

    def reset_running_courses(self) -> int:
        rows = self.query("SELECT id FROM courses WHERE status='syncing'")
        for row in rows:
            self.update_course(row["id"], status="failed", message="服务重启导致同步中断")
        return len(rows)
