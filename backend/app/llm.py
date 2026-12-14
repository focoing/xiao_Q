from openai import AsyncOpenAI

from app.config import settings


def get_client() -> AsyncOpenAI:
    if settings.llm_provider == "ollama":
        # Ollama 原生提供 OpenAI 兼容接口，只需指到 /v1 端点
        return AsyncOpenAI(
            base_url=f"{settings.ollama_base_url.rstrip('/')}/v1",
            api_key="ollama",
        )
    # 硅基流动（OpenAI 兼容接口）
    return AsyncOpenAI(
        base_url=settings.siliconflow_base_url,
        api_key=settings.siliconflow_api_key,
    )
