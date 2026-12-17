"""长期记忆：向量嵌入（硅基流动 BGE）+ Chroma 本地向量库。"""

from uuid import uuid4

import chromadb

from app.config import settings
from app.guard import embedding_gate
from app.llm import get_client

_collection = None


def _get_collection():
    global _collection
    if _collection is None:
        client = chromadb.PersistentClient(path=settings.chroma_path)
        _collection = client.get_or_create_collection(
            name="memories",
            metadata={"hnsw:space": "cosine"},  # 余弦相似度
        )
    return _collection


async def embed_texts(texts: list[str]) -> list[list[float]] | None:
    """调用 bge-m3 嵌入。返回 None = 降级信号（服务不可用/冷却中）。

    为什么返回 None 而不是抛异常：记忆是"锦上添花"的增强层，
    它挂了不该拖垮主对话。调用方拿到 None 后各自走兜底：
    读（检索）返回空、写（存记忆）跳过，两者都不算错误。
    """
    # 冷却期内直接走降级，不再发请求撞超时
    if embedding_gate.is_down():
        return None
    try:
        client = get_client()
        resp = await client.embeddings.create(
            model=settings.embedding_model,
            input=texts,
        )
    except Exception as e:
        # 静默降级 + 单条 warning（trip 里记），不向调用方抛错
        embedding_gate.trip(reason=type(e).__name__)
        return None
    embedding_gate.reset()  # 成功即自愈，退出冷却
    return [d.embedding for d in resp.data]


async def search(query: str, session_id: str, top_k: int = 0) -> list[str]:
    """根据用户消息检索最相关的长期记忆。嵌入不可用时返回空，主对话照常。"""
    top_k = top_k or settings.memory_top_k
    if not query.strip():
        return []
    emb = (await embed_texts([query]) or [None])[0]
    if emb is None:
        # 降级：没记忆就没记忆，人设照样生效
        return []
    col = _get_collection()
    if col.count() == 0:
        return []
    res = col.query(
        query_embeddings=[emb],
        n_results=min(top_k, col.count()),
        where={"session_id": session_id},
    )
    return res["documents"][0] if res["documents"] else []


async def add(session_id: str, text: str) -> bool:
    """存入一条长期记忆。与已有记忆高度相似的会被跳过（去重）。"""
    text = text.strip()
    if not text:
        return False
    emb = (await embed_texts([text]) or [None])[0]
    if emb is None:
        # 降级：本轮记忆丢了就丢了，不影响本次对话结果
        return False
    col = _get_collection()
    # 去重：余弦空间下 distance = 1 - 相似度；只在同一 session 内比较
    if col.get(where={"session_id": session_id}, limit=1)["ids"]:
        res = col.query(
            query_embeddings=[emb],
            n_results=1,
            where={"session_id": session_id},
        )
        dists = res["distances"][0] if res["distances"] else []
        if dists and 1 - dists[0] > settings.memory_dedup_threshold:
            return False
    col.add(
        ids=[f"mem_{uuid4().hex}"],
        embeddings=[emb],
        documents=[text],
        metadatas=[{"session_id": session_id}],
    )
    return True


def clear(session_id: str):
    _get_collection().delete(where={"session_id": session_id})
