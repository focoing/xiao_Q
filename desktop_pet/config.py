import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PET_ROOT = Path(__file__).resolve().parent
BACKEND_DIR = PET_ROOT.parent / "backend"

# 桌宠与 backend 共享同一份 .env（API key 等敏感配置只存这里，绝不硬编码）
load_dotenv(BACKEND_DIR / ".env")

# 复用 backend 的对话历史/长期记忆/笔记索引，必须在 import app.* 之前注入
os.environ.setdefault("XIAOQ_DB", str(BACKEND_DIR / "xiaoq.db"))
os.environ.setdefault("XIAOQ_CHROMA_PATH", str(BACKEND_DIR / "chroma_data"))
os.environ.setdefault("XIAOQ_NOTES_DIR", str(PET_ROOT / "notes"))
os.environ.setdefault("XIAOQ_PET_DB", str(PET_ROOT / "data" / "pet.db"))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _flag(name: str, default: str = "1") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


def _csv(name: str) -> tuple[str, ...]:
    raw = os.getenv(name, "")
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def _paths(name: str) -> tuple[Path, ...]:
    raw = os.getenv(name, "")
    sep = ";" if ";" in raw else ","
    return tuple(Path(p.strip()).expanduser() for p in raw.split(sep) if p.strip())


@dataclass
class PetSettings:
    # ---- LLM（与 backend/app/config.py 同一套约定，可切换 provider） ----
    llm_provider: str = os.getenv("XIAOQ_LLM_PROVIDER", "siliconflow")
    model_name: str = os.getenv("XIAOQ_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    siliconflow_api_key: str = os.getenv("SILICONFLOW_API_KEY", "")
    siliconflow_base_url: str = os.getenv(
        "SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"
    )

    # ---- 采集总开关与隐私边界 ----
    # 总开关：关掉后既不看窗口也不听文件，桌宠只剩聊天与历史报告
    capture_enabled: bool = _flag("XIAOQ_CAPTURE_ENABLED", "1")
    # 进程白名单：留空 = 不限制；一旦配置，只记录名单内的进程（大小写不敏感）
    process_whitelist: tuple[str, ...] = field(
        default_factory=lambda: tuple(p.lower() for p in _csv("XIAOQ_PROCESS_WHITELIST"))
    )
    # 只读观测的目录：留空 = 不监听文件。建议只放文档/笔记/代码目录
    watch_dirs: tuple[Path, ...] = field(
        default_factory=lambda: _paths("XIAOQ_WATCH_DIRS")
    )
    watch_flush_s: int = int(os.getenv("XIAOQ_WATCH_FLUSH", "60"))
    # 笔记目录：复盘笔记写这里，同时作为 RAG 的检索源
    notes_dir: Path = Path(os.getenv("XIAOQ_NOTES_DIR", str(PET_ROOT / "notes")))
    # 命中笔记片段是否随反思请求外发；关掉则 RAG 只做本地索引不参与推理
    notes_to_cloud: bool = _flag("XIAOQ_NOTES_TO_CLOUD", "1")

    # ---- 桌宠行为 ----
    sample_interval_s: int = int(os.getenv("XIAOQ_PET_SAMPLE_INTERVAL", "5"))
    idle_break_s: int = int(os.getenv("XIAOQ_PET_IDLE_BREAK", "120"))
    min_session_s: int = int(os.getenv("XIAOQ_PET_MIN_SESSION", "60"))
    # 状态机兜底轮询间隔；有新数据时会事件驱动提前触发
    agent_every_s: int = int(os.getenv("XIAOQ_PET_AGENT_EVERY", "600"))
    # 两次复盘的最小间隔，防止文件频繁保存导致刷屏
    min_run_gap_s: int = int(os.getenv("XIAOQ_PET_MIN_RUN_GAP", "180"))
    # 同一条提醒在多少小时内不重复（字符二元组相似度判重）
    reminder_cooldown_h: float = float(os.getenv("XIAOQ_REMINDER_COOLDOWN_H", "2"))

    # ---- 专注模式 ----
    focus_minutes: int = int(os.getenv("XIAOQ_FOCUS_MINUTES", "25"))
    # 专注期间切到这些进程会被温柔提醒一次（留空 = 不拦截）
    distract_apps: tuple[str, ...] = field(
        default_factory=lambda: tuple(p.lower() for p in _csv("XIAOQ_DISTRACT_APPS"))
    )
    distract_cooldown_s: int = int(os.getenv("XIAOQ_DISTRACT_COOLDOWN", "300"))

    # ---- 只读 MCP（可选，留空 = 不启用）----
    mcp_command: str = os.getenv("XIAOQ_MCP_COMMAND", "")
    mcp_allow: tuple[str, ...] = field(
        default_factory=lambda: _csv("XIAOQ_MCP_ALLOW")
    )

    pet_gif: Path = PET_ROOT / "assets" / "pet.gif"
    pet_size: int = int(os.getenv("XIAOQ_PET_SIZE", "180"))
    # 贴边隐藏：闲置多少秒后自动缩到最近的屏幕侧边（只露一半），悬停滑出
    dock_enabled: bool = _flag("XIAOQ_PET_DOCK", "1")
    dock_idle_s: float = float(os.getenv("XIAOQ_PET_DOCK_IDLE", "10"))
    db_path: Path = PET_ROOT / "data" / "pet.db"


settings = PetSettings()
