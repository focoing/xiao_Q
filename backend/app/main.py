from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from app import memory, storage
from app.chat_service import chat_stream
from app.config import settings
from app.schemas import ChatRequest


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init_db()
    yield


app = FastAPI(title="小Q", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.post("/api/chat")
async def chat(req: ChatRequest):
    return StreamingResponse(
        chat_stream(req.session_id, req.message),
        media_type="text/event-stream",
    )


@app.get("/api/history/{session_id}")
async def history(session_id: str):
    return {"messages": storage.get_history(session_id, 200)}


@app.delete("/api/history/{session_id}")
async def clear_history(session_id: str):
    storage.clear_history(session_id)
    storage.clear_profile(session_id)
    memory.clear(session_id)
    return {"ok": True}


@app.get("/api/profile/{session_id}")
async def list_profile(session_id: str):
    """调试用：查看结构化长期档案（SQLite）。"""
    return {"profile": storage.get_profile(session_id, settings.profile_limit)}


@app.get("/api/memories/{session_id}")
async def list_memories(session_id: str):
    """调试用：查看小Q记住的长期记忆。"""
    col = memory._get_collection()
    res = col.get(where={"session_id": session_id})
    return {"memories": res["documents"] or []}


@app.get("/api/health")
async def health():
    return {"status": "ok"}
