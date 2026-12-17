"""聊天大脑（路线 A）：直接 import backend 的人设/长期记忆/对话历史，不起服务。

session_id 用 "default"，与原浏览器前端一致——小Q在桌宠形态直接继承
已有的聊天历史和长期记忆，认得你。

对话形态：原生 OpenAI function calling（流式）。模型可以调用本地工具
（查笔记/查活动/写笔记/设提醒）以及可选的只读 MCP 工具，答不上来就去查，
而不是凭记忆编。
"""

import asyncio
import os
import sys
import threading
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
# 历史库和 Chroma 向量库仍放在 backend/，延续已有数据（必须在 import app 前设置）
os.environ.setdefault("XIAOQ_DB", str(BACKEND_DIR / "xiaoq.db"))
os.environ.setdefault("XIAOQ_CHROMA_PATH", str(BACKEND_DIR / "chroma_data"))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import extractor, memory, rag, storage, timeline  # noqa: E402
from app.chat_service import FALLBACK_REPLY  # noqa: E402
from app.config import settings as backend_settings  # noqa: E402
from app.llm import get_client  # noqa: E402
from app.persona import build_system_prompt  # noqa: E402

from . import tools  # noqa: E402
from .config import settings as pet_settings  # noqa: E402
from .store import Store  # noqa: E402

# 桌宠不起 FastAPI，不会走 backend 的 lifespan 建表，这里补一次幂等初始化
storage.init_db()

SESSION_ID = "default"

# 工具调用最多来回几轮：够模型「查一次 → 再补一次」，防止死循环烧钱
MAX_TOOL_ROUNDS = 3
# 单个工具结果回填给模型的最大长度，防上下文被截断
TOOL_RESULT_LIMIT = 1500

TOOL_PROMPT = (
    "\n\n你有工具可以查本地笔记、查活动统计、查历史时间线/反思/报告、写笔记、设提醒。"
    "用户问到具体事实（'我上次记的''昨天在忙什么''之前提醒过我什么'）时，先用工具确认再回答，不要凭印象编。"
)


async def _pre_retrieve(user_message: str) -> list[str]:
    """不依赖模型调工具的前置检索：笔记 + 时间线各取少量带阈值片段。"""
    if not pet_settings.notes_to_cloud:
        return []
    try:
        notes, history = await asyncio.gather(
            rag.search(user_message, top_k=2),
            timeline.search(user_message, top_k=2),
        )
    except Exception:
        return []
    return (notes + history)[:4]


async def _stream_once(client, messages: list[dict], tool_list: list[dict], on_chunk):
    """一次流式请求，返回 (正文, 工具调用列表)。"""
    kwargs = {"model": backend_settings.model_name, "messages": messages,
              "temperature": backend_settings.chat_temperature, "stream": True}
    if tool_list:
        kwargs["tools"] = tool_list

    stream = await client.chat.completions.create(**kwargs)
    parts: list[str] = []
    calls: dict[int, dict] = {}
    async for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta is None:
            continue
        if delta.content:
            parts.append(delta.content)
            on_chunk(delta.content)
        for tc in delta.tool_calls or []:
            slot = calls.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
            if tc.id and not slot["id"]:
                slot["id"] = tc.id
            fn = getattr(tc, "function", None)
            if fn is not None:
                if fn.name and not slot["name"]:
                    slot["name"] = fn.name
                if fn.arguments:
                    slot["arguments"] += fn.arguments
    ordered = [calls[i] for i in sorted(calls) if calls[i]["name"]]
    return "".join(parts), ordered


def _assistant_tool_message(reply: str, calls: list[dict]) -> dict:
    return {
        "role": "assistant",
        "content": reply or None,
        "tool_calls": [
            {
                "id": call["id"] or f"call_{index}",
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"] or "{}"},
            }
            for index, call in enumerate(calls)
        ],
    }


async def _achat(
    user_message: str, activity_context: str, on_chunk, store: Store
) -> str:
    storage.save_message(SESSION_ID, "user", user_message)

    # 分层记忆注入：SQLite 档案（稳定事实）在前，向量检索（模糊召回）在后
    profile = [p["content"] for p in storage.get_profile(SESSION_ID, 15)]
    recalled = await memory.search(user_message, SESSION_ID)
    memories = profile + [m for m in recalled if m not in profile]
    system_prompt = build_system_prompt(memories)
    related = await _pre_retrieve(user_message)
    if related:
        system_prompt += (
            "\n\n本地检索到的可能相关资料（与当前问题无关就忽略，不要提及检索过程）：\n"
            + "\n".join(related)
        )
    if activity_context:
        system_prompt += (
            "\n\n用户今天的主要电脑活动（相关时可自然提起，别罗列）：\n"
            + activity_context
        )

    messages = [{"role": "system", "content": system_prompt}]
    for m in storage.get_history(SESSION_ID, backend_settings.max_history_turns * 2):
        messages.append({"role": m["role"], "content": m["content"]})

    client = get_client()
    tool_list = tools.build_tools()
    if tool_list:
        messages[0]["content"] += TOOL_PROMPT

    reply = ""
    try:
        for round_index in range(MAX_TOOL_ROUNDS + 1):
            active_tools = tool_list if round_index < MAX_TOOL_ROUNDS else []
            try:
                reply, calls = await _stream_once(client, messages, active_tools, on_chunk)
            except Exception:
                # 网关不支持 tools 时退回纯聊天（只在本轮还没吐字时降级）
                if round_index == 0 and active_tools and not reply.strip():
                    reply, calls = await _stream_once(client, messages, [], on_chunk)
                else:
                    raise
            if not calls:
                break
            messages.append(_assistant_tool_message(reply, calls))
            results = await asyncio.gather(
                *(tools.execute(c["name"], c["arguments"], store) for c in calls)
            )
            for index, (call, result) in enumerate(zip(calls, results)):
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"] or f"call_{index}",
                        "content": result[:TOOL_RESULT_LIMIT],
                    }
                )
    except Exception:
        # 服务不可用时人设化兜底，用户看到的是小Q在打盹而不是报错
        reply = FALLBACK_REPLY
        on_chunk(reply)

    storage.save_message(SESSION_ID, "assistant", reply)
    # 后台线程提炼记忆：不阻塞气泡结束，也避免随本轮事件循环关闭被取消
    def _extract():
        try:
            asyncio.run(extractor.extract_and_store(SESSION_ID, user_message, reply))
        except Exception:
            pass

    threading.Thread(target=_extract, daemon=True).start()
    return reply


def chat(
    user_message: str,
    activity_context: str = "",
    on_chunk=lambda t: None,
    store: Store | None = None,
) -> str:
    """工作线程里调用的同步入口：每轮对话独立事件循环。"""
    store = store or Store(pet_settings.db_path)
    return asyncio.run(_achat(user_message, activity_context, on_chunk, store))
