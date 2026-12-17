"""LLM 小脑：会话分类/主题提取 + 每日成长建议。

脱敏原则：只把窗口标题喂给云端，且先截断、去掉长随机串，
避免把带 token 的完整 URL、邮箱等敏感内容送出本机。
"""

import json
import re

from openai import OpenAI

from .config import settings


def _client() -> OpenAI:
    if settings.llm_provider == "ollama":
        return OpenAI(
            base_url=f"{settings.ollama_base_url.rstrip('/')}/v1", api_key="ollama"
        )
    return OpenAI(
        base_url=settings.siliconflow_base_url, api_key=settings.siliconflow_api_key
    )


def _sanitize(title: str) -> str:
    # 截断超长标题，抹掉 URL/邮箱/长随机串，只保留描述性文字
    text = title[:120]
    text = re.sub(r"https?://\S+", "[链接]", text)
    text = re.sub(r"[\w.+-]+@[\w-]+\.+\w+", "[邮箱]", text)
    text = re.sub(r"\b[a-zA-Z0-9_\-]{32,}\b", "[串]", text)
    return text.strip()


def _chat(prompt: str, system: str, temperature: float) -> str:
    resp = _client().chat.completions.create(
        model=settings.model_name,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        temperature=temperature,
    )
    return resp.choices[0].message.content or ""


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?|```$", "", text, flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 模型偶尔会在 JSON 前后带一句废话，兜底截取最外层对象
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def analyze_sessions(sessions: list[dict]) -> list[dict]:
    """批量给未识别的会话打分类/主题/摘要，返回更新数据。"""
    items = [
        {
            "id": s["id"],
            "minutes": round(s["duration_s"] / 60, 1),
            "process": s["process"],
            "title": _sanitize(s["window_title"]),
        }
        for s in sessions
    ]
    prompt = (
        "对下列电脑使用会话逐条分析，返回 JSON：{\"results\":["
        "{\"id\":原样返回,\"category\":\"学习|娱乐|工作|摸鱼|其他\","
        "\"topic\":\"4字以内主题\",\"summary\":\"15字以内摘要\"}]}\n"
        f"会话列表：{json.dumps(items, ensure_ascii=False)}"
    )
    reply = _chat(prompt, "你是严格输出 JSON 的行为分析助手，不要输出其他文字。", 0.2)
    data = _extract_json(reply)
    minutes = {item["id"]: item["minutes"] for item in items}
    results = []
    for item in data.get("results", []):
        sid = item.get("id")
        if sid is None:
            continue
        results.append(
            {
                "id": sid,
                "minutes": minutes.get(sid, 0),
                "category": str(item.get("category", "其他"))[:8],
                "topic": str(item.get("topic", ""))[:20],
                "summary": str(item.get("summary", ""))[:60],
            }
        )
    return results


def daily_report(stats: dict) -> str:
    """根据当日统计生成成长建议（人设：温和引路人，语气自然有温度）。"""
    system = (
        "你是一只在用户屏幕角落陪伴学习的小宠物。根据用户今日的电脑活动统计，"
        "给一段简短的成长反馈：先肯定亮点，再温柔指出一个可以改进的点，"
        "最后给一条具体可行的小建议。语气亲切自然，可用少量表情，"
        "不要说教，不要列表式报告腔。控制在 120 字以内。"
    )
    reply = _chat(
        f"今日活动统计（分钟）：{json.dumps(stats, ensure_ascii=False)}",
        system,
        0.7,
    )
    return reply.strip()


REFLECT_SYSTEM = (
    "你是小Q的反思模块：只看精简摘要，不做长篇分析。\n"
    "任务：判断用户这段时间在做什么、有没有偏航或过度消耗，然后给出：\n"
    "1) insight：一句客观观察（30字内）；\n"
    "2) reminder：一句温和可执行的提醒（40字内），不值得提醒就留空串；\n"
    "3) note_title / note：只有这段活动确实值得沉淀时才写一条 markdown 复盘笔记"
    "（正文 120 字内），否则都留空串。\n"
    "要求：别重复摘要里的字面内容，别说教，严格输出 JSON。"
)


def reflect(summary: str, stats: dict, notes: list[str] | None = None) -> dict:
    """反思推理：精简摘要 + 今日统计 + 笔记片段 → 观察/提醒/复盘笔记。"""
    payload = {
        "活动摘要": summary,
        "今日统计": stats,
        "过往笔记片段": notes or [],
    }
    prompt = (
        json.dumps(payload, ensure_ascii=False)
        + '\n\n严格输出：{"insight":"","reminder":"","note_title":"","note":""}'
    )
    try:
        data = _extract_json(_chat(prompt, REFLECT_SYSTEM, 0.3))
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        "insight": str(data.get("insight", "")).strip()[:80],
        "reminder": str(data.get("reminder", "")).strip()[:80],
        "note_title": str(data.get("note_title", "")).strip()[:40],
        "note": str(data.get("note", "")).strip()[:800],
    }
