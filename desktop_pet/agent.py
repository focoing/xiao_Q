"""原生状态机 Agent 编排（不依赖 LangGraph）。

状态流转：
    OBSERVE ──有原始数据──> SUMMARIZE ──有摘要──> REFLECT ──> ACT ──> DONE
       └──无数据──> IDLE                        └──无可执行动作──> ACT（空转）

设计取舍：
- 用 Enum + while 循环显式转移，状态和出口都看得见，调试时 trace 能直接打出来；
- 每一步都可能失败，失败即进 FAILED 且不标记数据已消费，下一轮自动重试；
- 摘要阶段先本地聚合（不花 token），只有"精简摘要"进 LLM，控制成本与隐私暴露面。
"""

import asyncio
import re
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path

from .config import settings  # 先导入：它负责把 backend 目录注入 sys.path
from . import brain
from .store import Store

from app import rag, timeline  # noqa: E402  （依赖上一行注入的 sys.path）


class State(Enum):
    OBSERVE = "OBSERVE"
    SUMMARIZE = "SUMMARIZE"
    REFLECT = "REFLECT"
    ACT = "ACT"
    DONE = "DONE"
    IDLE = "IDLE"
    FAILED = "FAILED"


def _today() -> str:
    return date.today().isoformat()


def _bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", text)
    return {compact[i : i + 2] for i in range(len(compact) - 1)}


def _recently_said(store: Store, text: str) -> bool:
    """同一条建议在冷却期内说过就闭嘴——唠叨比不说更烦人。"""
    since = (datetime.now() - timedelta(hours=settings.reminder_cooldown_h)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    current = _bigrams(text)
    if not current:
        return False
    for old in store.recent_insights("REMINDER", since):
        old_grams = _bigrams(old)
        if old_grams and len(current & old_grams) / len(current | old_grams) >= 0.5:
            return True
    return False


def _compose_summary(analyzed: list[dict], files: list[dict]) -> str:
    """本地降噪聚合：把一堆会话/文件事件压成两三行，再交给 LLM。"""
    parts = []
    if analyzed:
        totals: dict[tuple[str, str], float] = {}
        for item in analyzed:
            key = (item.get("category") or "其他", item.get("topic") or "未命名")
            totals[key] = totals.get(key, 0.0) + float(item.get("minutes", 0) or 0)
        ranked = sorted(totals.items(), key=lambda kv: kv[1], reverse=True)[:5]
        parts.append(
            "电脑活动：" + "；".join(f"{c}·{t} {round(m, 1)}分钟" for (c, t), m in ranked)
        )
    if files:
        ranked_files = sorted(files, key=lambda f: f["events"], reverse=True)[:6]
        parts.append(
            "文件改动："
            + "；".join(
                f"{f['alias']} {f['ext']} {f['events']}次/{f['files']}个文件"
                for f in ranked_files
            )
        )
    return "；".join(parts)


def _write_note(title: str, body: str) -> Path:
    """复盘笔记落地到本地 notes 目录，同时成为下一轮 RAG 的语料。"""
    target = settings.notes_dir
    target.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r'[\\/:*?"<>|\s]+', "-", title).strip("-")[:40] or "复盘"
    path = target / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{safe}.md"
    header = f"# {title}\n\n> 小Q自动整理 · {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
    path.write_text(header + body + "\n", encoding="utf-8")
    return path


def _recall_notes(query: str) -> list[str]:
    """检索过往笔记片段。XIAOQ_NOTES_TO_CLOUD=0 时完全不外发。"""
    if not settings.notes_to_cloud:
        return []
    try:
        return asyncio.run(rag.search(query))
    except Exception as exc:
        print("[pet] rag search error:", exc)
        return []


async def _sync_indexes() -> tuple[int, int]:
    notes = -1
    history = -1
    try:
        notes = await rag.sync()
    except Exception as exc:
        print("[pet] rag sync error:", exc)
    try:
        history = await timeline.sync()
    except Exception as exc:
        print("[pet] timeline sync error:", exc)
    return notes, history


def index_notes() -> int:
    """公开入口：增量同步笔记索引与时间线 RAG。返回笔记重建文件数，-1 = 降级。"""
    notes, _ = asyncio.run(_sync_indexes())
    return notes


def run_once(store: Store, emit=lambda text: None) -> dict:
    """跑一轮状态机。emit 用于把提醒推给桌宠气泡。"""
    result = {
        "trace": [],
        "summary": "",
        "insight": "",
        "reminder": "",
        "note_path": None,
        "error": None,
    }
    state = State.OBSERVE
    sessions: list[dict] = []
    files: list[dict] = []
    reflection: dict = {}

    while state not in (State.DONE, State.IDLE, State.FAILED):
        result["trace"].append(state.value)
        try:
            if state is State.OBSERVE:
                sessions = store.unanalyzed()
                files = store.unsummarized_files()
                state = State.SUMMARIZE if (sessions or files) else State.IDLE

            elif state is State.SUMMARIZE:
                analyzed = brain.analyze_sessions(sessions) if sessions else []
                for item in analyzed:
                    store.update_analysis(
                        item["id"], item["category"], item["topic"], item["summary"]
                    )
                summary = _compose_summary(analyzed, files)
                result["summary"] = summary
                # 文件桶在聚合完成后才标记消费；LLM 挂了也不会丢数据
                store.mark_files_summarized([f["id"] for f in files])
                if summary:
                    store.save_insight(_today(), "SUMMARIZE", summary)
                state = State.REFLECT if summary else State.IDLE

            elif state is State.REFLECT:
                notes = _recall_notes(result["summary"])
                reflection = brain.reflect(result["summary"], store.today_stats(), notes)
                result["insight"] = reflection.get("insight", "")
                if result["insight"]:
                    store.save_insight(_today(), "REFLECT", result["insight"])
                state = State.ACT

            elif state is State.ACT:
                reminder = reflection.get("reminder", "")
                if reminder and not _recently_said(store, reminder):
                    result["reminder"] = reminder
                    store.save_insight(_today(), "REMINDER", reminder)
                    emit(reminder)

                note_body = reflection.get("note", "")
                if note_body:
                    title = reflection.get("note_title") or "今日复盘"
                    path = _write_note(title, note_body)
                    result["note_path"] = str(path)
                    store.add_note(_today(), str(path), title)
                    emit("这段值得记下来，我写成笔记了 📝")

                # 本轮新增的洞察/报告/笔记立即入索引，下一轮检索可命中
                index_notes()
                state = State.DONE
        except Exception as exc:  # 单步失败不炸整条流程
            result["error"] = str(exc)
            state = State.FAILED

    result["trace"].append(state.value)
    return result
