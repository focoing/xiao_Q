import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PET_ROOT = Path(__file__).resolve().parent
# 桌宠与 backend 共享同一份 .env（API key 等敏感配置只存这里，绝不硬编码）
load_dotenv(PET_ROOT.parent / "backend" / ".env")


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

    # ---- 桌宠行为 ----
    sample_interval_s: int = int(os.getenv("XIAOQ_PET_SAMPLE_INTERVAL", "5"))
    idle_break_s: int = int(os.getenv("XIAOQ_PET_IDLE_BREAK", "120"))
    min_session_s: int = int(os.getenv("XIAOQ_PET_MIN_SESSION", "60"))
    analyze_every_s: int = int(os.getenv("XIAOQ_PET_ANALYZE_EVERY", "600"))
    pet_gif: Path = PET_ROOT / "assets" / "pet.gif"
    pet_size: int = int(os.getenv("XIAOQ_PET_SIZE", "180"))
    db_path: Path = PET_ROOT / "data" / "pet.db"


settings = PetSettings()
