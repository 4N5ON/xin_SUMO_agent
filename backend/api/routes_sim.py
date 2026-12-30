"""仿真控制、运行历史、仿真结果与 WebSocket 实时画面桥接路由。"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import websockets
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.config.settings import DATA_DIR, get_config
from backend.core.mcp_manager import mcp_manager
from backend.state import get_state, update_state

router = APIRouter(tags=["sim"])

SIDECAR_URL = "http://127.0.0.1:18762"
SIDECAR_WS = "ws://127.0.0.1:18762/ws"
RUNS_DIR = DATA_DIR / "runs"

# 将 mcp_servers 目录加入路径以复用 result_utils（纯 Python XML 解析，不依赖进程状态）
sys.path.insert(0, str(DATA_DIR.parent / "mcp_servers"))
from result_utils import parse_tripinfo  # noqa: E402


@router.get("/api/sim/status")
async def sim_status() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            r = await client.get(f"{SIDECAR_URL}/status")
            data = r.json()
            data["sidecar_online"] = True
            return data
    except Exception as exc:
        return {"state": "offline", "sidecar_online": False, "sim_time": 0, "progress_pct": 0, "live_stats": {}, "error": f"仿真 MCP sidecar 离线: {type(exc).__name__}"}


@router.post("/api/sim/control")
async def sim_control(body: dict[str, Any]) -> dict[str, Any]:
    action = body.get("action", "")
    # 停止也支持走 sidecar 直连（快），其余同样走 sidecar
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            r = await client.post(f"{SIDECAR_URL}/control", json=body)
            return r.json()
    except Exception as exc:
        return {"ok": False, "error": f"仿真 MCP 离线，无法控制：{type(exc).__name__}。请在 MCP 管理中启动「仿真 MCP」。"}


@router.post("/api/sim/prepare-start")
async def prepare_and_start(body: dict[str, Any]) -> dict[str, Any]:
    """一键流程：生成车流(MCP map.generate_routes) -> 启动仿真(MCP sumo.start_simulation)。"""
    state = get_state()
    net_path = body.get("net_path") or state.get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "当前还没有导入路网，请先在地图页导入 .osm 或点击「生成演示路网」。"}

    # 若当前已有仿真在运行或暂停，提前返回明确提示，避免重复生成与冲突
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            cur = (await client.get(f"{SIDECAR_URL}/status")).json()
            if cur.get("state") in ("running", "paused"):
                return {"ok": False, "error": f"已有仿真正在运行（run_id={cur.get('run_id')}，状态 {cur.get('state')}），请先点击「停止」再启动新仿真。"}
    except Exception:
        pass

    duration = float(body.get("duration") or get_config()["agent"].get("default_sim_duration", 300))
    vehicle_count = int(body.get("vehicle_count") or get_config()["agent"].get("default_vehicle_count", 200))
    speed_factor = float(body.get("speed_factor") if body.get("speed_factor") is not None else get_config()["agent"].get("default_speed_factor", 1.0))
    seed = int(body.get("seed") or 42)

    route_args: dict[str, Any] = {
        "net_path": net_path,
        "vehicle_count": vehicle_count,
        "begin": 0,
        "end": duration,
        "seed": seed,
    }
    for opt_key in ("origins", "destinations", "type_counts", "vehicle_mix", "custom_vtypes", "extra_vtype_params", "depart_mode", "additional_files", "depart_pos_mode"):
        if body.get(opt_key) is not None:
            route_args[opt_key] = body.get(opt_key)

    routes = await mcp_manager.call_tool_async("map", "generate_routes", route_args)
    if not routes.get("ok"):
        return {"ok": False, "stage": "generate_routes", "error": routes.get("error"), "detail": routes}

    update_state(last_sumocfg_path=routes["sumocfg_path"], last_route_path=routes["route_path"], last_net_path=net_path)
    step_length = body.get("step_length")
    sim_args: dict[str, Any] = {
        "sumocfg_path": routes["sumocfg_path"],
        "duration": duration,
        "speed_factor": speed_factor,
    }
    if routes.get("applied_additional_files"):
        sim_args["additional_files"] = routes["applied_additional_files"]
    elif body.get("additional_files"):
        sim_args["additional_files"] = body.get("additional_files")
    if step_length:
        sim_args["step_length"] = float(step_length)
    sim = await mcp_manager.call_tool_async("sumo", "start_simulation", sim_args)
    return {**sim, "routes": routes}


@router.post("/api/sim/start-existing")
async def start_existing(body: dict[str, Any]) -> dict[str, Any]:
    state = get_state()
    sumocfg = body.get("sumocfg_path") or state.get("last_sumocfg_path")
    if not sumocfg:
        return {"ok": False, "error": "尚未找到已生成的 scenario.sumocfg，请先生成车流。"}
    duration = float(body.get("duration") or get_config()["agent"].get("default_sim_duration", 300))
    speed_factor = float(body.get("speed_factor") if body.get("speed_factor") is not None else 1.0)
    return await mcp_manager.call_tool_async("sumo", "start_simulation", {
        "sumocfg_path": sumocfg,
        "duration": duration,
        "speed_factor": speed_factor,
    })


@router.get("/api/sim/tls")
async def sim_tls_list() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            return (await client.get(f"{SIDECAR_URL}/tls")).json()
    except Exception as exc:
        return {"ok": False, "error": f"获取红绿灯状态失败：{type(exc).__name__}"}


@router.post("/api/sim/tls/update")
async def sim_tls_update(body: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            return (await client.post(f"{SIDECAR_URL}/tls/update", json=body)).json()
    except Exception as exc:
        return {"ok": False, "error": f"热更新红绿灯失败：{type(exc).__name__}"}


@router.post("/api/sim/tls/manual")
async def sim_tls_manual(body: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            return (await client.post(f"{SIDECAR_URL}/tls/manual", json=body)).json()
    except Exception as exc:
        return {"ok": False, "error": f"手动控制红绿灯失败：{type(exc).__name__}"}


@router.get("/api/sim/runs")
async def list_runs(limit: int = 30) -> dict[str, Any]:
    items = []
    if RUNS_DIR.exists():
        dirs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()], key=lambda d: d.name, reverse=True)
        live_id = ""
        try:
            async with httpx.AsyncClient(timeout=2.0) as client:
                st = (await client.get(f"{SIDECAR_URL}/status")).json()
                if st.get("state") in ("running", "paused"):
                    live_id = st.get("run_id", "")
        except Exception:
            pass

        for d in dirs[:limit]:
            meta_p = d / "run_meta.json"
            res_p = d / "results.json"
            meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
            res = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else {}
            state_val = "running" if d.name == live_id else meta.get("state", "unknown")
            items.append({
                "run_id": d.name,
                "state": state_val,
                "started_at": meta.get("started_at", ""),
                "duration": meta.get("duration"),
                "sim_time_final": meta.get("sim_time_final"),
                "completed_trips": res.get("completed_trips"),
                "inserted_vehicles": res.get("inserted_vehicles"),
                "mean_duration_s": res.get("mean_duration_s"),
                "mean_travel_speed_kmh": res.get("mean_travel_speed_kmh"),
            })
    return {"ok": True, "runs": items}


@router.get("/api/sim/runs/{run_id}")
async def run_detail(run_id: str) -> dict[str, Any]:
    if "/" in run_id or "\\" in run_id or ".." in run_id:
        return {"ok": False, "error": "非法 run_id"}
    # 优先向仿真 MCP sidecar 获取（含运行中的内存实时曲线与最新状态）
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{SIDECAR_URL}/runs/{run_id}")
            if r.status_code == 200:
                data = r.json()
                if data.get("ok"):
                    return data
    except Exception:
        pass
    d = RUNS_DIR / run_id
    if not d.exists():
        return {"ok": False, "error": f"运行记录不存在: {run_id}"}
    meta = json.loads((d / "run_meta.json").read_text(encoding="utf-8")) if (d / "run_meta.json").exists() else {}
    res_p = d / "results.json"
    if res_p.exists():
        results = json.loads(res_p.read_text(encoding="utf-8"))
    else:
        # 运行中或刚结束尚未写入 results.json：直接从 XML 计算
        sys.path.insert(0, str(DATA_DIR.parent / "mcp_servers"))
        from result_utils import build_run_metrics
        results = build_run_metrics(d)

    series = []
    if (d / "series.json").exists():
        series = json.loads((d / "series.json").read_text(encoding="utf-8"))
    elif (d / "summary.xml").exists():
        from result_utils import parse_summary_series
        series = parse_summary_series(d / "summary.xml")

    trip_info = parse_tripinfo(d / "tripinfo.xml", max_samples=120)
    return {
        "ok": True,
        "run_id": run_id,
        "meta": meta,
        "results": results,
        "series": series,
        "trip_samples": trip_info.get("samples", []),
    }


@router.websocket("/ws/sim")
async def ws_sim_proxy(ws: WebSocket):
    await ws.accept()
    try:
        async with websockets.connect(SIDECAR_WS, open_timeout=5, close_timeout=3) as upstream:
            async def upstream_to_client():
                async for msg in upstream:
                    await ws.send_text(msg)

            async def client_to_upstream():
                try:
                    while True:
                        await ws.receive_text()
                except Exception:
                    pass

            t1 = asyncio.create_task(upstream_to_client())
            t2 = asyncio.create_task(client_to_upstream())
            done, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
            for p in pending:
                p.cancel()
    except Exception as exc:
        try:
            await ws.send_text(json.dumps({
                "type": "bridge_error",
                "message": f"仿真 MCP 实时通道未连接（{type(exc).__name__}）。请确认「仿真 MCP」已启动后刷新或自动重连。",
            }, ensure_ascii=False))
            await ws.close(code=1013)
        except Exception:
            pass
