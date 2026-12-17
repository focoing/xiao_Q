"""笔记 RAG：本地 Markdown / TXT / PDF → 切块 → 嵌入 → Chroma，供复盘检索。

隐私边界：
- 索引只落在本机 Chroma 目录，文件路径/内容都不出本机；
- 只有检索命中的少量片段（默认 3 段、每段截断 400 字）才会随反思请求送去 LLM，
  可在 XIAOQ_NOTES_TO_CLOUD=0 时整条链路关闭；
- 嵌入不可用时整体降级为空结果，不影响对话与复盘主流程。
"""

import hashlib
import logging
import re
from pathlib import Path

import chromadb

from app import memory
from app.config import settings

logger = logging.getLogger(__name__)

SUPPORTED = {".md", ".markdown", ".txt", ".pdf"}
CHUNK_CHARS = 600  # 中文按字符切，600 字约等于一个自然段群
CHUNK_OVERLAP = 80  # 相邻块留一点重叠，避免一句话被拦腰截断
EMBED_BATCH = 16

_collection = None


def _col():
    global _collection
    if _collection is None:
        client = chromadb.PersistentClient(path=settings.chroma_path)
        _collection = client.get_or_create_collection(
            name="notes",
            metadata={"hnsw:space": "cosine"},
        )
    return _collection


def notes_dir() -> Path:
    return Path(settings.notes_dir)


def _is_hidden(path: Path, root: Path) -> bool:
    try:
        rel = path.relative_to(root)
    except ValueError:
        return True
    return any(part.startswith(".") for part in rel.parts)


def _iter_notes(root: Path):
    if not root.exists():
        return
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in SUPPORTED:
            continue
        if _is_hidden(path, root):
            continue
        yield path


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        logger.warning("未安装 pypdf，跳过 PDF 笔记：%s", path.name)
        return ""
    try:
        return "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
    except Exception as exc:
        logger.warning("PDF 解析失败，跳过 %s：%s", path.name, exc)
        return ""


def _read(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        return _read_pdf(path)
    return path.read_text(encoding="utf-8", errors="ignore")


def _chunk(text: str) -> list[str]:
    """按段落聚合切块：优先在空行/标题边界断开，超长段落再按字符兜底切。"""
    text = re.sub(r"\n{3,}", "\n\n", text or "").strip()
    if not text:
        return []
    blocks: list[str] = []
    for block in text.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        if len(block) <= CHUNK_CHARS:
            blocks.append(block)
            continue
        step = CHUNK_CHARS - CHUNK_OVERLAP
        for start in range(0, len(block), step):
            piece = block[start : start + CHUNK_CHARS].strip()
            if piece:
                blocks.append(piece)

    chunks: list[str] = []
    current = ""
    for block in blocks:
        if current and len(current) + len(block) + 2 > CHUNK_CHARS:
            chunks.append(current)
            current = current[-CHUNK_OVERLAP:] + "\n\n" + block
        else:
            current = f"{current}\n\n{block}" if current else block
    if current.strip():
        chunks.append(current.strip())
    return chunks


def _doc_id(source: str, index: int) -> str:
    return "note_" + hashlib.md5(f"{source}:{index}".encode()).hexdigest()


async def sync(force: bool = False) -> int:
    """增量同步笔记目录：只重建时间戳变化的文件。返回重建文件数，-1 = 降级跳过。"""
    root = notes_dir()
    if not root.exists():
        return 0
    col = _col()
    rebuilt = 0
    current_sources: set[str] = set()
    for path in _iter_notes(root):
        rel = path.relative_to(root).as_posix()
        current_sources.add(rel)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        # 用 Chroma 里的 mtime 元数据做增量判断，避免额外维护索引文件
        existing = col.get(where={"source": rel}, limit=1)
        metas = existing.get("metadatas") or []
        if not force and metas and abs(float(metas[0].get("mtime", 0)) - mtime) < 1:
            continue

        chunks = _chunk(_read(path))
        if not chunks:
            continue
        embeddings: list[list[float]] = []
        for start in range(0, len(chunks), EMBED_BATCH):
            batch = await memory.embed_texts(chunks[start : start + EMBED_BATCH])
            if batch is None:  # 嵌入服务冷却中：索引保持原样，下次再同步
                return -1
            embeddings.extend(batch)

        col.delete(where={"source": rel})
        col.add(
            ids=[_doc_id(rel, i) for i in range(len(chunks))],
            embeddings=embeddings,
            documents=chunks,
            metadatas=[
                {"source": rel, "mtime": mtime, "chunk": i} for i in range(len(chunks))
            ],
        )
        rebuilt += 1

    # 清理已删除/改名文件的残留块：Chroma 里存在但磁盘上已不存在的 source
    existing = col.get(include=["metadatas"])
    stale = set()
    for m in existing.get("metadatas") or []:
        source = (m or {}).get("source")
        if source and source not in current_sources:
            stale.add(source)
    for source in stale:
        col.delete(where={"source": source})
    return rebuilt


async def search(query: str, top_k: int = 0) -> list[str]:
    """按语义检索笔记片段。嵌入不可用/没索引时返回空列表。"""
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
        source = (meta or {}).get("source", "笔记")
        snippets.append(f"[笔记 {source}] {doc.strip()[:400]}")
    return snippets
