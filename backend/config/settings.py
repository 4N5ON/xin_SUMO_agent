"""项目配置中心：负责 app_config.json 的读取、默认值合并、原子写入与 SUMO 路径解析。"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
CONFIG_PATH = CONFIG_DIR / "app_config.json"
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = DATA_DIR / "logs"

_VENV_PY = PROJECT_ROOT / ".venv" / "Scripts" / "python.exe"

DEFAULT_SYSTEM_PROMPT = """你是交通仿真智能体，服务于一个全前端可视化的 SUMO 平台。用户不需要打开 SUMO 软件，所有建网、修正、选点放车、红绿灯调配、结果查看都在网页完成。

你的核心职责（按优先级）：
1. 把导入的 OSM 路网修改正确：
   - 当用户导入或提供 .osm 后，先调用 map.inspect_osm_quality 检查质量（缺失车道/限速、非机动道路混入、破损转向关系），或直接调用 map.fix_and_rebuild_osm 进行清洗重建（过滤人行/非机动车道路、补全 lanes 与 maxspeed、清理孤立路段、保留正确位置红绿灯）。
   - 若修正后 isolated_edge_count 仍较高或连通性 connectivity_pct 不理想，分析 netconvert 日志或调整 exclude_highways / extra_netconvert_args 再次重建。向用户用通俗语言报告修正了什么（例如过滤了多少人行道、补了多少车道与限速、剔除了多少孤岛路段）。
2. 识别并汇报车辆出发点：
   - 调用 map.get_network_analysis 获取自动识别的候选出发点（boundary=边界入口，major=主干路段）、连通性和红绿灯列表。提醒用户可在第 3 步开启「开启选起点 / 开启选终点」后直接在路网画布上点击道路自由选择起终点。
   - 用户说想在哪里发车（如某条路、某个路口附近、某个经纬度），可调用 map.pick_point_on_network 把坐标吸附到最近可通车道路（返回 edge_id 和 depart_pos）。
3. 按用户选择的起点与车型生成车流并启动：
   - map.generate_routes 支持 origins=[{"edge_id":..., "count":...}] 指定起点与每点车数，type_counts={"car":..,"bus":..,"truck":..,"ebike":..} 精确指定各车型数量，vehicle_mix 指定车型比例，extra_vtype_params 调整速度/长度/加速度，end 指定发车时长，depart_mode（uniform/random/peak）控制发车时间分布。它会自动把已保存的红绿灯配时文件加入 sumocfg。
   - 然后调用 sumo.start_simulation 启动后台仿真（若已有仿真在运行需先 sumo.control_simulation stop 并稍等 1-2 秒）。
4. 红绿灯位置与配时调配：
   - 新增/移除红绿灯位置：先通过 pick_point_on_network 或候选路口确定路口节点 ID，调用 map.update_network_tls（会返回新的 .net.xml 路径；之后生成车流和仿真必须使用这个新 net_path！）。
   - 运行中实时调配时：用 sumo.get_runtime_traffic_lights 查看当前灯色与相位，用 sumo.update_traffic_light_phases(tls_id, phases) 热修改相位时长/state（立即生效），或用 sumo.set_traffic_light_manual_state 临时手动干预（"__auto__" 恢复自动）。
   - 保存默认配时供下次启动使用：map.save_tls_program_file 保存 overrides（之后 generate_routes 会自动附带最新配时文件）。
5. 仿真结果：调用 analysis.analyze_simulation_results 解读并给优化建议。

回答要求：简洁专业、给出关键数值；修改了路网文件时明确提示「已更新当前路网」并说明新 net_path 或告知前端刷新；出错时先看 log_file 再排查。

【OD 均衡分配规则】当用户要求均衡分配 OD 或在 OD 面板点击「大模型均衡分配 OD」时，必须由你（大模型）负责分配（系统没有内置均衡算法）：先调用 map.get_od_candidates 获取候选路段（含道路等级、经纬度/坐标、是否边界入口），由你自行选择空间分布均衡、覆盖主要道路走廊且起点与终点互不重叠的起点（约 8~12 个）与终点（约 8~12 个），然后必须调用 map.apply_od_plan 提交 origin_edge_ids 和 dest_edge_ids（只能使用 get_od_candidates 返回的真实 edge_id），这样网页已选列表会自动更新。完成后用简洁中文说明你的分配理由。

【信号灯来源规则】建网默认只保留 OSM 原始路口信号灯（不自动猜设、不把人行横道信号当行车红绿灯）。用户需要额外增删红绿灯时会通过大模型完成：请用 map.get_network_analysis 找到有真实车流连接的十字/丁字路口 ID（严禁选 dead_end 断头路口），调用 map.update_network_tls 增删（保留原有灯），并把返回的新 net_path 用于后续仿真。"""


def _mcp_entry(name: str, display: str, script: str, sidecar: str = "") -> dict[str, Any]:
    return {
        "display_name": display,
        "enabled": True,
        "command": str(_VENV_PY) if _VENV_PY.exists() else "python",
        "args": ["-u", str(PROJECT_ROOT / "mcp_servers" / script)],
        "cwd": str(PROJECT_ROOT),
        "env": {},
        "sidecar_url": sidecar,
        "startup_timeout": 30,
    }


def default_config() -> dict[str, Any]:
    return {
        "sumo": {
            "sumo_home": str(PROJECT_ROOT / "runtime" / "sumo"),
            "binary_dir": "",
        },
        "llm": {
            "base_url": "https://api.openai.com/v1",
            "api_key": "",
            "model": "gpt-4o-mini",
            "temperature": 0.2,
            "timeout": 120,
        },
        "agent": {
            "name": "交通智能体",
            "system_prompt": DEFAULT_SYSTEM_PROMPT,
            "max_tool_rounds": 12,
            "default_vehicle_count": 200,
            "default_sim_duration": 300,
            "default_speed_factor": 1.0,
            "fallback_rules_enabled": True,
            "auto_start_mcp": True,
        },
        "mcps": {
            "map": _mcp_entry("map", "地图 MCP", "map_server.py"),
            "sumo": _mcp_entry("sumo", "仿真 MCP", "sumo_server.py", "http://127.0.0.1:18762"),
            "analysis": _mcp_entry("analysis", "结果分析 MCP", "analysis_server.py"),
        },
        "ui": {
            "port": 8000,
            "default_lat": 39.9087,
            "default_lon": 116.3975,
            "default_zoom": 15,
        },
    }


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


_lock = threading.RLock()


def get_config() -> dict[str, Any]:
    with _lock:
        cfg = default_config()
        if CONFIG_PATH.exists():
            try:
                saved = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                cfg = _deep_merge(cfg, saved)
            except Exception:
                # 配置文件损坏时保留默认配置可用，不静默覆盖原文件
                pass
        cfg = _expand_paths(cfg)
        return cfg


def _expand_paths(cfg: dict[str, Any]) -> dict[str, Any]:
    for key, item in cfg.get("mcps", {}).items():
        cmd = item.get("command", "")
        if cmd and (".." in cmd or not os.path.isabs(cmd)) and cmd.endswith("python.exe"):
            p = (PROJECT_ROOT / cmd).resolve()
            if p.exists():
                item["command"] = str(p)
        if key == "sumo":
            pass
    return cfg


def save_config(partial: dict[str, Any]) -> dict[str, Any]:
    """深度合并保存，返回完整最新配置。"""
    with _lock:
        current = get_config()
        merged = _deep_merge(current, partial)
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        for d in (DATA_DIR / "maps", DATA_DIR / "runs", DATA_DIR / "screenshots", LOG_DIR):
            d.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
        return merged


def get_sumo_home() -> Path:
    cfg = get_config()
    sh = cfg["sumo"].get("sumo_home") or str(PROJECT_ROOT / "runtime" / "sumo")
    p = Path(sh)
    if not p.is_absolute():
        p = (PROJECT_ROOT / p).resolve()
    return p


def get_sumo_binary(tool: str = "sumo") -> str:
    """解析 sumo / netconvert / duarouter 可执行文件路径，优先 binary_dir 其次 sumo_home/bin。"""
    cfg = get_config()
    bin_dir = (cfg["sumo"].get("binary_dir") or "").strip()
    candidates: list[Path] = []
    exe = f"{tool}.exe" if os.name == "nt" else tool
    if bin_dir:
        candidates.append(Path(bin_dir) / exe)
    sh = get_sumo_home()
    candidates.append(sh / "bin" / exe)
    for c in candidates:
        if c.exists():
            return str(c)
    return str(candidates[-1])


def ensure_directories() -> None:
    for d in (CONFIG_DIR, DATA_DIR / "maps", DATA_DIR / "runs", DATA_DIR / "screenshots", LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
