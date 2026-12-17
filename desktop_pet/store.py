"""SQLite 存储：活动会话时间线 + 每日成长报告。"""

import sqlite3
import threading
from datetime import date
from pathlib import Path


class Store:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._init_db()

    def _init_db(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                duration_s REAL NOT NULL,
                window_title TEXT NOT NULL,
                process TEXT NOT NULL,
                category TEXT,
                topic TEXT,
                summary TEXT
            );
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL UNIQUE,
                content TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS file_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                alias TEXT NOT NULL,
                ext TEXT NOT NULL,
                files INTEGER NOT NULL DEFAULT 0,
                events INTEGER NOT NULL DEFAULT 0,
                summarized INTEGER NOT NULL DEFAULT 0,
                UNIQUE(day, alias, ext)
            );
            CREATE TABLE IF NOT EXISTS insights (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                state TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day TEXT NOT NULL,
                path TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                due_at TEXT NOT NULL,
                text TEXT NOT NULL,
                done INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def insert_session(
        self, started_at: str, ended_at: str, duration_s: float, title: str, process: str
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO sessions (started_at, ended_at, duration_s, window_title, process)"
                " VALUES (?, ?, ?, ?, ?)",
                (started_at, ended_at, duration_s, title, process),
            )
            self._conn.commit()
            return cur.lastrowid

    def unanalyzed(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sessions WHERE category IS NULL ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_analysis(
        self, session_id: int, category: str, topic: str, summary: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET category=?, topic=?, summary=? WHERE id=?",
                (category, topic, summary, session_id),
            )
            self._conn.commit()

    def day_stats(self, day: str) -> dict:
        with self._lock:
            rows = self._conn.execute(
                "SELECT category, topic, SUM(duration_s) AS total, COUNT(*) AS cnt"
                " FROM sessions WHERE started_at LIKE ? AND category IS NOT NULL"
                " GROUP BY category, topic ORDER BY total DESC",
                (f"{day}%",),
            ).fetchall()
        return {
            "day": day,
            "items": [
                {
                    "category": r["category"],
                    "topic": r["topic"],
                    "minutes": round(r["total"] / 60, 1),
                    "sessions": r["cnt"],
                }
                for r in rows
            ],
        }

    def today_stats(self) -> dict:
        return self.day_stats(date.today().isoformat())

    def range_stats(self, start_day: str, end_day: str) -> dict:
        """区间活动统计：按天聚合，日期格式 YYYY-MM-DD（含边界）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT substr(started_at,1,10) AS day, category, topic,"
                " SUM(duration_s) AS total, COUNT(*) AS cnt FROM sessions"
                " WHERE substr(started_at,1,10) BETWEEN ? AND ? AND category IS NOT NULL"
                " GROUP BY day, category, topic ORDER BY day DESC, total DESC",
                (start_day, end_day),
            ).fetchall()
        days: dict[str, list[dict]] = {}
        for r in rows:
            days.setdefault(r["day"], []).append(
                {
                    "category": r["category"],
                    "topic": r["topic"],
                    "minutes": round(r["total"] / 60, 1),
                    "sessions": r["cnt"],
                }
            )
        return {
            "start": start_day,
            "end": end_day,
            "days": [{"day": d, "items": items} for d, items in days.items()],
        }

    def search_insights(self, since_day: str, keyword: str = "", limit: int = 30) -> list[dict]:
        """按起始日期（含）和可选关键词查历史反思/提醒记录。"""
        with self._lock:
            if keyword:
                rows = self._conn.execute(
                    "SELECT day, state, content FROM insights"
                    " WHERE day >= ? AND content LIKE ? ORDER BY id DESC LIMIT ?",
                    (since_day, f"%{keyword}%", limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT day, state, content FROM insights"
                    " WHERE day >= ? ORDER BY id DESC LIMIT ?",
                    (since_day, limit),
                ).fetchall()
        return [dict(r) for r in rows]

    def save_report(self, day: str, content: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO reports (day, content) VALUES (?, ?)"
                " ON CONFLICT(day) DO UPDATE SET content=excluded.content",
                (day, content),
            )
            self._conn.commit()

    def get_report(self, day: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT content FROM reports WHERE day=?", (day,)
            ).fetchone()
        return row["content"] if row else None

    # ---- 文件观测（由 FileWatcher 批量 flush 进来）----
    def add_file_events(self, rows) -> None:
        if not rows:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT INTO file_events (day, alias, ext, files, events)"
                " VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(day, alias, ext) DO UPDATE SET"
                " files = file_events.files + excluded.files,"
                " events = file_events.events + excluded.events",
                list(rows),
            )
            self._conn.commit()

    def unsummarized_files(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM file_events WHERE summarized=0 ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_files_summarized(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self._conn.executemany(
                "UPDATE file_events SET summarized=1 WHERE id=?", [(i,) for i in ids]
            )
            self._conn.commit()

    # ---- 状态机轨迹 / 复盘笔记 ----
    def save_insight(self, day: str, state: str, content: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO insights (day, state, content, created_at)"
                " VALUES (?, ?, ?, datetime('now', 'localtime'))",
                (day, state, content),
            )
            self._conn.commit()

    def today_insights(self, day: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT state, content, created_at FROM insights"
                " WHERE day=? ORDER BY id DESC",
                (day,),
            ).fetchall()
        return [dict(r) for r in rows]

    def add_note(self, day: str, path: str, title: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO notes (day, path, title, created_at)"
                " VALUES (?, ?, ?, datetime('now', 'localtime'))",
                (day, path, title),
            )
            self._conn.commit()

    def recent_insights(self, state: str, since: str, limit: int = 20) -> list[str]:
        """取某类状态机产物（如 REMINDER）的近期内容，用于去重冷却。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT content FROM insights WHERE state=? AND created_at>=?"
                " ORDER BY id DESC LIMIT ?",
                (state, since, limit),
            ).fetchall()
        return [r["content"] for r in rows]

    # ---- 提醒（由 LLM 工具或托盘创建，主线程定时器负责弹出）----
    def add_reminder(self, due_at: str, text: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO reminders (due_at, text, created_at)"
                " VALUES (?, ?, datetime('now', 'localtime'))",
                (due_at, text),
            )
            self._conn.commit()
            return cur.lastrowid

    def due_reminders(self, now: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM reminders WHERE done=0 AND due_at<=? ORDER BY due_at",
                (now,),
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_reminder_done(self, reminder_id: int) -> None:
        with self._lock:
            self._conn.execute("UPDATE reminders SET done=1 WHERE id=?", (reminder_id,))
            self._conn.commit()
