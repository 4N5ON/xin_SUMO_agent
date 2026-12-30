"""地图 MCP 服务（独立进程，stdio 传输）：
- download_osm_by_bbox: 通过 Overpass API 按经纬度框下载 OpenStreetMap .osm
- search_place: 地名转经纬度（ArcGIS / Nominatim 双通道）
- osm_to_net: 调用本地 netconvert 将 .osm 转为 SUMO .net.xml，返回统计和经纬度边界
- get_network_geometry: 导出 SUMO 路网车道折线与边界供前端 Canvas 绘制
- generate_routes: 调用 SUMO randomTrips.py + duarouter 生成车流与 .sumocfg
- create_demo_network: 无需联网生成演示网格路网（离线兜底与测试用）
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, PROJECT_ROOT, get_sumo_binary, get_sumo_home, setup_logger, sumo_env  # noqa: E402
import network_tools as nt  # noqa: E402

logger = setup_logger("mcp_map")
mcp = FastMCP("map-mcp")

MAPS_DIR = DATA_DIR / "maps"
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]


def _new_map_dir(name: str = "map") -> Path:
    safe = re.sub(r"[^\w\-一-龥]", "_", name)[:40] or "map"
    d = MAPS_DIR / f"{time.strftime('%Y%m%d_%H%M%S')}_{safe}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _run_with_retry(cmd: list[str], cwd: Path, log_file: Path, timeout: int = 180, retries: int = 2) -> subprocess.CompletedProcess:
    """运行外部命令，非 0 退出码自动重试（Windows 偶发子进程启动拒绝错误码 5 可通过重试消除），全程记录日志。"""
    chunks: list[str] = []
    last_proc: subprocess.CompletedProcess | None = None
    last_exc: Exception | None = None
    for attempt in range(1, retries + 2):
        header = f"$ {' '.join(cmd)}\n[attempt {attempt}/{retries + 1} at {time.strftime('%H:%M:%S')}]"
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(cwd),
                env=sumo_env(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="replace",
            )
            last_proc = proc
            last_exc = None
            chunks.append(header + f"\n[returncode] {proc.returncode}\n[stdout]\n{proc.stdout}\n[stderr]\n{proc.stderr}")
            log_file.write_text("\n\n".join(chunks), encoding="utf-8")
            if proc.returncode == 0:
                return proc
        except Exception as exc:
            last_exc = exc
            chunks.append(header + f"\n[exception] {type(exc).__name__}: {exc}")
            log_file.write_text("\n\n".join(chunks), encoding="utf-8")
        if attempt <= retries:
            time.sleep(0.5)
    if last_proc is not None:
        return last_proc
    raise RuntimeError(f"命令执行异常：{last_exc}")



def _osm_road_signals_input(osm_path: Path, out_dir: Path, include_footways: bool = False) -> Path:
    """生成 SUMO 转换输入文件：完整保留 OSM 中全部道路与小路 way（不删任何小路）；
    仅剥离纯人行横道 crossing=traffic_signals 标签，不开启 --tls.guess（信号灯只用 OSM 路口原始灯）。"""
    root = ET.parse(osm_path).getroot()
    def tags(el):
        return {t.get("k"): t.get("v") for t in el.findall("tag")}
    changed = False
    # 不删除任何道路 way：完整保留 OSM 中的大路、支路与内部小路
    for el in list(root.findall("node")) + list(root.findall("way")):
        t = tags(el)
        if t.get("crossing") == "traffic_signals" and t.get("highway") != "traffic_signals":
            for tag in list(el.findall("tag")):
                if tag.get("k") == "crossing" and tag.get("v") == "traffic_signals":
                    el.remove(tag)
                    changed = True
    out_dir.mkdir(parents=True, exist_ok=True)
    out_p = out_dir / ("signals_input.osm" if changed else osm_path.name)
    if changed or out_p.resolve() != osm_path.resolve():
        ET.ElementTree(root).write(out_p, encoding="utf-8", xml_declaration=True)
        return out_p.resolve()
    return osm_path.resolve()

def _net_stats_and_meta(net_path: str) -> dict[str, Any]:
    """纯 ElementTree 解析 .net.xml 统计信息（避免在工具内懒加载 numpy C 扩展导致 Windows 卡死）。"""
    root = ET.parse(net_path).getroot()
    loc = root.find("location")
    meta: dict[str, Any] = dict(loc.attrib) if loc is not None else {}

    edge_count = 0
    lane_count = 0
    junction_count = 0
    total_len = 0.0
    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")

    for el in root:
        if el.tag == "edge" and el.get("function") != "internal":
            edge_count += 1
            lanes = el.findall("lane")
            lane_count += len(lanes)
            if lanes:
                total_len += float(lanes[0].get("length", "0") or 0)
                for ln in lanes:
                    for pt in (ln.get("shape") or "").split():
                        xy = pt.split(",")
                        if len(xy) == 2:
                            x, y = float(xy[0]), float(xy[1])
                            min_x, max_x = min(min_x, x), max(max_x, x)
                            min_y, max_y = min(min_y, y), max(max_y, y)
        elif el.tag == "junction" and el.get("type") != "internal":
            junction_count += 1

    bounds = [min_x, min_y, max_x, max_y] if min_x != float("inf") else [0, 0, 0, 0]
    orig_boundary = None
    if meta.get("origBoundary"):
        nums = [float(x) for x in meta["origBoundary"].replace(",", " ").split()]
        if len(nums) == 4:
            orig_boundary = nums  # [minLon, minLat, maxLon, maxLat]

    net_offset = None
    if meta.get("netOffset"):
        parts = meta["netOffset"].split(",")
        if len(parts) >= 2:
            net_offset = [float(parts[0]), float(parts[1])]

    return {
        "edge_count": edge_count,
        "lane_count": lane_count,
        "junction_count": junction_count,
        "total_length_m": round(total_len, 1),
        "net_bounds": [round(v, 2) for v in bounds],
        "orig_boundary_lonlat": orig_boundary,
        "net_offset": net_offset,
        "proj_parameter": meta.get("projParameter"),
    }


@mcp.tool()
def download_osm_by_bbox(
    min_lon: float,
    min_lat: float,
    max_lon: float,
    max_lat: float,
    name: str = "osm_area",
    timeout: int = 120,
) -> dict[str, Any]:
    """从 OpenStreetMap Overpass API 下载指定经纬度矩形范围内的道路数据，保存为标准 .osm 文件。
    参数顺序：min_lon 西经界(最小经度), min_lat 南界(最小纬度), max_lon 东界(最大经度), max_lat 北界(最大纬度)。
    """
    if max_lon <= min_lon or max_lat <= min_lat:
        return {"ok": False, "error": "bbox 参数错误：必须满足 max_lon > min_lon 且 max_lat > min_lat"}
    if (max_lon - min_lon) > 0.3 or (max_lat - min_lat) > 0.3:
        return {"ok": False, "error": "框选范围过大（单边超过约30km），建议框选 0.01~0.05 度的城市街区或片区。"}

    south, west, north, east = min_lat, min_lon, max_lat, max_lon
    query = (
        f"[out:xml][timeout:{min(timeout, 90)}];("
        f'way["highway"]({south},{west},{north},{east});'
        f">;"
        f'relation["type"="restriction"]({south},{west},{north},{east});'
        f">;"
        f");out body qt;"
    )
    out_dir = _new_map_dir(name)
    osm_path = out_dir / "map.osm"
    errors: list[str] = []
    used_url = ""

    for url in OVERPASS_ENDPOINTS:
        t0 = time.time()
        try:
            logger.info("Overpass 请求 %s bbox=%s", url, (south, west, north, east))
            with httpx.Client(timeout=timeout, follow_redirects=True) as client:
                resp = client.post(
                    url,
                    data={"data": query},
                    headers={"User-Agent": "TrafficAgent-SUMO/1.0"},
                )
            if resp.status_code != 200:
                errors.append(f"{url} HTTP {resp.status_code}: {resp.text[:120]}")
                continue
            text = resp.text
            if "<osm" not in text[:2000]:
                errors.append(f"{url} 返回非 OSM XML 内容: {text[:120]}")
                continue
            osm_path.write_text(text, encoding="utf-8")
            used_url = url
            logger.info("Overpass 成功，耗时 %.1fs，大小 %d bytes", time.time() - t0, len(text))
            break
        except Exception as exc:
            errors.append(f"{url} 异常: {type(exc).__name__}: {exc}")

    if not osm_path.exists():
        return {
            "ok": False,
            "error": "所有 Overpass 服务器请求均失败，可改用「上传本地 .osm 文件」导入。",
            "details": errors,
        }

    way_count = 0
    node_count = 0
    try:
        root = ET.parse(osm_path).getroot()
        node_count = sum(1 for _ in root.findall("node"))
        way_count = sum(1 for w in root.findall("way") if w.find("tag[@k='highway']") is not None)
    except Exception as exc:
        return {"ok": False, "error": f".osm 解析失败: {exc}", "osm_path": str(osm_path)}

    # 额外拉取一次建筑物轮廓单独保存为 buildings.osm（不混入 netconvert 输入的 map.osm，避免影响路网生成）
    try:
        b_query = f'[out:xml][timeout:{min(timeout, 45)}];way["building"]({south},{west},{north},{east});out body;>;out skel qt;'
        with httpx.Client(timeout=min(timeout, 60), follow_redirects=True) as client:
            b_resp = client.post(OVERPASS_ENDPOINTS[0], data={"data": b_query}, headers={"User-Agent": "TrafficAgent-SUMO/1.0"})
        if b_resp.status_code == 200 and "<osm" in b_resp.text[:2000]:
            (out_dir / "buildings.osm").write_text(b_resp.text, encoding="utf-8")
            logger.info("建筑物数据已保存 %s (%d bytes)", out_dir / "buildings.osm", len(b_resp.text))
    except Exception as exc:
        logger.warning("建筑物数据下载跳过（不影响路网）: %s", exc)

    return {
        "ok": True,
        "osm_path": str(osm_path),
        "map_dir": str(out_dir),
        "bbox": [min_lon, min_lat, max_lon, max_lat],
        "size_bytes": osm_path.stat().st_size,
        "highway_way_count": way_count,
        "node_count": node_count,
        "overpass_endpoint": used_url,
    }


# 常用城市离线坐标词典（0 毫秒秒出，不依赖网络与大模型）
_CITY_DICT: dict[str, tuple[float, float]] = {
    "北京": (116.3975, 39.9087), "北京市": (116.3975, 39.9087),
    "上海": (121.4737, 31.2304), "上海市": (121.4737, 31.2304),
    "广州": (113.2644, 23.1291), "广州市": (113.2644, 23.1291),
    "深圳": (114.0579, 22.5431), "深圳市": (114.0579, 22.5431),
    "杭州": (120.1551, 30.2741), "杭州市": (120.1551, 30.2741),
    "成都": (104.0668, 30.5728), "成都市": (104.0668, 30.5728),
    "武汉": (114.3055, 30.5928), "武汉市": (114.3055, 30.5928),
    "西安": (108.9398, 34.3416), "西安市": (108.9398, 34.3416),
    "南京": (118.7969, 32.0603), "重庆": (106.5048, 29.5332), "重庆": (106.5048, 29.5332),
    "天津": (117.2008, 39.0842), "苏州": (120.5853, 31.2989), "郑州": (113.6254, 34.7466),
    "长沙": (112.9388, 28.2282), "沈阳": (123.4315, 41.8057), "青岛": (120.3826, 36.0671),
    "大连": (121.6147, 38.9140), "厦门": (118.0894, 24.4798), "宁波": (121.5503, 29.8746),
    "合肥": (117.2272, 31.8206), "福州": (119.2965, 26.0745), "济南": (117.1201, 36.6512),
    "昆明": (102.8329, 24.8801), "哈尔滨": (126.5349, 45.8038), "长春": (125.3235, 43.8171),
    "石家庄": (114.5149, 38.0428), "南昌": (115.8582, 28.6829), "太原": (112.5489, 37.8706),
    "南宁": (108.3669, 22.8170), "贵阳": (106.6302, 26.6477), "兰州": (103.8343, 36.0611),
    "乌鲁木齐": (87.6168, 43.8256), "海口": (110.3312, 20.0440), "三亚": (109.5119, 18.2528),
    "香港": (114.1694, 22.3193), "澳门": (113.5439, 22.1987), "台北": (121.5654, 25.0330),
}

# 知名地标离线精确坐标（省得常见地标还要去在线搜索，秒出且位置准）
_LANDMARK_DICT: dict[str, tuple[float, float]] = {
    "天安门": (116.3913, 39.9074), "故宫": (116.3972, 39.9169), "王府井": (116.4053, 39.9098),
    "三里屯": (116.4488, 39.9361), "中关村": (116.3168, 39.9838), "西单": (116.3737, 39.9082),
    "国贸": (116.4600, 39.9120), "望京": (116.4730, 39.9960), "南锣鼓巷": (116.4022, 39.9368),
    "外滩": (121.4876, 31.2353), "上海外滩": (121.4876, 31.2353), "陆家嘴": (121.4997, 31.2397),
    "南京路步行街": (121.4750, 31.2354), "徐家汇": (121.4370, 31.1933), "五角场": (121.5135, 31.3004),
    "新天地": (121.4755, 31.2195), "静安寺": (121.4450, 31.2235),
    "西湖": (120.1431, 30.2460), "杭州西湖": (120.1431, 30.2460), "湖滨银泰": (120.1640, 30.2550),
    "珠江新城": (113.3200, 23.1190), "天河城": (113.3210, 23.1320), "北京路": (113.2690, 23.1280),
    "深圳湾": (113.9430, 22.5180), "华强北": (114.0850, 22.5430), "前海": (113.8970, 22.5340),
    "太古里": (104.0795, 30.6563), "成都太古里": (104.0795, 30.6563), "春熙路": (104.0780, 30.6510),
    "解放碑": (106.5770, 29.5560), "洪崖洞": (106.5780, 29.5620), "宽窄巷子": (104.0550, 30.6610),
    "楚河汉街": (114.3380, 30.5510), "江汉路": (114.2940, 30.5810), "光谷广场": (114.3990, 30.5060),
    "钟楼": (108.9420, 34.2590), "回民街": (108.9390, 34.2650), "大唐不夜城": (108.9640, 34.2130),
    "新街口": (118.7860, 32.0410), "夫子庙": (118.7910, 32.0210), "橘子洲": (112.9620, 28.1890),
}


def _city_bias(q: str, lat: float | None, lon: float | None) -> tuple[str, float | None, float | None]:
    """把「上海外滩」这类连写拆成 Photon 友好的「上海 外滩」并附带城市坐标偏置。"""
    clean = q.strip()
    for cname, (clon, clat) in _CITY_DICT.items():
        short_c = cname.rstrip("市")
        if clean.startswith(cname) and len(clean) > len(cname):
            return f"{short_c} {clean[len(cname):]}", clat, clon
        if clean.startswith(short_c) and len(clean) > len(short_c) and not clean.startswith(short_c + " "):
            rest = clean[len(short_c):]
            if rest not in ("市", "区", "县"):
                return f"{short_c} {rest}", clat, clon
    return clean, lat, lon


@mcp.tool()
def search_place(
    query: str,
    lat: float | None = None,
    lon: float | None = None,
) -> dict[str, Any]:
    """地名/地址转经纬度（地理编码，无需大模型、无需 API Key）。
    顺序：坐标输入直接解析 -> 常用城市/地标离线词典秒回 -> Photon 地理编码（自动城市分词与中心位置偏置） -> Overpass 精确名称备用。
    可选传 lat/lon 表示优先搜索用户当前地图中心附近的结果。
    """
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "请输入地名或经纬度"}

    # 1. 纯经纬度输入：支持 "lat,lon" 或 "lon,lat" 自动识别
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*[,，\s]\s*(-?\d+(?:\.\d+)?)$", q)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        if abs(a) > 90 and abs(b) <= 90:
            lon_v, lat_v = a, b
        else:
            lat_v, lon_v = a, b
        if -90 <= lat_v <= 90 and -180 <= lon_v <= 180:
            bb = [round(lon_v - 0.006, 6), round(lat_v - 0.005, 6), round(lon_v + 0.006, 6), round(lat_v + 0.005, 6)]
            item = {"name": f"坐标 ({lat_v:.5f}, {lon_v:.5f})", "lon": lon_v, "lat": lat_v, "bbox": bb}
            return {"ok": True, "source": "coordinate", "best": item, "results": [item]}

    # 2. 离线词典（只做精确匹配，避免「北京朝阳大悦城」被截断成「北京」；其余交给 Photon 全文解析）
    merged_local = {**_CITY_DICT, **_LANDMARK_DICT}
    hit_key = q if q in merged_local else (f"{q}市" if f"{q}市" in merged_local and len(q) <= 4 else None)
    if hit_key:
        lon_v, lat_v = merged_local[hit_key]
        bb = [round(lon_v - 0.006, 6), round(lat_v - 0.005, 6), round(lon_v + 0.006, 6), round(lat_v + 0.005, 6)]
        item = {"name": hit_key, "lon": lon_v, "lat": lat_v, "bbox": bb}
        return {"ok": True, "source": "offline_dict", "results": [item], "best": item}

    # 3. Photon 地理编码（中文名友好；已实测在用户网络 2~3 秒返回）
    is_cn = bool(re.search(r"[一-龥]", q))
    photon_q, bias_lat, bias_lon = _city_bias(q, lat, lon)
    results: list[dict[str, Any]] = []
    for try_q, bla, blo in [(photon_q, bias_lat, bias_lon), (q, None, None)]:
        if results:
            break
        try:
            params: dict[str, Any] = {"q": try_q, "limit": 6}
            if bla is not None and blo is not None:
                params["lat"] = round(float(bla), 4)
                params["lon"] = round(float(blo), 4)
            r = httpx.get("https://photon.komoot.io/api/", params=params, headers={"User-Agent": "TrafficAgent-SUMO/1.0"}, timeout=8)
            if r.status_code != 200:
                continue
            for f in r.json().get("features", []):
                p = f.get("properties", {})
                coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
                flon, flat = coords[0], coords[1]
                if flon is None or flat is None:
                    continue
                # 中文地名优先保留国内范围（排除日本/韩国等同名汉字地）
                if is_cn and not (73.0 <= float(flon) <= 135.5 and 17.5 <= float(flat) <= 54.0):
                    continue
                nm = p.get("name") or try_q
                area = p.get("city") or p.get("district") or p.get("county") or p.get("state") or p.get("country") or ""
                label = f"{nm}（{area}）" if area and area != nm else nm
                if all(abs(it["lon"] - flon) > 0.002 or abs(it["lat"] - flat) > 0.002 for it in results):
                    ext = p.get("extent")
                    bb = None
                    if isinstance(ext, list) and len(ext) == 4:
                        try:
                            w, s, e, n = [float(v) for v in ext]
                            if 0 < e - w < 0.35 and 0 < n - s < 0.35:
                                bb = [round(w, 6), round(s, 6), round(e, 6), round(n, 6)]
                        except Exception:
                            bb = None
                    if bb is None:
                        bb = [round(float(flon) - 0.006, 6), round(float(flat) - 0.005, 6), round(float(flon) + 0.006, 6), round(float(flat) + 0.005, 6)]
                    results.append({"name": label, "lon": round(float(flon), 6), "lat": round(float(flat), 6), "bbox": bb})
            if results:
                return {"ok": True, "source": "photon", "results": results[:6], "best": results[0]}
        except Exception as exc:
            logger.warning("Photon 查询 %s 异常: %s", try_q, exc)

    # 4. Overpass 精确名称备用（精确等值查询有索引，较快）
    try:
        safe = q.replace('"', "")
        ov = f'[out:json][timeout:12];(nwr["name"="{safe}"]["place"](18,73,54,135);nwr["name"="{safe}"]["railway"="station"](18,73,54,135);nwr["name"="{safe}"]["tourism"](18,73,54,135););out center tags 10;'
        r = httpx.post(OVERPASS_ENDPOINTS[0], data={"data": ov}, headers={"User-Agent": "TrafficAgent-SUMO/1.0"}, timeout=18)
        if r.status_code == 200:
            for e in r.json().get("elements", []):
                t = e.get("tags") or {}
                if t.get("country") and t.get("country") != "CN":
                    continue
                elon = e.get("lon") or (e.get("center") or {}).get("lon")
                elat = e.get("lat") or (e.get("center") or {}).get("lat")
                if elon is not None and elat is not None and 73.0 <= float(elon) <= 135.5 and 17.5 <= float(elat) <= 54.0:
                    elon_f, elat_f = float(elon), float(elat)
                    results.append({"name": t.get("name", safe), "lon": round(elon_f, 6), "lat": round(elat_f, 6), "bbox": [round(elon_f - 0.006, 6), round(elat_f - 0.005, 6), round(elon_f + 0.006, 6), round(elat_f + 0.005, 6)]})
            if results:
                return {"ok": True, "source": "overpass", "results": results[:6], "best": results[0]}
    except Exception as exc:
        logger.warning("Overpass 地理编码备用异常: %s", exc)

    return {"ok": False, "error": f"未能解析地名「{q}」，可换个更完整的名称（如「北京市朝阳区XX路」）、输入 纬度,经度，或直接在地图上框选。"}


def _parse_region_elements(elements: list[dict[str, Any]], main: str, out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for e in elements or []:
        t = e.get("tags") or {}
        nm = t.get("name") or ""
        if not nm or main[:4] not in nm:
            continue
        try:
            b = e.get("bounds")
            if b and "minlon" in b:
                w, s, e_e, n = float(b["minlon"]), float(b["minlat"]), float(b["maxlon"]), float(b["maxlat"])
            elif e.get("geometry"):
                glons = [float(g["lon"]) for g in e["geometry"]]
                glats = [float(g["lat"]) for g in e["geometry"]]
                w, s, e_e, n = min(glons), min(glats), max(glons), max(glats)
            elif "lon" in e and "lat" in e:
                w = e_e = float(e["lon"])
                s = n = float(e["lat"])
            else:
                continue
        except Exception:
            continue
        if not (0.0008 <= e_e - w <= 0.35 and 0.0008 <= n - s <= 0.35):
            continue
        cx, cy = (w + e_e) / 2, (s + n) / 2
        bb = [round(w, 6), round(s, 6), round(e_e, 6), round(n, 6)]
        if any(abs(c["lon"] - cx) < 0.001 and abs(c["lat"] - cy) < 0.001 for c in out):
            continue
        out.append({"name": nm, "lon": round(cx, 6), "lat": round(cy, 6), "bbox": bb})
    return out


def _overpass_around(center: tuple[float, float], main: str, radius: int = 2000, timeout: int = 8) -> list[dict[str, Any]]:
    clat, clon = center
    q = (
        f'[out:json][timeout:{timeout}];('
        f'nwr["amenity"~"university|college|school"](around:{radius},{clat:.6f},{clon:.6f})["name"~"{re.escape(main)}"];'
        f');out geom 30;'
    )
    for ep in OVERPASS_ENDPOINTS[:2]:
        try:
            r = httpx.post(ep, data={"data": q}, headers={"User-Agent": "TrafficAgent-SUMO/1.0"}, timeout=timeout + 2)
            if r.status_code != 200:
                continue
            els = r.json().get("elements")
            if els:
                return els
        except Exception as exc:
            logger.warning("校园面要素查询异常: %s", exc)
    return []


def _overpass_region_polygons(query: str, centers: list[tuple[float, float]], main: str) -> list[dict[str, Any]]:
    """对地名中心点渐进式查询校园/学校真实多边形边界：先查最匹配中心（快），再补充其他校区（超时不影响主结果）。"""
    if not centers:
        return []
    out: list[dict[str, Any]] = []
    # 1) 最匹配中心单条快查
    _parse_region_elements(_overpass_around(centers[0], main, 2000, 8), main, out)
    # 2) 补充其余中心（最多再查 3 个，用于列出同校其他校区）
    for c in centers[1:4]:
        if len(out) >= 4:
            break
        _parse_region_elements(_overpass_around(c, main, 2000, 6), main, out)
    return out


def _lookup_region_polygons(query: str) -> list[dict[str, Any]]:
    """先用地理编码拿到该地名及同名校区中心点，再批量查各校区的真实多边形边界框。"""
    q = (query or "").strip()
    if not q:
        return []
    main = re.sub(r"[（(].*?[)）]", "", q).strip()
    main = re.sub(r"(东|西|南|北|中心|主)校区$", "", main).strip() or main
    out: list[dict[str, Any]] = []

    sr = search_place(q)
    sr_main = search_place(main) if main != q else sr
    centers: list[tuple[float, float]] = []
    for src in (sr_main, sr):
        if not src.get("ok"):
            continue
        for it in src.get("results", [])[:5]:
            ilat, ilon = float(it.get("lat") or 0), float(it.get("lon") or 0)
            if ilat and ilon and all(abs(ilat - a) > 0.01 or abs(ilon - b) > 0.01 for a, b in centers):
                centers.append((ilat, ilon))

    if centers:
        out = _overpass_region_polygons(q, centers, main)

    if out:
        def _score(c: dict[str, Any]) -> float:
            nm = c["name"]
            sc = 0.0
            if q == nm:
                sc += 100
            if q in nm:
                sc += 30
            for kw in ("东校区", "西校区", "南校区", "北校区", "白云校区", "白云", "河源", "天河", "大学城", "中心校区", "本部"):
                if kw in q and kw in nm:
                    sc += 60
            return sc
        out.sort(key=_score, reverse=True)
        return out

    # 兜底：地理编码结果（bbox 来自 Photon extent 或中心外扩）
    res = []
    for it in (sr_main.get("results", [])[:4] if sr_main.get("ok") else []):
        bb = it.get("bbox")
        if bb:
            res.append({"name": it["name"], "lon": it["lon"], "lat": it["lat"], "bbox": bb})
    return res


@mcp.tool()
def preview_place_extent(query: str, lat: float | None = None, lon: float | None = None) -> dict[str, Any]:
    """只在地图上定位并预览某地名/区域的参考范围（不下载 OSM、不转换路网、不改动当前仿真路网）。
    当用户提到的区域范围不明确时调用此工具：前端会自动切换到「地图选区」视图，缩放到该位置并画出参考范围框供用户确认或手动调整。
    返回 bbox（[西, 南, 东, 北] 经纬度）及范围尺寸（约多少 km），可在回复中引用并询问用户是否需要调整或确认导入。
    """
    # 优先使用校园/学校面要素真实边界框，使画在地图上的蓝框与实际区域范围一致
    try:
        polys = _lookup_region_polygons(query)
    except Exception:
        polys = []
    if polys:
        p = polys[0]
        bb = p["bbox"]
        w_km = round((bb[2] - bb[0]) * 111.32 * math.cos(bb[1] * math.pi / 180.0), 2)
        h_km = round((bb[3] - bb[1]) * 110.94, 2)
        return {
            "ok": True,
            "preview_only": True,
            "query": query,
            "place_name": p["name"],
            "lon": p["lon"],
            "lat": p["lat"],
            "bbox": bb,
            "size_km": [w_km, h_km],
            "alternatives": polys[1:4],
            "summary": f"已在地图选区上定位「{p['name']}」的真实边界范围（约 {w_km} × {h_km} km），仅画出参考框，尚未下载或导入路网",
        }
    r = search_place(query=query, lat=lat, lon=lon)
    if not r.get("ok") or not r.get("best"):
        return {"ok": False, "error": r.get("error") or f"未找到地名「{query}」对应的地图位置"}
    b = r["best"]
    bb = b.get("bbox") or [round(b["lon"] - 0.006, 6), round(b["lat"] - 0.005, 6), round(b["lon"] + 0.006, 6), round(b["lat"] + 0.005, 6)]
    w_km = round((bb[2] - bb[0]) * 111.32 * math.cos(bb[1] * math.pi / 180.0), 2)
    h_km = round((bb[3] - bb[1]) * 110.94, 2)
    return {
        "ok": True,
        "preview_only": True,
        "query": query,
        "place_name": b.get("name") or query,
        "lon": b["lon"],
        "lat": b["lat"],
        "bbox": bb,
        "size_km": [w_km, h_km],
        "alternatives": r.get("results", [])[1:4],
        "summary": f"已在地图选区上定位「{b.get('name') or query}」，画出约 {w_km} × {h_km} km 的参考范围框（仅预览范围，尚未导入路网）",
    }


@mcp.tool()
def osm_to_net(
    osm_path: str,
    name: str = "",
    extra_args: list[str] | None = None,
    include_service: bool = True,
    include_footways: bool = True,
) -> dict[str, Any]:
    """使用本地 SUMO 的 netconvert 将 OpenStreetMap 的 .osm 文件转换为 SUMO 路网 .net.xml。"""
    src = Path(osm_path)
    if not src.exists():
        return {"ok": False, "error": f".osm 文件不存在: {osm_path}"}
    netconvert = Path(get_sumo_binary("netconvert"))
    if not netconvert.exists():
        return {"ok": False, "error": f"netconvert 不存在: {netconvert}，请检查 SUMO 配置路径"}

    out_dir = Path(osm_path).resolve().parent
    if name:
        safe = re.sub(r"[^\w\-]", "_", name)
        net_path = out_dir / f"{safe}.net.xml"
    else:
        net_path = out_dir / "network.net.xml"
    log_file = out_dir / "netconvert.log"

    typemap_file = nt.build_car_typemap(out_dir, include_service=include_service, include_footways=include_footways)
    sig_src = _osm_road_signals_input(src, out_dir / "osm_input", include_footways=include_footways)
    # 检查过滤后是否还有可用车行道（若区域全是步行道/台阶，给出清晰中文提示而不是 netconvert 的 No nodes loaded）
    try:
        sig_root = ET.parse(sig_src).getroot()
        road_ways = sum(1 for w in sig_root.findall("way") if any(t.get("k") == "highway" for t in w.findall("tag")))
        if road_ways == 0:
            return {"ok": False, "stage": "filter_osm", "error": "所选框内没有任何 OSM 道路数据（water/空地区域），请换一个包含道路的区域框选。"}
    except Exception:
        pass
    cmd = [
        str(netconvert),
        "--osm-files", str(sig_src),
        "--output-file", str(net_path),
        "--type-files", typemap_file,
        "--roundabouts.guess",
        "--xml-validation", "never",
    ]
    if extra_args:
        cmd.extend(extra_args)

    logger.info("执行 netconvert: %s", " ".join(cmd))
    try:
        proc = _run_with_retry(cmd, out_dir, log_file, timeout=180, retries=2)
    except Exception as exc:
        return {"ok": False, "error": f"netconvert 执行异常: {exc}", "log_file": str(log_file)}
    if proc.returncode != 0 or not net_path.exists():
        return {
            "ok": False,
            "error": f"netconvert 失败（退出码 {proc.returncode}），请查看日志",
            "log_file": str(log_file),
            "stderr_tail": proc.stderr[-1500:],
            "netconvert_cmd": cmd,
        }

    try:
        meta = _net_stats_and_meta(str(net_path))
    except Exception as exc:
        meta = {"parse_warning": str(exc)}

    # 保存一份转换元信息，便于前端快速定位与地图对齐
    meta_json = out_dir / "map_meta.json"
    meta_json.write_text(
        json.dumps({
            "osm_path": str(src.resolve()),
            "net_path": str(net_path.resolve()),
            "log_file": str(log_file.resolve()),
            **meta,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {
        "ok": True,
        "net_path": str(net_path.resolve()),
        "osm_path": str(src.resolve()),
        "log_file": str(log_file.resolve()),
        "netconvert_cmd": cmd,
        **meta,
    }


def _parse_building_polys_from_osm(osm_p: Path, geo: dict[str, Any]) -> list[list[list[float]]]:
    """解析 .osm 文件里带 building 标签的 way，转换为 SUMO 画布局部坐标多边形列表。"""
    root = ET.parse(osm_p).getroot()
    nodes: dict[str, tuple[float, float]] = {}
    for nd in root.findall("node"):
        try:
            nodes[nd.get("id")] = (float(nd.get("lon")), float(nd.get("lat")))
        except Exception:
            continue
    polys: list[list[list[float]]] = []
    for w in root.findall("way"):
        tags = {t.get("k"): (t.get("v") or "") for t in w.findall("tag")}
        bval = tags.get("building")
        if bval is None or bval == "no":
            continue
        coords = []
        for nd in w.findall("nd"):
            ref = nd.get("ref")
            if ref in nodes:
                coords.append(nodes[ref])
        if len(coords) < 3:
            continue
        xy = []
        try:
            for lon, lat in coords[:80]:  # 抽稀超复杂轮廓顶点，保持绘制流畅
                x, y = nt.lonlat_to_net_xy(geo, lon, lat)
                xy.append([round(x, 1), round(y, 1)])
        except Exception:
            continue
        if len(xy) >= 3:
            polys.append(xy)
    return polys


@mcp.tool()
def get_building_polygons(net_path: str, bbox_hint: list[float] | None = None) -> dict[str, Any]:
    """获取路网对应区域的建筑物轮廓多边形（局部坐标），用于画布「显示建筑物」开关叠加绘制。
    - 若原始 .osm 含 building 标签则直接解析；
    - 若早期下载的 OSM 只含道路（无 building 标签），会按路网经纬度范围自动从 Overpass 补拉一次建筑轮廓并存入地图目录的 buildings.osm（不改动 SUMO 路网与原始 map.osm）。
    """
    p = Path(net_path)
    if not p.exists():
        return {"ok": False, "error": f"路网文件不存在: {net_path}"}
    try:
        net_root = ET.parse(p).getroot()
        geo = nt.parse_geo_meta(net_root)
        if not geo.get("geo_enabled") or not geo.get("zone"):
            return {"ok": True, "count": 0, "buildings": [], "note": "非经纬度投影路网，不支持叠加 OSM 建筑物"}

        # 定位地图目录（兼容 current_edited.net.xml 与 snapshots/vXXXX.net.xml）
        pdir = p.resolve().parent
        cand_dirs = [pdir, pdir.parent] if pdir.name == "snapshots" else [pdir]
        map_dir = pdir
        for d in cand_dirs:
            if (d / "map.osm").exists():
                map_dir = d
                break

        b_file = map_dir / "buildings.osm"
        polys: list[list[list[float]]] = []
        source = ""
        # 1) 优先已有缓存的 buildings.osm
        if b_file.exists():
            polys = _parse_building_polys_from_osm(b_file, geo)
            source = str(b_file)
        # 2) 尝试从原始 map.osm 解析（用户上传含建筑的 OSM 时直接有数据）
        if not polys and (map_dir / "map.osm").exists():
            polys = _parse_building_polys_from_osm(map_dir / "map.osm", geo)
            if polys:
                source = str(map_dir / "map.osm")

        # 3) 仍无建筑物轮廓 -> 从 Overpass 按该路网经纬度范围补拉一次建筑物
        if not polys:
            bb = bbox_hint if (bbox_hint and len(bbox_hint) == 4) else geo.get("orig_boundary")
            if not bb:
                # 从 location 的 origBoundary / convBoundary 反算
                loc = net_root.find("location")
                raw_b = (loc.get("origBoundary") if loc is not None else "") or ""
                vals = [float(v) for v in raw_b.replace(",", " ").split()] if raw_b else []
                if len(vals) == 4:
                    bb = vals
            if bb and len(bb) == 4:
                # 外扩 4% 保证边界建筑不缺失
                w, s, e, n = [float(v) for v in bb]
                dw, dn = (e - w) * 0.04, (n - s) * 0.04
                s2, w2, n2, e2 = s - dn, w - dw, n + dn, e + dw
                b_query = (
                    f'[out:xml][timeout:40];way["building"]({s2},{w2},{n2},{e2});out body;>;out skel qt;'
                )
                for ep in OVERPASS_ENDPOINTS[:3]:
                    try:
                        with httpx.Client(timeout=45, follow_redirects=True) as client:
                            resp = client.post(ep, data={"data": b_query}, headers={"User-Agent": "TrafficAgent-SUMO/1.0"})
                        if resp.status_code == 200 and "<osm" in resp.text[:2000]:
                            b_file.write_text(resp.text, encoding="utf-8")
                            polys = _parse_building_polys_from_osm(b_file, geo)
                            source = str(b_file)
                            break
                    except Exception as exc:
                        logger.warning("补拉建筑物失败 %s: %s", ep, exc)

        return {
            "ok": True,
            "count": len(polys),
            "buildings": polys,
            "source": source,
            "summary": f"已加载 {len(polys)} 个建筑物轮廓" if polys else "该区域 OSM 中未查询到建筑物轮廓数据",
        }
    except Exception as exc:
        return {"ok": False, "error": f"解析建筑物轮廓异常: {exc}"}


@mcp.tool()
def get_network_geometry(net_path: str) -> dict[str, Any]:
    """读取 .net.xml 路网的车道折线、宽度与边界，供前端实时仿真画布渲染。"""
    p = Path(net_path)
    if not p.exists():
        return {"ok": False, "error": f"路网文件不存在: {net_path}"}
    root = ET.parse(p).getroot()
    loc = root.find("location")
    orig_boundary = None
    bounds = None
    if loc is not None:
        if loc.get("origBoundary"):
            vals = [float(v) for v in loc.attrib["origBoundary"].replace(",", " ").split()]
            if len(vals) == 4:
                orig_boundary = vals
        if loc.get("convBoundary"):
            vals = [float(v) for v in loc.attrib["convBoundary"].replace(",", " ").split()]
            if len(vals) == 4:
                bounds = vals

    lanes: list[dict[str, Any]] = []
    for edge in root.findall("edge"):
        if edge.get("function") == "internal":
            continue
        for lane in edge.findall("lane"):
            shape_str = lane.get("shape") or ""
            if not shape_str:
                continue
            pts: list[list[float]] = []
            raw_pts = [tuple(map(float, xy.split(","))) for xy in shape_str.split()]
            # 抽稀过密点以减小传输，保留首尾
            step = max(1, len(raw_pts) // 16)
            sampled = raw_pts[::step]
            if sampled[-1] != raw_pts[-1]:
                sampled.append(raw_pts[-1])
            for x, y in sampled:
                pts.append([round(x, 2), round(y, 2)])
            lanes.append({
                "id": lane.get("id"),
                "eid": edge.get("id"),
                "pts": pts,
                "w": float(lane.get("width", "3.2")),
                "s": round(float(lane.get("speed", "13.89")), 1),
            })

    if not bounds and lanes:
        xs = [pt[0] for l in lanes for pt in l["pts"]]
        ys = [pt[1] for l in lanes for pt in l["pts"]]
        bounds = [min(xs), min(ys), max(xs), max(ys)]

    # 附带路口坐标与红绿灯位置，供仿真画布叠加显示红绿灯状态
    j_pos = {j.get("id"): (float(j.get("x", "0")), float(j.get("y", "0"))) for j in root.findall("junction") if j.get("type") != "internal"}
    tls_xy = []
    for tl in root.findall("tlLogic"):
        tid = tl.get("id")
        if tid in j_pos:
            tls_xy.append({"id": tid, "x": round(j_pos[tid][0], 2), "y": round(j_pos[tid][1], 2)})
    junctions_xy = [{"id": jid, "x": round(xy[0], 2), "y": round(xy[1], 2), "tls": (jid in {t["id"] for t in tls_xy})} for jid, xy in j_pos.items()]

    # 路口填充多边形与内部连接车道：把相邻路段在路口处无缝连成一体（解决视觉上路网断裂问题）
    junction_polys: list[dict[str, Any]] = []
    internal_lanes: list[dict[str, Any]] = []
    edges_meta: list[dict[str, Any]] = []
    for j in root.findall("junction"):
        if j.get("type") == "internal":
            continue
        sh = j.get("shape") or ""
        pts = [[round(float(xy.split(",")[0]), 1), round(float(xy.split(",")[1]), 1)] for xy in sh.split() if "," in xy]
        if len(pts) >= 3:
            junction_polys.append({"pts": pts})

    for edge in root.findall("edge"):
        eid = edge.get("id")
        lanes_els = edge.findall("lane")
        if edge.get("function") == "internal":
            for ln in lanes_els:
                raw_pts = [tuple(map(float, xy.split(","))) for xy in (ln.get("shape") or "").split() if "," in xy]
                if len(raw_pts) >= 2:
                    stp = max(1, len(raw_pts) // 12)
                    ipts = [[round(x, 1), round(y, 1)] for x, y in (raw_pts[::stp] + [raw_pts[-1]] if stp > 1 else raw_pts)]
                    internal_lanes.append({"pts": ipts, "w": float(ln.get("width", "3.2") or 3.2)})
            continue
        # 取中间车道形状作为路段代表线，供画布点选/高亮用
        mid_ln = lanes_els[len(lanes_els) // 2] if lanes_els else None
        mid_pts = []
        if mid_ln is not None:
            raw_pts = [tuple(map(float, xy.split(","))) for xy in (mid_ln.get("shape") or "").split() if "," in xy]
            stp = max(1, len(raw_pts) // 24)
            sampled = raw_pts[::stp]
            if sampled and sampled[-1] != raw_pts[-1]:
                sampled.append(raw_pts[-1])
            mid_pts = [[round(x, 1), round(y, 1)] for x, y in sampled]
        sp = float(mid_ln.get("speed", "13.89")) * 3.6 if mid_ln is not None else 0.0
        edges_meta.append({
            "id": eid,
            "pts": mid_pts,
            "type": edge.get("type", ""),
            "speed_kmh": round(sp, 1),
            "lanes": len(lanes_els),
        })

    return {
        "ok": True,
        "net_path": str(p.resolve()),
        "bounds": bounds or [0, 0, 1000, 1000],
        "orig_boundary_lonlat": orig_boundary,
        "lanes": lanes,
        "lane_count": len(lanes),
        "internal_lanes": internal_lanes,
        "junction_polys": junction_polys,
        "edges": edges_meta,
        "tls": tls_xy,
        "junctions": junctions_xy,
    }


@mcp.tool()
def generate_routes(
    net_path: str,
    vehicle_count: int = 200,
    begin: float = 0,
    end: float = 300,
    seed: int = 42,
    fringe_factor: float = 5.0,
    min_distance: float = 0,
    extra_args: list[str] | None = None,
    output_dir: str = "",
    origins: list[dict[str, Any]] | None = None,
    destinations: list[str] | None = None,
    type_counts: dict[str, int] | None = None,
    vehicle_mix: dict[str, float] | None = None,
    custom_vtypes: dict[str, dict[str, Any]] | None = None,
    extra_vtype_params: dict[str, Any] | None = None,
    depart_mode: str = "uniform",
    depart_pos_mode: str = "random",
    additional_files: list[str] | None = None,
) -> dict[str, Any]:
    """生成 SUMO 车流与 scenario.sumocfg（内部用 duarouter 精确算路并写入车型定义）。
    参数说明：
    - net_path: 路网 .net.xml
    - vehicle_count: 未指定 origins 的 count 且未指定 type_counts 时的总车辆数
    - origins: 可选，指定出发点列表，如 [{"edge_id": "123#0", "count": 50}]，也可带 lane_id、depart_pos
    - destinations: 可选，指定候选终点边 ID 列表（空则自动选择所有可达终点）
    - type_counts: 可选，精确指定各车型车辆数，如 {"car": 150, "bus": 10, "truck": 20}
    - vehicle_mix: 可选，车型权重配比，如 {"car": 0.8, "bus": 0.1, "truck": 0.1}
    - extra_vtype_params: 可选，覆盖车型参数，如 {"car": {"maxSpeed": 20, "accel": 3.0}}
    - depart_mode: 发车时间分布 uniform(均匀) / random(随机) / peak(前段高峰集中)
    - additional_files: 可选，加入 scenario.sumocfg 的附加文件（如红绿灯配时 xml）
    """
    net = Path(net_path)
    if not net.exists():
        return {"ok": False, "error": f"路网文件不存在: {net_path}"}

    # 若未显式指定附加文件，自动加载最近保存的红绿灯配时覆盖文件（先清洗校验，防止坏文件导致 SUMO 拒绝启动）
    add_files = list(additional_files or [])
    if not add_files:
        tls_dir = net.resolve().parent / "tls_programs"
        if tls_dir.exists():
            cand = sorted(tls_dir.glob("tls_custom_*.xml"), key=lambda p: p.stat().st_mtime, reverse=True)
            for cp in cand:
                clean = nt.sanitize_tls_additional(str(net.resolve()), str(cp.resolve()))
                if clean:
                    add_files = [clean]
                    break

    r = nt.generate_custom_routes(
        net_path=str(net.resolve()),
        vehicle_count=vehicle_count,
        end=float(end),
        seed=int(seed),
        origins=origins,
        destinations=destinations,
        type_counts=type_counts,
        vehicle_mix=vehicle_mix,
        custom_vtypes=custom_vtypes,
        extra_vtype_params=extra_vtype_params,
        depart_mode=depart_mode,
        depart_pos_mode=depart_pos_mode,
        additional_files=add_files or None,
        output_dir=output_dir,
    )
    if r.get("ok"):
        r["applied_additional_files"] = add_files
    return r


@mcp.tool()
def create_demo_network(name: str = "demo_grid", grid_size: int = 4, spacing: float = 260.0) -> dict[str, Any]:
    """创建离线演示网格路网（不需要网络），生成 .net.xml 及配套 .osm 占位说明，可立即用于仿真测试。"""
    grid_size = max(2, min(int(grid_size), 8))
    out_dir = _new_map_dir(name or "demo_grid")
    nod_path = out_dir / "grid.nod.xml"
    edg_path = out_dir / "grid.edg.xml"
    net_path = out_dir / "network.net.xml"
    log_file = out_dir / "netconvert.log"

    nodes_xml = ['<nodes>']
    for r in range(grid_size):
        for c in range(grid_size):
            nodes_xml.append(f'  <node id="n_{r}_{c}" x="{c*spacing:.1f}" y="{r*spacing:.1f}" type="traffic_light"/>')
    nodes_xml.append('</nodes>')
    nod_path.write_text("\n".join(nodes_xml), encoding="utf-8")

    edges_xml = ['<edges>']
    for r in range(grid_size):
        for c in range(grid_size):
            for dr, dc in ((0, 1), (1, 0)):
                nr, nc = r + dr, c + dc
                if nr < grid_size and nc < grid_size:
                    edges_xml.append(f'  <edge id="e_{r}_{c}_{nr}_{nc}" from="n_{r}_{c}" to="n_{nr}_{nc}" numLanes="2" speed="13.89"/>')
                    edges_xml.append(f'  <edge id="e_{nr}_{nc}_{r}_{c}" from="n_{nr}_{nc}" to="n_{r}_{c}" numLanes="2" speed="13.89"/>')
    edges_xml.append('</edges>')
    edg_path.write_text("\n".join(edges_xml), encoding="utf-8")

    netconvert = get_sumo_binary("netconvert")
    cmd = [netconvert, "-n", str(nod_path), "-e", str(edg_path), "-o", str(net_path), "--tls.guess"]
    try:
        proc = _run_with_retry(cmd, out_dir, log_file, timeout=120, retries=2)
    except Exception as exc:
        return {"ok": False, "error": f"演示路网生成异常: {exc}", "log_file": str(log_file)}
    if proc.returncode != 0 or not net_path.exists():
        return {"ok": False, "error": f"演示路网生成失败: {proc.stderr[-500:]}", "log_file": str(log_file)}

    meta = _net_stats_and_meta(str(net_path))
    return {
        "ok": True,
        "net_path": str(net_path.resolve()),
        "map_dir": str(out_dir),
        "log_file": str(log_file.resolve()),
        **meta,
    }


# ---------------- OSM 修正、出发点识别与红绿灯管理工具 ----------------

@mcp.tool()
def inspect_osm_quality(osm_path: str) -> dict[str, Any]:
    """体检 .osm 文件质量：道路等级分布、缺失车道数与限速标签数量、破损转向限制关系、非机动车道路占比等。
    大模型在导入或修正 OSM 前应调用此工具分析问题，再调用 fix_and_rebuild_osm 修复。
    """
    try:
        return nt.inspect_osm(osm_path)
    except Exception as exc:
        return {"ok": False, "error": f"OSM 解析失败: {exc}"}


@mcp.tool()
def fix_and_rebuild_osm(
    osm_path: str,
    exclude_highways: list[str] | None = None,
    fill_missing_lanes: bool = True,
    fill_missing_maxspeed: bool = True,
    extra_netconvert_args: list[str] | None = None,
    include_service: bool = True,
    include_footways: bool = False,
) -> dict[str, Any]:
    """修正 OSM 数据并重建干净的 SUMO 路网：
    - 过滤人行道/自行车道/小径等非机动道路（可通过 exclude_highways 调整排除类型）
    - 补全缺失的车道数 lanes 与限速 maxspeed
    - 清理引用破损的转向限制关系与孤立道路片段，并用 netconvert 重建 .net.xml（--remove-edges.isolated）
    返回修正前后对比、修正统计、新 .net.xml 路径及连通性与出发点/红绿灯概览。
    """
    src = Path(osm_path)
    if not src.exists():
        return {"ok": False, "error": f".osm 文件不存在: {osm_path}"}
    try:
        before = nt.inspect_osm(src)
        out_dir = _new_map_dir("fixed_osm")
        fixed_osm = out_dir / "map_fixed.osm"
        rep = nt.repair_osm(
            src, fixed_osm,
            exclude_highways=exclude_highways,
            fill_missing_lanes=fill_missing_lanes,
            fill_missing_maxspeed=fill_missing_maxspeed,
            include_service=include_service,
            include_footways=include_footways,
        )
    except Exception as exc:
        return {"ok": False, "error": f"OSM 清洗异常: {exc}"}

    netconvert = get_sumo_binary("netconvert")
    net_path = out_dir / "network.net.xml"
    log_file = out_dir / "netconvert.log"
    typemap_file = nt.build_car_typemap(out_dir, include_service=include_service, include_footways=include_footways)
    sig_src = _osm_road_signals_input(fixed_osm, out_dir / "osm_input", include_footways=include_footways)
    cmd = [
        netconvert, "--osm-files", str(sig_src), "-o", str(net_path),
        "--type-files", typemap_file,
        "--roundabouts.guess",
        "--remove-edges.isolated", "--xml-validation", "never",
    ]
    if extra_netconvert_args:
        cmd.extend(extra_netconvert_args)
    try:
        proc = _run_with_retry(cmd, out_dir, log_file, timeout=180, retries=2)
    except Exception as exc:
        return {"ok": False, "error": f"netconvert 执行异常: {exc}"}
    if proc.returncode != 0 or not net_path.exists():
        return {"ok": False, "error": f"修正后 netconvert 失败（退出码 {proc.returncode}）", "log_file": str(log_file), "stderr_tail": proc.stderr[-1200:]}

    ana = nt.analyze_network(str(net_path), max_candidates=100)
    meta = _net_stats_and_meta(str(net_path))
    return {
        "ok": True,
        "net_path": str(net_path.resolve()),
        "osm_path": str(fixed_osm.resolve()),
        "map_dir": str(out_dir.resolve()),
        "log_file": str(log_file.resolve()),
        "lane_count": meta.get("lane_count"),
        "junction_count": meta.get("junction_count"),
        "orig_boundary_lonlat": meta.get("orig_boundary_lonlat"),
        "repair_summary": rep,
        "osm_before": before,
        "connectivity_pct": ana["connectivity_pct"],
        "edge_count": ana["edge_count"],
        "passenger_edge_count": ana["passenger_edge_count"],
        "isolated_edge_count": ana["isolated_edge_count"],
        "tls_count": ana["tls_count"],
        "candidate_count": ana["candidate_total"],
        "geo": ana["geo"],
    }


@mcp.tool()
def get_network_analysis(net_path: str, max_candidates: int = 120) -> dict[str, Any]:
    """分析 SUMO 路网，返回可供车辆出发的候选起点（边界入口/主干路，含 SUMO 坐标与经纬度）、可达终点池、连通性与所有红绿灯列表及相位。"""
    try:
        r = nt.analyze_network(net_path, max_candidates=max_candidates)
        r.pop("_reach_map", None)
        return r
    except Exception as exc:
        return {"ok": False, "error": f"路网分析失败: {exc}"}


@mcp.tool()
def pick_point_on_network(
    net_path: str,
    lon: float | None = None,
    lat: float | None = None,
    x: float | None = None,
    y: float | None = None,
    for_tls: bool = False,
) -> dict[str, Any]:
    """把画布/地图点击位置吸附到最近可通车道路与最近路口节点（for_tls=True 时排除断头路等非信号路口）。"""
    try:
        return nt.pick_point(net_path, lon=lon, lat=lat, x=x, y=y, for_tls=for_tls)
    except Exception as exc:
        return {"ok": False, "error": f"坐标吸附失败: {exc}"}


@mcp.tool()
def update_network_tls(
    net_path: str,
    add_junctions: list[str] | None = None,
    remove_tls_ids: list[str] | None = None,
) -> dict[str, Any]:
    """在指定路口节点 ID 上新增红绿灯（add_junctions）或移除指定红绿灯（remove_tls_ids），使用 netconvert --tls.set/--tls.unset 自动重建连接关系，输出新路网文件（不覆盖原文件）。"""
    try:
        return nt.apply_tls_location_changes(net_path, add_junctions=add_junctions, remove_tls_ids=remove_tls_ids)
    except Exception as exc:
        return {"ok": False, "error": f"红绿灯位置修改异常: {exc}"}


@mcp.tool()
def save_tls_program_file(net_path: str, overrides: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """把一组红绿灯的相位时长/state 保存为 SUMO additional-files 配时 XML（沿用原 programID 覆盖默认配时），下次仿真自动加载。
    overrides 示例：{"路口节点ID": [{"duration": 45, "state": "GrGr..."}, ...]}
    """
    try:
        p = nt.build_tls_additional(net_path, overrides)
        return {"ok": True, "additional_file": p, "saved_tls_count": len(overrides)}
    except Exception as exc:
        return {"ok": False, "error": f"保存红绿灯配时失败: {exc}"}


# ---------------- 手动路网编辑与版本回退工具 ----------------

@mcp.tool()
def edit_network_manually(
    net_path: str,
    delete_edges: list[str] | None = None,
    delete_types: list[str] | None = None,
    speed_kmh: float | None = None,
    speed_target_edges: list[str] | None = None,
    label: str = "",
    chain_id: str = "",
) -> dict[str, Any]:
    """手动修改路网并自动保存版本快照（可撤销回退）：
    - delete_edges: 指定删除的路段 edge_id 列表
    - delete_types: 批量删除某类型的路段（如 ["highway.service"]）
    - speed_kmh: 修改限速值；speed_target_edges 指定路段 ID 列表（不传则应用到全部非内部路段）
    返回编辑后的新 .net.xml 路径与版本历史摘要。
    """
    try:
        return nt.manual_edit_network(net_path, delete_edges, delete_types, speed_kmh, speed_target_edges, label, chain_id)
    except Exception as exc:
        return {"ok": False, "error": f"手动编辑异常: {exc}"}


@mcp.tool()
def get_network_edit_history(net_path: str, chain_id: str = "", label: str = "") -> dict[str, Any]:
    """获取指定路网的版本历史链（包含 can_undo / can_redo / 全部历史版本列表），首次调用自动建立初始版本。"""
    return nt.get_network_edit_history(net_path, chain_id, label)


@mcp.tool()
def change_network_version(chain_id: str, action: str, version: int | None = None) -> dict[str, Any]:
    """切换路网版本历史：action 可选 undo(撤销一步)、redo(重做一步)、jump(跳转到指定 version 版本号)。"""
    try:
        return nt.change_version(chain_id, action, version)
    except Exception as exc:
        return {"ok": False, "error": f"版本切换失败: {exc}"}


@mcp.tool()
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
) -> dict[str, Any]:
    """在现有路网上新建一条路段：给定起点 (x1,y1) 与终点 (x2,y2)（SUMO 局部坐标，米），靠近路口自动吸附到路口，生成新 .net.xml 并保存版本快照（可撤销）。"""
    try:
        return nt.create_road_segment(net_path, x1, y1, x2, y2, num_lanes, speed_kmh, snap_radius_m, chain_id)
    except Exception as exc:
        return {"ok": False, "error": f"创建路段异常: {exc}"}




@mcp.tool()
def get_od_candidates(net_path: str, limit: int = 80) -> dict[str, Any]:
    """获取路网候选 OD 路段清单（供大模型做均衡分配时读取与决策）。
    返回每条路段的 edge_id、道路类型、长度、车道数、中心点经纬度与局部坐标、是否边界入口及上下游连通边数量，
    让大模型能真正依据道路等级、空间位置与连通性做均衡规划。
    """
    try:
        net = nt.load_net(net_path)
        ana = nt.analyze_network(net_path, max_candidates=min(max(int(limit), 20), 160))
        cands = ana.get("candidates", [])
        dest_pool = set(ana.get("destination_pool", []))
        # 精简字段，控制返回大小便于大模型完整阅读（保证 JSON 紧凑不被截断）
        lim = max(20, min(int(limit), 120))
        items = []
        for c in cands[:lim]:
            items.append({
                "edge_id": c["edge_id"],
                "kind": c.get("kind"),
                "type": c.get("road_type") or c.get("type"),
                "len_m": round(float(c.get("length_m") or c.get("length") or 0)),
                "lon": round(float(c.get("lon") or 0), 5),
                "lat": round(float(c.get("lat") or 0), 5),
                "can_be_dest": bool(c["edge_id"] in dest_pool),
            })
        xs = [float(c.get("x") or 0) for c in cands if c.get("x") is not None]
        ys = [float(c.get("y") or 0) for c in cands if c.get("y") is not None]
        lons = [x["lon"] for x in items if x["lon"]]
        lats = [x["lat"] for x in items if x["lat"]]
        return {
            "ok": True,
            "net_path": str(Path(net_path).resolve()),
            "total_passenger_edges": ana.get("passenger_edge_count"),
            "connectivity_pct": ana.get("connectivity_pct"),
            "boundary_count": sum(1 for x in items if x.get("kind") == "boundary"),
            "lon_range": [min(lons), max(lons)] if lons else [],
            "lat_range": [min(lats), max(lats)] if lats else [],
            "x_range": [min(xs), max(xs)] if xs else [],
            "y_range": [min(ys), max(ys)] if ys else [],
            "tip": "candidates 已按代表性排序。请直接从 candidates 里挑选 edge_id 调用 apply_od_plan，无需再调用其他工具查询坐标或逐点吸附。kind=boundary 表示路网边界入口（适合起点），can_be_dest=True 表示适合作为终点。",
            "candidates": items,
        }
    except Exception as exc:
        return {"ok": False, "error": f"获取候选 OD 异常: {exc}"}


@mcp.tool()
def get_area_od_candidates(place_name: str, net_path: str = "", limit: int = 50) -> dict[str, Any]:
    """查询某指定地名/学校/校区/园区（如“广东技术师范大学”）的真实地理范围，并返回落在该范围内的 OD 候选路段。
    - 自动识别学校多个校区（优先匹配当前已导入路网所在校区，或用户点名校区），范围取 OSM 校园面要素的真实边界框；
    - 若目标区域在当前已导入路网内（in_current_net=True）：candidates 全部为当前路网中落在该范围内的可通行路段，可直接挑选后调用 apply_od_plan（带上 scope_bbox=target_bbox）；
    - 若目标区域不在当前已导入路网内（in_current_net=False）：不要硬用旧路网路段，可按返回的 download_bbox 调用 download_osm_by_bbox 与 osm_to_net 导入该区域后再调用本工具分配。
    """
    try:
        regions = _lookup_region_polygons(place_name)
        if not regions:
            return {"ok": False, "error": f"未找到「{place_name}」的明确地理边界范围，请补充城市名或校区名（如「广东技术师范大学白云校区」）"}

        net_bbox = None
        net = None
        edges = {}
        if net_path and Path(net_path).exists():
            net = nt.load_net(net_path)
            edges = net["edges"]
            pts_ll = []
            for e in edges.values():
                mx, my = nt._mid_point(e)
                pts_ll.append(nt.net_xy_to_lonlat(net["geo"], mx, my))
            if pts_ll:
                lons = [p[0] for p in pts_ll]
                lats = [p[1] for p in pts_ll]
                net_bbox = [round(min(lons), 6), round(min(lats), 6), round(max(lons), 6), round(max(lats), 6)]

        def _in_bb(lon: float, lat: float, bb: list[float], pad: float = 0.0) -> bool:
            return bb[0] - pad <= lon <= bb[2] + pad and bb[1] - pad <= lat <= bb[3] + pad

        # 选择目标校区：优先落在当前路网范围内的同名校区，其次按名称匹配度第一个
        target = regions[0]
        matched_reason = "按名称最匹配的校区"
        if net_bbox:
            in_net = [r for r in regions if _in_bb(r["lon"], r["lat"], net_bbox, 0.002)]
            named_match = [r for r in regions if any(kw in place_name and kw in r["name"] for kw in ("东校区", "西校区", "南校区", "北校区", "白云校区", "河源", "本部", "天河"))]
            if named_match:
                target = named_match[0]
                matched_reason = "用户点名了具体校区"
            elif in_net:
                target = in_net[0]
                matched_reason = "当前已导入路网覆盖该校区"

        tb = target["bbox"]
        in_current = False
        cands: list[dict[str, Any]] = []
        if net is not None and net_bbox is not None:
            # 判断当前路网是否基本覆盖该目标区域：区域内能筛出足够可用边即视为覆盖
            foot_types = {"highway.footway", "highway.pedestrian", "highway.path", "highway.cycleway", "highway.steps"}
            scored: list[tuple[float, dict[str, Any]]] = []
            for eid, e in edges.items():
                if not e["allow_passenger"] or e.get("length", 0) < 20:
                    continue
                mx, my = nt._mid_point(e)
                lon, lat = nt.net_xy_to_lonlat(net["geo"], mx, my)
                if not _in_bb(lon, lat, tb):
                    continue
                adj_set = nt._bfs_limit(eid, net["adj"], 80)
                reach = len(adj_set)
                rtype = e.get("type") or ""
                is_foot = rtype in foot_types
                # 距范围边缘距离（米级近似），越靠边越适合做“进入该区域”的起点
                d_edge_deg = min(lon - tb[0], tb[2] - lon, lat - tb[1], tb[3] - lat)
                near_edge = d_edge_deg * 111000.0 < 160.0
                if is_foot:
                    role = "footway"
                    prio = 1.0
                elif near_edge and reach >= 25:
                    role = "gate_or_ring"
                    prio = 3.0
                else:
                    role = "inside_main"
                    prio = 2.0
                score = prio * 100 + min(reach, 60)
                scored.append((score, {
                    "edge_id": eid, "role": role, "type": rtype,
                    "len_m": round(float(e.get("length", 0))),
                    "lon": round(lon, 5), "lat": round(lat, 5), "reach": reach,
                }))
            scored.sort(key=lambda x: -x[0])
            lim = max(12, min(int(limit), 90))
            cands = [x[1] for x in scored[:lim]]
            in_current = len(cands) >= 8

        w_km = round((tb[2] - tb[0]) * 111.32 * math.cos(tb[1] * math.pi / 180.0), 2)
        h_km = round((tb[3] - tb[1]) * 110.94, 2)
        pad_w, pad_h = (tb[2] - tb[0]) * 0.08, (tb[3] - tb[1]) * 0.08
        dl_bb = [round(tb[0] - pad_w, 6), round(tb[1] - pad_h, 6), round(tb[2] + pad_w, 6), round(tb[3] + pad_h, 6)]

        others = []
        for r in regions:
            if r["name"] == target["name"]:
                continue
            d_km = math.hypot((r["lon"] - target["lon"]) * 111.32 * math.cos(target["lat"] * math.pi / 180.0), (r["lat"] - target["lat"]) * 110.94)
            others.append({"name": r["name"], "lon": r["lon"], "lat": r["lat"], "bbox": r["bbox"], "dist_km": round(d_km, 1)})

        if in_current:
            tip = (
                f"目标范围已确定：{target['name']}（边界约 {w_km}×{h_km} km），且在当前已导入路网内。"
                "candidates 就是该范围内的候选路段（role=gate_or_ring 近边缘适合起点，inside_main 内部主支路起终点皆可，footway 内部步道适合短终点）。"
                f"请从中挑选空间分布均衡的起点与终点（互不重合），调用 apply_od_plan 并传 scope_bbox={tb}，确保 OD 点全部落在该区域内。"
            )
        else:
            tip = (
                f"目标范围 {target['name']}（真实边界约 {w_km}×{h_km} km，bbox={tb}）不在当前已导入路网内。"
                "请遵循手动框选确认流程：不要自动调用 download_osm_by_bbox 或 osm_to_net 替换当前路网！系统会自动把该范围画到「地图选区」上供用户确认与调整，"
                "你只需在回复里说明识别到的目标校区、告知用户请在地图上确认蓝框范围后点击「截图并导入 SUMO」导入该区域（导入后回复继续即可自动补 OD）。"
                "唯一例外：用户在本次消息里明确说了「直接下载/直接导入/不用确认」，才可调用 download_osm_by_bbox 和 osm_to_net。"
            )

        return {
            "ok": True,
            "place_name": place_name,
            "target_name": target["name"],
            "matched_reason": matched_reason,
            "target_bbox": tb,
            "size_km": [w_km, h_km],
            "in_current_net": in_current,
            "net_path": str(Path(net_path).resolve()) if net_path and Path(net_path).exists() else "",
            "download_bbox": dl_bb,
            "other_campuses": others[:5],
            "candidate_count": len(cands),
            "tip": tip,
            "candidates": cands,
        }
    except Exception as exc:
        return {"ok": False, "error": f"解析区域 OD 候选异常: {exc}"}


@mcp.tool()
def apply_od_plan(
    net_path: str,
    origin_edge_ids: list[str],
    dest_edge_ids: list[str],
    rationale: str = "",
    scope_bbox: list[float] | None = None,
    append: bool = False,
) -> dict[str, Any]:
    """大模型 OD 方案写入工具（由大模型决策后调用，直接写入前端已选起点/终点列表）。
    - origin_edge_ids / dest_edge_ids 必须来自 get_od_candidates 或 get_area_od_candidates 返回的真实 edge_id；
    - scope_bbox 可选（[西经度, 南纬度, 东经度, 北纬度]）：指定目标区域范围时，会自动剔除落在该区域外的 OD 点；
    - append 默认 False（替换前端当前 OD 列表）；用户要求“追加/再添加 OD 点”时传 True（与上一份已写入的 OD 方案合并）；
    - 自动校验路段是否存在、起终点是否重合，并检查起点是否能到达所选终点。
    """
    try:
        net = nt.load_net(net_path)
        edges = net["edges"]
        adj = net["adj"]

        clean_o: list[str] = []
        for e in origin_edge_ids or []:
            eid = str(e).strip()
            if eid in edges and eid not in clean_o:
                clean_o.append(eid)
        clean_d: list[str] = []
        for e in dest_edge_ids or []:
            eid = str(e).strip()
            if eid in edges and eid not in clean_d:
                clean_d.append(eid)

        # 若指定了目标区域范围，剔除中点落在范围外的路段（容差约 80m 避免边缘车道中点略出框被误杀）
        outside_removed: list[str] = []
        if scope_bbox and len(scope_bbox) == 4:
            try:
                sw, ss, se, sn = [float(v) for v in scope_bbox]
                pad = 0.0008
                def _in_scope(eid: str) -> bool:
                    mx, my = nt._mid_point(edges[eid])
                    lon, lat = nt.net_xy_to_lonlat(net["geo"], mx, my)
                    return (sw - pad) <= lon <= (se + pad) and (ss - pad) <= lat <= (sn + pad)
                keep_o = [eid for eid in clean_o if _in_scope(eid)]
                keep_d = [eid for eid in clean_d if _in_scope(eid)]
                outside_removed = [eid for eid in (clean_o + clean_d) if eid not in set(keep_o) and eid not in set(keep_d)]
                clean_o, clean_d = keep_o, keep_d
            except Exception:
                pass

        # 优先剔除起终点重合的路段（从终点集合移除已做起点者，若终点会空则保留）
        overlap_removed = []
        d_no_overlap = [d for d in clean_d if d not in set(clean_o)]
        if d_no_overlap and clean_o:
            overlap_removed = [d for d in clean_d if d in set(clean_o)]
            clean_d = d_no_overlap

        if not clean_o or not clean_d:
            return {
                "ok": False,
                "error": (
                    f"有效的起点/终点数量不足（识别到起点 {len(clean_o)} 个、终点 {len(clean_d)} 个）。"
                    "请检查 origin_edge_ids 与 dest_edge_ids 是否全部来自 get_od_candidates 返回的 edge_id 原值（不要编造或截断字符串），且各至少提供 4 个不同路段。"
                ),
            }

        # 可达性校验：对每个起点求可达终点集合，剔除无法到达任何所选终点的起点
        valid_o: list[str] = []
        dropped_o: list[str] = []
        dest_set = set(clean_d)
        for o in clean_o:
            seen = nt._bfs_limit(o, adj, max(200, len(edges)))
            if seen & dest_set:
                valid_o.append(o)
            else:
                dropped_o.append(o)
        # 若全部被剔除则保留原起点（交给后端 generate_routes 的兜底逻辑处理并提醒）
        if not valid_o and clean_o:
            valid_o = clean_o[:max(1, min(8, len(clean_o)))]
            dropped_o = [x for x in clean_o if x not in valid_o]

        def info_of(eid: str) -> dict[str, Any]:
            e = edges[eid]
            mx, my = nt._mid_point(e)
            lon, lat = nt.net_xy_to_lonlat(net["geo"], mx, my)
            return {"edge_id": eid, "x": round(mx, 2), "y": round(my, 2), "lon": round(lon, 6), "lat": round(lat, 6), "type": e.get("type", "")}

        o_infos = [info_of(e) for e in valid_o]
        d_infos = [info_of(d) for d in clean_d]
        o_ids = list(valid_o)
        d_ids = list(clean_d)

        # append=True：与上一份已提交到前端的 OD 方案合并（同一 net_path 下），实现“给 XX 追加 OD 点”
        merged_prev = 0
        if append:
            try:
                from common import DATA_DIR as _DD
                prev_file = _DD / "last_od_plan.json"
                if prev_file.exists():
                    prev = json.loads(prev_file.read_text(encoding="utf-8"))
                    if prev.get("net_path") == str(Path(net_path).resolve()):
                        existing_o = {x["edge_id"] for x in o_infos}
                        existing_d = {x["edge_id"] for x in d_infos}
                        for it in prev.get("origins", []):
                            eid = it.get("edge_id")
                            if eid in edges and eid not in existing_o:
                                o_infos.append(info_of(eid))
                                o_ids.append(eid)
                                existing_o.add(eid)
                        for it in prev.get("destinations", []):
                            eid = it.get("edge_id")
                            if eid in edges and eid not in existing_d:
                                d_infos.append(info_of(eid))
                                d_ids.append(eid)
                                existing_d.add(eid)
                        merged_prev = 1
            except Exception:
                pass

        plan = {
            "ok": True,
            "net_path": str(Path(net_path).resolve()),
            "origins": o_infos,
            "destinations": d_infos,
            "origin_ids": o_ids,
            "destination_ids": d_ids,
            "dropped_unreachable_origins": dropped_o,
            "overlap_removed_from_dests": overlap_removed,
            "outside_scope_removed": outside_removed,
            "scope_bbox": scope_bbox or None,
            "appended": append,
            "merged_prev": merged_prev,
            "rationale": rationale or "",
            "ts": time.strftime("%H:%M:%S"),
        }
        from common import DATA_DIR as DDIR
        (DDIR / "last_od_plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "od_plan": plan,
            "origin_count": len(o_ids),
            "destination_count": len(d_ids),
            "summary": f"已写入 {len(o_ids)} 个起点和 {len(d_ids)} 个终点到前端 OD 列表" + (f"（剔除范围外路段 {len(outside_removed)} 个）" if outside_removed else ""),
        }
    except Exception as exc:
        return {"ok": False, "error": f"写入 OD 方案异常: {exc}"}

if __name__ == "__main__":
    logger.info("地图 MCP 服务启动 (stdio)")
    mcp.run(transport="stdio")
