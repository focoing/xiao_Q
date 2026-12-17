"""最小 MCP 客户端（stdio + JSON-RPC 2.0），只做「只读接入」。

为什么自己写而不是引 SDK：这里只需要 initialize / tools/list / tools/call 三个方法，
一个 200 行的进程内客户端比拖一整棵依赖树更适合桌面小工具。

隐私边界（重要）：
- 默认只放行名字像"查询/读取"的工具，写操作一律拒绝；可用 XIAOQ_MCP_ALLOW 显式放行；
- 未配置 XIAOQ_MCP_COMMAND 时整个模块静默不启动，不会拉起任何子进程；
- 每次接入一个 MCP 就多一个数据出口，建议一次只接一个只读服务。
"""

import asyncio
import json
import logging
import shlex
import subprocess
import threading

from .config import settings

logger = logging.getLogger(__name__)

READ_HINTS = (
    "get", "list", "search", "read", "query", "fetch", "find", "lookup", "describe", "show",
)
WRITE_HINTS = (
    "create", "update", "delete", "write", "remove", "append", "post", "send",
    "set", "add", "move", "edit", "upload", "put", "patch",
)

_client = None
_failed = False
_lock = threading.Lock()


def _readonly(name: str) -> bool:
    if settings.mcp_allow and name in settings.mcp_allow:
        return True
    lowered = name.lower()
    if any(word in lowered for word in WRITE_HINTS):
        return False
    return any(word in lowered for word in READ_HINTS)


class McpClient:
    def __init__(self, command: str):
        self._command = command
        self._proc: subprocess.Popen | None = None
        self._pending: dict[int, dict] = {}
        self._lock = threading.Lock()
        self._next_id = 0
        self.tools: list[dict] = []

    # ---- 生命周期 ----
    def start(self, timeout: float = 12.0) -> bool:
        try:
            argv = shlex.split(self._command, posix=False)
            self._proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                bufsize=1,
            )
        except Exception as exc:
            logger.warning("MCP 服务启动失败：%s", exc)
            return False
        threading.Thread(target=self._read_loop, daemon=True).start()
        try:
            self._request(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "xiaoq-pet", "version": "1.0"},
                },
                timeout,
            )
            self._notify("notifications/initialized")
            result = self._request("tools/list", {}, timeout)
        except Exception as exc:
            logger.warning("MCP 握手失败：%s", exc)
            self.close()
            return False
        raw_tools = result.get("result", {}).get("tools", []) or []
        self.tools = [t for t in raw_tools if _readonly(str(t.get("name", "")))]
        logger.info("MCP 已连接：%d 个只读工具", len(self.tools))
        return True

    def close(self):
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None

    # ---- 协议 ----
    def _read_loop(self):
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            mid = msg.get("id")
            if mid is None:
                continue
            with self._lock:
                box = self._pending.get(mid)
            if box is not None:
                box["msg"] = msg
                box["event"].set()

    def _write(self, payload: dict):
        if self._proc is None or self._proc.stdin is None:
            raise RuntimeError("MCP 进程未运行")
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _notify(self, method: str, params: dict | None = None):
        self._write({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _request(self, method: str, params: dict, timeout: float) -> dict:
        with self._lock:
            self._next_id += 1
            mid = self._next_id
            box = {"event": threading.Event(), "msg": None}
            self._pending[mid] = box
        self._write({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        if not box["event"].wait(timeout):
            with self._lock:
                self._pending.pop(mid, None)
            raise TimeoutError(f"MCP {method} 超时")
        with self._lock:
            self._pending.pop(mid, None)
        msg = box["msg"] or {}
        if "error" in msg:
            raise RuntimeError(str(msg["error"]))
        return msg

    def call(self, name: str, arguments: dict, timeout: float = 30.0) -> str:
        msg = self._request("tools/call", {"name": name, "arguments": arguments}, timeout)
        result = msg.get("result") or {}
        parts = []
        for item in result.get("content", []) or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts).strip() or "（工具没有返回内容）"


def _ensure() -> McpClient | None:
    """懒启动：只尝试一次，失败后不反复拉起进程。"""
    global _client, _failed
    if _client is not None:
        return _client
    if _failed:
        return None
    with _lock:
        if _client is not None:
            return _client
        if _failed:
            return None
        if not settings.mcp_command.strip():
            _failed = True
            return None
        client = McpClient(settings.mcp_command)
        if not client.start():
            _failed = True
            return None
        _client = client
        return _client


def warmup():
    """应用启动时后台预热，避免第一条消息等握手。"""
    try:
        _ensure()
    except Exception as exc:
        logger.warning("MCP 预热失败：%s", exc)


def tool_specs() -> list[dict]:
    """把只读 MCP 工具翻译成 OpenAI function 定义。"""
    client = _client
    if client is None or not client.tools:
        return []
    specs = []
    for tool in client.tools:
        name = str(tool.get("name", "")).strip()
        if not name:
            continue
        specs.append(
            {
                "type": "function",
                "function": {
                    "name": f"mcp_{name}",
                    "description": str(tool.get("description", ""))[:300],
                    "parameters": tool.get("inputSchema")
                    or {"type": "object", "properties": {}},
                },
            }
        )
    return specs


async def call_tool(name: str, arguments: dict) -> str:
    client = _ensure()
    if client is None:
        return "MCP 未连接，无法调用该工具。"
    if not _readonly(name):
        return "该 MCP 工具被只读策略拒绝（写操作需要 XIAOQ_MCP_ALLOW 显式放行）。"
    return await asyncio.to_thread(client.call, name, arguments)
