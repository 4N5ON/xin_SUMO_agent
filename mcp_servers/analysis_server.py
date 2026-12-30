"""结果分析 MCP 服务（独立进程，stdio）：
- analyze_simulation_results: 解析指定/最新一次仿真运行的核心指标、拥堵路段与问题诊断
- compare_simulation_runs: 横向对比多次仿真的指标变化
- list_runs: 列出历史运行
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, setup_logger  # noqa: E402
from result_utils import build_run_metrics  # noqa: E402

logger = setup_logger("mcp_analysis")
mcp = FastMCP("analysis-mcp")
RUNS_DIR = DATA_DIR / "runs"


def _find_run_dir(run_id: str = "") -> Path | None:
    if run_id:
        p = RUNS_DIR / run_id
        return p if p.exists() else (Path(run_id) if Path(run_id).is_dir() else None)
    if not RUNS_DIR.exists():
        return None
    dirs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir() and (d / "run_meta.json").exists()], key=lambda d: d.name, reverse=True)
    return dirs[0] if dirs else None


@mcp.tool()
def list_runs(limit: int = 20) -> dict[str, Any]:
    """列出历史仿真运行列表（按时间倒序）。"""
    out = []
    for p in sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()], key=lambda d: d.name, reverse=True)[:limit] if RUNS_DIR.exists() else []:
        meta_p = p / "run_meta.json"
        meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
        out.append({"run_id": p.name, "state": meta.get("state"), "started_at": meta.get("started_at"), "duration": meta.get("duration")})
    return {"ok": True, "runs": out}


@mcp.tool()
def analyze_simulation_results(run_id: str = "") -> dict[str, Any]:
    """分析仿真结果，返回行程时间、等待时间、时间损失、平均速度、完成率、 teleport 数及最拥堵路段。
    run_id 为空时分析最近一次运行。
    """
    run_dir = _find_run_dir(run_id)
    if run_dir is None:
        return {"ok": False, "error": f"未找到仿真运行记录: {run_id or '(最新)'}"}
    m = build_run_metrics(run_dir)
    insights: list[str] = []
    if m["mean_waiting_time_s"] > 15:
        insights.append(f"平均等待时间 {m['mean_waiting_time_s']:.1f}s 偏高，存在信号配时或交叉口瓶颈问题。")
    if m["mean_time_loss_s"] > 30:
        insights.append(f"平均时间损失 {m['mean_time_loss_s']:.1f}s 较大，可优化绿波协调或调整信号配时。")
    if m["teleports"] > 0:
        insights.append(f"发生 {m['teleports']} 次车辆瞬移（teleport），说明部分路段严重拥堵或网格路口连接不合理。")
    if m["inserted_vehicles"] > 0 and m["completion_rate_pct"] < 30:
        insights.append(f"完成率仅 {m['completion_rate_pct']}%，若是提前停止属正常；若已跑完则存在严重通行能力不足。")
    if not insights:
        insights.append("整体运行指标处于合理区间，未出现明显大面积瘫痪或异常拥堵。")

    return {"ok": True, "run_dir": str(run_dir), **m, "insights": insights}


@mcp.tool()
def compare_simulation_runs(run_ids: list[str]) -> dict[str, Any]:
    """对比多次仿真的关键指标差异。run_ids 为要对比的 run_id 列表（2 个或以上）。"""
    rows: list[dict[str, Any]] = []
    for rid in run_ids:
        d = _find_run_dir(rid)
        if d is None:
            continue
        m = build_run_metrics(d)
        rows.append({
            "run_id": m["run_id"],
            "inserted": m["inserted_vehicles"],
            "completed": m["completed_trips"],
            "mean_duration_s": m["mean_duration_s"],
            "mean_waiting_time_s": m["mean_waiting_time_s"],
            "mean_time_loss_s": m["mean_time_loss_s"],
            "mean_speed_kmh": m["mean_travel_speed_kmh"],
            "teleports": m["teleports"],
        })
    if len(rows) < 2:
        return {"ok": False, "error": "对比至少需要 2 个有效的 run_id", "found": rows}
    return {"ok": True, "count": len(rows), "comparison": rows}


if __name__ == "__main__":
    logger.info("结果分析 MCP 服务启动 (stdio)")
    mcp.run(transport="stdio")
