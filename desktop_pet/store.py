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

    def today_stats(self) -> dict:
        today = date.today().isoformat()
        with self._lock:
            rows = self._conn.execute(
            "SELECT category, topic, SUM(duration_s) AS total, COUNT(*) AS cnt"
            " FROM sessions WHERE started_at LIKE ? AND category IS NOT NULL"
            " GROUP BY category, topic ORDER BY total DESC",
            (f"{today}%",),
        ).fetchall()
        return {            "day": today,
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
