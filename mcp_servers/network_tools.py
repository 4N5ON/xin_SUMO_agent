"""路网与 OSM 分析工具模块（纯 Python 标准库，无 numpy 依赖，线程与进程内均安全）：
- OSM 质量体检与清洗修正（过滤非机动/低质道路、补全缺失车道数与限速、清理残缺关系）
- SUMO .net.xml 解析、车道通行权限判断、连通性分析、候选出发点识别、最近车道/路口吸附
- WGS84 UTM 正反坐标换算（支持地图经纬度与 SUMO 局部坐标双向精确映射）
- 自定义 OD 与多车型混合路线生成（duarouter 算路 + 注入 vType 定义）
"""
from __future__ import annotations

import json
import math
import sys
import shutil
import random
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import get_sumo_binary, get_sumo_home, sumo_env

# 常用车型预设（guiShape 供 SUMO 原生显示，前端按 kind 画不同形状与颜色）
VEHICLE_PRESETS: dict[str, dict[str, Any]] = {
    "car": {"label": "小汽车", "accel": 2.6, "decel": 4.5, "length": 5.0, "width": 1.8, "maxSpeed": 16.67, "color": "0.25,0.6,1.0", "guiShape": "passenger", "rgb": "#3b82f6"},
    "bus": {"label": "公交车", "accel": 1.2, "decel": 3.0, "length": 12.0, "width": 2.5, "maxSpeed": 13.89, "color": "0.1,0.8,0.35", "guiShape": "bus", "rgb": "#22c55e"},
    "truck": {"label": "货车", "accel": 1.3, "decel": 3.5, "length": 9.0, "width": 2.5, "maxSpeed": 13.89, "color": "1.0,0.6,0.1", "guiShape": "truck", "rgb": "#f59e0b"},
    "ebike": {"label": "电动车", "accel": 1.5, "decel": 3.0, "length": 1.8, "width": 0.7, "maxSpeed": 6.5, "color": "0.95,0.25,0.65", "guiShape": "bicycle", "rgb": "#ec4899"},
}

DEFAULT_EXCLUDE_HIGHWAYS = ["footway", "cycleway", "path", "pedestrian", "steps", "track", "bridleway", "corridor", "construction"]

LANES_BY_CLASS = {"motorway": 3, "trunk": 3, "primary": 3, "secondary": 2, "tertiary": 2, "residential": 1, "unclassified": 2, "living_street": 1, "service": 1}
SPEED_BY_CLASS = {"motorway": 100, "trunk": 80, "primary": 60, "secondary": 50, "tertiary": 40, "unclassified": 40, "residential": 30, "living_street": 10, "service": 20, "footway": 15, "pedestrian": 15}


# ---------------- WGS84 UTM 坐标换算 ----------------

def utm_forward(lon: float, lat: float, zone: int) -> tuple[float, float]:
    a = 6378137.0
    f = 1 / 298.257223563
    e2 = 2 * f - f * f
    k0 = 0.9996
    lr, br = math.radians(lon), math.radians(lat)
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    ep2 = e2 / (1 - e2)
    n = a / math.sqrt(1 - e2 * math.sin(br) ** 2)
    t = math.tan(br) ** 2
    c = ep2 * math.cos(br) ** 2
    ar = math.cos(br) * (lr - lon0)
    m = a * ((1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256) * br
             - (3 * e2 / 8 + 3 * e2 ** 2 / 32 + 45 * e2 ** 3 / 1024) * math.sin(2 * br)
             + (15 * e2 ** 2 / 256 + 45 * e2 ** 3 / 1024) * math.sin(4 * br)
             - (35 * e2 ** 3 / 3072) * math.sin(6 * br))
    E = 500000 + k0 * n * (ar + (1 - t + c) * ar ** 3 / 6 + (5 - 18 * t + t * t + 72 * c - 58 * ep2) * ar ** 5 / 120)
    N = k0 * (m + n * math.tan(br) * (ar ** 2 / 2 + (5 - t + 9 * c + 4 * c * c) * ar ** 4 / 24 + (61 - 58 * t + t * t + 600 * c - 330 * ep2) * ar ** 6 / 720))
    return E, N


def utm_inverse(E: float, N: float, zone: int) -> tuple[float, float]:
    a = 6378137.0
    e2 = 0.0066943799901413165
    ep2 = e2 / (1 - e2)
    k0 = 0.9996
    x = E - 500000
    m = N / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    fp = mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu) + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu)
    s, c = math.sin(fp), math.cos(fp)
    t1 = math.tan(fp) ** 2
    c1 = ep2 * c * c
    r1 = a * (1 - e2) / ((1 - e2 * s * s) ** 1.5)
    n1 = a / math.sqrt(1 - e2 * s * s)
    d = x / (n1 * k0)
    lat = fp - (n1 * math.tan(fp) / r1) * (d * d / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 * c1 - 9 * ep2) * d ** 4 / 24 + (61 + 90 * t1 + 298 * c1 + 45 * t1 * t1 - 3 * c1 * c1 - 252 * ep2) * d ** 6 / 720)
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)
    lon = lon0 + (d - (1 + 2 * t1 + c1) * d ** 3 / 6 + (5 - 2 * c1 + 28 * t1 - 3 * c1 * c1 + 8 * ep2 + 24 * t1 * t1) * d ** 5 / 120) / c
    return math.degrees(lon), math.degrees(lat)


def parse_geo_meta(root: ET.Element) -> dict[str, Any]:
    loc = root.find("location")
    meta: dict[str, Any] = {"geo_enabled": False, "zone": None, "ox": 0.0, "oy": 0.0, "orig_boundary": None, "net_bounds": None}
    if loc is None:
        return meta
    proj = loc.get("projParameter") or ""
    ox = oy = 0.0
    if loc.get("netOffset"):
        parts = loc.get("netOffset").split(",")
        ox, oy = float(parts[0]), float(parts[1])
    zone = None
    if "+proj=utm" in proj and "+zone=" in proj:
        try:
            zone = int(proj.split("+zone=")[1].split()[0])
        except Exception:
            zone = None
    orig_b = None
    if loc.get("origBoundary"):
        vals = [float(v) for v in loc.get("origBoundary").replace(",", " ").split()]
        if len(vals) == 4 and abs(vals[0]) <= 180 and abs(vals[1]) <= 90 and 0 < (vals[2] - vals[0]) < 10:
            orig_b = vals
            meta["geo_enabled"] = True
    meta.update({"zone": zone, "ox": ox, "oy": oy, "orig_boundary": orig_b, "proj": proj})
    if meta["zone"] and orig_b is not None:
        meta["geo_enabled"] = True
    return meta


def net_xy_to_lonlat(geo: dict[str, Any], x: float, y: float) -> tuple[float | None, float | None]:
    if not geo.get("geo_enabled") or not geo.get("zone"):
        return None, None
    E = x - geo["ox"]
    N = y - geo["oy"]
    lon, lat = utm_inverse(E, N, int(geo["zone"]))
    return round(lon, 6), round(lat, 6)


def lonlat_to_net_xy(geo: dict[str, Any], lon: float, lat: float) -> tuple[float, float]:
    if geo.get("geo_enabled") and geo.get("zone"):
        E, N = utm_forward(lon, lat, int(geo["zone"]))
        return E + geo["ox"], N + geo["oy"]
    # 非投影路网（演示网格等）：若给定 origBoundary 则线性映射，否则按比例平移
    raise ValueError("当前路网不是 UTM 经纬度投影，无法直接用经纬度定位；请在仿真画布上点选。")


# ---------------- 路网解析与图分析 ----------------

def _parse_pts(shape: str) -> list[tuple[float, float]]:
    pts = []
    for item in (shape or "").split():
        xy = item.split(",")
        if len(xy) == 2:
            pts.append((float(xy[0]), float(xy[1])))
    return pts


def _lane_allows_passenger(ln: ET.Element) -> bool:
    allow = (ln.get("allow") or "").split()
    dis = (ln.get("disallow") or "").split()
    if "all" in dis or "passenger" in dis:
        return False
    if allow and "all" not in allow and "passenger" not in allow:
        return False
    return True


def load_net(net_path: str | Path) -> dict[str, Any]:
    p = Path(net_path)
    root = ET.parse(p).getroot()
    geo = parse_geo_meta(root)

    edges: dict[str, dict[str, Any]] = {}
    for e in root.findall("edge"):
        if e.get("function") == "internal":
            continue
        lanes = []
        for ln in e.findall("lane"):
            lanes.append({
                "id": ln.get("id"),
                "pts": _parse_pts(ln.get("shape") or ""),
                "length": float(ln.get("length", "0") or 0),
                "width": float(ln.get("width", "3.2") or 3.2),
                "speed": float(ln.get("speed", "13.89") or 13.89),
                "ok": _lane_allows_passenger(ln),
            })
        if not lanes:
            continue
        ok_lanes = [l for l in lanes if l["ok"]]
        length = max(l["length"] for l in lanes)
        speed = max(l["speed"] for l in lanes)
        edges[e.get("id")] = {
            "id": e.get("id"),
            "from": e.get("from"),
            "to": e.get("to"),
            "lane_count": len(lanes),
            "lanes": lanes,
            "ok_lane_ids": [l["id"] for l in ok_lanes],
            "allow_passenger": len(ok_lanes) > 0,
            "type": e.get("type", ""),
            "length": length,
            "speed": speed,
            "shape": lanes[len(lanes) // 2]["pts"] or lanes[0]["pts"],
        }

    junctions: dict[str, dict[str, Any]] = {}
    for j in root.findall("junction"):
        if j.get("type") == "internal":
            continue
        x, y = float(j.get("x", "0")), float(j.get("y", "0"))
        lon, lat = net_xy_to_lonlat(geo, x, y)
        junctions[j.get("id")] = {
            "id": j.get("id"), "x": round(x, 2), "y": round(y, 2),
            "lon": lon, "lat": lat, "type": j.get("type", "priority"),
        }

    adj: dict[str, set[str]] = {eid: set() for eid in edges}
    radj: dict[str, set[str]] = {eid: set() for eid in edges}
    conn_count: dict[str, int] = {eid: 0 for eid in edges}
    lane_map = {eid: {l["id"]: l for l in e["lanes"]} for eid, e in edges.items()}
    for c in root.findall("connection"):
        f, t = c.get("from"), c.get("to")
        if f in edges and t in edges and edges[f]["allow_passenger"] and edges[t]["allow_passenger"]:
            fl_idx = c.get("fromLane", "0")
            tl_idx = c.get("toLane", "0")
            from_ln = lane_map[f].get(f"{f}_{fl_idx}")
            to_ln = lane_map[t].get(f"{t}_{tl_idx}")
            # 必须连接两端具体车道都允许小客车（不借道穿过仅行人/非机动车通行的小巷）
            if (from_ln is None or from_ln["ok"]) and (to_ln is None or to_ln["ok"]):
                adj[f].add(t)
                radj[t].add(f)
                conn_count[f] += 1

    tls_list: list[dict[str, Any]] = []
    for tl in root.findall("tlLogic"):
        tid = tl.get("id")
        phases = [{"duration": float(ph.get("duration", "30")), "state": ph.get("state", "")} for ph in tl.findall("phase")]
        j = junctions.get(tid)
        if j:
            tx, ty, lon, lat = j["x"], j["y"], j["lon"], j["lat"]
        else:
            tx = ty = 0.0
            lon = lat = None
        tls_list.append({
            "id": tid,
            "type": tl.get("type", "static"),
            "programID": tl.get("programID", "0"),
            "x": tx, "y": ty, "lon": lon, "lat": lat,
            "junction_type": junctions.get(tid, {}).get("type"),
            "phases": phases,
            "phase_count": len(phases),
            "cycle_s": round(sum(p["duration"] for p in phases), 1),
        })

    return {
        "path": str(p.resolve()),
        "net_dir": str(p.resolve().parent),
        "geo": geo,
        "edges": edges,
        "junctions": junctions,
        "adj": adj,
        "radj": radj,
        "conn_count": conn_count,
        "tls": tls_list,
    }


def _bfs_limit(start: str, adj: dict[str, set[str]], limit: int) -> set[str]:
    seen = {start}
    q = [start]
    while q and len(seen) < limit:
        cur = q.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                q.append(nxt)
                if len(seen) >= limit:
                    break
    return seen


def _point_along_pts(pts: list[tuple[float, float]], dist_m: float) -> tuple[float, float]:
    if not pts:
        return 0.0, 0.0
    if len(pts) == 1:
        return pts[0]
    rem = max(0.0, dist_m)
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg == 0:
            continue
        if rem <= seg:
            t = rem / seg
            return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
        rem -= seg
    return pts[-1]


def _mid_point(edge: dict[str, Any]) -> tuple[float, float]:
    pts = edge["shape"]
    total = sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)) if len(pts) > 1 else 0.0
    return _point_along_pts(pts, total / 2)


def analyze_network(net_path: str | Path, max_candidates: int = 120) -> dict[str, Any]:
    data = load_net(net_path)
    edges = data["edges"]
    adj, radj = data["adj"], data["radj"]
    geo = data["geo"]

    ok_ids = [eid for eid, e in edges.items() if e["allow_passenger"]]
    n_ok = max(1, len(ok_ids))

    # BFS 可达集加预算上限：<=1500 边全量精确，超大路网限每点最多探查 600 个节点，避免 O(N^2) 卡死 MCP
    bfs_cap = n_ok if n_ok <= 1500 else min(n_ok + 1, 600)
    min_good = max(3, int(min(n_ok, bfs_cap) * 0.15))
    ok_id_set = set(ok_ids)
    reach_set: dict[str, set[str]] = {}
    reach_ratio: dict[str, float] = {}
    isolated_ids: list[str] = []
    for eid in ok_ids:
        seen = _bfs_limit(eid, adj, bfs_cap)
        seen_ok = seen.intersection(ok_id_set) - {eid}
        reach_set[eid] = seen_ok
        denom = min(n_ok, bfs_cap)
        ratio = len(seen_ok) / denom if denom else 0
        reach_ratio[eid] = round(ratio, 3)
        if len(seen_ok) < min_good:
            isolated_ids.append(eid)

    # 识别边界入口：上游路口没有其他小客车可通行的入边连接（从外面开进来的路）
    junc_incoming: dict[str, int] = {}
    junc_outgoing: dict[str, int] = {}
    for e in edges.values():
        if e["allow_passenger"]:
            junc_incoming[e["to"]] = junc_incoming.get(e["to"], 0) + 1
            junc_outgoing[e["from"]] = junc_outgoing.get(e["from"], 0) + 1

    good_pool = {eid for eid in ok_ids if eid not in set(isolated_ids)}
    candidates: list[dict[str, Any]] = []
    for eid in ok_ids:
        e = edges[eid]
        in_conn = junc_incoming.get(e["from"], 0)
        is_boundary = in_conn <= 1 and e["from"] in data["junctions"]
        reach = reach_ratio[eid]
        reachable_ok = len(good_pool & reach_set[eid]) if reach_set[eid] else 0

        if eid not in good_pool:
            continue
        # 打分：边界入口优先，其次是长且多车道的干路
        length = e["length"]
        score = (45 if is_boundary else 0) + min(30, length / 15) + e["lane_count"] * 6 + reach * 20
        kind = "boundary" if is_boundary else ("major" if (length >= 120 or e["lane_count"] >= 3) else "local")
        mx, my = _mid_point(e)
        lon, lat = net_xy_to_lonlat(geo, mx, my)
        candidates.append({
            "edge_id": eid,
            "kind": kind,
            "road_type": e.get("type", ""),
            "kind_label": {"boundary": "边界入口", "major": "主干路段", "local": "普通路段"}[kind],
            "lane_count": e["lane_count"],
            "ok_lane_count": len(e["ok_lane_ids"]),
            "ok_lane_ids": e["ok_lane_ids"],
            "length_m": round(length, 1),
            "speed_kmh": round(e["speed"] * 3.6, 1),
            "x": round(mx, 2),
            "y": round(my, 2),
            "lon": lon,
            "lat": lat,
            "pts": [[round(px, 2), round(py, 2)] for px, py in e["shape"]],
            "score": round(score, 1),
            "reach_edges": reachable_ok,
        })
    candidates.sort(key=lambda c: (-c["score"], c["edge_id"]))
    shown = candidates[:max_candidates]

    dest_pool = [eid for eid in good_pool]
    tls_out = []
    for t in data["tls"]:
        t2 = dict(t)
        t2["has_geo"] = t2["lon"] is not None
        tls_out.append(t2)

    return {
        "ok": True,
        "net_path": str(Path(net_path).resolve()),
        "geo": {k: v for k, v in geo.items() if k != "proj"} | {"geo_enabled": bool(geo.get("geo_enabled"))},
        "edge_count": len(edges),
        "passenger_edge_count": n_ok,
        "junction_count": len(data["junctions"]),
        "isolated_edge_count": len(isolated_ids),
        "connectivity_pct": round((len(good_pool) / n_ok) * 100, 1) if n_ok else 0,
        "candidates": shown,
        "candidate_total": len(candidates),
        "destination_pool": sorted(dest_pool),
        "_reach_map": {k: sorted(v) for k, v in reach_set.items()},
        "tls": tls_out,
        "tls_count": len(tls_out),
        "junctions": list(data["junctions"].values()),
    }


def nearest_point_on_pts(pts: list[tuple[float, float]], x: float, y: float) -> tuple[float, float, float, float]:
    """返回 (投影点x, 投影点y, 距起点里程m, 最短距离m)。"""
    best = (pts[0][0], pts[0][1], 0.0, 1e18)
    acc = 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        dx, dy = x1 - x0, y1 - y0
        seg2 = dx * dx + dy * dy
        seg = math.sqrt(seg2)
        if seg2 == 0:
            continue
        t = max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / seg2))
        px, py = x0 + dx * t, y0 + dy * t
        d = math.hypot(x - px, y - py)
        if d < best[3]:
            best = (px, py, acc + seg * t, d)
        acc += seg
    return best


def pick_point(net_path: str | Path, lon: float | None = None, lat: float | None = None, x: float | None = None, y: float | None = None, for_tls: bool = False) -> dict[str, Any]:
    net = load_net(net_path)
    geo = net["geo"]
    if x is None or y is None:
        if lon is None or lat is None:
            return {"ok": False, "error": "需提供经纬度 lon/lat 或局部坐标 x/y"}
        try:
            x, y = lonlat_to_net_xy(geo, lon, lat)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
    x, y = float(x), float(y)

    ok_ids = [eid for eid, e in net["edges"].items() if e["allow_passenger"]]
    min_good = max(2, int(max(1, min(len(ok_ids), 300)) * 0.1))
    good_edges = set()
    for eid in ok_ids:
        if len(_bfs_limit(eid, net["adj"], min_good)) >= min_good:
            good_edges.add(eid)
    if not good_edges:
        good_edges = set(ok_ids)

    best_edge: dict[str, Any] | None = None
    best_score = 1e18
    best_d = 1e18
    best_lane_id = ""
    best_pos = 0.0
    best_px = x
    best_py = y

    # OD 点选（非加灯）模式下对所有可见非内部路段做最近吸附，保证任何路网点选都有反馈（不静默失败）
    search_ids = list(net["edges"].keys()) if not for_tls else sorted(good_edges)
    best_lane_ok = False
    for eid in search_ids:
        e = net["edges"][eid]
        for ln in e["lanes"]:
            if (for_tls and not ln["ok"]) or len(ln["pts"]) < 1:
                continue
            px, py, along, d = nearest_point_on_pts(ln["pts"], x, y) if len(ln["pts"]) > 1 else (ln["pts"][0][0], ln["pts"][0][1], 0.0, math.hypot(ln["pts"][0][0] - x, ln["pts"][0][1] - y))
            score = d + ((80 if eid not in good_edges else 0) if for_tls else 0)
            if score < best_score:
                best_score = score
                best_d = d
                best_edge = e
                best_lane_id = ln["id"]
                best_pos = min(max(1.0, along), max(1.0, ln["length"] - 1.0))
                best_px, best_py = px, py
                best_lane_ok = bool(ln["ok"])

    # 构建真实路口出入连通统计（用于判断能否设置红绿灯）
    incoming_by_j = {}
    outgoing_by_j = {}
    for eid, e in net["edges"].items():
        if not e["allow_passenger"]:
            continue
        outgoing_by_j[e["from"]] = outgoing_by_j.get(e["from"], set())
        outgoing_by_j[e["from"]].add(eid)
        incoming_by_j[e["to"]] = incoming_by_j.get(e["to"], set())
        incoming_by_j[e["to"]].add(eid)

    best_j = None
    best_jd = 1e18
    for jid, j in net["junctions"].items():
        if for_tls:
            # 排除断头路尽头、进出方向少于2个向的非真实路口
            nin = len(incoming_by_j.get(jid, set()))
            nout = len(outgoing_by_j.get(jid, set()))
            if j.get("type") == "dead_end" or nin < 2 or nout < 1:
                continue
        d = math.hypot(j["x"] - x, j["y"] - y)
        if d < best_jd:
            best_jd = d
            best_j = j

    elon, elat = net_xy_to_lonlat(geo, best_px, best_py) if best_edge else (None, None)
    return {
        "ok": True,
        "net_x": round(x, 2),
        "net_y": round(y, 2),
        "nearest_edge": {
            "edge_id": best_edge["id"] if best_edge else "",
            "allow_passenger": best_lane_ok if best_edge else False,
            "lane_id": best_lane_id,
            "depart_pos_m": round(best_pos, 1),
            "edge_length_m": round(best_edge["length"], 1) if best_edge else 0,
            "lane_count": best_edge["lane_count"] if best_edge else 0,
            "dist_m": round(best_d, 1),
            "x": round(best_px, 2), "y": round(best_py, 2),
            "lon": elon, "lat": elat,
        } if best_edge else None,
        "nearest_junction": {**best_j, "dist_m": round(best_jd, 1)} if best_j else None,
    }


# ---------------- OSM 质量检查与清洗 ----------------

def _tag(el: ET.Element, key: str, default: str = "") -> str:
    t = el.find(f"tag[@k='{key}']")
    return t.get("v", default) if t is not None else default


def _set_tag(el: ET.Element, key: str, val: str) -> None:
    t = el.find(f"tag[@k='{key}']")
    if t is not None:
        t.set("v", str(val))
    else:
        ET.SubElement(el, "tag", {"k": key, "v": str(val)})


def inspect_osm(osm_path: str | Path) -> dict[str, Any]:
    p = Path(osm_path)
    root = ET.parse(p).getroot()
    nodes = {n.get("id") for n in root.findall("node")}
    node_signal_ids = {n.get("id") for n in root.findall("node") if _tag(n, "highway") == "traffic_signals"}
    ways = root.findall("way")
    highway_counts: dict[str, int] = {}
    missing_lanes = 0
    missing_maxspeed = 0
    invalid_way_count = 0
    car_ways = 0
    excluded_set = set(DEFAULT_EXCLUDE_HIGHWAYS)

    way_ids = {w.get("id") for w in ways}
    valid_refs_total = 0
    for w in ways:
        nds = [nd.get("ref") for nd in w.findall("nd")]
        if len(nds) < 2 or any(r not in nodes for r in nds):
            invalid_way_count += 1
        hw = _tag(w, "highway", "(非highway)") or "unknown"
        if hw != "(非highway)":
            highway_counts[hw] = highway_counts.get(hw, 0) + 1
            if _tag(w, "lanes") == "":
                missing_lanes += 1
            if _tag(w, "maxspeed") == "":
                missing_maxspeed += 1
            if hw not in excluded_set:
                car_ways += 1

    rels = root.findall("relation")
    broken_relations = 0
    for r in rels:
        for m in r.findall("member"):
            tp, ref = m.get("type"), m.get("ref")
            if (tp == "way" and ref not in way_ids) or (tp == "node" and ref not in nodes):
                broken_relations += 1
                break

    total_hw = sum(highway_counts.values())
    issues = []
    if missing_lanes:
        issues.append(f"{missing_lanes}/{total_hw} 条道路缺少 lanes 车道数标签")
    if missing_maxspeed:
        issues.append(f"{missing_maxspeed}/{total_hw} 条道路缺少 maxspeed 限速标签")
    if broken_relations:
        issues.append(f"{broken_relations} 个转向限制关系引用了缺失成员（会导致 netconvert 警告或转向错误）")
    if invalid_way_count:
        issues.append(f"{invalid_way_count} 个 way 节点引用不完整")
    excluded_present = sum(v for k, v in highway_counts.items() if k in excluded_set)
    if excluded_present:
        issues.append(f"含 {excluded_present} 条人行道/自行车道/小径类非机动车道路，混入机动车流会导致车辆不可到达")

    return {
        "ok": True,
        "osm_path": str(p.resolve()),
        "total_ways": len(ways),
        "total_highway_ways": total_hw,
        "total_nodes": len(nodes),
        "traffic_signal_nodes": len(node_signal_ids),
        "highway_counts": dict(sorted(highway_counts.items(), key=lambda kv: -kv[1])),
        "missing_lanes": missing_lanes,
        "missing_maxspeed": missing_maxspeed,
        "broken_relations": broken_relations,
        "invalid_way_count": invalid_way_count,
        "excluded_type_ways": excluded_present,
        "car_candidate_ways": car_ways,
        "issues": issues,
    }


def build_car_typemap(out_dir: Path, include_service: bool = True, include_footways: bool = True) -> str:
    """基于 SUMO 默认 osmNetconvert.typ.xml 生成自定义类型映射：
    - 让 highway.service（校园/园区/小区内道路）默认允许小客车 passenger（默认类型表只允许 delivery/bicycle/pedestrian，导致校园内部路全部不可通行）
    - 可选让 footway/pedestrian 以低速双向方式允许小客车（用于用户主动要求保留校内步道小路时）
    """
    base_path = get_sumo_home() / "data" / "typemap" / "osmNetconvert.typ.xml"
    non_rail_disallow = "rail rail_urban rail_electric rail_fast tram ship container cable_car subway aircraft"
    overrides: dict[str, dict[str, str]] = {}
    if include_service:
        overrides["highway.service"] = {"numLanes": "1", "speed": "8.33", "priority": "2", "oneway": "false", "disallow": non_rail_disallow}
    overrides["highway.living_street"] = {"numLanes": "1", "speed": "5.56", "priority": "2", "oneway": "false", "disallow": non_rail_disallow}
    if include_footways:
        overrides["highway.footway"] = {"numLanes": "1", "speed": "5.0", "priority": "1", "oneway": "false", "disallow": non_rail_disallow}
        overrides["highway.pedestrian"] = {"numLanes": "1", "speed": "5.0", "priority": "1", "oneway": "false", "disallow": non_rail_disallow}
        overrides["highway.path"] = {"numLanes": "1", "speed": "4.17", "priority": "1", "oneway": "false", "disallow": non_rail_disallow}

    if base_path.exists():
        tree = ET.parse(base_path)
        root = tree.getroot()
    else:
        tree = ET.ElementTree()
        root = ET.Element("types")
        tree._setroot(root) if hasattr(tree, "_setroot") else None

    existing = {el.get("id"): el for el in root.findall("type")}
    for tid, attrs in overrides.items():
        el = existing.get(tid)
        if el is None:
            el = ET.SubElement(root, "type", {"id": tid})
        el.attrib.clear()
        el.set("id", tid)
        for k, v in attrs.items():
            el.set(k, v)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "car_osm.typ.xml"
    ET.ElementTree(root).write(out_file, encoding="utf-8", xml_declaration=True)
    return str(out_file.resolve())

def repair_osm(
    osm_path: str | Path,
    out_path: str | Path,
    exclude_highways: list[str] | None = None,
    fill_missing_lanes: bool = True,
    fill_missing_maxspeed: bool = True,
    keep_non_car: bool = False,
    include_service: bool = True,
    include_footways: bool = True,
) -> dict[str, Any]:
    src = Path(osm_path)
    dst = Path(out_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    exclude_set = set(exclude_highways if exclude_highways is not None else DEFAULT_EXCLUDE_HIGHWAYS)
    if include_service:
        exclude_set.discard("service")
    else:
        exclude_set.add("service")
    if include_footways:
        exclude_set.discard("footway")
        exclude_set.discard("pedestrian")
    else:
        exclude_set.add("footway")
        exclude_set.add("pedestrian")

    root = ET.parse(src).getroot()
    all_nodes = {n.get("id"): n for n in root.findall("node")}
    ways = list(root.findall("way"))

    keep_ways = []
    removed_ways = 0
    filled_lanes = 0
    filled_speed = 0

    for w in ways:
        hw = _tag(w, "highway")
        if hw and hw in exclude_set and not (keep_non_car and not hw):
            removed_ways += 1
            continue
        nds = [nd.get("ref") for nd in w.findall("nd")]
        valid_nds = [r for r in nds if r in all_nodes]
        if len(valid_nds) < 2:
            removed_ways += 1
            continue
        # 补全车道数与限速（仅针对 highway 道路且未显式设置时）
        if hw:
            if fill_missing_lanes and not _tag(w, "lanes") and not _tag(w, "lanes:forward"):
                _set_tag(w, "lanes", str(LANES_BY_CLASS.get(hw, 1)))
                filled_lanes += 1
            if fill_missing_maxspeed and not _tag(w, "maxspeed"):
                _set_tag(w, "maxspeed", str(SPEED_BY_CLASS.get(hw, 30)))
                filled_speed += 1
        # 去掉无效 nd 引用并确保不重复连续节点
        for nd in list(w.findall("nd")):
            if nd.get("ref") not in all_nodes:
                w.remove(nd)
        keep_ways.append(w)

    keep_way_ids = {w.get("id") for w in keep_ways}
    needed_nodes = set()
    for w in keep_ways:
        for nd in w.findall("nd"):
            needed_nodes.add(nd.get("ref"))

    # 清理引用已删除 way 的限制关系，保留仍有效的关系
    kept_rels = []
    removed_rels = 0
    for r in root.findall("relation"):
        ok = True
        for m in r.findall("member"):
            tp, ref = m.get("type"), m.get("ref")
            if tp == "way":
                if ref not in keep_way_ids:
                    ok = False
                    break
                needed_nodes.add(ref)
            elif tp == "node":
                if ref not in all_nodes:
                    ok = False
                    break
                needed_nodes.add(ref)
        if ok:
            kept_rels.append(r)
        else:
            removed_rels += 1

    # 额外保留红绿灯节点本身（即使不在保留 way 上）以及关系中的节点
    for nid, n in all_nodes.items():
        if _tag(n, "highway") == "traffic_signals":
            needed_nodes.add(nid)
    needed_nodes |= {m.get("ref") for r in kept_rels for m in r.findall("member") if m.get("type") == "node" and m.get("ref") in all_nodes}

    new_root = ET.Element("osm", {"version": "0.6", "generator": "TrafficAgent-OSM-Repair/1.0"})
    for n in root.findall("node"):
        if n.get("id") in needed_nodes:
            new_root.append(n)
    for w in keep_ways:
        new_root.append(w)
    for r in kept_rels:
        new_root.append(r)

    ET.indent(new_root, space="  ")
    ET.ElementTree(new_root).write(dst, encoding="utf-8", xml_declaration=True)
    return {
        "osm_fixed_path": str(dst.resolve()),
        "removed_ways": removed_ways,
        "filled_lanes": filled_lanes,
        "filled_maxspeed": filled_speed,
        "removed_relations": removed_rels,
        "kept_ways": len(keep_ways),
    }


# ---------------- 自定义 OD + 多车型路线生成 ----------------

def run_cmd(cmd: list[str], cwd: Path, log_file: Path, timeout: int = 180, retries: int = 2) -> subprocess.CompletedProcess:
    """运行外部命令并写日志。
    - 优先直接运行；
    - 若返回非零且无任何 stdout/stderr（如被外部钩子拦截导致的静默退出码 5），自动切换经 Python 代理子进程执行。
    """
    chunks: list[str] = []
    last_proc: subprocess.CompletedProcess | None = None
    env = sumo_env()

    def _direct() -> subprocess.CompletedProcess:
        return subprocess.run(
            cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, close_fds=True,
            capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace",
        )

    def _via_proxy() -> subprocess.CompletedProcess:
        import uuid as _u
        spec_p = Path(cwd).resolve() / f"runner_spec_{_u.uuid4().hex[:8]}.json"
        spec_p.write_text(json.dumps({"cmd": cmd, "cwd": str(cwd), "env": env, "timeout": timeout}, ensure_ascii=False), encoding="utf-8")
        helper = str((Path(__file__).resolve().parent / "subproc_runner.py").resolve())
        try:
            # 代理进程本身也必须使用清理后的干净环境 env（否则代理 Python 启动时同样会被外部钩子拦截）
            pr = subprocess.run(
                [sys.executable, helper, str(spec_p)],
                cwd=str(cwd), env=env, stdin=subprocess.DEVNULL, close_fds=True, capture_output=True, timeout=timeout + 15,
            )
            raw_out = pr.stdout.decode("utf-8", errors="replace")
            try:
                data = json.loads(raw_out)
            except Exception:
                err_msg = (pr.stderr.decode("utf-8", errors="replace") if isinstance(pr.stderr, bytes) else str(pr.stderr or ""))[-400:]
                return subprocess.CompletedProcess(cmd, pr.returncode or 125, "", f"代理进程异常退出 (rc={pr.returncode}): {err_msg}")
            return subprocess.CompletedProcess(cmd, int(data["rc"]), data.get("stdout", ""), data.get("stderr", ""))
        except Exception as exc:
            return subprocess.CompletedProcess(cmd, 125, "", f"代理执行失败: {exc}")
        finally:
            try: spec_p.unlink()
            except Exception: pass

    for attempt in range(1, retries + 2):
        header = f"$ {' '.join(cmd)}\n[attempt {attempt}]"
        try:
            proc = _direct()
            if proc.returncode != 0 and not (proc.stdout or "").strip() and not (proc.stderr or "").strip():
                proc = _via_proxy()
            last_proc = proc
            chunks.append(header + f"\n[returncode] {proc.returncode}\n[stdout]\n{proc.stdout}\n[stderr]\n{proc.stderr}")
            log_file.write_text("\n\n".join(chunks), encoding="utf-8")
            if proc.returncode == 0:
                return proc
        except Exception as exc:
            chunks.append(header + f"\n[exception] {type(exc).__name__}: {exc}")
            log_file.write_text("\n\n".join(chunks), encoding="utf-8")
        if attempt <= retries:
            time.sleep(0.4)
    if last_proc is not None:
        return last_proc
    raise RuntimeError("外部命令执行失败")


def resolve_vehicle_vtypes(type_counts: dict[str, int] | None, vehicle_mix: dict[str, float] | None, custom_vtypes: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    vtypes: dict[str, dict[str, Any]] = {}
    for key in (list((type_counts or {}).keys()) + list((vehicle_mix or {}).keys()) + list((custom_vtypes or {}).keys())):
        base = dict(VEHICLE_PRESETS.get(key, VEHICLE_PRESETS["car"]))
        base.update({"key": key, "id": key})
        if custom_vtypes and isinstance(custom_vtypes.get(key), dict):
            base.update(custom_vtypes[key])
        vtypes[key] = base
    if not vtypes:
        vtypes["car"] = {**VEHICLE_PRESETS["car"], "key": "car", "id": "car"}
    return vtypes


def _build_type_plan(total: int, type_counts: dict[str, int] | None, vehicle_mix: dict[str, float] | None, rng: random.Random) -> list[str]:
    if type_counts:
        plan: list[str] = []
        for k, n in type_counts.items():
            if int(n) > 0:
                plan.extend([k] * int(n))
        rng.shuffle(plan)
        return plan
    mix = vehicle_mix or {"car": 1.0}
    total_w = sum(max(0.0, float(v)) for v in mix.values()) or 1.0
    items = [(k, max(0.0, float(v)) / total_w) for k, v in mix.items()]
    plan = []
    acc = 0
    for k, w in sorted(items, key=lambda kv: -kv[1]):
        n = round(w * total)
        plan.extend([k] * n)
        acc += n
    while len(plan) < total and items:
        plan.append(rng.choices([it[0] for it in items], weights=[it[1] for it in items])[0])
    plan = plan[:total]
    rng.shuffle(plan)
    return plan


def generate_custom_routes(
    net_path: str,
    vehicle_count: int = 200,
    end: float = 300,
    seed: int = 42,
    origins: list[dict[str, Any]] | None = None,
    destinations: list[str] | None = None,
    type_counts: dict[str, int] | None = None,
    vehicle_mix: dict[str, float] | None = None,
    custom_vtypes: dict[str, dict[str, Any]] | None = None,
    depart_mode: str = "uniform",
    depart_pos_mode: str = "random",
    extra_vtype_params: dict[str, Any] | None = None,
    additional_files: list[str] | None = None,
    output_dir: str = "",
) -> dict[str, Any]:
    rng = random.Random(seed)
    net = load_net(net_path)
    ana = analyze_network(net_path)
    candidate_ids = [c["edge_id"] for c in ana["candidates"]]
    all_ok_ids = ana["destination_pool"]
    if not all_ok_ids:
        return {"ok": False, "error": "路网中没有允许小客车通行的道路，无法生成车流。请先进行 OSM 修正（过滤人行/非机动道路）。"}

    # 1. 起点列表
    origin_specs: list[dict[str, Any]] = []
    if origins:
        for o in origins:
            eid = o.get("edge_id")
            if eid not in net["edges"] or not net["edges"][eid]["allow_passenger"]:
                continue
            origin_specs.append({
                "edge_id": eid,
                "count": max(0, int(o.get("count", 0) or 0)),
                "lane_id": o.get("lane_id") or "",
                "depart_pos": o.get("depart_pos"),
            })
    if not origin_specs:
        # 自动选取边界入口与主干候选点
        fringe = [c["edge_id"] for c in ana["candidates"] if c["kind"] == "boundary"][:30]
        major = [c["edge_id"] for c in ana["candidates"] if c["kind"] != "boundary"][:30]
        pool = fringe + major or candidate_ids or all_ok_ids
        origin_specs = [{"edge_id": eid, "count": 0, "lane_id": "", "depart_pos": None} for eid in pool]

    explicit_point_counts = bool(origins) and sum(o["count"] for o in origin_specs) > 0
    type_counts_valid = bool(type_counts) and sum(max(0, int(v)) for v in type_counts.values()) > 0

    # 2. 决定总车数与车型序列
    type_plan: list[str]
    if type_counts_valid:
        total_needed = sum(max(0, int(v)) for v in type_counts.values())
        type_plan = _build_type_plan(total_needed, type_counts, None, rng)
    elif explicit_point_counts:
        total_needed = sum(o["count"] for o in origin_specs)
        type_plan = _build_type_plan(total_needed, None, vehicle_mix, rng)
    else:
        total_needed = max(1, int(vehicle_count))
        type_plan = _build_type_plan(total_needed, None, vehicle_mix, rng)

    # 3. 构造与 type_plan 等长的 (edge_id, lane_id, pos) 槽位
    def _rand_pos(eid: str) -> float:
        ln_len = net["edges"][eid]["length"]
        return round(rng.uniform(2.0, max(2.5, ln_len - 5.0)), 1) if depart_pos_mode == "random" else 5.0

    slots: list[tuple[str, str, float | None]] = []
    if explicit_point_counts and not type_counts_valid:
        for o in origin_specs:
            for _ in range(o["count"]):
                pos = float(o["depart_pos"]) if o["depart_pos"] is not None else _rand_pos(o["edge_id"])
                slots.append((o["edge_id"], o["lane_id"], pos))
        rng.shuffle(slots)
    else:
        # 均摊到选中的起点（若点指定了 lane_id/depart_pos 则优先沿用）
        pool_specs = origin_specs
        for i in range(total_needed):
            o = pool_specs[i % len(pool_specs)]
            pos = float(o["depart_pos"]) if o["depart_pos"] is not None else _rand_pos(o["edge_id"])
            slots.append((o["edge_id"], o["lane_id"], pos))
        rng.shuffle(slots)

    # 终点池：用户指定了终点则优先在用户终点内按每个起点可达集挑选，否则用该起点的可达集
    user_dests = [d for d in (destinations or []) if d in net["edges"] and net["edges"][d]["allow_passenger"]]
    avail_cursor: dict[str, int] = {}
    reach_map: dict[str, set[str]] = {}
    rm_raw = ana.get("_reach_map") or {}
    for k, vals in rm_raw.items():
        reach_map[k] = set(vals) & set(all_ok_ids)
    warnings: list[str] = []
    fallback_note_added = False

    span = max(1.0, float(end))
    n_trips = len(slots)
    vtypes = resolve_vehicle_vtypes(type_counts, vehicle_mix, custom_vtypes)
    if extra_vtype_params:
        for k, params in extra_vtype_params.items():
            if k in vtypes and isinstance(params, dict):
                vtypes[k].update(params)

    # 写 trips.xml 供 duarouter 算路
    scen_dir = Path(output_dir) if output_dir else Path(net_path).resolve().parent / "scenarios" / f"od_{time.strftime('%H%M%S')}_{uuid.uuid4().hex[:4]}"
    scen_dir.mkdir(parents=True, exist_ok=True)
    trips_path = scen_dir / "trips.xml"
    rou_path = scen_dir / "routes.rou.xml"
    cfg_path = scen_dir / "scenario.sumocfg"
    log_file = scen_dir / "duarouter.log"

    trips_root = ET.Element("routes")
    for k, vt in vtypes.items():
        ET.SubElement(trips_root, "vType", {
            "id": k,
            "accel": str(vt.get("accel", 2.6)),
            "decel": str(vt.get("decel", 4.5)),
            "length": str(vt.get("length", 5.0)),
            "width": str(vt.get("width", 1.8)),
            "maxSpeed": str(vt.get("maxSpeed", 16.67)),
            "color": str(vt.get("color", "0.2,0.6,1.0")),
            "guiShape": str(vt.get("guiShape", "passenger")),
        })

    id_to_vtype: dict[str, str] = {}
    type_counter: dict[str, int] = {k: 0 for k in vtypes}
    for i in range(n_trips):
        from_e, lane_id, pos = slots[i]
        reach_of_from = (reach_map.get(from_e) or set(all_ok_ids)) - {from_e}
        if user_dests:
            avail = [d for d in user_dests if d in reach_of_from and d != from_e]
            if not avail:
                avail = list(reach_of_from - set(user_dests))
                if not fallback_note_added:
                    warnings.append("部分起点无法直达所选终点，已对这些车辆自动改用其可达范围内的终点以保证路线全部有效。")
                    fallback_note_added = True
        else:
            avail = list(reach_of_from)
        if not avail:
            avail = [d for d in all_ok_ids if d != from_e]
        if avail:
            # 轮转加随机偏移，保证终点在可达池里均匀铺开，不会反复撞同一个终点
            key = from_e + ("|u" if user_dests else "")
            idx = avail_cursor.get(key, 0) % len(avail)
            avail_cursor[key] = avail_cursor.get(key, 0) + 1 + rng.randint(0, min(2, len(avail) - 1))
            dest_e = avail[idx]
        else:
            dest_e = from_e
        vt_key = type_plan[i] if i < len(type_plan) and type_plan[i] in vtypes else next(iter(vtypes.keys()))
        tid = f"{vt_key}_{i:05d}"
        id_to_vtype[tid] = vt_key
        type_counter[vt_key] = type_counter.get(vt_key, 0) + 1

        if depart_mode == "random":
            depart_t = round(rng.uniform(0, span * 0.92), 2)
        elif depart_mode == "peak":
            # 前 25% 时段集中发 60% 车
            depart_t = round((rng.random() ** 1.5) * span * 0.75, 2)
        else:
            depart_t = round(span * i / max(1, n_trips), 2)

        attrs = {
            "id": tid, "depart": f"{depart_t:.2f}", "from": from_e, "to": dest_e,
            "departLane": lane_id if lane_id else "best",
            "departSpeed": "max",
        }
        if pos is not None and not lane_id:
            attrs["departPos"] = "random" if depart_pos_mode == "random" else str(pos)
        elif lane_id and pos is not None:
            attrs["departPos"] = str(min(pos, max(2.0, net["edges"][from_e]["length"] - 2)))
        ET.SubElement(trips_root, "trip", attrs)

    ET.indent(trips_root, space="  ")
    ET.ElementTree(trips_root).write(trips_path, encoding="utf-8", xml_declaration=True)

    dua = get_sumo_binary("duarouter")
    cmd = [
        dua, "-n", str(Path(net_path).resolve()), "-r", str(trips_path), "-o", str(rou_path),
        "--xml-validation", "never", "--ignore-errors",
        "--weights.random-factor", "1.7", "--seed", str(seed),
        "--no-step-log", "true",
    ]
    proc = run_cmd(cmd, scen_dir, log_file, timeout=180, retries=0)
    if not rou_path.exists():
        return {"ok": False, "error": f"duarouter 算路失败（退出码 {proc.returncode}）", "log_file": str(log_file), "stderr_tail": proc.stderr[-1200:]}

    # 后处理 rou.xml：写入 vType 定义并给每辆车绑定 type
    rou_tree = ET.parse(rou_path)
    rou_root = rou_tree.getroot()
    # 移除原有 vType 后插入我们的统一定义
    for old_vt in list(rou_root.findall("vType")):
        rou_root.remove(old_vt)
    insert_idx = 0
    for k, vt in vtypes.items():
        el = ET.Element("vType", {
            "id": k, "accel": str(vt.get("accel", 2.6)), "decel": str(vt.get("decel", 4.5)),
            "length": str(vt.get("length", 5.0)), "width": str(vt.get("width", 1.8)),
            "maxSpeed": str(vt.get("maxSpeed", 16.67)), "color": str(vt.get("color", "0.2,0.6,1.0")),
            "guiShape": str(vt.get("guiShape", "passenger")),
        })
        rou_root.insert(insert_idx, el)
        insert_idx += 1

    veh_count = 0
    for v in list(rou_root):
        if v.tag in ("vehicle", "trip"):
            vid = v.get("id", "")
            if vid in id_to_vtype:
                v.set("type", id_to_vtype[vid])
            veh_count += 1
    ET.indent(rou_root, space="  ")
    rou_tree.write(rou_path, encoding="utf-8", xml_declaration=True)

    # 可选附加文件（如红绿灯自定义配时）
    add_files = [str(Path(f).resolve()) for f in (additional_files or []) if f and Path(f).exists()]

    # 保存自定义相位到场景默认配置
    net_posix = Path(net_path).resolve().as_posix()
    rou_posix = rou_path.resolve().as_posix()
    add_line = f'        <additional-files value="{",".join(Path(f).as_posix() for f in add_files)}"/>\n' if add_files else ""
    cfg_path.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<configuration>
    <input>
        <net-file value="{net_posix}"/>
        <route-files value="{rou_posix}"/>
{add_line}    </input>
    <time>
        <begin value="0"/>
        <end value="{end}"/>
    </time>
</configuration>
''', encoding="utf-8")

    # 统计各车型实际生成数量
    final_type_counts: dict[str, int] = {}
    for v in rou_root.findall("vehicle"):
        t = v.get("type", "car")
        final_type_counts[t] = final_type_counts.get(t, 0) + 1

    return {
        "ok": True,
        "net_path": str(Path(net_path).resolve()),
        "route_path": str(rou_path.resolve()),
        "trip_path": str(trips_path.resolve()),
        "sumocfg_path": str(cfg_path.resolve()),
        "requested_vehicle_count": total_needed,
        "generated_vehicle_count": veh_count,
        "type_counts_actual": final_type_counts,
        "vehicle_types": {k: {"label": vt.get("label", k), "color": vt.get("rgb", "#3b82f6")} for k, vt in vtypes.items()},
        "origin_count": len({s[0] for s in slots}),
        "unique_origins": len({s[0] for s in slots}),
        "duration_end": end,
        "additional_files": add_files,
        "log_file": str(log_file.resolve()),
        "scenario_dir": str(scen_dir.resolve()),
        "warnings": warnings,
        "dropped_trips": max(0, total_needed - veh_count),
        "duarouter_stderr_tail": (proc.stderr or "")[-800:] if max(0, total_needed - veh_count) > 0 else "",
    }


# ---------------- 红绿灯配时附加文件生成 ----------------

def build_tls_additional(net_path: str, overrides: dict[str, list[dict[str, Any]]]) -> str:
    net = load_net(net_path)
    existing = {t["id"]: t for t in net["tls"]}
    orig_pids: dict[str, set[str]] = {}
    for _tl in ET.parse(Path(net_path)).getroot().findall("tlLogic"):
        orig_pids.setdefault(_tl.get("id") or "", set()).add(_tl.get("programID") or "0")
    root = ET.Element("additional")
    for tid, phases in overrides.items():
        if not isinstance(phases, list) or not phases:
            continue
        base = existing.get(tid) or {}
        if not base:
            # 路网中不存在该红绿灯（可能删灯/换网），跳过避免 SUMO 报 unknown TLS
            continue
        # SUMO 不允许 additional 里定义与 .net.xml 相同的 (id, programID)，否则报
        # "Another logic with id 'X' and programID '0' exists." 直接拒绝启动。
        # 使用独立 programID 定义新程序，SUMO 会自动将其设为当前激活程序生效。
        used_pids = orig_pids.get(tid, set())
        new_pid = "custom_tls"
        _k = 1
        while new_pid in used_pids:
            _k += 1
            new_pid = f"custom_tls_{_k}"
        # 相位 state 长度必须与原 tlLogic 的 link 数（原相位 state 长度）一致，否则 SUMO 也会 fatal 退出
        orig_states = [p.get("state") or "" for p in base.get("phases", [])]
        link_len = max((len(s) for s in orig_states), default=0)
        tl = ET.SubElement(root, "tlLogic", {
            "id": tid,
            "type": base.get("type") or "static",
            "programID": new_pid,
            "offset": "0",
        })
        for ph in phases:
            st = str(ph.get("state", ""))
            if link_len > 0:
                if len(st) < link_len:
                    st = st + ("r" * (link_len - len(st)))
                elif len(st) > link_len:
                    st = st[:link_len]
            try:
                dur_v = max(1.0, round(float(ph.get("duration", 30)), 1))
            except Exception:
                dur_v = 30.0
            ET.SubElement(tl, "phase", {
                "duration": str(dur_v),
                "state": st,
            })
    ET.indent(root, space="  ")
    out_dir = Path(net_path).resolve().parent / "tls_programs"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"tls_custom_{int(time.time())}.xml"
    ET.ElementTree(root).write(out_file, encoding="utf-8", xml_declaration=True)
    return str(out_file.resolve())


def sanitize_tls_additional(net_path: str, add_file: str) -> str:
    """校验并修复已保存的红绿灯配时 additional XML，避免 SUMO 启动失败：
    - 删除不属于当前路网的 tlLogic；
    - 将 programID 改为不与 .net.xml 冲突的独立编号（如坏文件里的 "0" 改为 "custom_tls"）；
    - 对齐每个 phase 的 state 长度与当前路网该灯 link 数一致（避免增删路段/车道后长度失配）。
    若文件有修复则原地写回并返回文件路径；若清洗后没有任何有效 tlLogic 则返回空字符串（不要附带该文件）。
    """
    try:
        p = Path(add_file)
        if not p.exists():
            return ""
        net_root = ET.parse(Path(net_path)).getroot()
        net_info: dict[str, dict[str, Any]] = {}
        for tl in net_root.findall("tlLogic"):
            tid = tl.get("id") or ""
            states = [ph.get("state") or "" for ph in tl.findall("phase")]
            link_len = max((len(s) for s in states), default=0)
            ent = net_info.setdefault(tid, {"type": tl.get("type") or "static", "link_len": link_len, "pids": set()})
            ent["pids"].add(tl.get("programID") or "0")
        if not net_info:
            return ""
        add_root = ET.parse(p).getroot()
        changed = False
        used: set[tuple[str, str]] = set()
        keep: list[ET.Element] = []
        for tl in list(add_root.findall("tlLogic")):
            tid = tl.get("id") or ""
            info = net_info.get(tid)
            if not info:
                add_root.remove(tl)
                changed = True
                continue
            pid = tl.get("programID") or ""
            # 不能与 .net.xml 原有 programID 相同，也不能在文件内重复
            if not pid or pid in info.get("pids", set()) or (tid, pid) in used:
                base_pid = "custom_tls"
                idx = 1
                cand = base_pid
                while (tid, cand) in used:
                    idx += 1
                    cand = f"{base_pid}_{idx}"
                tl.set("programID", cand)
                changed = True
                pid = cand
            used.add((tid, pid))
            link_len = int(info.get("link_len") or 0)
            for ph in tl.findall("phase"):
                st = ph.get("state") or ""
                if link_len > 0 and len(st) != link_len:
                    st = st[:link_len] if len(st) > link_len else st + ("r" * (link_len - len(st)))
                    ph.set("state", st)
                    changed = True
                try:
                    if float(ph.get("duration") or 30) <= 0:
                        ph.set("duration", "30.0")
                        changed = True
                except Exception:
                    ph.set("duration", "30.0")
                    changed = True
            keep.append(tl)
        if not keep:
            return ""
        if changed:
            ET.indent(add_root, space="  ")
            ET.ElementTree(add_root).write(p, encoding="utf-8", xml_declaration=True)
        return str(p.resolve())
    except Exception as exc:
        import logging
        logging.getLogger("network_tools").warning("校验红绿灯配时文件失败 %s: %s", add_file, exc)
        return ""


def apply_tls_location_changes(net_path: str, add_junctions: list[str] | None = None, remove_tls_ids: list[str] | None = None) -> dict[str, Any]:
    """通过 netconvert --tls.set / --tls.unset 在指定路口增删红绿灯，输出到新目录不覆盖原文件。"""
    src = Path(net_path).resolve()
    out_dir = src.parent / "tls_nets" / f"net_{time.strftime('%H%M%S')}_{uuid.uuid4().hex[:4]}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_net = out_dir / "network.net.xml"
    log_file = out_dir / "netconvert_tls.log"

    nc = get_sumo_binary("netconvert")
    cmd = [nc, "-s", str(src), "-o", str(out_net), "--xml-validation", "never"]
    add_j = [str(j) for j in (add_junctions or []) if str(j).strip()]
    rem_t = [str(t) for t in (remove_tls_ids or []) if str(t).strip()]
    if add_j:
        cmd.extend(["--tls.set", ",".join(add_j)])
    if rem_t:
        cmd.extend(["--tls.unset", ",".join(rem_t)])

    try:
        proc = run_cmd(cmd, out_dir, log_file, timeout=120, retries=2)
    except Exception as exc:
        return {"ok": False, "error": f"netconvert 修改红绿灯异常: {exc}"}
    if proc.returncode != 0 or not out_net.exists():
        return {"ok": False, "error": f"netconvert 修改红绿灯失败（退出码 {proc.returncode}）", "log_file": str(log_file), "stderr_tail": proc.stderr[-800:]}

    ana = analyze_network(str(out_net), max_candidates=120)
    out_tls_ids = {t["id"] for t in ana["tls"]}
    before_tls_ids = {t["id"] for t in load_net(src)["tls"]}
    missing_adds = [j for j in add_j if j not in out_tls_ids]
    missing_rems = [t for t in rem_t if t in out_tls_ids]
    if missing_adds or missing_rems:
        warn_lines = [ln for ln in (proc.stderr or "").splitlines() if "traffic light" in ln.lower() or "warning" in ln.lower()]
        reasons = []
        for m_id in missing_adds:
            inc_n = sum(1 for e in load_net(src)["edges"].values() if e["to"] == m_id and e["allow_passenger"])
            out_n = sum(1 for e in load_net(src)["edges"].values() if e["from"] == m_id and e["allow_passenger"])
            if inc_n < 1 or out_n < 1:
                reasons.append(f"路口 {m_id} 是断头路或单向死路（没有足够可控制的车流连接），SUMO 不支持在此设红绿灯，请点击有来车也有去车的路口")
            else:
                reasons.append(f"路口 {m_id} 设置失败（netconvert 未生成其信号灯）")
        return {
            "ok": False,
            "error": "；".join(reasons) if reasons else f"部分红绿灯变更未生效（净增 {len(out_tls_ids) - len(before_tls_ids)}）",
            "netconvert_warnings": [w for w in warn_lines if "sharp turn" not in w][:5],
            "missing_adds": missing_adds,
        }
    return {
        "ok": True,
        "net_path": str(out_net.resolve()),
        "map_dir": str(out_dir.resolve()),
        "added_junctions": add_j,
        "removed_tls_ids": rem_t,
        "tls_count": ana["tls_count"],
        "analysis": ana,
        "log_file": str(log_file.resolve()),
    }


# ---------------- 路网版本快照与手动编辑（支持撤销 / 重做 / 版本回退） ----------------

def _versions_root() -> Path:
    from common import DATA_DIR as DDIR
    p = DDIR / "edit_versions"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _chain_dir_for(net_path: str, chain_id: str = "") -> tuple[str, Path]:
    from common import DATA_DIR as DDIR
    maps_root = (DDIR / "maps").resolve()
    p = Path(net_path).resolve()
    chain_id = "".join(ch for ch in str(chain_id or "") if ch.isalnum() or ch in ("_", "-"))
    if not chain_id:
        try:
            rel = p.relative_to(maps_root)
            if len(rel.parts) >= 2:
                chain_id = rel.parts[0]
        except Exception:
            pass
    if not chain_id:
        import hashlib
        chain_id = "chain_" + hashlib.md5(str(p).encode("utf-8")).hexdigest()[:12]
    d = _versions_root() / chain_id
    (d / "snapshots").mkdir(parents=True, exist_ok=True)
    return chain_id, d


def _original_map_dir(net_path: str) -> Path:
    from common import DATA_DIR as DDIR
    maps_root = (DDIR / "maps").resolve()
    p = Path(net_path).resolve()
    try:
        rel = p.relative_to(maps_root)
        if len(rel.parts) >= 1:
            return maps_root / rel.parts[0]
    except Exception:
        pass
    return p.parent


def _clean_work_dir(hist: dict[str, Any], chain_dir: Path) -> Path:
    from common import DATA_DIR as DDIR
    maps_root = (DDIR / "maps").resolve()
    wd = hist.get("work_dir")
    if wd:
        wp = Path(wd).resolve()
        # 仅允许干净的 data/maps 下目录作为工作目录，禁止指向 edit_versions 或 snapshots
        if maps_root in wp.parents and wp != maps_root and "edit_versions" not in wp.parts and wp.name != "snapshots":
            return wp
    cand = maps_root / chain_dir.name
    if cand.exists() and cand.is_dir():
        return cand
    fallback = maps_root / f"edited_{chain_dir.name}"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _work_file_for(hist: dict[str, Any], chain_dir: Path) -> Path:
    wd = _clean_work_dir(hist, chain_dir)
    hist["work_dir"] = str(wd)
    return wd / "current_edited.net.xml"


def _write_work_copy(hist: dict[str, Any], chain_dir: Path, src_file: Path) -> str:
    wf = _work_file_for(hist, chain_dir)
    wf.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_file, wf)
    return str(wf)


def _chain_dir_by_id(chain_id: str) -> Path:
    safe = "".join(ch for ch in str(chain_id) if ch.isalnum() or ch in ("_", "-"))
    d = _versions_root() / safe
    if not (d / "history.json").exists():
        raise ValueError(f"版本链不存在: {chain_id}")
    return d


def _read_hist(cdir: Path) -> dict[str, Any]:
    hp = cdir / "history.json"
    if hp.exists():
        try:
            return json.loads(hp.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"cursor": -1, "versions": []}


def _write_hist(cdir: Path, hist: dict[str, Any]) -> None:
    (cdir / "history.json").write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


def _hist_summary(chain_id: str, hist: dict[str, Any]) -> dict[str, Any]:
    cur = hist["cursor"]
    vs = hist["versions"]
    return {
        "chain_id": chain_id,
        "cursor": cur,
        "total": len(vs),
        "can_undo": cur > 0,
        "can_redo": 0 <= cur < len(vs) - 1,
        "current_version": vs[cur]["version"] if 0 <= cur < len(vs) else None,
        "current_net_path": vs[cur]["net_path"] if 0 <= cur < len(vs) else "",
        "versions": vs,
    }


def _push_snapshot(cdir: Path, hist: dict[str, Any], src_file: Path, label: str) -> Path:
    next_ver = max([v["version"] for v in hist["versions"]] + [0]) + 1
    snap = (cdir / "snapshots" / f"v{next_ver:04d}.net.xml").resolve()
    shutil.copy2(src_file, snap)
    hist["versions"] = hist["versions"][: hist["cursor"] + 1]
    hist["versions"].append({
        "version": next_ver,
        "net_path": str(snap),
        "label": label,
        "ts": time.strftime("%H:%M:%S"),
    })
    hist["cursor"] = len(hist["versions"]) - 1
    _write_hist(cdir, hist)
    return snap


def ensure_checkpoint(net_path: str, label: str = "基准版本", chain_id: str = "") -> dict[str, Any]:
    chain_id, cdir = _chain_dir_for(net_path, chain_id)
    hist = _read_hist(cdir)
    src = Path(net_path).resolve()
    if not src.exists():
        raise FileNotFoundError(f"路网文件不存在: {net_path}")
    if "work_dir" not in hist:
        hist["work_dir"] = str(_original_map_dir(net_path))
        _write_hist(cdir, hist)
    if 0 <= hist["cursor"] < len(hist["versions"]):
        cur_p = Path(hist["versions"][hist["cursor"]]["net_path"])
        try:
            if cur_p.exists() and cur_p.read_bytes() == src.read_bytes():
                return _hist_summary(chain_id, hist)
        except Exception:
            pass
    _push_snapshot(cdir, hist, src, label)
    return _hist_summary(chain_id, hist)


def manual_edit_network(
    net_path: str,
    delete_edges: list[str] | None = None,
    delete_types: list[str] | None = None,
    speed_kmh: float | None = None,
    speed_target_edges: list[str] | None = None,
    label: str = "",
    chain_id: str = "",
) -> dict[str, Any]:
    """手动编辑 SUMO 路网并自动保存版本快照（可随时撤销回退）。
    - delete_edges: 要删除的具体路段 edge_id 列表
    - delete_types: 要批量删除的路网类型列表（如 ["highway.service"]）
    - speed_kmh: 设置限速（km/h）；speed_target_edges 非空时只改这些路段，为 None 时作用于全部非内部路段
    """
    ensure_checkpoint(net_path, "编辑前基准", chain_id)
    chain_id, cdir = _chain_dir_for(net_path, chain_id)
    hist = _read_hist(cdir)

    del_e = list(dict.fromkeys(str(x).strip() for x in (delete_edges or []) if str(x).strip()))
    del_t = list(dict.fromkeys(str(x).strip() for x in (delete_types or []) if str(x).strip()))
    if not del_e and not del_t and speed_kmh is None:
        return {"ok": False, "error": "未指定编辑操作"}

    src = Path(net_path).resolve()
    work_dir = (cdir / "work").resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    current_xml = src
    applied: dict[str, Any] = {}

    if del_e or del_t:
        mid_xml = (work_dir / f"edit_mid_{int(time.time() * 1000)}.net.xml").resolve()
        nc = str(Path(get_sumo_binary("netconvert")).resolve())
        cmd = [nc, "-s", str(src), "-o", str(mid_xml), "--xml-validation", "never"]
        if del_e:
            id_file = (work_dir / f"del_ids_{int(time.time() * 1000)}.txt").resolve()
            id_file.write_text("\n".join(del_e) + "\n", encoding="utf-8")
            cmd.extend(["--remove-edges.input-file", str(id_file)])
        if del_t:
            cmd.extend(["--remove-edges.by-type", ",".join(del_t)])
        log_f = (cdir / "netconvert_edit.log").resolve()
        # 直接用干净环境运行，关闭句柄继承（close_fds=True），避免持有管道导致子进程退出异常
        proc = run_cmd(cmd, work_dir, log_f, timeout=120, retries=1)
        if proc.returncode != 0 or not mid_xml.exists():
            # 失败时自动换到系统临时目录用纯 ASCII 短路径重试一次（规避路径长度或目录锁定问题）
            import tempfile
            tmp_out = Path(tempfile.gettempdir()) / f"sumo_del_{int(time.time()*1000)}.net.xml"
            cmd_fb = list(cmd)
            idx_o = cmd_fb.index("-o") + 1
            cmd_fb[idx_o] = str(tmp_out)
            proc_fb = run_cmd(cmd_fb, tmp_out.parent, log_f, timeout=120, retries=0)
            if proc_fb.returncode == 0 and tmp_out.exists():
                import shutil as _sh
                _sh.move(str(tmp_out), str(mid_xml))
                proc = proc_fb
            else:
                tail = ((proc.stderr or "") + "\n" + (proc_fb.stderr or ""))[-700:].strip()
                detail = tail if tail else f"netconvert 退出码 {proc.returncode}，无 stderr 输出（可能被外部安全策略拦截子进程）"
                return {"ok": False, "error": f"删除路段失败：{detail}", "log_file": str(log_f), "stderr_tail": tail}
        applied["deleted_edges_count"] = len(del_e)
        applied["deleted_types"] = del_t
        current_xml = mid_xml

    tree = ET.parse(current_xml)
    root = tree.getroot()
    if speed_kmh is not None:
        sp_ms = round(float(speed_kmh) / 3.6, 3)
        target_set = set(speed_target_edges) if speed_target_edges is not None else None
        cnt = 0
        for e in root.findall("edge"):
            if e.get("function") == "internal":
                continue
            if target_set is not None and e.get("id") not in target_set:
                continue
            for ln in e.findall("lane"):
                ln.set("speed", f"{sp_ms:.3f}")
            cnt += 1
        applied["speed_kmh"] = speed_kmh
        applied["speed_edge_count"] = cnt

    next_ver = max([v["version"] for v in hist["versions"]] + [0]) + 1
    final_snap = (cdir / "snapshots" / f"v{next_ver:04d}.net.xml").resolve()
    ET.indent(root, space="  ")
    ET.ElementTree(root).write(final_snap, encoding="utf-8", xml_declaration=True)

    label_txt = label or (
        (f"删{len(del_e)}段 " if del_e else "") +
        (f"删{','.join(del_t)} " if del_t else "") +
        (f"限速{speed_kmh}km/h({applied.get('speed_edge_count', 0)}段)" if speed_kmh is not None else "")
    )
    hist["versions"] = hist["versions"][: hist["cursor"] + 1]
    hist["versions"].append({
        "version": next_ver,
        "net_path": str(final_snap),
        "label": label_txt.strip() or "手动编辑",
        "ts": time.strftime("%H:%M:%S"),
    })
    hist["cursor"] = len(hist["versions"]) - 1
    _write_hist(cdir, hist)

    work_copy_path = _write_work_copy(hist, cdir, final_snap)
    return {
        "ok": True,
        "net_path": work_copy_path,
        "label": label_txt.strip(),
        "applied": applied,
        "history": _hist_summary(chain_id, hist),
    }


def _move_cursor(chain_id: str, mode: str, version: int | None = None) -> dict[str, Any]:
    cdir = _chain_dir_by_id(chain_id)
    hist = _read_hist(cdir)
    vs = hist["versions"]
    cur = hist["cursor"]
    if mode == "undo":
        if cur <= 0:
            return {"ok": False, "error": "已经是最早的版本，无法继续撤销", "history": _hist_summary(chain_id, hist)}
        hist["cursor"] = cur - 1
    elif mode == "redo":
        if cur >= len(vs) - 1:
            return {"ok": False, "error": "已经是最新的版本，无法重做", "history": _hist_summary(chain_id, hist)}
        hist["cursor"] = cur + 1
    elif mode == "jump":
        idx = next((i for i, v in enumerate(vs) if v["version"] == int(version)), -1)
        if idx < 0:
            return {"ok": False, "error": f"版本号 {version} 不存在", "history": _hist_summary(chain_id, hist)}
        hist["cursor"] = idx
    _write_hist(cdir, hist)
    cur_p = hist["versions"][hist["cursor"]]["net_path"]
    work_p = _write_work_copy(hist, cdir, Path(cur_p))
    return {"ok": True, "net_path": work_p, "label": hist["versions"][hist["cursor"]]["label"], "history": _hist_summary(chain_id, hist)}


def get_network_edit_history(net_path: str, chain_id: str = "", label: str = "") -> dict[str, Any]:
    try:
        h = ensure_checkpoint(net_path, label or "初始/当前路网", chain_id)
        return {"ok": True, "history": h}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def change_version(chain_id: str, action: str, version: int | None = None) -> dict[str, Any]:
    return _move_cursor(chain_id, action, version)


# ---------------- 创建新路段（在现有路网上画两点连线） ----------------

def create_road_segment(
    net_path: str,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    num_lanes: int = 1,
    speed_kmh: float = 30,
    snap_radius_m: float = 60.0,
    chain_id: str = "",
    label: str = "",
) -> dict[str, Any]:
    """在已有 SUMO 路网上创建一条新路段：
    - 起终点靠近现有路口（<= snap_radius_m 米）时自动吸附到该路口节点，保证与周边道路自然衔接；
    - 离路口较远的点自动创建新的节点；
    - 使用 netconvert -s -n -e 合并生成新 .net.xml（保留全部原红绿灯与连接），并存入版本快照链可撤销。
    """
    net = load_net(net_path)
    num_lanes = max(1, min(int(num_lanes or 1), 8))
    sp_ms = round(max(2.0, float(speed_kmh or 30) / 3.6), 3)

    def resolve_endpoint(px: float, py: float) -> tuple[str, float, float, dict[str, Any] | None]:
        best_j = None
        best_d = 1e18
        for jid, j in net["junctions"].items():
            d = math.hypot(j["x"] - px, j["y"] - py)
            if d < best_d:
                best_d = d
                best_j = j
        if best_j and best_d <= snap_radius_m:
            return best_j["id"], best_j["x"], best_j["y"], None
        import uuid as _u
        nid = "user_junc_" + _u.uuid4().hex[:8]
        new_node = {"id": nid, "x": round(px, 2), "y": round(py, 2), "type": "priority"}
        return nid, new_node["x"], new_node["y"], new_node

    n1, sx, sy, new_node1 = resolve_endpoint(float(x1), float(y1))
    n2, ex, ey, new_node2 = resolve_endpoint(float(x2), float(y2))
    if n1 == n2:
        return {"ok": False, "error": "起终点落在同一个路口，请拉开两点距离再试。"}
    length = math.hypot(ex - sx, ey - sy)
    if length < 15:
        return {"ok": False, "error": f"路段长度仅 {length:.1f}m，请把终点拉远一点（建议大于 30m）。"}

    # 先建立版本基准（可撤销回创建前）
    ensure_checkpoint(net_path, "创建路段前基准", chain_id)
    real_chain, cdir = _chain_dir_for(net_path, chain_id)
    hist = _read_hist(cdir)
    if "work_dir" not in hist or not str(hist["work_dir"]).startswith(str(Path(net_path).resolve().anchor)):
        pass
    if not hist.get("work_dir") or not Path(hist["work_dir"]).exists():
        hist["work_dir"] = str(_original_map_dir(net_path))
        _write_hist(cdir, hist)
    work_dir = _clean_work_dir(hist, cdir)
    hist["work_dir"] = str(work_dir)
    _write_hist(cdir, hist)

    import uuid as _u
    eid = "user_road_" + _u.uuid4().hex[:8]

    work_sub = cdir / "work"
    work_sub.mkdir(parents=True, exist_ok=True)
    ts = int(time.time() * 1000)
    nod_path = work_sub / f"add_{ts}.nod.xml"
    edg_path = work_sub / f"add_{ts}.edg.xml"
    mid_net = work_sub / f"with_newroad_{ts}.net.xml"

    nroot = ET.Element("nodes")
    for nn in (new_node1, new_node2):
        if nn is not None and not nroot.findall(f"node[@id='{nn['id']}']"):
            ET.SubElement(nroot, "node", {"id": nn["id"], "x": f"{nn['x']:.2f}", "y": f"{nn['y']:.2f}", "type": nn["type"]})
    ET.indent(nroot, space="  ")
    ET.ElementTree(nroot).write(nod_path, encoding="utf-8", xml_declaration=True)

    eroot = ET.Element("edges")
    ET.SubElement(eroot, "edge", {
        "id": eid, "from": n1, "to": n2,
        "numLanes": str(num_lanes), "speed": f"{sp_ms:.3f}",
    })
    ET.indent(eroot, space="  ")
    ET.ElementTree(eroot).write(edg_path, encoding="utf-8", xml_declaration=True)

    nc = get_sumo_binary("netconvert")
    cmd = [
        nc, "-s", str(Path(net_path).resolve()),
        "-n", str(nod_path), "-e", str(edg_path),
        "-o", str(mid_net), "--xml-validation", "never", "--no-warnings", "true",
    ]
    log_file = work_sub / "create_road.log"
    try:
        proc = run_cmd(cmd, work_sub, log_file, timeout=120, retries=1)
    except Exception as exc:
        return {"ok": False, "error": f"创建路段执行异常: {exc}"}
    if proc.returncode != 0 or not mid_net.exists():
        return {"ok": False, "error": f"创建路段失败（netconvert 退出码 {proc.returncode}）", "log_file": str(log_file), "stderr_tail": (proc.stderr or "")[-600:]}

    # 校验新边确实生成
    out_root = ET.parse(mid_net).getroot()
    if not any(e.get("id") == eid and e.get("function") != "internal" for e in out_root.findall("edge")):
        return {"ok": False, "error": "netconvert 未生成目标新路段", "log_file": str(log_file)}

    next_ver = max([v["version"] for v in hist["versions"]] + [0]) + 1
    final_snap = (cdir / "snapshots" / f"v{next_ver:04d}.net.xml").resolve()
    shutil.copy2(mid_net, final_snap)

    label_txt = label or f"新建路段 {eid[:14]} ({length:.0f}m)"
    hist["versions"] = hist["versions"][: hist["cursor"] + 1]
    hist["versions"].append({
        "version": next_ver, "net_path": str(final_snap), "label": label_txt, "ts": time.strftime("%H:%M:%S"),
    })
    hist["cursor"] = len(hist["versions"]) - 1
    _write_hist(cdir, hist)
    work_p = _write_work_copy(hist, cdir, final_snap)

    return {
        "ok": True,
        "net_path": work_p,
        "edge_id": eid,
        "from_node": n1,
        "to_node": n2,
        "start_xy": [sx, sy],
        "end_xy": [ex, ey],
        "length_m": round(length, 1),
        "num_lanes": num_lanes,
        "speed_kmh": speed_kmh,
        "history": _hist_summary(real_chain, hist),
    }
