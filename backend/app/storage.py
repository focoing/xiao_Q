import sqlite3
from contextlib import closing

from app.config import settings


def _connect():
    conn = sqlite3.connect(settings.db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with closing(_connect()) as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        # 长期用户档案：结构化事实（向量库负责模糊召回，这里负责稳定、可枚举）
        conn.execute(
            """CREATE TABLE IF NOT EXISTS user_profile (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                content TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'chat',
                confidence REAL NOT NULL DEFAULT 0.8,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(session_id, content)
            )"""
        )
        conn.commit()


def save_message(session_id: str, role: str, content: str):
    with closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO messages (session_id, role, content) VALUES (?, ?, ?)",
            (session_id, role, content),
        )
        conn.commit()


def get_history(session_id: str, limit: int):
    with closing(_connect()) as conn:
        rows = conn.execute(
            """SELECT role, content FROM messages
            WHERE session_id = ? ORDER BY id DESC LIMIT ?""",
            (session_id, limit),
        ).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def clear_history(session_id: str):
    with closing(_connect()) as conn:
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.commit()


def upsert_profile(
    session_id: str,
    kind: str,
    content: str,
    source: str = "chat",
    confidence: float = 0.8,
) -> bool:
    """写入一条长期档案事实。已存在则只刷新时间/置信度，返回 False。"""
    content = content.strip()
    if not content:
        return False
    with closing(_connect()) as conn:
        exists = conn.execute(
            "SELECT id FROM user_profile WHERE session_id=? AND content=?",
            (session_id, content),
        ).fetchone()
        if exists:
            conn.execute(
                """UPDATE user_profile SET kind=?, source=?,
                   confidence=max(confidence, ?), updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (kind, source, confidence, exists["id"]),
            )
            conn.commit()
            return False
        conn.execute(
            """INSERT INTO user_profile (session_id, kind, content, source, confidence)
               VALUES (?, ?, ?, ?, ?)""",
            (session_id, kind, content, source, confidence),
        )
        conn.commit()
        return True


def get_profile(session_id: str, limit: int = 40) -> list[dict]:
    """按最近更新优先取档案，注入对话时用。"""
    with closing(_connect()) as conn:
        rows = conn.execute(
            """SELECT kind, content, confidence FROM user_profile
               WHERE session_id=? ORDER BY updated_at DESC, id DESC LIMIT ?""",
            (session_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def clear_profile(session_id: str):
    with closing(_connect()) as conn:
        conn.execute("DELETE FROM user_profile WHERE session_id = ?", (session_id,))
        conn.commit()
