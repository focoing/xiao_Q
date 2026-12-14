"""聊天大脑（路线 A）：直接 import backend 的人设/长期记忆/对话历史，不起服务。

session_id 用 "default"，与原浏览器前端一致——小Q在桌宠形态直接继承
已有的聊天历史和长期记忆，认得你。
"""

import asyncio
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
# 历史库和 Chroma 向量库仍放在 backend/，延续已有数据（必须在 import app 前设置）
os.environ.setdefault("XIAOQ_DB", str(BACKEND_DIR / "xiaoq.db"))
os.environ.setdefault("XIAOQ_CHROMA_PATH", str(BACKEND_DIR / "chroma_data"))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app import extractor, memory, storage  # noqa: E402
from app.chat_service import FALLBACK_REPLY  # noqa: E402
from app.config import settings as backend_settings  # noqa: E402
from app.llm import get_client  # noqa: E402
from app.persona import build_system_prompt  # noqa: E402

SESSION_ID = "default"


async def _achat(user_message: str, activity_context: str, on_chunk) -> str:
    storage.save_message(SESSION_ID, "user", user_message)

    # 检索相关长期记忆，注入人设（嵌入不可用时自动降级为空）
    memories = await memory.search(user_message, SESSION_ID)
    system_prompt = build_system_prompt(memories)
    if activity_context:
        system_prompt += (
            "\n\n用户今天的主要电脑活动（相关时可自然提起，别罗列）：\n"
            + activity_context
        )

    messages = [{"role": "system", "content": system_prompt}]
    for m in storage.get_history(SESSION_ID, backend_settings.max_history_turns * 2):
        messages.append({"role": m["role"], "content": m["content"]})

    client = get_client()
    try:
        stream = await client.chat.completions.create(
            model=backend_settings.model_name,
            messages=messages,
            temperature=backend_settings.chat_temperature,
            stream=True,
        )
        chunks = []
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                text = chunk.choices[0].delta.content
                chunks.append(text)
                on_chunk(text)
        reply = "".join(chunks)
    except Exception:
        # 服务不可用时人设化兜底，用户看到的是小Q在打盹而不是报错
        reply = FALLBACK_REPLY
        on_chunk(reply)

    storage.save_message(SESSION_ID, "assistant", reply)
    # 后台提炼记忆（失败静默，不影响对话）
    try:
        await extractor.extract_and_store(SESSION_ID, user_message, reply)
    except Exception:
        pass
    return reply


def chat(user_message: str, activity_context: str = "", on_chunk=lambda t: None) -> str:
    """工作线程里调用的同步入口：每轮对话独立事件循环。"""
    return asyncio.run(_achat(user_message, activity_context, on_chunk))
