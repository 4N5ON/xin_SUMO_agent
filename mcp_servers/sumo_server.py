"""仿真 MCP 服务（独立进程）：
- 通过 MCP stdio 暴露工具：start_simulation / control_simulation / get_simulation_status / list_simulation_runs / get_simulation_result
- 内置轻量 HTTP + WebSocket sidecar（默认 http://127.0.0.1:18762）：
  供前端网页实时接收车辆位置帧、获取状态与控制仿真（暂停/继续/停止/倍速）。
  SUMO 由本进程用 TraCI 在独立后台线程驱动，与主 Web 后端解耦。
"""
from __future__ import annotations

import asyncio
import json
import queue
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import traci
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from mcp.server.fastmcp import FastMCP
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import DATA_DIR, get_sumo_binary, setup_logger  # noqa: E402
from result_utils import build_run_metrics  # noqa: E402

logger = setup_logger("mcp_sumo")
mcp = FastMCP("sumo-sim-mcp")

RUNS_DIR = DATA_DIR / "runs"
SIDECAR_PORT = 18762


class SimManager:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.state = "idle"  # idle | running | paused | finished | stopped | error
        self.run_id = ""
        self.run_dir: Path | None = None
        self.cfg_path = ""
        self.net_path = ""
        self.route_path = ""
        self.duration = 300.0
        self.step_length = 1.0
        self.speed_factor = 1.0  # <=0 表示全速（不实时限速）
        self.sim_time = 0.0
        self.error = ""
        self.started_at = 0.0
        self.ended_at = 0.0
        self._pause_flag = threading.Event()
        self._stop_flag = threading.Event()
        self._thread: threading.Thread | None = None
        self.latest_frame: dict[str, Any] = {"type": "frame", "state": "idle", "sim_time": 0, "vehicles": [], "stats": {}}
        self.frame_seq = 0
        self.series: list[dict[str, Any]] = []
        self.live_stats: dict[str, Any] = {}
        self._tls_queue: queue.Queue = queue.Queue()
        self.last_tls_states: dict[str, str] = {}

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "run_id": self.run_id,
                "run_dir": str(self.run_dir) if self.run_dir else "",
                "cfg_path": self.cfg_path,
                "net_path": self.net_path,
                "duration": self.duration,
                "step_length": self.step_length,
                "speed_factor": self.speed_factor,
                "sim_time": round(self.sim_time, 2),
                "progress_pct": round(min(100.0, self.sim_time / self.duration * 100), 1) if self.duration else 0.0,
                "error": self.error,
                "live_stats": self.live_stats,
            }

    def _resolve_cfg_inputs(self, cfg_path: Path) -> tuple[str, str, float | None, float | None]:
        """从 sumocfg 中解析 net-file、route-files、begin、end（支持相对路径）。"""
        root = ET.parse(cfg_path).getroot()
        base = cfg_path.resolve().parent

        def _resolve_val(sec: str, tag: str) -> str:
            el = root.find(f"./{sec}/{tag}")
            if el is None:
                return ""
            val = el.get("value", "").strip()
            if not val:
                return ""
            first = val.split(",")[0].strip()
            p = Path(first)
            return str(p if p.is_absolute() else (base / p).resolve())

        net_p = _resolve_val("input", "net-file")
        rou_p = _resolve_val("input", "route-files")
        add_list: list[str] = []
        a_el = root.find("./input/additional-files")
        if a_el is not None and a_el.get("value"):
            for item in a_el.get("value").split(","):
                item = item.strip()
                if item:
                    p = Path(item)
                    add_list.append(str(p if p.is_absolute() else (base / p).resolve()))
        begin_v = None
        end_v = None
        b_el = root.find("./time/begin")
        e_el = root.find("./time/end")
        if b_el is not None and b_el.get("value"):
            begin_v = float(b_el.get("value"))
        if e_el is not None and e_el.get("value"):
            end_v = float(e_el.get("value"))
        return net_p, rou_p, begin_v, end_v, add_list

    def start(
        self,
        sumocfg_path: str = "",
        net_path: str = "",
        route_path: str = "",
        duration: float = 300.0,
        speed_factor: float = 1.0,
        step_length: float | None = None,
        additional_files: list[str] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self.state in ("running", "paused"):
                return {"ok": False, "error": f"已有仿真正在运行（run_id={self.run_id}），请先停止后再启动新仿真。"}

            net_resolved = net_path
            rou_resolved = route_path
            cfg_begin, cfg_end = None, None
            cfg_add_files: list[str] = []
            cfg_p: Path | None = Path(sumocfg_path) if sumocfg_path else None

            if cfg_p is not None:
                if not cfg_p.exists():
                    return {"ok": False, "error": f"sumocfg 文件不存在: {sumocfg_path}"}
                try:
                    n, r, cfg_begin, cfg_end, cfg_add_files = self._resolve_cfg_inputs(cfg_p)
                    net_resolved = net_resolved or n
                    rou_resolved = rou_resolved or r
                except Exception as exc:
                    return {"ok": False, "error": f"解析 sumocfg 失败: {exc}"}

            if not net_resolved or not Path(net_resolved).exists():
                return {"ok": False, "error": f"未找到有效路网 .net.xml：{net_resolved or '(空)'}"}
            if not rou_resolved or not Path(rou_resolved).exists():
                return {"ok": False, "error": f"未找到有效车流 .rou.xml：{rou_resolved or '(空)'}"}

            run_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
            run_dir = RUNS_DIR / run_id
            run_dir.mkdir(parents=True, exist_ok=True)

            step = float(step_length) if step_length else 1.0
            dur = float(duration)
            if (not sumocfg_path or dur <= 0) and cfg_end:
                dur = cfg_end
            self.step_length = step

            # 合并附加文件（红绿灯自定义配时等），去重且只保留存在的文件；对红绿灯配时文件做清洗兜底防止 SUMO 拒绝启动
            merged_add: list[str] = []
            try:
                import network_tools as _nt
            except Exception:
                _nt = None
            for f in (cfg_add_files + list(additional_files or [])):
                if f and Path(f).exists():
                    rp = str(Path(f).resolve())
                    if rp in merged_add:
                        continue
                    try:
                        with open(rp, encoding="utf-8", errors="ignore") as _fh:
                            head = _fh.read(4096)
                        if "<tlLogic" in head and _nt is not None:
                            clean = _nt.sanitize_tls_additional(str(net_resolved), rp)
                            if not clean:
                                logger.warning("附加的红绿灯配时文件无效已跳过：%s", rp)
                                continue
                            rp = clean
                    except Exception:
                        pass
                    merged_add.append(rp)
            add_xml = f'        <additional-files value="{",".join(Path(f).as_posix() for f in merged_add)}"/>\n' if merged_add else ""

            # 在 run 目录生成独立可复现的 sumocfg 及结果输出配置
            run_cfg = run_dir / "scenario.sumocfg"
            run_cfg.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<configuration>
    <input>
        <net-file value="{Path(net_resolved).resolve().as_posix()}"/>
        <route-files value="{Path(rou_resolved).resolve().as_posix()}"/>
{add_xml}    </input>
    <time>
        <begin value="0"/>
        <end value="{dur}"/>
    </time>
    <output>
        <tripinfo-output value="tripinfo.xml"/>
        <edgedata-output value="edgedata.xml"/>
    </output>
</configuration>
''', encoding="utf-8")

            meta = {
                "run_id": run_id,
                "state": "starting",
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "net_path": str(Path(net_resolved).resolve()),
                "route_path": str(Path(rou_resolved).resolve()),
                "source_cfg": str(cfg_p.resolve()) if cfg_p else "",
                "run_cfg": str(run_cfg.resolve()),
                "run_dir": str(run_dir.resolve()),
                "duration": dur,
                "step_length": step,
                "speed_factor": speed_factor,
            }
            (run_dir / "run_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

            self.run_id = run_id
            self.run_dir = run_dir
            self.cfg_path = str(run_cfg.resolve())
            self.net_path = str(Path(net_resolved).resolve())
            self.route_path = str(Path(rou_resolved).resolve())
            self.duration = dur
            self.speed_factor = speed_factor
            self.sim_time = 0.0
            self.state = "running"
            self.error = ""
            self.started_at = time.time()
            self.ended_at = 0.0
            self._pause_flag.clear()
            self._stop_flag.clear()
            self.series = []
            self.live_stats = {}
            self.latest_frame = {
                "type": "frame", "state": "running", "run_id": run_id,
                "sim_time": 0, "duration": dur, "vehicles": [], "stats": {"active": 0},
            }
            self.frame_seq += 1

            self._thread = threading.Thread(target=self._worker, name=f"sumo-{run_id}", daemon=True)
            self._thread.start()
            logger.info("仿真已启动 run_id=%s cfg=%s duration=%s", run_id, self.cfg_path, dur)
            return {
                "ok": True,
                "run_id": run_id,
                "state": self.state,
                "run_dir": str(run_dir.resolve()),
                "run_cfg": self.cfg_path,
                "duration": dur,
                "message": "仿真已在后台启动，网页「实时仿真」画面可实时观看车辆运行。",
            }

    def _worker(self) -> None:
        run_dir = self.run_dir
        label = f"sim_{self.run_id}"
        sumo_bin = get_sumo_binary("sumo")
        cmd = [
            sumo_bin,
            "-c", self.cfg_path,
            "--step-length", str(self.step_length),
            "--duration-log.statistics",
            "--statistic-output", "statistics.xml",
            "--summary-output", "summary.xml",
            "--xml-validation", "never",
            "--no-warnings", "true",
            "--no-step-log", "true",
        ]
        conn: traci.connection.Connection | None = None
        subscribed: set[str] = set()
        final_state = "finished"
        sumo_log_fh = open(run_dir / "sumo_process.log", "w", encoding="utf-8") if run_dir else None
        try:
            logger.info("TraCI 启动命令: %s", " ".join(cmd))
            traci.start(cmd, label=label, doSwitch=False, stdout=sumo_log_fh)
            conn = traci.connection.get(label)
            conn.simulationStep()  # 初始化第 0 步

            record_stride = max(1, int(round(1.0 / self.step_length)))
            last_wall = time.monotonic()
            step_idx = 0
            tls_sub_ok = False
            try:
                tls_ids = list(conn.trafficlight.getIDList())
                for tid in tls_ids:
                    try:
                        conn.trafficlight.subscribe(tid, [traci.constants.TL_RED_YELLOW_GREEN_STATE])
                    except Exception:
                        pass
                tls_sub_ok = True
            except Exception:
                tls_ids = []

            while conn.simulation.getTime() < self.duration:
                if self._stop_flag.is_set():
                    final_state = "stopped"
                    break
                # 暂停控制（暂停时也处理红绿灯热修改队列，方便暂停状态下调相位）
                while self._pause_flag.is_set() and not self._stop_flag.is_set():
                    with self._lock:
                        self.state = "paused"
                    self._drain_tls_queue(conn, tls_ids)
                    time.sleep(0.05)
                if self._stop_flag.is_set():
                    final_state = "stopped"
                    break
                with self._lock:
                    self.state = "running"

                loop_t0 = time.monotonic()
                # 读取最新倍速（支持运行中通过 speed/set_speed 热更新），高倍速时按每批约 40ms 现实时间批量推进仿真步
                sf = float(self.speed_factor)
                if sf <= 0:
                    batch = 25
                    target_wall = 0.0
                elif sf <= 1.0:
                    batch = 1
                    target_wall = self.step_length / sf
                else:
                    batch = max(1, min(60, int(round((0.04 * sf) / max(1e-6, self.step_length)))))
                    target_wall = (batch * self.step_length) / sf

                arrived_total = 0
                departed_total = 0
                teleports_step = 0
                for _b in range(batch):
                    if self._stop_flag.is_set():
                        break
                    while self._pause_flag.is_set() and not self._stop_flag.is_set():
                        with self._lock:
                            self.state = "paused"
                        self._drain_tls_queue(conn, tls_ids)
                        time.sleep(0.05)
                    if self._stop_flag.is_set():
                        break
                    self._drain_tls_queue(conn, tls_ids)
                    conn.simulationStep()
                    step_idx += 1
                    try:
                        arrived_total += int(conn.simulation.getArrivedNumber())
                        departed_total += int(conn.simulation.getDepartedNumber())
                        teleports_step += int(conn.simulation.getStartingTeleportNumber())
                    except Exception:
                        pass
                    if conn.simulation.getTime() >= self.duration:
                        break

                t = conn.simulation.getTime()
                ids = set(conn.vehicle.getIDList())
                new_ids = ids - subscribed
                gone_ids = subscribed - ids
                for vid in new_ids:
                    try:
                        conn.vehicle.subscribe(vid, [
                            traci.constants.VAR_POSITION,
                            traci.constants.VAR_ANGLE,
                            traci.constants.VAR_SPEED,
                            traci.constants.VAR_LANE_ID,
                            traci.constants.VAR_TYPE,
                        ])
                    except Exception:
                        pass
                for vid in gone_ids:
                    try:
                        conn.vehicle.unsubscribe(vid)
                    except Exception:
                        pass
                subscribed = ids

                res = conn.vehicle.getAllSubscriptionResults() or {}
                vehicles: list[dict[str, Any]] = []
                speed_sum = 0.0
                for vid in ids:
                    r = res.get(vid)
                    if not r:
                        continue
                    pos = r.get(traci.constants.VAR_POSITION, (0.0, 0.0))
                    spd = r.get(traci.constants.VAR_SPEED, 0.0)
                    ang = r.get(traci.constants.VAR_ANGLE, 0.0)
                    lane = r.get(traci.constants.VAR_LANE_ID, "")
                    speed_sum += spd
                    vehicles.append({
                        "id": vid,
                        "x": round(pos[0], 2),
                        "y": round(pos[1], 2),
                        "a": round(ang, 1),
                        "s": round(spd, 2),
                        "l": lane,
                        "t": r.get(traci.constants.VAR_TYPE, "car") or "car",
                    })

                tls_states: dict[str, str] = {}
                if tls_sub_ok:
                    try:
                        tsub = conn.trafficlight.getAllSubscriptionResults() or {}
                        for tid in tls_ids:
                            rv = tsub.get(tid)
                            if isinstance(rv, dict):
                                tls_states[tid] = str(rv.get(traci.constants.TL_RED_YELLOW_GREEN_STATE, ""))
                            elif isinstance(rv, str):
                                tls_states[tid] = rv
                    except Exception:
                        tls_sub_ok = False
                if not tls_sub_ok:
                    for tid in tls_ids:
                        try:
                            tls_states[tid] = conn.trafficlight.getRedYellowGreenState(tid)
                        except Exception:
                            pass

                stats = {
                    "active": len(vehicles),
                    "mean_speed_ms": round(speed_sum / len(vehicles), 2) if vehicles else 0.0,
                    "mean_speed_kmh": round(speed_sum / len(vehicles) * 3.6, 1) if vehicles else 0.0,
                    "step_arrived": arrived_total,
                    "departed_step": departed_total,
                    "teleports": teleports_step,
                }

                with self._lock:
                    self.sim_time = t
                    self.live_stats = stats
                    self.last_tls_states = tls_states
                    if self._stop_flag.is_set():
                        break

                if step_idx == 1 or not self.series or (t - self.series[-1]["t"]) >= 0.9:
                    with self._lock:
                        self.series.append({
                            "t": round(t, 2),
                            "running": stats["active"],
                            "mean_speed": stats["mean_speed_ms"],
                            "step_arrived": arrived_total,
                            "step_departed": departed_total,
                        })

                with self._lock:
                    self.latest_frame = {
                        "type": "frame",
                        "run_id": self.run_id,
                        "state": "running",
                        "sim_time": round(t, 2),
                        "duration": self.duration,
                        "progress_pct": round(min(100.0, t / self.duration * 100), 1),
                        "vehicles": vehicles,
                        "stats": stats,
                        "tls": tls_states,
                    }
                    self.frame_seq += 1

                # 实时倍速限速（仅在速度因子 > 0 时睡眠对齐）
                if sf > 0:
                    elapsed = time.monotonic() - loop_t0
                    if target_wall > elapsed:
                        time.sleep(min(0.5, target_wall - elapsed))
                last_wall = time.monotonic()

            try:
                self.sim_time = conn.simulation.getTime()
            except Exception:
                pass
        except Exception as exc:
            final_state = "error"
            base_err = f"{type(exc).__name__}: {exc}"
            # 若 SUMO 启动即退出，把 sumo_process.log 里的真实 Error 原因透出给用户（避免只看到看不懂的 Connection closed）
            detail = ""
            try:
                if sumo_log_fh is not None:
                    sumo_log_fh.flush()
                log_p = (run_dir / "sumo_process.log") if run_dir else None
                if log_p and log_p.exists():
                    tail = log_p.read_text(encoding="utf-8", errors="ignore")
                    lines = [ln.strip() for ln in tail.splitlines() if ln.strip()]
                    errs = [ln for ln in lines if "Error" in ln or "failed" in ln.lower()]
                    if errs:
                        detail = " | ".join(errs[:4])
                        if detail.startswith("Error:"):
                            detail = detail[6:].strip()
            except Exception:
                pass
            self.error = f"{detail}（{base_err}）" if detail else base_err
            logger.exception("仿真运行异常: %s", self.error)
        finally:
            if conn is not None:
                try:
                    conn.close(False)
                except Exception as close_exc:
                    logger.warning("关闭 TraCI 连接异常（可忽略）: %s", close_exc)
            if sumo_log_fh is not None:
                try:
                    sumo_log_fh.close()
                except Exception:
                    pass
            # 给 SUMO 一点时间落盘输出文件
            time.sleep(0.3)

            if run_dir is not None:
                (run_dir / "series.json").write_text(json.dumps(self.series, ensure_ascii=False), encoding="utf-8")
                meta_path = run_dir / "run_meta.json"
                meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
                meta.update({
                    "state": final_state,
                    "sim_time_final": round(self.sim_time, 2),
                    "ended_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "error": self.error,
                    "wall_duration_s": round(time.time() - self.started_at, 2),
                })
                meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
                try:
                    metrics = build_run_metrics(run_dir)
                    (run_dir / "results.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception as exc:
                    logger.warning("计算结果指标异常: %s", exc)

            with self._lock:
                self.state = final_state
                self.ended_at = time.time()
                frame = dict(self.latest_frame)
                frame["state"] = final_state
                frame["stats"] = dict(self.live_stats)
                self.latest_frame = frame
                self.frame_seq += 1
            logger.info("仿真结束 run_id=%s state=%s sim_time=%.2f", self.run_id, final_state, self.sim_time)

    # ---------------- TraCI 红绿灯安全热修改（全部在 TraCI 工作线程执行） ----------------
    def _drain_tls_queue(self, conn, tls_ids: list[str]) -> None:
        processed = False
        while True:
            try:
                fn, ev, box = self._tls_queue.get_nowait()
            except queue.Empty:
                break
            try:
                box["result"] = fn(conn)
            except Exception as exc:
                box["result"] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            ev.set()
            processed = True
        if processed:
            tls_states = dict(self.last_tls_states)
            for tid in tls_ids:
                try:
                    tls_states[tid] = conn.trafficlight.getRedYellowGreenState(tid)
                except Exception:
                    pass
            with self._lock:
                self.last_tls_states = tls_states
                frame = dict(self.latest_frame)
                frame["tls"] = tls_states
                frame["state"] = self.state
                frame["sim_time"] = round(self.sim_time, 2)
                self.latest_frame = frame
                self.frame_seq += 1

    def _exec_on_sim_thread(self, fn, timeout: float = 6.0) -> dict[str, Any]:
        if self.state not in ("running", "paused"):
            return {"ok": False, "error": f"当前没有正在运行/暂停的仿真（状态：{self.state}），红绿灯热修改仅在仿真进行中生效。可先保存配时文件供下次启动使用。"}
        ev = threading.Event()
        box: dict[str, Any] = {}
        self._tls_queue.put((fn, ev, box))
        if not ev.wait(timeout):
            return {"ok": False, "error": "红绿灯热修改请求超时（仿真线程可能正忙或 SUMO 计算较慢）"}
        return box.get("result", {"ok": False, "error": "空响应"})

    def tls_runtime_list(self) -> dict[str, Any]:
        def _do(conn):
            out = []
            for tid in conn.trafficlight.getIDList():
                try:
                    prog_id = conn.trafficlight.getProgram(tid)
                    logics = conn.trafficlight.getAllProgramLogics(tid)
                    active = next((l for l in logics if l.programID == prog_id), logics[0] if logics else None)
                    phases = [{"duration": round(float(p.duration), 2), "state": p.state} for p in active.phases] if active else []
                    out.append({
                        "id": tid,
                        "state": conn.trafficlight.getRedYellowGreenState(tid),
                        "phase_index": conn.trafficlight.getPhase(tid),
                        "phase_duration": round(float(conn.trafficlight.getPhaseDuration(tid)), 1),
                        "programID": prog_id,
                        "phases": phases,
                    })
                except Exception as exc:
                    out.append({"id": tid, "error": str(exc)})
            return {"ok": True, "lights": out}
        return self._exec_on_sim_thread(_do, timeout=10.0)

    def tls_update_phases(self, tls_id: str, phases: list[dict[str, Any]]) -> dict[str, Any]:
        def _do(conn):
            prog_id = conn.trafficlight.getProgram(tls_id)
            logics = conn.trafficlight.getAllProgramLogics(tls_id)
            active = next((l for l in logics if l.programID == prog_id), logics[0] if logics else None)
            ph_objs = [traci.trafficlight.Phase(duration=float(p.get("duration", 30)), state=str(p.get("state", ""))) for p in phases]
            if active is not None:
                active.phases = ph_objs
                logic = active
            else:
                logic = traci.trafficlight.Logic(programID=prog_id or "web_custom", type=1, currentPhaseIndex=0, phases=ph_objs)
            conn.trafficlight.setProgramLogic(tls_id, logic)
            conn.trafficlight.setProgram(tls_id, logic.programID)
            try:
                conn.trafficlight.setPhase(tls_id, 0)
            except Exception:
                pass
            return {"ok": True, "tls_id": tls_id, "state": conn.trafficlight.getRedYellowGreenState(tls_id), "programID": logic.programID, "phase_count": len(ph_objs)}
        return self._exec_on_sim_thread(_do, timeout=8.0)

    def tls_manual_state(self, tls_id: str, state_str: str) -> dict[str, Any]:
        def _do(conn):
            if state_str == "__auto__":
                # 恢复当前激活自动程序
                conn.trafficlight.setProgram(tls_id, conn.trafficlight.getProgram(tls_id))
            else:
                if len(state_str) != len(conn.trafficlight.getRedYellowGreenState(tls_id)) or any(ch not in "GgYyRruUoO" for ch in state_str):
                    return {"ok": False, "error": f"状态串 {state_str} 长度或字符不合法"}
                conn.trafficlight.setRedYellowGreenState(tls_id, state_str)
            return {"ok": True, "tls_id": tls_id, "state": conn.trafficlight.getRedYellowGreenState(tls_id)}
        return self._exec_on_sim_thread(_do, timeout=6.0)

    def control(self, action: str, value: float | None = None) -> dict[str, Any]:
        action = (action or "").lower()
        if action == "pause":
            if self.state != "running":
                return {"ok": False, "error": f"当前状态 {self.state} 不能暂停"}
            self._pause_flag.set()
            with self._lock:
                self.state = "paused"
            return {"ok": True, "state": "paused"}
        if action == "resume":
            if self.state != "paused":
                return {"ok": False, "error": f"当前状态 {self.state} 不是暂停状态"}
            self._pause_flag.clear()
            with self._lock:
                self.state = "running"
            return {"ok": True, "state": "running"}
        if action == "stop":
            logger.info("收到停止控制指令 run_id=%s state=%s sim_time=%.2f value=%s", self.run_id, self.state, self.sim_time, value)
            self._stop_flag.set()
            self._pause_flag.clear()
            return {"ok": True, "state": "stopping"}
        if action in ("speed", "set_speed"):
            v = float(value if value is not None else 1.0)
            self.speed_factor = v
            return {"ok": True, "speed_factor": self.speed_factor}
        if action == "status":
            return {"ok": True, **self.status()}
        return {"ok": False, "error": f"未知控制动作: {action}（支持 pause/resume/stop/speed/status）"}

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        if not RUNS_DIR.exists():
            return []
        dirs = sorted([d for d in RUNS_DIR.iterdir() if d.is_dir()], key=lambda d: d.name, reverse=True)
        items: list[dict[str, Any]] = []
        for d in dirs[:limit]:
            meta_p = d / "run_meta.json"
            meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.exists() else {}
            res_p = d / "results.json"
            res = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else {}
            items.append({
                "run_id": d.name,
                "state": meta.get("state", "unknown"),
                "started_at": meta.get("started_at", ""),
                "duration": meta.get("duration"),
                "sim_time_final": meta.get("sim_time_final"),
                "net_path": meta.get("net_path", ""),
                "completed_trips": res.get("completed_trips"),
                "mean_duration_s": res.get("mean_duration_s"),
                "mean_travel_speed_kmh": res.get("mean_travel_speed_kmh"),
                "inserted_vehicles": res.get("inserted_vehicles"),
            })
        return items

    def get_run_detail(self, run_id: str = "") -> dict[str, Any]:
        if not run_id:
            if self.run_id:
                run_id = self.run_id
            else:
                runs = self.list_runs(1)
                if not runs:
                    return {"ok": False, "error": "还没有任何仿真运行记录"}
                run_id = runs[0]["run_id"]
        d = RUNS_DIR / run_id
        if not d.exists():
            return {"ok": False, "error": f"运行记录不存在: {run_id}"}
        meta = json.loads((d / "run_meta.json").read_text(encoding="utf-8")) if (d / "run_meta.json").exists() else {}
        res_p = d / "results.json"
        results = json.loads(res_p.read_text(encoding="utf-8")) if res_p.exists() else build_run_metrics(d)
        series = self.series if (d.name == self.run_id and self.series) else (
            json.loads((d / "series.json").read_text(encoding="utf-8")) if (d / "series.json").exists() else []
        )
        trip_samples: list[dict[str, Any]] = []
        try:
            from result_utils import parse_tripinfo
            trip_samples = parse_tripinfo(d / "tripinfo.xml", max_samples=150)["samples"]
        except Exception:
            pass
        is_live = d.name == self.run_id and self.state in ("running", "paused")
        if is_live and isinstance(results, dict):
            active = int(self.live_stats.get("active", 0))
            est_inserted = max(int(results.get("inserted_vehicles", 0)), int(results.get("completed_trips", 0)) + active)
            results["inserted_vehicles"] = est_inserted
            if est_inserted:
                results["completion_rate_pct"] = round(results.get("completed_trips", 0) / est_inserted * 100, 1)
        if d.name == self.run_id:
            meta = dict(meta)
            meta["state"] = self.state
        return {
            "ok": True,
            "run_id": run_id,
            "meta": meta,
            "results": results,
            "series": series,
            "trip_samples": trip_samples,
            "is_live": is_live,
            "live": {
                "state": self.state,
                "sim_time": round(self.sim_time, 2),
                "stats": self.live_stats,
            } if d.name == self.run_id else None,
        }


manager = SimManager()

# ---------------- Sidecar HTTP / WS 服务 ----------------
app = FastAPI(title="SUMO Sim Sidecar")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.get("/health")
def health():
    return {"ok": True, "service": "sumo-sidecar", "port": SIDECAR_PORT}


@app.get("/status")
def status():
    return manager.status()


@app.post("/control")
def control(body: dict[str, Any]):
    action = body.get("action", "")
    value = body.get("value", body.get("speed_factor"))
    return manager.control(action, float(value) if value is not None else None)


@app.get("/runs")
def runs(limit: int = 30):
    return {"ok": True, "runs": manager.list_runs(limit)}


@app.get("/runs/{run_id}")
def run_detail(run_id: str):
    return manager.get_run_detail(run_id)


@app.get("/tls")
def tls_list():
    return manager.tls_runtime_list()


@app.post("/tls/update")
def tls_update(body: dict[str, Any]):
    return manager.tls_update_phases(body.get("tls_id", ""), body.get("phases") or [])


@app.post("/tls/manual")
def tls_manual(body: dict[str, Any]):
    return manager.tls_manual_state(body.get("tls_id", ""), body.get("state", ""))


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    last_seq = -1
    last_hb = time.time()
    try:
        while True:
            with manager._lock:
                seq = manager.frame_seq
                frame = manager.latest_frame
            if seq != last_seq:
                await ws.send_text(json.dumps(frame, ensure_ascii=False))
                last_seq = seq
                last_hb = time.time()
            elif time.time() - last_hb > 2.0:
                await ws.send_text(json.dumps({"type": "heartbeat", "status": manager.status()}, ensure_ascii=False))
                last_hb = time.time()
            await asyncio.sleep(0.05)
    except WebSocketDisconnect:
        return
    except Exception:
        return


def _start_sidecar() -> None:
    config = uvicorn.Config(app, host="127.0.0.1", port=SIDECAR_PORT, log_level="warning")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True, name="sumo-sidecar")
    t.start()
    logger.info("Sidecar HTTP/WS 服务已在 127.0.0.1:%d 启动", SIDECAR_PORT)


# ---------------- MCP 工具 ----------------

@mcp.tool()
def start_simulation(
    sumocfg_path: str = "",
    duration: float = 300,
    speed_factor: float = 1.0,
    step_length: float | None = None,
    net_path: str = "",
    route_path: str = "",
    additional_files: list[str] | None = None,
) -> dict[str, Any]:
    """启动 SUMO 仿真（后台异步执行，不阻塞对话；网页端通过 WebSocket 实时观看车辆位置与速度）。
    speed_factor=1 为 1 倍速，2 为 2 倍速，0 表示全速运行（尽快跑完）。
    可直接传 map.generate_routes 返回的 sumocfg_path；也可显式传 net_path 与 route_path。
    additional_files 可传地图 MCP save_tls_program_file 返回的附加配时文件路径以覆盖红绿灯默认配时。
    """
    return manager.start(
        sumocfg_path=sumocfg_path,
        net_path=net_path,
        route_path=route_path,
        duration=duration,
        speed_factor=speed_factor,
        step_length=step_length,
        additional_files=additional_files,
    )


@mcp.tool()
def get_runtime_traffic_lights() -> dict[str, Any]:
    """获取当前正在运行仿真中所有红绿灯的实时灯色状态与相位时长配置。"""
    return manager.tls_runtime_list()


@mcp.tool()
def update_traffic_light_phases(tls_id: str, phases: list[dict[str, Any]]) -> dict[str, Any]:
    """在运行中的仿真里实时热修改指定红绿灯的相位配时（如 [{'duration': 50, 'state': 'GrGr...'}, ...]），立即生效无需重启。"""
    return manager.tls_update_phases(tls_id, phases)


@mcp.tool()
def set_traffic_light_manual_state(tls_id: str, state_str: str) -> dict[str, Any]:
    """临时手动指定某红绿灯灯色状态串（例如全红可传全 R 串），传 '__auto__' 恢复自动信号程序。"""
    return manager.tls_manual_state(tls_id, state_str)


@mcp.tool()
def control_simulation(action: str, value: float | None = None) -> dict[str, Any]:
    """控制当前仿真：action 可选 pause(暂停)、resume(继续)、stop(停止)、speed(设置倍速，value 为倍速值，0 为全速)、status(查询状态)。"""
    return manager.control(action, value)


@mcp.tool()
def get_simulation_status() -> dict[str, Any]:
    """获取当前仿真状态、仿真时间进度、在线车辆数与平均速度。"""
    return manager.status()


@mcp.tool()
def list_simulation_runs(limit: int = 10) -> dict[str, Any]:
    """列出最近的仿真运行记录（含已完成与进行中的 run_id）。"""
    return {"ok": True, "runs": manager.list_runs(limit)}


@mcp.tool()
def get_simulation_result(run_id: str = "") -> dict[str, Any]:
    """获取指定 run_id（为空则最新一次）仿真的核心指标、时间序列与车辆样本。"""
    detail = manager.get_run_detail(run_id)
    if detail.get("ok"):
        detail.pop("trip_samples", None)
        if detail.get("series") and len(detail["series"]) > 200:
            detail["series"] = detail["series"][:: max(1, len(detail["series"]) // 200)]
    return detail


if __name__ == "__main__":
    _start_sidecar()
    logger.info("仿真 MCP 服务启动 (stdio)")
    mcp.run(transport="stdio")
