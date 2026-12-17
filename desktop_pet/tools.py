"""聊天工具集：让小Q真正伸手查库、写字、定提醒，而不是凭记忆编。

只注册少量高价值工具（4 个本地 + 可选 MCP 只读工具）：
工具太多模型反而挑错，这是经验。
"""

import json
from datetime import datetime, timedelta

from .config import settings  # 先导入：把 backend 注入 sys.path

from app import rag, timeline  # noqa: E402

TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "search_notes",
            "description": "语义检索用户本地的历史笔记（Markdown/PDF）。当用户问'我之前记过什么''上次研究到哪了'时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词或自然语言问题"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_activity",
            "description": "查询用户某一天的电脑活动统计（分类、主题、分钟数）。用户问'我昨天在忙什么''这周学了多久'时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "day": {
                        "type": "string",
                        "description": "日期，格式 YYYY-MM-DD；不传默认今天",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_activity_range",
            "description": "查询一段日期范围内的电脑活动统计（按天汇总）。用户问'上周我在忙什么''这周学了多少'时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "start_day": {"type": "string", "description": "起始日期 YYYY-MM-DD（含）"},
                    "end_day": {"type": "string", "description": "结束日期 YYYY-MM-DD（含），不传默认今天"},
                },
                "required": ["start_day"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_insights",
            "description": "查过往的反思、提醒记录（状态机的观察与建议）。用户问'之前提醒过我什么''我前阵子状态怎么样'时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "days": {"type": "integer", "description": "往回查多少天，默认 7"},
                    "keyword": {"type": "string", "description": "可选关键词过滤"},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_history",
            "description": "语义检索过往每日活动时间线、反思与成长报告。适合模糊回溯类问题，如'我上次赶工那几天在干什么'。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "自然语言问题或关键词"}
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_daily_report",
            "description": "读取某一天的成长报告。用户问'今天/昨天的成长报告说了什么'时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "day": {"type": "string", "description": "日期 YYYY-MM-DD，不传默认今天"}
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_note",
            "description": "把一段结论、计划或复盘写成一条本地 Markdown 笔记。只在用户明确想记下来、或内容确实值得沉淀时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "笔记标题，不超过 20 字"},
                    "content": {"type": "string", "description": "Markdown 正文"},
                },
                "required": ["title", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_reminder",
            "description": "设置一个本地定时提醒，到点桌宠会弹气泡。用户说'提醒我 20 分钟后休息''下午三点叫我开会'时使用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "due_at": {
                        "type": "string",
                        "description": "触发时间，格式 YYYY-MM-DD HH:MM（24 小时制，本地时间）",
                    },
                    "text": {"type": "string", "description": "提醒内容，一句话"},
                },
                "required": ["due_at", "text"],
            },
        },
    },
]


def build_tools() -> list[dict]:
    """本地工具 + 已连接的只读 MCP 工具。"""
    from . import mcp

    return TOOL_SPECS + mcp.tool_specs()


async def _search_notes(args: dict, store) -> str:
    if not settings.notes_to_cloud:
        return "已关闭云端资料检索（XIAOQ_NOTES_TO_CLOUD=0），无法读取笔记内容。"
    query = str(args.get("query", "")).strip()
    if not query:
        return "缺少查询关键词。"
    hits = await rag.search(query, top_k=3)
    if not hits:
        return "本地笔记里没有检索到相关内容（也可能索引还没同步）。"
    return "\n".join(hits)


def _parse_day(raw: str) -> str | None:
    raw = raw.strip()
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


async def _get_activity_range(args: dict, store) -> str:
    end_day = _parse_day(str(args.get("end_day", "")).strip()) or datetime.now().date().isoformat()
    start_raw = str(args.get("start_day", "")).strip()
    start_day = _parse_day(start_raw)
    if start_day is None:
        return "start_day 格式无法识别，请用 YYYY-MM-DD。"
    if start_day > end_day:
        return "起始日期晚于结束日期。"
    stats = store.range_stats(start_day, end_day)
    if not stats["days"]:
        return f"{start_day} ~ {end_day} 没有记录到活动数据。"
    lines = []
    for day in stats["days"][:14]:
        parts = "；".join(
            f"{i['category']}·{i['topic']} {i['minutes']}分钟" for i in day["items"][:8]
        )
        lines.append(f"{day['day']}：{parts}")
    return f"{start_day} ~ {end_day} 活动统计：\n" + "\n".join(lines)


async def _search_insights(args: dict, store) -> str:
    try:
        days = max(1, min(int(args.get("days", 7)), 90))
    except (TypeError, ValueError):
        days = 7
    keyword = str(args.get("keyword", "")).strip()
    since = (datetime.now() - timedelta(days=days - 1)).date().isoformat()
    rows = store.search_insights(since, keyword)
    if not rows:
        return f"近 {days} 天没有符合条件的反思/提醒记录。"
    return "\n".join(f"[{r['day']} {r['state']}] {r['content']}" for r in rows)


async def _search_history(args: dict, store) -> str:
    if not settings.notes_to_cloud:
        return "已关闭云端资料检索（XIAOQ_NOTES_TO_CLOUD=0），无法读取历史时间线。"
    query = str(args.get("query", "")).strip()
    if not query:
        return "缺少查询关键词。"
    hits = await timeline.search(query, top_k=3)
    if not hits:
        return "时间线里没有检索到相关记录。"
    return "\n".join(hits)


async def _get_daily_report(args: dict, store) -> str:
    raw = str(args.get("day", "")).strip()
    day = _parse_day(raw) if raw else datetime.now().date().isoformat()
    if day is None:
        return "day 格式无法识别，请用 YYYY-MM-DD。"
    report = store.get_report(day)
    if not report:
        return f"还没有 {day} 的成长报告。"
    return report


async def _get_activity(args: dict, store) -> str:
    day = str(args.get("day", "")).strip() or None
    stats = store.day_stats(day) if day else store.today_stats()
    if not stats["items"]:
        return f"{stats['day']} 没有记录到活动数据。"
    lines = [
        f"{item['category']}·{item['topic']} {item['minutes']}分钟（{item['sessions']}段）"
        for item in stats["items"][:10]
    ]
    return f"{stats['day']} 活动统计：\n" + "\n".join(lines)


async def _create_note(args: dict, store) -> str:
    from .agent import _write_note

    title = str(args.get("title", "")).strip() or "随手记"
    body = str(args.get("content", "")).strip()
    if not body:
        return "笔记内容为空，没有写入。"
    path = _write_note(title, body)
    store.add_note(datetime.now().date().isoformat(), str(path), title)
    # 新笔记立刻进索引，之后能被检索到
    try:
        await rag.sync()
    except Exception:
        pass
    return f"已写入笔记：{path.name}"


async def _set_reminder(args: dict, store) -> str:
    raw = str(args.get("due_at", "")).strip().replace("/", "-").replace("T", " ")
    text = str(args.get("text", "")).strip()
    if not text:
        return "缺少提醒内容。"
    due = None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%H:%M"):
        try:
            due = datetime.strptime(raw, fmt)
            break
        except ValueError:
            continue
    if due is None:
        return "时间格式无法识别，请用 YYYY-MM-DD HH:MM。"
    if len(raw) <= 5:  # 只给了时分，补到今天；已过则顺延到明天
        now = datetime.now()
        due = datetime.combine(now.date(), due.time())
        if due <= now:
            due += timedelta(days=1)
    if due <= datetime.now():
        return "这个时间已经过去了，换个将来的时间吧。"
    store.add_reminder(due.strftime("%Y-%m-%d %H:%M"), text)
    return f"已设定提醒：{due.strftime('%Y-%m-%d %H:%M')} · {text}"


_LOCAL = {
    "search_notes": _search_notes,
    "get_activity": _get_activity,
    "get_activity_range": _get_activity_range,
    "search_insights": _search_insights,
    "search_history": _search_history,
    "get_daily_report": _get_daily_report,
    "create_note": _create_note,
    "set_reminder": _set_reminder,
}


async def execute(name: str, raw_args: str, store) -> str:
    """执行一个工具调用，返回给模型的纯文本结果。任何失败都转成可读文本。"""
    try:
        args = json.loads(raw_args) if raw_args.strip() else {}
    except json.JSONDecodeError:
        return "工具参数不是合法 JSON。"
    if not isinstance(args, dict):
        return "工具参数格式错误。"

    handler = _LOCAL.get(name)
    if handler is not None:
        try:
            return await handler(args, store)
        except Exception as exc:
            return f"工具执行失败：{exc}"

    if name.startswith("mcp_"):
        from . import mcp

        try:
            return await mcp.call_tool(name[4:], args)
        except Exception as exc:
            return f"MCP 工具调用失败：{exc}"

    return f"未知工具：{name}"
