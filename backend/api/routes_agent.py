"""智能体对话路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from backend.core.agent import agent

router = APIRouter(prefix="/api/agent", tags=["agent"])


class ChatRequest(BaseModel):
    message: str
    history: list[dict[str, Any]] = []


@router.post("/chat")
async def chat(req: ChatRequest) -> dict[str, Any]:
    msg = req.message.strip()
    if not msg:
        return {"ok": False, "reply": "消息为空。"}
    return await agent.chat(msg, req.history)


class PlanOdRequest(BaseModel):
    net_path: str = ""


@router.post("/plan-od")
async def plan_od(req: PlanOdRequest) -> dict[str, Any]:
    return await agent.plan_balanced_od(req.net_path)


@router.get("/presets")
def presets() -> dict[str, Any]:
    return {
        "ok": True,
        "items": [
            "运行演示仿真（离线网格路网+200辆车）",
            "下载路网 116.390,39.900,116.405,39.915 并转成SUMO",
            "在当前路网生成 300 辆车，发 300 秒",
            "启动仿真 时长 300 秒 2 倍速",
            "查看最近一次仿真结果",
        ],
    }
