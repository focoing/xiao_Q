"""记忆提炼：每轮对话结束后，用 LLM 从对话中提取值得长期记住的用户事实。"""

import json
import logging
import re

from app import memory
from app.config import settings
from app.guard import embedding_gate
from app.llm import get_client

logger = logging.getLogger(__name__)

EXTRACT_PROMPT = """你是记忆提取器。分析下面这轮对话，提取"值得长期记住的用户事实"。

只提取关于用户本人的稳定信息，例如：
- 喜好与习惯（喜欢什么、讨厌什么）
- 经历与背景（工作、学习、去过的地方）
- 在意的人（家人、朋友、宠物，包括名字）
- 计划与安排（面试、约会、旅行）
- 明显的情绪状态及原因（最近压力很大，因为项目赶工）

不要提取：闲聊内容、AI说过的话、无法确认的猜测。
每条用一句简短的中文陈述，用第三人称"用户"开头。

对话内容：
用户：{user}
小Q：{assistant}

严格输出 JSON（不要 markdown 代码块，不要解释）：
{{"memories": ["事实1", "事实2"]}}
没有值得记住的就输出 {{"memories": []}}"""


def _parse_json(content: str) -> dict:
    """容错解析：剥掉可能包裹的 ```json 代码块后再解析。"""
    content = content.strip()
    m = re.search(r"\{.*\}", content, re.DOTALL)
    if m:
        content = m.group(0)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return {}


async def extract_and_store(session_id: str, user_message: str, assistant_reply: str):
    """从一轮对话中提炼记忆并存入向量库。失败静默（不阻塞主对话）。"""
    # 提炼出的记忆最终要过 embedding 写入库；嵌入服务冷却中就没必要
    # 再调 LLM 提炼了——白花一次调用费，结果也存不进去
    if embedding_gate.is_down():
        return
    try:
        client = get_client()
        resp = await client.chat.completions.create(
            model=settings.model_name,
            messages=[
                {
                    "role": "user",
                    "content": EXTRACT_PROMPT.format(
                        user=user_message, assistant=assistant_reply
                    ),
                }
            ],
            temperature=0.1,
        )
        content = resp.choices[0].message.content or ""
        data = _parse_json(content)
        for fact in data.get("memories", []):
            if isinstance(fact, str) and fact.strip():
                await memory.add(session_id, fact)
    except Exception as e:
        # 记忆提炼失败不影响主流程；LLM 提炼环节自身挂了记一条 warning，
        # embedding 环节的降级日志由闸门负责，不重复记
        logger.warning("记忆提炼失败，本轮跳过（不影响主对话）：%s", e)
