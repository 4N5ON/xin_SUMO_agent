"""配置管理路由：读取/保存 LLM、智能体、SUMO、MCP 配置，测试大模型与 SUMO 可用性。"""
from __future__ import annotations

import subprocess
from typing import Any

from fastapi import APIRouter

from backend.config.settings import get_config, get_sumo_binary, save_config
from backend.core.llm_client import llm_client

router = APIRouter(prefix="/api/config", tags=["config"])


@router.get("")
def read_config() -> dict[str, Any]:
    cfg = get_config()
    return {"ok": True, "config": cfg, "sumo_runtime_default": str(get_sumo_binary("sumo"))}


@router.put("")
def update_config(body: dict[str, Any]) -> dict[str, Any]:
    cfg = save_config(body)
    return {"ok": True, "config": cfg}


@router.post("/test-llm")
async def test_llm() -> dict[str, Any]:
    return await llm_client.test()


@router.get("/sumo-check")
def check_sumo() -> dict[str, Any]:
    out: dict[str, Any] = {"sumo_home": get_config()["sumo"].get("sumo_home"), "tools": {}}
    for tool in ("sumo", "netconvert", "duarouter", "sumo-gui"):
        path = get_sumo_binary(tool)
        try:
            p = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15, encoding="utf-8", errors="replace")
            version = (p.stdout or p.stderr).strip().splitlines()[0] if (p.stdout or p.stderr) else ""
            out["tools"][tool] = {"path": path, "ok": p.returncode == 0, "version": version}
        except Exception as exc:
            out["tools"][tool] = {"path": path, "ok": False, "version": str(exc)}
    out["ok"] = out["tools"]["sumo"]["ok"] and out["tools"]["netconvert"]["ok"]
    return out
