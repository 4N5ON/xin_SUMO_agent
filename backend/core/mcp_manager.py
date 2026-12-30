"""MCP 连接管理器：
- 所有 MCP server 子进程与 ClientSession 都在专属后台 asyncio 事件循环（mcp-loop）上创建、调用与关闭，
  严格避免跨事件循环使用 stream 导致的异常。
- 对外提供同步方法（供普通线程/脚本）和 async 方法（供 FastAPI 非阻塞调用）。
- 支持单个 MCP 启动/停止/重启、配置热同步、工具 Schema 发现、调用历史记录（方便网页排查）。
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections import deque
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import Any

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from backend.config.settings import LOG_DIR, PROJECT_ROOT, get_config


def _parse_tool_result(result: Any) -> tuple[bool, Any]:
    ok = not getattr(result, "isError", False)
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        if isinstance(structured, dict) and set(structured.keys()) == {"result"} and isinstance(structured["result"], dict):
            return ok, structured["result"]
        return ok, structured
    texts = []
    for block in getattr(result, "content", []) or []:
        txt = getattr(block, "text", None)
        if txt is not None:
            texts.append(txt)
    if len(texts) == 1:
        try:
            return ok, json.loads(texts[0])
        except Exception:
            pass
    return ok, "\n".join(texts)


class MCPServerHandle:
    def __init__(self, key: str, cfg: dict[str, Any]) -> None:
        self.key = key
        self.cfg = cfg
        self.session: ClientSession | None = None
        self.tools: list[Any] = []
        self.connected = False
        self.error = ""
        self.stop_event: asyncio.Event | None = None
        self.task: asyncio.Task | None = None
        self.last_connected_at = ""

    def info(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "display_name": self.cfg.get("display_name", self.key),
            "enabled": self.cfg.get("enabled", True),
            "connected": self.connected,
            "error": self.error,
            "tool_count": len(self.tools),
            "tools": [t.name for t in self.tools],
            "last_connected_at": self.last_connected_at,
        }


class MCPManager:
    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name="mcp-loop", daemon=True)
        self._started = False
        self._handles: dict[str, MCPServerHandle] = {}
        self.call_history: deque[dict[str, Any]] = deque(maxlen=200)

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    # ---------------- 内部协程（只在 self._loop 执行） ----------------
    async def _serve_one(self, h: MCPServerHandle) -> None:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stderr_path = LOG_DIR / f"mcp_{h.key}.stderr.log"
        cfg = h.cfg
        # 使用 os.environ 自身的 Windows 大小写不敏感映射合并，避免产生 PATH/Path 等大小写重复键导致子进程异常退出
        env_map = os.environ.copy()
        for k, v in (cfg.get("env") or {}).items():
            env_map[str(k)] = str(v)
        env_map["PYTHONIOENCODING"] = "utf-8"
        env = {str(k): str(v) for k, v in env_map.items()}
        params = StdioServerParameters(
            command=cfg["command"],
            args=list(cfg.get("args", [])),
            cwd=cfg.get("cwd") or str(PROJECT_ROOT),
            env=env,
        )
        h.stop_event = asyncio.Event()
        try:
            async with AsyncExitStack() as stack:
                err_fh = stack.enter_context(open(stderr_path, "a", encoding="utf-8", buffering=1))
                err_fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} starting {h.key} =====\n")
                read, write = await stack.enter_async_context(stdio_client(params, errlog=err_fh))
                session = await stack.enter_async_context(ClientSession(read, write))
                await asyncio.wait_for(session.initialize(), timeout=float(cfg.get("startup_timeout", 30)))
                tl = await asyncio.wait_for(session.list_tools(), timeout=20)
                h.session = session
                h.tools = list(tl.tools)
                h.connected = True
                h.error = ""
                h.last_connected_at = time.strftime("%Y-%m-%d %H:%M:%S")
                await h.stop_event.wait()
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if isinstance(exc, BaseExceptionGroup):
                parts = []
                for sub in exc.exceptions:
                    while isinstance(sub, BaseExceptionGroup) and getattr(sub, "exceptions", None):
                        sub = sub.exceptions[0]
                    parts.append(f"{type(sub).__name__}: {sub}")
                h.error = " | ".join(parts)
            else:
                h.error = f"{type(exc).__name__}: {exc}"
            h.connected = False
        finally:
            h.connected = False
            h.session = None
            h.tools = []

    async def _start_one(self, key: str, cfg: dict[str, Any], force: bool = False) -> dict[str, Any]:
        existing = self._handles.get(key)
        if existing and existing.task and not existing.task.done() and not force:
            return existing.info()
        if existing and existing.task and not existing.task.done():
            if existing.stop_event:
                existing.stop_event.set()
            try:
                await asyncio.wait_for(existing.task, timeout=10)
            except Exception:
                existing.task.cancel()

        h = MCPServerHandle(key, cfg)
        self._handles[key] = h
        h.task = asyncio.create_task(self._serve_one(h))
        timeout = float(cfg.get("startup_timeout", 30)) + 5
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if h.connected or h.error or (h.task and h.task.done()):
                break
            await asyncio.sleep(0.1)
        return h.info()

    async def _stop_one(self, key: str) -> dict[str, Any]:
        h = self._handles.get(key)
        if not h:
            return {"connected": False}
        if h.stop_event:
            h.stop_event.set()
        if h.task and not h.task.done():
            try:
                await asyncio.wait_for(h.task, timeout=10)
            except Exception:
                h.task.cancel()
        h.connected = False
        return {"connected": False}

    async def _call_on_loop(self, key: str, tool: str, args: dict[str, Any], timeout: float) -> dict[str, Any]:
        h = self._handles.get(key)
        if not h or not h.connected or not h.session:
            return {"ok": False, "error": f"MCP 服务「{key}」未连接（当前可在 MCP 管理页重启该服务）。", "error_detail": h.error if h else "no handle"}
        t0 = time.time()
        try:
            res = await h.session.call_tool(tool, args or {}, read_timeout_seconds=timedelta(seconds=timeout))
            ok, parsed = _parse_tool_result(res)
            dt = round((time.time() - t0) * 1000, 1)
            entry = {
                "ts": time.strftime("%H:%M:%S"),
                "server": key,
                "tool": tool,
                "arguments": args,
                "ok": ok and (parsed.get("ok", True) if isinstance(parsed, dict) else True),
                "ms": dt,
                "preview": (json.dumps(parsed, ensure_ascii=False)[:300] if not isinstance(parsed, str) else parsed[:300]),
            }
            self.call_history.appendleft(entry)
            if isinstance(parsed, dict):
                return parsed if "ok" in parsed else {"ok": ok, **parsed}
            return {"ok": ok, "result": parsed}
        except Exception as exc:
            dt = round((time.time() - t0) * 1000, 1)
            self.call_history.appendleft({
                "ts": time.strftime("%H:%M:%S"),
                "server": key,
                "tool": tool,
                "arguments": args,
                "ok": False,
                "ms": dt,
                "preview": f"{type(exc).__name__}: {exc}"[:300],
            })
            return {"ok": False, "error": f"调用 {key}.{tool} 异常: {type(exc).__name__}: {exc}"}

    # ---------------- 对外接口 ----------------
    def start(self) -> None:
        if not self._started:
            self._thread.start()
            self._started = True

    def shutdown(self) -> None:
        if not self._started:
            return
        try:
            asyncio.run_coroutine_threadsafe(self._shutdown_async(), self._loop).result(timeout=15)
        except Exception:
            pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._started = False

    async def _shutdown_async(self) -> None:
        for key in list(self._handles.keys()):
            await self._stop_one(key)

    def _submit(self, coro, timeout: float = 60):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout=timeout)

    def start_server_sync(self, key: str, cfg: dict[str, Any] | None = None, force: bool = False) -> dict[str, Any]:
        cfg = cfg or get_config()["mcps"][key]
        return self._submit(self._start_one(key, cfg, force=force), timeout=45)

    def stop_server_sync(self, key: str) -> dict[str, Any]:
        return self._submit(self._stop_one(key), timeout=20)

    def restart_server_sync(self, key: str) -> dict[str, Any]:
        cfg = get_config()["mcps"][key]
        return self._submit(self._start_one(key, cfg, force=True), timeout=50)

    async def _sync_async(self) -> dict[str, Any]:
        mcps = get_config().get("mcps", {})
        coros = []
        keys = []
        for key, item in mcps.items():
            keys.append(key)
            if item.get("enabled", True):
                coros.append(self._start_one(key, item, force=False))
            else:
                coros.append(self._stop_one(key))
        vals = await asyncio.gather(*coros)
        return dict(zip(keys, vals))

    def sync_from_config(self) -> dict[str, Any]:
        return self._submit(self._sync_async(), timeout=60)

    def status(self) -> dict[str, Any]:
        known = set(get_config().get("mcps", {}).keys()) | set(self._handles.keys())
        out = {}
        for key in sorted(known):
            h = self._handles.get(key)
            cfg = get_config()["mcps"].get(key, {})
            if h:
                out[key] = h.info()
            else:
                out[key] = {
                    "key": key,
                    "display_name": cfg.get("display_name", key),
                    "enabled": cfg.get("enabled", True),
                    "connected": False,
                    "error": "尚未启动",
                    "tool_count": 0,
                    "tools": [],
                    "last_connected_at": "",
                }
        return out

    def get_tools_schema(self, only_servers: list[str] | None = None) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for key, h in self._handles.items():
            if only_servers is not None and key not in only_servers:
                continue
            if not h.connected:
                continue
            for t in h.tools:
                tools.append({
                    "type": "function",
                    "function": {
                        "name": f"{key}__{t.name}",
                        "description": (t.description or f"{key}.{t.name}")[:800],
                        "parameters": t.inputSchema or {"type": "object", "properties": {}},
                    },
                })
        return tools

    async def call_tool_async(self, server: str, tool: str, arguments: dict[str, Any] | None = None, timeout: float = 180) -> dict[str, Any]:
        fut = asyncio.run_coroutine_threadsafe(
            self._call_on_loop(server, tool, arguments or {}, timeout),
            self._loop,
        )
        return await asyncio.wrap_future(fut)

    def call_tool_sync(self, server: str, tool: str, arguments: dict[str, Any] | None = None, timeout: float = 180) -> dict[str, Any]:
        return self._submit(self._call_on_loop(server, tool, arguments or {}, timeout), timeout=timeout + 10)


mcp_manager = MCPManager()
