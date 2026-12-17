import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# 加载 backend/.env（命令行里已设置的环境变量优先级更高）
load_dotenv(Path(__file__).resolve().parent.parent / ".env")


@dataclass
class Settings:
    llm_provider: str = os.getenv("XIAOQ_LLM_PROVIDER", "siliconflow")
    model_name: str = os.getenv("XIAOQ_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash")
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
    siliconflow_api_key: str = os.getenv("SILICONFLOW_API_KEY", "")
    siliconflow_base_url: str = os.getenv(
        "SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"
    )



    db_path: str = os.getenv("XIAOQ_DB", "xiaoq.db")
    max_history_turns: int = int(os.getenv("XIAOQ_MAX_TURNS", "20"))
    embedding_model: str = os.getenv("XIAOQ_EMBED_MODEL", "BAAI/bge-m3")
    chroma_path: str = os.getenv("XIAOQ_CHROMA_PATH", "chroma_data")
    memory_top_k: int = int(os.getenv("XIAOQ_MEMORY_TOP_K", "5"))
    memory_dedup_threshold: float = float(
        os.getenv("XIAOQ_MEMORY_DEDUP", "0.92")
    )
    chat_temperature: float = float(os.getenv("XIAOQ_CHAT_TEMPERATURE", "0.7"))
    # ---- 长期用户档案 / 笔记 RAG ----
    profile_limit: int = int(os.getenv("XIAOQ_PROFILE_LIMIT", "40"))
    notes_dir: str = os.getenv("XIAOQ_NOTES_DIR", "notes")
    rag_top_k: int = int(os.getenv("XIAOQ_RAG_TOP_K", "3"))
    # 检索相似度下限（余弦相似度，低于它的片段不注入上下文）
    rag_min_score: float = float(os.getenv("XIAOQ_RAG_MIN_SCORE", "0.35"))
    # 桌宠活动库（时间线 RAG 的只读数据源）
    pet_db_path: str = os.getenv(
        "XIAOQ_PET_DB",
        str(Path(__file__).resolve().parents[2] / "desktop_pet" / "data" / "pet.db"),
    )
    cors_origins: list = field(
        default_factory=lambda: ["http://localhost:5173"]
    )


settings = Settings()
