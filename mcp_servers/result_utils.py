"""仿真结果解析公共模块：供仿真 MCP、后端与结果分析 MCP 共同调用。
所有 XML 解析均容错处理（文件被中断写入不完整时返回已解析部分，不抛异常）。
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Iterator


def _f(el: ET.Element, key: str, default: float = 0.0) -> float:
    try:
        return float(el.get(key, default))
    except (TypeError, ValueError):
        return default


def _iter_tags(path: Path, tag: str) -> Iterator[ET.Element]:
    path = Path(path)
    if not path.exists():
        return
    try:
        for _, el in ET.iterparse(path, events=("end",)):
            if el.tag == tag:
                try:
                    yield el
                finally:
                    el.clear()
    except Exception:
        return


def _parse_xml_root(path: Path) -> ET.Element | None:
    try:
        return ET.parse(path).getroot()
    except Exception:
        return None


def parse_tripinfo(path: Path, max_samples: int = 120) -> dict[str, Any]:
    out: dict[str, Any] = {
        "completed_trips": 0,
        "mean_duration_s": 0.0,
        "mean_waiting_time_s": 0.0,
        "mean_time_loss_s": 0.0,
        "mean_travel_speed_kmh": 0.0,
        "mean_depart_delay_s": 0.0,
        "mean_trip_length_m": 0.0,
        "samples": [],
    }
    n = 0
    sum_dur = sum_wait = sum_loss = sum_len = sum_delay = 0.0
    samples: list[dict[str, Any]] = []
    for el in _iter_tags(path, "tripinfo"):
        dur = _f(el, "duration")
        wait = _f(el, "waitingTime")
        loss = _f(el, "timeLoss")
        length = _f(el, "length", _f(el, "routeLength"))
        delay = _f(el, "departDelay")
        n += 1
        sum_dur += dur
        sum_wait += wait
        sum_loss += loss
        sum_len += length
        sum_delay += delay
        if len(samples) < max_samples:
            samples.append({
                "id": el.get("id"),
                "depart": round(_f(el, "depart"), 2),
                "arrival": round(_f(el, "arrival"), 2),
                "duration": round(dur, 2),
                "waiting": round(wait, 2),
                "time_loss": round(loss, 2),
                "length_m": round(length, 1),
            })
    if n:
        out.update({
            "completed_trips": n,
            "mean_duration_s": round(sum_dur / n, 2),
            "mean_waiting_time_s": round(sum_wait / n, 2),
            "mean_time_loss_s": round(sum_loss / n, 2),
            "mean_travel_speed_kmh": round(sum_len / sum_dur * 3.6, 2) if sum_dur > 0 else 0.0,
            "mean_depart_delay_s": round(sum_delay / n, 2),
            "mean_trip_length_m": round(sum_len / n, 1),
            "samples": samples,
        })
    return out


def parse_summary_series(path: Path) -> list[dict[str, Any]]:
    series: list[dict[str, Any]] = []
    for el in _iter_tags(path, "step"):
        series.append({
            "t": round(_f(el, "time"), 2),
            "running": int(_f(el, "running")),
            "arrived": int(_f(el, "arrived", _f(el, "ended"))),
            "ended": int(_f(el, "ended")),
            "waiting": int(_f(el, "waiting")),
            "mean_speed": round(_f(el, "meanSpeed", 0), 2),
            "mean_time_loss": round(_f(el, "meanTimeLoss", 0), 2),
            "mean_travel_time": round(_f(el, "meanTravelTime", 0), 2),
            "teleports": int(_f(el, "teleports", 0)),
        })
    return series


def _is_num(v: str) -> bool:
    try:
        float(v)
        return True
    except Exception:
        return False


def parse_statistics(path: Path) -> dict[str, Any]:
    stats: dict[str, Any] = {}
    root = _parse_xml_root(path)
    if root is None:
        return stats
    for tag in ("vehicles", "teleports", "safety", "vehicleTripStatistics"):
        el = root.find(tag)
        if el is not None:
            stats[tag] = {k: round(float(v), 3) if _is_num(v) else v for k, v in el.attrib.items()}
    return stats


def parse_edgedata(path: Path, top_n: int = 10) -> list[dict[str, Any]]:
    root = _parse_xml_root(path)
    if root is None:
        return []
    intervals = root.findall("interval")
    edges: list[dict[str, Any]] = []
    for iv in intervals[-1:]:
        for e in iv.findall("edge"):
            if e.get("function") == "internal":
                continue
            sampled = _f(e, "sampledSeconds")
            entered = _f(e, "entered")
            if sampled < 30 and entered < 3:
                continue
            edges.append({
                "edge_id": e.get("id"),
                "sampled_seconds": round(sampled, 1),
                "traveltime": round(_f(e, "traveltime"), 2),
                "waiting_time": round(_f(e, "waitingTime"), 2),
                "time_loss": round(_f(e, "timeLoss", _f(e, "waitingTime")), 2),
                "speed_kmh": round(_f(e, "speed") * 3.6, 2) if e.get("speed") else 0.0,
                "entered": int(entered),
            })
    edges.sort(key=lambda x: x["time_loss"], reverse=True)
    return edges[:top_n]


def build_run_metrics(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    meta_path = run_dir / "run_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    trip = parse_tripinfo(run_dir / "tripinfo.xml")
    series = parse_summary_series(run_dir / "summary.xml")
    if not series:
        sp = run_dir / "series.json"
        if sp.exists():
            try:
                series = json.loads(sp.read_text(encoding="utf-8"))
            except Exception:
                series = []
    stats = parse_statistics(run_dir / "statistics.xml")
    congested = parse_edgedata(run_dir / "edgedata.xml")

    veh = stats.get("vehicles", {})
    inserted = int(veh.get("inserted", 0))
    loaded = int(veh.get("loaded", 0))
    running = int(veh.get("running", 0))
    teleports = int(stats.get("teleports", {}).get("total", 0))
    safety = stats.get("safety", {})

    sim_time = meta.get("sim_time_final", meta.get("duration"))
    return {
        "run_id": meta.get("run_id", run_dir.name),
        "sim_time_reached": sim_time,
        "loaded_vehicles": loaded,
        "inserted_vehicles": inserted,
        "still_running_vehicles": running,
        **{k: trip[k] for k in trip if k != "samples"},
        "completion_rate_pct": round(trip["completed_trips"] / inserted * 100, 1) if inserted else 0.0,
        "teleports": teleports,
        "collisions": int(safety.get("collisions", 0)),
        "series_points": len(series),
        "top_congested_edges": congested,
        "files": {
            "tripinfo": str(run_dir / "tripinfo.xml") if (run_dir / "tripinfo.xml").exists() else "",
            "summary": str(run_dir / "summary.xml") if (run_dir / "summary.xml").exists() else "",
            "edgedata": str(run_dir / "edgedata.xml") if (run_dir / "edgedata.xml").exists() else "",
            "statistics": str(run_dir / "statistics.xml") if (run_dir / "statistics.xml").exists() else "",
        },
    }
