import asyncio
import json
import logging

from app import extractor, memory, storage
from app.config import settings
from app.llm import get_client
from app.persona import build_system_prompt

logger = logging.getLogger(__name__)

# 建流失败的退避重试：等待秒数列表，用完即走兜底
RETRY_BACKOFF = [1, 3]

# 兜底话术：硅基流动彻底不可用时，以小Q的口吻优雅认错，
# 用户看到的是一句人设化回复而不是报错页面
FALLBACK_REPLY = (
    "呜……小Q的大脑好像暂时连不上了（网络或服务在打盹）🥺 "
    "给我一两分钟缓一缓，再重新发一次消息好不好？刚才你说的小Q都记在心里了。"
)


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _build_messages(system_prompt: str, session_id: str):
    messages = [{"role": "system", "content": system_prompt}]
    history = storage.get_history(session_id, settings.max_history_turns * 2)
    for m in history:
        # storage 里存的 role 就是 user/assistant，与 OpenAI 格式一致
        messages.append({"role": m["role"], "content": m["content"]})
    return messages


async def _open_stream_with_retry(system_prompt: str, session_id: str):
    """带退避重试的建流：只在建流阶段重试，一旦开始吐字就不重试（避免重复输出）。"""
    client = get_client()
    last_err = None
    for attempt, backoff in enumerate([0] + RETRY_BACKOFF):
        if backoff:
            await asyncio.sleep(backoff)
        try:
            return await client.chat.completions.create(
                model=settings.model_name,
                messages=_build_messages(system_prompt, session_id),
                temperature=settings.chat_temperature,
                stream=True,
            )
        except Exception as e:
            last_err = e
            logger.warning("LLM 建流失败（第 %d 次）：%s", attempt + 1, e)
    raise last_err


async def chat_stream(session_id: str, user_message: str):
    storage.save_message(session_id, "user", user_message)

    # 分层记忆：SQLite 档案（稳定事实）+ 向量检索（模糊召回），嵌入不可用时自动降级
    profile = [p["content"] for p in storage.get_profile(session_id, 15)]
    recalled = await memory.search(user_message, session_id)
    memories = profile + [m for m in recalled if m not in profile]
    system_prompt = build_system_prompt(memories)

    chunks = []
    try:
        stream = await _open_stream_with_retry(system_prompt, session_id)
        async for chunk in stream:
            if chunk.choices and chunk.choices[0].delta.content:
                text = chunk.choices[0].delta.content
                chunks.append(text)
                yield _sse({"content": text})
    except Exception as e:
        # 主对话是核心功能，无法静默，但不向用户抛 500：
        # 流式输出一句人设化的兜底话术，前端照常收到 done
        logger.warning("LLM 主对话降级：重试后仍建流失败，输出兜底话术。原因：%s", e)
        reply = FALLBACK_REPLY
        yield _sse({"content": reply})
        yield _sse({"done": True})
        return

    reply = "".join(chunks)
    storage.save_message(session_id, "assistant", reply)

    # 后台异步提炼记忆，不阻塞 done 信号（用户无感知）
    asyncio.create_task(
        extractor.extract_and_store(session_id, user_message, reply)
    )

    yield _sse({"done": True})
