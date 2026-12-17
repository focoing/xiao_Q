"""时间线 RAG：把桌宠记录的活动会话 / 反思洞察 / 每日报告按天汇总进 Chroma，
让「上周在忙什么」「之前那次复盘怎么说的」这类跨天问题可被语义检索。

数据源只读打开 desktop_pet/data/pet.db；嵌入不可用时整体降级为空结果。
"""

import hashlib
import logging
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

import chromadb

from app import memory
from app.config import settings
from app.rag import _chunk

logger = logging.getLogger(__name__)

EMBED_BATCH = 16

_collection = None


def _col():
    global _collection
    if _collection is None:
        client = chromadb.PersistentClient(path=settings.chroma_path)
        _collection = client.get_or_create_collection(
            name="timeline",
            metadata={"hnsw:space": "cosine"},
        )
    return _collection


def _day_docs() -> dict[str, str]:
    """从桌宠库里按天拼出时间线文档；库不存在或缺表时返回空。"""
    path = Path(settings.pet_db_path)
    if not path.exists():
        return {}
    try:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
    except sqlite3.Error as exc:
        logger.warning("时间线源库打不开：%s", exc)
        return {}

    days: dict[str, dict[str, list[str]]] = defaultdict(
        lambda: {"act": [], "file": [], "ins": [], "report": []}
    )
    with closing(conn):
        try:
            rows = conn.execute(
                """SELECT substr(started_at,1,10) AS day, category, topic,
                   SUM(duration_s) AS total FROM sessions
                   WHERE category IS NOT NULL
                   GROUP BY day, category, topic ORDER BY day, total DESC"""
            ).fetchall()
            for r in rows:
                days[r["day"]]["act"].append(
                    f"{r['category']}·{r['topic']} {round(r['total'] / 60, 1)}分钟"
                )
        except sqlite3.Error:
            pass
        try:
            rows = conn.execute(
                """SELECT day, alias, ext, files, events FROM file_events
                   ORDER BY day, events DESC"""
            ).fetchall()
            for r in rows:
                days[r["day"]]["file"].append(
                    f"{r['alias']} {r['ext']} {r['files']}个文件/{r['events']}次"
                )
        except sqlite3.Error:
            pass
        try:
            rows = conn.execute(
                "SELECT day, state, content FROM insights ORDER BY id"
            ).fetchall()
            for r in rows:
                days[r["day"]]["ins"].append(f"[{r['state']}] {r['content']}")
        except sqlite3.Error:
            pass
        try:
            rows = conn.execute("SELECT day, content FROM reports").fetchall()
            for r in rows:
                days[r["day"]]["report"].append(r["content"])
        except sqlite3.Error:
            pass

    docs: dict[str, str] = {}
    for day, sec in days.items():
        lines = [f"日期：{day}"]
        if sec["act"]:
            lines.append("电脑活动：" + "；".join(sec["act"][:12]))
        if sec["file"]:
            lines.append("文件改动：" + "；".join(sec["file"][:8]))
        if sec["ins"]:
            lines.append("反思与提醒：" + "；".join(sec["ins"][:10]))
        if sec["report"]:
            lines.append("成长报告：" + "；".join(sec["report"]))
        docs[day] = "\n".join(lines)
    return docs


async def sync() -> int:
    """增量同步时间线：按天内容哈希判断变化。返回重建天数，-1 = 嵌入降级。"""
    docs = _day_docs()
    if not docs:
        return 0
    col = _col()
    rebuilt = 0
    for day, doc in docs.items():
        digest = hashlib.md5(doc.encode("utf-8")).hexdigest()
        existing = col.get(where={"day": day}, include=["metadatas"])
        metas = existing.get("metadatas") or []
        if metas and all((m or {}).get("hash") == digest for m in metas):
            continue
        chunks = _chunk(doc)
        if not chunks:
            continue
        embeddings: list[list[float]] = []
        for start in range(0, len(chunks), EMBED_BATCH):
            batch = await memory.embed_texts(chunks[start : start + EMBED_BATCH])
            if batch is None:
                return -1
            embeddings.extend(batch)
        col.delete(where={"day": day})
        col.add(
            ids=[f"timeline_{day}_{i}" for i in range(len(chunks))],
            embeddings=embeddings,
            documents=chunks,
            metadatas=[
                {"day": day, "chunk": i, "hash": digest} for i in range(len(chunks))
            ],
        )
        rebuilt += 1
    return rebuilt


async def search(query: str, top_k: int = 0) -> list[str]:
    """按语义检索过往某天的时间线片段；嵌入不可用/没索引时返回空。"""
    if not query.strip():
        return []
    top_k = top_k or settings.rag_top_k
    emb = (await memory.embed_texts([query]) or [None])[0]
    if emb is None:
        return []
    col = _col()
    if col.count() == 0:
        return []
    res = col.query(query_embeddings=[emb], n_results=min(top_k, col.count()))
    docs = (res.get("documents") or [[]])[0]
    metas = (res.get("metadatas") or [[]])[0]
    dists = (res.get("distances") or [[]])[0]
    snippets = []
    for doc, meta, dist in zip(docs, metas, dists):
        if 1 - float(dist) < settings.rag_min_score:
            continue
        day = (meta or {}).get("day", "未知日期")
        snippets.append(f"[时间线 {day}] {doc.strip()[:400]}")
    return snippets
