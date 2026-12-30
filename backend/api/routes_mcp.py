"""MCP 状态、调试调用与日志查询路由。"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from backend.config.settings import LOG_DIR
from backend.core.mcp_manager import mcp_manager

router = APIRouter(prefix="/api/mcp", tags=["mcp"])


@router.get("/status")
def mcp_status() -> dict[str, Any]:
    return {"ok": True, "servers": mcp_manager.status()}


@router.post("/sync")
def mcp_sync() -> dict[str, Any]:
    res = mcp_manager.sync_from_config()
    return {"ok": True, "result": res, "servers": mcp_manager.status()}


@router.post("/{key}/restart")
def mcp_restart(key: str) -> dict[str, Any]:
    info = mcp_manager.restart_server_sync(key)
    return {"ok": info.get("connected", False), "server": info}


@router.post("/{key}/stop")
def mcp_stop(key: str) -> dict[str, Any]:
    return {"ok": True, "result": mcp_manager.stop_server_sync(key), "servers": mcp_manager.status()}


@router.get("/tools-schema")
def tools_schema() -> dict[str, Any]:
    return {"ok": True, "tools": mcp_manager.get_tools_schema()}


@router.post("/call")
async def mcp_manual_call(body: dict[str, Any]) -> dict[str, Any]:
    server = body.get("server", "")
    tool = body.get("tool", "")
    arguments = body.get("arguments") or {}
    timeout = float(body.get("timeout", 180))
    return await mcp_manager.call_tool_async(server, tool, arguments, timeout=timeout)


@router.get("/calls")
def mcp_calls() -> dict[str, Any]:
    return {"ok": True, "calls": list(mcp_manager.call_history)}


@router.get("/logs/{key}")
def mcp_logs(key: str, lines: int = 120) -> dict[str, Any]:
    out: dict[str, str] = {}
    candidates = {
        "service_log": LOG_DIR / f"mcp_{key}.log",
        "stderr_log": LOG_DIR / f"mcp_{key}.stderr.log",
    }
    for label, p in candidates.items():
        if p.exists():
            content = p.read_text(encoding="utf-8", errors="replace").splitlines()
            out[label] = "\n".join(content[-lines:])
        else:
            out[label] = f"（日志文件尚未生成：{p.name}）"
    return {"ok": True, "logs": out}
