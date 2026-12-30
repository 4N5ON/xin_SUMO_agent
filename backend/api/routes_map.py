"""地图相关路由：截图上传、框选 bbox 下载 .osm 转 SUMO、上传本地 .osm 导入、演示路网、路网几何与文件下载。"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from backend.config.settings import DATA_DIR, PROJECT_ROOT
from backend.core.mcp_manager import mcp_manager
from backend.state import get_state, update_state

router = APIRouter(tags=["map"])

async def _stop_active_simulation() -> None:
    """获取全新路网前停止一切正在运行/暂停的旧仿真，确保新路网从头开始。"""
    import asyncio
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            st = (await client.get("http://127.0.0.1:18762/status")).json()
            if st.get("state") in ("running", "paused", "starting"):
                await client.post("http://127.0.0.1:18762/control", json={"action": "stop"})
                for _ in range(20):
                    await asyncio.sleep(0.3)
                    cur = (await client.get("http://127.0.0.1:18762/status")).json()
                    if cur.get("state") not in ("running", "paused", "starting"):
                        break
    except Exception:
        pass


SCREEN_DIR = DATA_DIR / "screenshots"
MAPS_DIR = DATA_DIR / "maps"
_geo_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def _parse_bbox(raw: str) -> list[float]:
    try:
        vals = json.loads(raw)
    except Exception:
        vals = [x.strip() for x in raw.replace("，", ",").split(",") if x.strip()]
    nums = [float(x) for x in vals]
    if len(nums) != 4:
        raise ValueError("bbox 必须为 4 个数字 [min_lon, min_lat, max_lon, max_lat]")
    return nums


@router.get("/api/map/state")
def map_state() -> dict[str, Any]:
    return {"ok": True, "state": get_state()}


@router.post("/api/map/screenshot")
async def save_screenshot(file: UploadFile = File(...), bbox: str = Form(...)) -> dict[str, Any]:
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S") + f"_{int(time.time()*1000)%1000:03d}"
    fname = f"map_{ts}.png"
    fpath = SCREEN_DIR / fname
    data = await file.read()
    fpath.write_bytes(data)
    nums = _parse_bbox(bbox)
    update_state(last_screenshot=str(fpath.resolve()), last_bbox=nums)
    return {
        "ok": True,
        "screenshot_path": str(fpath.resolve()),
        "screenshot_url": f"/data/screenshots/{fname}",
        "bbox": nums,
        "size_bytes": len(data),
    }


@router.post("/api/map/from-bbox")
async def from_bbox(body: dict[str, Any]) -> dict[str, Any]:
    bbox = body.get("bbox")
    if not bbox or len(bbox) != 4:
        raise HTTPException(status_code=400, detail="bbox 格式错误，应为 [min_lon, min_lat, max_lon, max_lat]")
    min_lon, min_lat, max_lon, max_lat = [float(x) for x in bbox]
    if min_lon > max_lon:
        min_lon, max_lon = max_lon, min_lon
    if min_lat > max_lat:
        min_lat, max_lat = max_lat, min_lat
    name = str(body.get("name") or f"bbox_{min_lon:.4f}_{min_lat:.4f}")
    auto_repair = bool(body.get("auto_repair", False))
    include_service = bool(body.get("include_service", True))
    include_footways = bool(body.get("include_footways", False))

    dl = await mcp_manager.call_tool_async("map", "download_osm_by_bbox", {
        "min_lon": min_lon, "min_lat": min_lat, "max_lon": max_lon, "max_lat": max_lat,
        "name": name, "timeout": int(body.get("timeout", 120)),
    }, timeout=150)
    if not dl.get("ok"):
        return {"ok": False, "stage": "download_osm", "error": dl.get("error", "下载失败"), "detail": dl}

    if auto_repair:
        conv = await mcp_manager.call_tool_async("map", "fix_and_rebuild_osm", {
            "osm_path": dl["osm_path"],
            "exclude_highways": body.get("exclude_highways"),
            "extra_netconvert_args": body.get("extra_args"),
            "include_service": include_service,
            "include_footways": include_footways,
        }, timeout=240)
    else:
        conv = await mcp_manager.call_tool_async("map", "osm_to_net", {
            "osm_path": dl["osm_path"],
            "extra_args": body.get("extra_args"),
            "include_service": include_service,
            "include_footways": include_footways,
        }, timeout=200)
    if not conv.get("ok"):
        return {"ok": False, "stage": "osm_to_net", "error": conv.get("error", "转换失败"), "detail": conv, "osm_path": dl["osm_path"]}

    await _stop_active_simulation()
    update_state(
        last_osm_path=dl["osm_path"],
        last_net_path=conv["net_path"],
        last_sumocfg_path="",
        last_route_path="",
        last_map_dir=dl["map_dir"],
        last_orig_boundary=conv.get("orig_boundary_lonlat"),
        last_bbox=[min_lon, min_lat, max_lon, max_lat],
    )
    hist_r = await mcp_manager.call_tool_async("map", "get_network_edit_history", {"net_path": conv["net_path"], "chain_id": dl["map_dir"].replace("\\", "/").split("/")[-1]}, timeout=30)
    history = hist_r.get("history") if hist_r.get("ok") else None
    extra_fields = {k: conv[k] for k in ("repair_summary", "connectivity_pct", "tls_count", "passenger_edge_count", "isolated_edge_count", "osm_before") if k in conv}
    return {
        "ok": True,
        "chain_id": history.get("chain_id") if history else "",
        "history": history,
        "osm_path": dl["osm_path"],
        "net_path": conv["net_path"],
        "map_dir": conv.get("map_dir", dl["map_dir"]),
        "log_file": conv.get("log_file"),
        "edge_count": conv.get("edge_count"),
        "lane_count": conv.get("lane_count"),
        "junction_count": conv.get("junction_count"),
        "orig_boundary_lonlat": conv.get("orig_boundary_lonlat"),
        "highway_way_count": dl.get("highway_way_count"),
        **extra_fields,
    }


@router.post("/api/map/upload-osm")
async def upload_osm(file: UploadFile = File(...), name: str = Form(""), auto_repair: bool = Form(False), include_service: bool = Form(True), include_footways: bool = Form(False)) -> dict[str, Any]:
    raw = await file.read()
    if len(raw) < 100:
        raise HTTPException(status_code=400, detail="上传的文件内容过小，不是有效的 .osm XML 文件")
    if b"<osm" not in raw[:4096]:
        raise HTTPException(status_code=400, detail="文件内容未包含 <osm 标签，请上传 OpenStreetMap 导出的标准 .osm 文件")

    safe_base = re.sub(r"[^\w\-一-龥]", "_", Path(file.filename or "map.osm").stem)[:40] or "upload"
    d = MAPS_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{safe_base or 'upload'}"
    d.mkdir(parents=True, exist_ok=True)
    osm_path = d / "map.osm"
    osm_path.write_bytes(raw)

    if auto_repair:
        conv = await mcp_manager.call_tool_async("map", "fix_and_rebuild_osm", {
            "osm_path": str(osm_path),
            "include_service": include_service,
            "include_footways": include_footways,
        }, timeout=240)
    else:
        conv = await mcp_manager.call_tool_async("map", "osm_to_net", {
            "osm_path": str(osm_path),
            "name": name,
            "include_service": include_service,
            "include_footways": include_footways,
        }, timeout=200)
    if not conv.get("ok"):
        return {"ok": False, "stage": "osm_to_net", "error": conv.get("error"), "detail": conv, "osm_path": str(osm_path)}

    await _stop_active_simulation()
    update_state(
        last_osm_path=str(osm_path.resolve()),
        last_net_path=conv["net_path"],
        last_sumocfg_path="",
        last_route_path="",
        last_map_dir=conv.get("map_dir", str(d.resolve())),
        last_orig_boundary=conv.get("orig_boundary_lonlat"),
    )
    hist_r = await mcp_manager.call_tool_async("map", "get_network_edit_history", {"net_path": conv["net_path"], "chain_id": d.name}, timeout=30)
    history = hist_r.get("history") if hist_r.get("ok") else None
    extra_fields = {k: conv[k] for k in ("repair_summary", "connectivity_pct", "tls_count", "passenger_edge_count", "isolated_edge_count", "osm_before") if k in conv}
    return {
        "ok": True,
        "chain_id": history.get("chain_id") if history else d.name,
        "history": history,
        "osm_path": str(osm_path.resolve()),
        "net_path": conv["net_path"],
        "map_dir": conv.get("map_dir", str(d.resolve())),
        "log_file": conv.get("log_file"),
        "edge_count": conv.get("edge_count"),
        "lane_count": conv.get("lane_count"),
        "junction_count": conv.get("junction_count"),
        "orig_boundary_lonlat": conv.get("orig_boundary_lonlat"),
        **extra_fields,
    }


@router.post("/api/map/demo")
async def demo_network(body: dict[str, Any] | None = None) -> dict[str, Any]:
    body = body or {}
    r = await mcp_manager.call_tool_async("map", "create_demo_network", {
        "name": body.get("name", "demo_grid"),
        "grid_size": int(body.get("grid_size", 4)),
        "spacing": float(body.get("spacing", 260)),
    })
    if r.get("ok"):
        update_state(
            last_net_path=r["net_path"],
            last_osm_path="",
            last_sumocfg_path="",
            last_route_path="",
            last_map_dir=r["map_dir"],
            last_orig_boundary=None,
        )
    return r


@router.get("/api/map/geometry")
async def geometry(net_path: str) -> dict[str, Any]:
    p = Path(net_path)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"路网文件不存在: {net_path}")
    mtime = p.stat().st_mtime
    cached = _geo_cache.get(str(p.resolve()))
    if cached and cached[0] == mtime:
        return cached[1]
    r = await mcp_manager.call_tool_async("map", "get_network_geometry", {"net_path": net_path}, timeout=60)
    if r.get("ok"):
        _geo_cache[str(p.resolve())] = (mtime, r)
    return r


_bld_cache: dict[str, dict[str, Any]] = {}


@router.get("/api/map/buildings")
async def map_buildings(net_path: str, refresh: bool = False) -> dict[str, Any]:
    p = Path(net_path)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"路网文件不存在: {net_path}")
    key = str(p.resolve())
    if not refresh and key in _bld_cache:
        return _bld_cache[key]
    st = get_state()
    bbox_hint = st.get("last_bbox")
    r = await mcp_manager.call_tool_async("map", "get_building_polygons", {"net_path": net_path, "bbox_hint": bbox_hint}, timeout=100)
    if r.get("ok"):
        _bld_cache[key] = r
    return r


@router.get("/api/map/history")
def map_history(limit: int = 20) -> dict[str, Any]:
    items = []
    if MAPS_DIR.exists():
        dirs = sorted([d for d in MAPS_DIR.iterdir() if d.is_dir()], key=lambda d: d.name, reverse=True)
        for d in dirs:
            nets = list(d.glob("*.net.xml"))
            osms = list(d.glob("*.osm"))
            if not nets and not osms:
                continue
            items.append({
                "name": d.name,
                "dir": str(d.resolve()),
                "net_path": str(nets[0].resolve()) if nets else "",
                "osm_path": str(osms[0].resolve()) if osms else "",
            })
            if len(items) >= limit:
                break
    return {"ok": True, "items": items}


@router.post("/api/map/activate-net")
def activate_net(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path", "")
    if not net_path or not Path(net_path).exists():
        return {"ok": False, "error": f"路网文件不存在: {net_path}"}
    st = update_state(last_net_path=str(Path(net_path).resolve()), last_sumocfg_path="", last_route_path="")
    return {"ok": True, "state": st}


@router.post("/api/map/create-road")
async def create_road(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    r = await mcp_manager.call_tool_async("map", "create_road_segment", {
        "net_path": net_path,
        "x1": float(body.get("x1")), "y1": float(body.get("y1")),
        "x2": float(body.get("x2")), "y2": float(body.get("y2")),
        "num_lanes": int(body.get("num_lanes") or 1),
        "speed_kmh": float(body.get("speed_kmh") or 30),
        "chain_id": body.get("chain_id", ""),
    }, timeout=120)
    if r.get("ok"):
        update_state(last_net_path=r["net_path"], last_sumocfg_path="", last_route_path="")
    return r


@router.post("/api/map/manual-edit")
async def manual_edit(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    args: dict[str, Any] = {"net_path": net_path, "label": body.get("label", "")}
    for k in ("delete_edges", "delete_types", "speed_kmh", "speed_target_edges", "chain_id"):
        if body.get(k) is not None:
            args[k] = body[k]
    r = await mcp_manager.call_tool_async("map", "edit_network_manually", args, timeout=120)
    if r.get("ok"):
        update_state(last_net_path=r["net_path"], last_sumocfg_path="", last_route_path="")
    return r


@router.post("/api/map/version-change")
async def version_change(body: dict[str, Any]) -> dict[str, Any]:
    cid = body.get("chain_id") or ""
    if not cid:
        return {"ok": False, "error": "缺少 chain_id"}
    args: dict[str, Any] = {"chain_id": cid, "action": body.get("action", "undo")}
    if body.get("version") is not None:
        args["version"] = int(body["version"])
    r = await mcp_manager.call_tool_async("map", "change_network_version", args, timeout=60)
    if r.get("ok"):
        update_state(last_net_path=r["net_path"], last_sumocfg_path="", last_route_path="")
    return r


@router.get("/api/map/edit-history")
async def edit_history(net_path: str = "", chain_id: str = "") -> dict[str, Any]:
    np = net_path or get_state().get("last_net_path")
    if not np:
        return {"ok": False, "error": "尚无路网"}
    return await mcp_manager.call_tool_async("map", "get_network_edit_history", {"net_path": np, "chain_id": chain_id}, timeout=30)


@router.post("/api/map/generate-routes")
async def generate_routes_only(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    args: dict[str, Any] = {
        "net_path": net_path,
        "vehicle_count": int(body.get("vehicle_count") or 200),
        "end": float(body.get("end") or 300),
        "seed": int(body.get("seed") or 42),
    }
    for k in ("origins", "destinations", "type_counts", "vehicle_mix", "extra_vtype_params", "depart_mode", "depart_pos_mode", "additional_files"):
        if body.get(k) is not None:
            args[k] = body.get(k)
    r = await mcp_manager.call_tool_async("map", "generate_routes", args, timeout=200)
    if r.get("ok"):
        update_state(last_sumocfg_path=r["sumocfg_path"], last_route_path=r["route_path"], last_net_path=net_path)
    return r


@router.post("/api/map/analyze-net")
async def analyze_net(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "尚未导入路网"}
    return await mcp_manager.call_tool_async("map", "get_network_analysis", {
        "net_path": net_path,
        "max_candidates": int(body.get("max_candidates", 120)),
    }, timeout=90)


@router.post("/api/map/fix-osm")
async def fix_osm(body: dict[str, Any]) -> dict[str, Any]:
    osm_path = body.get("osm_path") or get_state().get("last_osm_path")
    if not osm_path:
        return {"ok": False, "error": "当前没有原始 .osm 文件路径，请先通过地图截图导入或上传 .osm 文件（离线演示网格路网无需 OSM 修正）。"}
    r = await mcp_manager.call_tool_async("map", "fix_and_rebuild_osm", {
        "osm_path": osm_path,
        "exclude_highways": body.get("exclude_highways"),
        "fill_missing_lanes": body.get("fill_missing_lanes", True),
        "fill_missing_maxspeed": body.get("fill_missing_maxspeed", True),
        "extra_netconvert_args": body.get("extra_netconvert_args"),
        "include_service": body.get("include_service", True),
        "include_footways": body.get("include_footways", False),
    }, timeout=240)
    if r.get("ok"):
        hist_r = await mcp_manager.call_tool_async("map", "get_network_edit_history", {"net_path": r["net_path"], "chain_id": body.get("chain_id", ""), "label": "自动清洗修正"}, timeout=30)
        if hist_r.get("ok"):
            r["history"] = hist_r["history"]
            r["chain_id"] = hist_r["history"]["chain_id"]
        update_state(
            last_osm_path=osm_path,
            last_net_path=r["net_path"],
            last_map_dir=r["map_dir"],
            last_sumocfg_path="",
            last_route_path="",
            last_orig_boundary=r.get("orig_boundary_lonlat"),
        )
    return r


@router.post("/api/map/suggest-od")
async def suggest_od(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    return await mcp_manager.call_tool_async("map", "suggest_balanced_od", {
        "net_path": net_path,
        "n_origins": int(body.get("n_origins") or 8),
        "n_dests": int(body.get("n_dests") or 8),
    }, timeout=45)


@router.post("/api/map/pick-point")
async def pick_point(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    args: dict[str, Any] = {"net_path": net_path}
    for k in ("lon", "lat", "x", "y", "for_tls"):
        if body.get(k) is not None:
            args[k] = body.get(k)
    return await mcp_manager.call_tool_async("map", "pick_point_on_network", args, timeout=60)


@router.post("/api/map/update-tls-location")
async def update_tls_location(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    r = await mcp_manager.call_tool_async("map", "update_network_tls", {
        "net_path": net_path,
        "add_junctions": body.get("add_junctions") or [],
        "remove_tls_ids": body.get("remove_tls_ids") or [],
    }, timeout=120)
    if r.get("ok"):
        update_state(last_net_path=r["net_path"], last_map_dir=r["map_dir"], last_sumocfg_path="", last_route_path="")
        _geo_cache.pop(str(net_path), None)
    return r


@router.post("/api/map/save-tls-program")
async def save_tls_program(body: dict[str, Any]) -> dict[str, Any]:
    net_path = body.get("net_path") or get_state().get("last_net_path")
    if not net_path:
        return {"ok": False, "error": "请先导入路网"}
    return await mcp_manager.call_tool_async("map", "save_tls_program_file", {
        "net_path": net_path,
        "overrides": body.get("overrides") or {},
    }, timeout=30)


@router.post("/api/map/geocode")
async def geocode(body: dict[str, Any]) -> dict[str, Any]:
    q = str(body.get("query", "")).strip()
    if not q:
        return {"ok": False, "error": "请输入地名"}
    args: dict[str, Any] = {"query": q}
    if body.get("lat") is not None and body.get("lon") is not None:
        args["lat"] = float(body["lat"])
        args["lon"] = float(body["lon"])
    return await mcp_manager.call_tool_async("map", "search_place", args, timeout=25)


@router.get("/api/files/download")
def download_file(path: str):
    p = Path(path).resolve()
    root = PROJECT_ROOT.resolve()
    if root not in p.parents and p != root:
        raise HTTPException(status_code=403, detail="仅允许下载本项目目录内的文件")
    if not p.exists() or not p.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(str(p), filename=p.name)
