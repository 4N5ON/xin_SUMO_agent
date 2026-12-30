"""交通智能体核心：LLM 工具调用循环 + 本地规则兜底模式（所有执行均通过 MCP 工具）。"""
from __future__ import annotations

import json
import re
from typing import Any

from backend.config.settings import get_config
from backend.core.llm_client import llm_client
from backend.core.mcp_manager import mcp_manager
from backend.state import get_state


def _fmt_num(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def _compact_for_llm(obj: Any, max_chars: int = 24000) -> str:
    s = json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))
    if len(s) > max_chars:
        return s[:max_chars] + f"...(截断，共{len(s)}字符)"
    return s


# 真正会产生/修改路网文件的工具；其余查询/写入 OD 工具返回的 net_path 只是“作用目标”，不代表路网被改动
_NET_PRODUCING_TOOLS = {
    "osm_to_net", "fix_and_rebuild_osm", "edit_network_manually",
    "update_network_tls", "create_road_segment", "change_network_version",
    "create_demo_network",
}


class TrafficAgent:
    async def plan_balanced_od(self, net_path: str = "") -> dict[str, Any]:
        """「大模型均衡分配 OD」专用快速通道：后端预取候选路段，模型直接做分配决策并调用 apply_od_plan。"""
        steps: list[dict[str, Any]] = []
        cfg = get_config()
        if not cfg["llm"].get("api_key"):
            return {
                "ok": False, "mode": "none",
                "reply": "尚未配置大模型 API Key。请点击右上角「设置 → 大模型配置」填入 API Key 并保存后再试。",
                "steps": steps,
            }
        net_path = net_path or get_state().get("last_net_path") or ""
        if not net_path:
            return {"ok": False, "reply": "当前还没有已导入的路网，请先在第 1 步导入路网。", "steps": steps}

        cand_res = await mcp_manager.call_tool_async("map", "get_od_candidates", {"net_path": net_path, "limit": 64})
        steps.append({
            "tool": "map.get_od_candidates",
            "arguments": {"net_path": net_path, "limit": 64},
            "ok": bool(cand_res.get("ok")),
            "summary": f"候选路段 {len(cand_res.get('candidates') or [])} 条" if cand_res.get("ok") else cand_res.get("error", "获取失败"),
        })
        if not cand_res.get("ok") or not cand_res.get("candidates"):
            return {"ok": False, "reply": f"获取候选路段失败：{cand_res.get('error') or '候选为空'}", "steps": steps}

        apply_schema = [
            t for t in mcp_manager.get_tools_schema(only_servers=["map"])
            if t.get("function", {}).get("name") == "map__apply_od_plan"
        ]
        compact_cands = json.dumps(cand_res["candidates"], ensure_ascii=False, separators=(",", ":"))
        sys_prompt = (
            "你是交通 OD 分配专家。系统需要你根据候选路段清单直接规划一组均衡的 OD 方案。\n"
            "要求：\n"
            "1. 起点约 8~12 个：优先选 kind=boundary 的边界入口或主干道，在经纬度/空间上覆盖东西南北不同方向，避免扎堆在同一片小区域；\n"
            "2. 终点约 8~12 个：优先选 can_be_dest=true 或道路等级较高的内部路段，同样分散在不同方位；\n"
            "3. 起点集合与终点集合的 edge_id 严禁重合；只能使用下方候选清单里原样给出的 edge_id，不得编造；\n"
            "4. 直接调用一次 map__apply_od_plan 提交 net_path、origin_edge_ids、dest_edge_ids 和 rationale（简短中文理由），不要再调用其他查询工具。若收到参数错误提示，修正 edge_id 后重新调用一次即可。"
        )
        user_prompt = (
            f"net_path = {net_path}\n"
            f"经纬度范围 lon_range={cand_res.get('lon_range')}，lat_range={cand_res.get('lat_range')}\n"
            f"候选路段列表（共 {len(cand_res['candidates'])} 条，字段：edge_id/kind/type/len_m/lon/lat/can_be_dest）：\n"
            f"{compact_cands}\n\n请现在直接调用 map__apply_od_plan 提交你的均衡 OD 方案。"
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ]

        od_plan: dict[str, Any] | None = None
        reply = ""
        try:
            for _ in range(4):
                msg = await llm_client.chat(messages, tools=apply_schema if apply_schema else None)
                tool_calls = getattr(msg, "tool_calls", None)
                if tool_calls:
                    assistant_item: dict[str, Any] = {
                        "role": "assistant",
                        "content": msg.content or "",
                        "tool_calls": [
                            {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                            for tc in tool_calls
                        ],
                    }
                    rc = getattr(msg, "reasoning_content", None)
                    if rc:
                        assistant_item["reasoning_content"] = rc
                    messages.append(assistant_item)

                    for tc in tool_calls:
                        tname = tc.function.name
                        try:
                            args = json.loads(tc.function.arguments or "{}")
                        except Exception:
                            args = {}
                        if not isinstance(args.get("origin_edge_ids"), list) and isinstance(args.get("origins"), list):
                            args["origin_edge_ids"] = args.pop("origins")
                        if not isinstance(args.get("dest_edge_ids"), list) and isinstance(args.get("destinations"), list):
                            args["dest_edge_ids"] = args.pop("destinations")
                        args["net_path"] = net_path
                        result = await mcp_manager.call_tool_async("map", "apply_od_plan", args)
                        ok = bool(result.get("ok")) and bool((result.get("od_plan") or {}).get("origin_ids"))
                        steps.append({
                            "tool": "map.apply_od_plan",
                            "arguments": args,
                            "ok": ok,
                            "summary": result.get("summary") if ok else result.get("error", "方案校验未通过"),
                            "od_plan": result.get("od_plan") if ok else None,
                        })
                        if ok:
                            od_plan = result["od_plan"]
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": _compact_for_llm({
                                "ok": result.get("ok"),
                                "error": result.get("error"),
                                "origin_count": result.get("origin_count"),
                                "destination_count": result.get("destination_count"),
                                "summary": result.get("summary"),
                                "dropped_unreachable_origins": (result.get("od_plan") or {}).get("dropped_unreachable_origins"),
                            }, 3000),
                        })
                    if od_plan:
                        reply = msg.content or (od_plan.get("rationale") or "已完成均衡 OD 分配。")
                        break
                    continue

                # 模型未走工具调用而直接输出文本：尝试提取其中的 JSON 数组兜底写入
                text_out = msg.content or ""
                reply = text_out
                m = re.search(r"\{[\s\S]*\}", text_out)
                if m:
                    try:
                        obj = json.loads(m.group(0))
                        o_ids = obj.get("origin_edge_ids") or obj.get("origins") or []
                        d_ids = obj.get("dest_edge_ids") or obj.get("destinations") or []
                        o_ids = [x.get("edge_id") if isinstance(x, dict) else x for x in o_ids]
                        d_ids = [x.get("edge_id") if isinstance(x, dict) else x for x in d_ids]
                        if o_ids and d_ids:
                            result = await mcp_manager.call_tool_async("map", "apply_od_plan", {
                                "net_path": net_path, "origin_edge_ids": o_ids, "dest_edge_ids": d_ids, "rationale": text_out[:200],
                            })
                            if result.get("ok") and (result.get("od_plan") or {}).get("origin_ids"):
                                od_plan = result["od_plan"]
                                steps.append({"tool": "map.apply_od_plan", "arguments": "由文本解析补交", "ok": True, "summary": result.get("summary"), "od_plan": od_plan})
                                break
                    except Exception:
                        pass

                # 提示模型必须提交方案
                messages.append({"role": "assistant", "content": text_out or "（无文本）"})
                messages.append({"role": "user", "content": "请立即调用 map__apply_od_plan 工具提交 origin_edge_ids 与 dest_edge_ids（各 8~12 个候选列表中真实存在的 edge_id），不要只输出文字。"})

            if od_plan:
                if not reply or reply.startswith("（"):
                    reply = od_plan.get("rationale") or "已完成均衡 OD 分配。"
                n_o, n_d = len(od_plan.get("origin_ids") or []), len(od_plan.get("destination_ids") or [])
                reply = f"已完成大模型均衡分配：**{n_o} 个起点、{n_d} 个终点**（已填入左侧已选列表并标在路网上）。\n\n{reply}"
                return {"ok": True, "mode": "llm", "reply": reply, "steps": steps, "od_plan": od_plan}

            return {
                "ok": False, "mode": "llm",
                "reply": f"大模型未能在限定轮次内提交有效的 OD 方案。{('最后回复：' + reply[:200]) if reply else ''}可再点击一次重试，或在对话框说明想要的起终点数量。",
                "steps": steps,
            }
        except Exception as exc:
            llm_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            return {
                "ok": False, "mode": "llm", "llm_error": llm_error,
                "reply": f"大模型均衡分配请求失败：{llm_error}\n\n请检查「设置 → 大模型配置」中的接口地址、模型名与 API Key 是否正确（或稍后重试）。",
                "steps": steps,
            }

    async def chat(self, user_message: str, history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        cfg = get_config()
        steps: list[dict[str, Any]] = []
        llm_error = ""

        # 均衡分配 OD 走专用快速通道，避免通用多工具循环超轮/超时
        if "【大模型均衡分配 OD】" in user_message or "均衡分配" in user_message:
            m_np = re.search(r"net_path\s*=\s*([^\s，,；;]+)", user_message)
            np = m_np.group(1) if m_np else ""
            return await self.plan_balanced_od(np)

        if cfg["llm"].get("api_key"):
            try:
                reply = await self._run_llm_loop(user_message, history or [], steps, cfg)
                net_out = next((st.get("net_path") for st in reversed(steps) if st.get("net_path")), None)
                od_plan = next((st.get("od_plan") for st in reversed(steps) if st.get("od_plan")), None)
                map_focus = next((st.get("map_focus") for st in reversed(steps) if st.get("map_focus")), None)
                if od_plan:
                    try:
                        from backend.state import update_state
                        update_state(pending_od_place="")
                    except Exception:
                        pass
                return {"ok": True, "mode": "llm", "reply": reply, "steps": steps, "net_path": net_out, "net_changed": bool(net_out), "od_plan": od_plan, "map_focus": map_focus}
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {str(exc)[:300]}"

        if cfg["agent"].get("fallback_rules_enabled", True):
            # 已配置 Key 但大模型调用异常时，只对明确的本地控制类指令做兜底；普通询问不输出命令模板/提示词清单
            cmd_like = any(k in user_message for k in ("启动仿真", "开始仿真", "暂停", "继续", "恢复", "停止", "下载路网", "生成", "修正", "修复", "查看结果", "运行演示", "状态"))
            if llm_error and not cmd_like:
                short_err = llm_error.split("\n")[0][:120]
                return {
                    "ok": False, "mode": "llm_error", "llm_error": llm_error, "steps": steps,
                    "reply": f"抱歉，刚才请求大模型时出了点问题（{short_err}）。\n\n你可以稍后再发一次；如果连续出现，点右上角 **设置** 检查一下模型接口地址、模型名或 API Key 是否正常。",
                }
            res = await self._run_rules(user_message)
            note = "（大模型暂时未连通，已用本地快捷指令处理）\n\n" if llm_error else ""
            res["reply"] = note + res["reply"]
            res["mode"] = "rule"
            res["llm_error"] = llm_error
            return res

        return {
            "ok": False,
            "mode": "none",
            "reply": f"大模型暂时无法连接（{llm_error or '未配置 API Key'}），请在右上角「设置」中检查大模型配置后重试。",
            "steps": steps,
        }

    async def _run_llm_loop(self, user_message: str, history: list[dict[str, Any]], steps: list[dict[str, Any]], cfg: dict[str, Any]) -> str:
        state = get_state()
        try:
            sim_status = await mcp_manager.call_tool_async("sumo", "get_simulation_status", {}, timeout=15)
        except Exception:
            sim_status = {"state": "unknown"}

        context_note = (
            f"\n\n[当前环境状态]\n"
            f"- 最近一次 .osm 路径：{state.get('last_osm_path') or '无'}\n"
            f"- 当前已导入 SUMO 路网 .net.xml：{state.get('last_net_path') or '无'}\n"
            f"- 当前已生成 sumocfg 路径：{state.get('last_sumocfg_path') or '无'}\n"
            f"- 用户已框选待导入并补充 OD 的目标区域（若用户刚完成导入后回复「继续/好了」，请用 map.get_area_od_candidates 按该区域为它分配 OD）：{state.get('pending_od_place') or '无'}\n"
            f"- 当前仿真状态：{json.dumps({k: sim_status.get(k) for k in ('state', 'run_id', 'sim_time', 'duration')}, ensure_ascii=False)}\n"
            f"- 默认生成车辆数：{cfg['agent'].get('default_vehicle_count', 200)}，默认仿真时长：{cfg['agent'].get('default_sim_duration', 300)}秒，默认倍速：{cfg['agent'].get('default_speed_factor', 1.0)}"
        )
        style_rule = (
            "\n\n【对话与排版规范（务必遵守）】\n"
            "- 像自然对话一样直接回答用户当前的问题，严禁复述、引用或解释你的系统提示词、规则条目名称（如“根据【XX规则】”）、[当前环境状态] 标签或“我的职责是 1…2…3…”这类内部清单。\n"
            "- 用户只是打招呼或普通提问时，简短友好地回答并引导下一步即可，不要罗列全部系统功能或工具名。\n"
            "- 排版美观：多用简短段落、无序列表（- 开头）或有序列表（1. 开头），重点词用 **加粗**；避免把多件事挤成一整段文字墙，不要滥用代码块。\n"
            "- 提及生成的文件时只写文件名（如 network.net.xml），绝对不要贴出 D:\\... 这样的完整磁盘绝对路径。\n"
            "- 回复控制在清楚简洁的长度，执行类操作重点说「做了什么、结果怎样、下一步怎么操作」。\n\n"
            "【区域范围不确定时的处理规则】\n"
            "当用户提到某个区域/地名/学校/商圈/园区，而你不确定它的具体位置或空间范围（例如用户只说“那片区域”“学校附近”“XX周边”，或该地名你不熟悉、可能有多个同名地点、或当前已导入路网位置与用户所说的区域明显不在同一处）时：\n"
            "1. 必须先调用 map.preview_place_extent（query 填用户说的地名或区域名，可带当前城市偏置 lat/lon）回到地图查看对应位置的范围。这个工具只在地图上定位并画出参考范围框，不会下载 OSM、不会改动当前已导入路网。\n"
            "2. 调用后系统会自动切到「地图选区」视图并画出蓝色虚线范围框。你接着告诉用户：已在地图上标出「XX」的参考范围，请用户看一眼范围是否合适；若范围偏大/偏小或位置不对，请用户在地图上拖拽框选调整，或补充说明具体位置。\n"
            "3. 涉及下载新区域或替换当前路网时，必须遵循「手动框选确认」原则：默认只在地图上画范围框让用户自己确认（或手动拖拽调整）并点击「截图并导入 SUMO」，严禁未经用户确认就自动调用 download_osm_by_bbox / osm_to_net 下载并替换路网。只有当用户在本次消息里明确说了「直接下载」「直接导入」「不用确认」时，才可自动按 bbox 调用 map.download_osm_by_bbox 下载并转换。\n\n"
            "【按指定学校/区域添加 OD 点的规则】\n"
            "当用户说「给 XX 添加 OD 点 / 在 XX 区域分配起终点 / 给 XX 校区加 OD」（例如「给广东技术师范大学添加 OD 点」）时：\n"
            "1. 必须先用 map.get_area_od_candidates（place_name=用户说的地名，net_path=当前已导入路网 .net.xml 路径）查出该学校的真实地理范围（含各校区真实边界 bbox）与该范围内的候选路段。不要拿全网边界的泛化候选冒充该校范围。\n"
            "2. 若返回 in_current_net=True（当前路网已覆盖该学校/校区，以 target_name 为准）：由你根据 candidates 里的 role（gate_or_ring 近边界入口适合起点、inside_main 校内主支路、footway 校内步道）、lon/lat 位置分布亲自挑选覆盖东西南北不同区域的起点（约 8~10 个）与终点（约 8~10 个，与起点不重合），调用 map.apply_od_plan 提交，并传入 scope_bbox=返回的 target_bbox 确保点都落在该区域范围内。如果用户用了「再添加/追加/补充」等词，apply_od_plan 传 append=True，否则 append=False。\n"
            "   - 若返回里 other_campuses 还有其他校区，回复时用一句话温和说明「本次按当前地图所在的 XX 校区范围（约 WxH km）添加了 OD，如需其他校区可直接告诉我校区名」，不要啰嗦。\n"
            "3. 若返回 in_current_net=False（目标学校/校区不在当前已导入路网内）：不要用当前旧路网别处路段充数，也不要自动下载或替换路网！系统会自动切回第 1 步「地图选区」并把该校区真实范围的蓝框画好（你无需再调 preview_place_extent）。你只需用 2~3 句简短中文告诉用户：识别到用户说的目标校区（target_name）不在当前路网上，已在左侧地图上框出它的真实范围，请用户看一眼蓝框（不合适可在地图上拖拽调整），确认后点「截图并导入 SUMO」导入该区域；导入完成后回复「继续」，你会自动为该校区补上 OD。若 other_campuses 有多个相距很远的同名校区且无法判断用户指哪个，先问清用户指哪个校区再框选。"
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": cfg["agent"]["system_prompt"] + context_note + style_rule}
        ]
        for item in history[-12:]:
            role = item.get("role")
            content = item.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content:
                messages.append({"role": role, "content": content})
        messages.append({"role": "user", "content": user_message})

        tools = mcp_manager.get_tools_schema()
        max_rounds = int(cfg["agent"].get("max_tool_rounds", 12))

        for _ in range(max_rounds):
            msg = await llm_client.chat(messages, tools=tools if tools else None)
            tool_calls = getattr(msg, "tool_calls", None)
            if not tool_calls:
                return msg.content or "（模型未返回文本内容）"

            assistant_item: dict[str, Any] = {
                "role": "assistant",
                "content": msg.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in tool_calls
                ],
            }
            rc = getattr(msg, "reasoning_content", None)
            if rc:
                assistant_item["reasoning_content"] = rc
            messages.append(assistant_item)
            for tc in tool_calls:
                name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except Exception:
                    args = {}
                server_key, _, tool_name = name.partition("__")
                if not tool_name:
                    server_key, tool_name = "map", name
                result = await mcp_manager.call_tool_async(server_key, tool_name, args)
                produced_net = result.get("net_path") if (result.get("ok") and tool_name in _NET_PRODUCING_TOOLS) else None
                if produced_net:
                    try:
                        from backend.state import update_state
                        update_state(last_net_path=produced_net, last_sumocfg_path="", last_route_path="")
                    except Exception:
                        pass
                map_focus = None
                if tool_name == "preview_place_extent" and result.get("ok") and result.get("bbox"):
                    map_focus = {"bbox": result["bbox"], "place_name": result.get("place_name") or args.get("query", "")}
                elif tool_name == "get_area_od_candidates" and result.get("ok") and not result.get("in_current_net") and result.get("target_bbox"):
                    # 目标校区不在当前路网：直接回地图框出该校区真实范围，交由用户确认框选并手动导入
                    map_focus = {"bbox": result["target_bbox"], "place_name": result.get("target_name") or args.get("place_name", "")}
                    try:
                        from backend.state import update_state
                        update_state(pending_od_place=str(result.get("target_name") or args.get("place_name") or ""))
                    except Exception:
                        pass
                steps.append({
                    "tool": f"{server_key}.{tool_name}",
                    "arguments": args,
                    "ok": result.get("ok", True),
                    "summary": result.get("summary") or result.get("net_path") or result.get("route_path") or result.get("run_id") or result.get("error") or "执行完成",
                    "net_path": produced_net,
                    "od_plan": result.get("od_plan") if (result.get("ok") and isinstance(result.get("od_plan"), dict)) else None,
                    "map_focus": map_focus,
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": _compact_for_llm(result, 30000 if tool_name == "get_od_candidates" else 24000),
                })

        od_plan = next((st.get("od_plan") for st in reversed(steps) if st.get("od_plan")), None)
        if od_plan:
            return f"已提交 OD 方案（起点 {len(od_plan.get('origin_ids', []))} 个、终点 {len(od_plan.get('destination_ids', []))} 个）并写入列表。"
        return "已达到最大工具调用轮数上限，尚未完成全部工具步骤。请把任务分小步告诉我（例如先只要求均衡分配 OD，再单独要求生成车辆）。"

    # ---------------- 本地规则模式（无 Key 也能真实调用 MCP 跑通全流程） ----------------
    async def _record_step(self, steps: list[dict[str, Any]], label: str, coro) -> dict[str, Any]:
        r = await coro
        steps.append({
            "tool": label,
            "arguments": "",
            "ok": bool(r.get("ok", True)),
            "summary": r.get("net_path") or r.get("sumocfg_path") or r.get("run_id") or r.get("error") or "完成",
        })
        return r

    @staticmethod
    def _extract_params(text: str) -> tuple[int | None, float | None, float | None]:
        vc = None
        dur = None
        spd = None
        m = re.search(r"(\d+)\s*(?:辆|车)", text)
        if m:
            vc = int(m.group(1))
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s\b)", text)
        if m:
            dur = float(m.group(1))
        m = re.search(r"(\d+(?:\.\d+)?)\s*(?:倍速|倍\b)", text)
        if m:
            spd = float(m.group(1))
        return vc, dur, spd

    async def _ensure_net_and_routes(self, steps: list[dict[str, Any]], vc: int | None = None, dur: float | None = None, force_demo: bool = False) -> dict[str, Any] | None:
        cfg = get_config()["agent"]
        vc = vc or int(cfg.get("default_vehicle_count", 200))
        dur = dur or float(cfg.get("default_sim_duration", 300))
        state = get_state()
        net_path = "" if force_demo else state.get("last_net_path", "")

        if not net_path:
            demo = await self._record_step(steps, "map.create_demo_network", mcp_manager.call_tool_async("map", "create_demo_network", {"name": "auto_demo"}))
            if not demo.get("ok"):
                return demo
            net_path = demo["net_path"]
        else:
            demo = {"ok": True, "net_path": net_path, "reused": True}

        routes = await self._record_step(
            steps,
            "map.generate_routes",
            mcp_manager.call_tool_async("map", "generate_routes", {"net_path": net_path, "vehicle_count": vc, "end": dur}),
        )
        if not routes.get("ok"):
            return routes
        from backend.state import update_state
        update_state(last_net_path=net_path, last_sumocfg_path=routes.get("sumocfg_path", ""), last_route_path=routes.get("route_path", ""))
        routes["net_path"] = net_path
        routes["demo_info"] = demo
        return routes

    async def _run_rules(self, text: str) -> dict[str, Any]:
        steps: list[dict[str, Any]] = []
        if "【大模型均衡分配 OD】" in text or "均衡分配" in text:
            return {
                "ok": True,
                "mode": "rule",
                "reply": "均衡分配 OD 已改为由**大模型**根据路网拓扑与道路分布来分析决策（旧的本地启发式均衡已移除）。\n\n当前还没有配置可用的大模型 API Key（或刚才调用失败），请点击右上角 **「设置 → 大模型配置」** 填入 API Key 并保存后再点击「大模型均衡分配 OD」。",
                "steps": steps,
            }
        if "【调用大模型添加红绿灯】" in text:
            return {
                "ok": True,
                "mode": "rule",
                "reply": "「调用大模型添加红绿灯」需要大模型来规划路口位置。\n\n当前还没有配置大模型 API Key，请点击右上角 **「设置 → 大模型配置」** 填入 API Key 并保存（支持 DeepSeek、通义千问、Kimi、本地 Ollama 等），配置好后再次点击该按钮，或直接在对话框告诉我「帮我在主要路口加几个红绿灯」。\n\n补充说明：目前路网默认只保留 OSM 文件里原有的路口信号灯，不再自动猜设。",
                "steps": steps,
            }
        cfg = get_config()["agent"]
        vc, dur, spd = self._extract_params(text)

        # 1. 演示全流程
        if any(k in text for k in ("演示", "demo", "示例路网")) and any(k in text for k in ("跑", "运行", "启动", "仿真", "演示")):
            dur = dur or float(cfg.get("default_sim_duration", 300))
            r = await self._ensure_net_and_routes(steps, vc, dur, force_demo=True)
            if not r or not r.get("ok"):
                return {"ok": False, "reply": f"准备演示场景失败：{r.get('error') if r else '未知'}", "steps": steps}
            sim = await self._record_step(steps, "sumo.start_simulation", mcp_manager.call_tool_async("sumo", "start_simulation", {
                "sumocfg_path": r["sumocfg_path"],
                "duration": dur,
                "speed_factor": spd if spd is not None else 1.0,
            }))
            if not sim.get("ok"):
                return {"ok": False, "reply": f"路线已生成，但启动仿真失败：{sim.get('error')}", "steps": steps}
            return {
                "ok": True,
                "reply": f"已生成离线演示网格路网并启动仿真！\n\n- 运行编号：`{sim['run_id']}`\n- 仿真时长：{_fmt_num(dur)} 秒\n- 运行车辆数：{vc or cfg.get('default_vehicle_count')} 辆\n\n实时仿真画布正在播放车辆运行，跑完后点击顶部「仿真结果」查看指标。",
                "steps": steps,
                "net_path": r.get("net_path"),
            }

        # 2. 地图 / 下载 / bbox
        if any(k in text for k in ("下载路网", "下载osm", "下载 osm", "拉取路网", "osm转")) or re.search(r"\d+\.\d+\s*[,，]\s*\d+\.\d+\s*[,，]\s*\d+\.\d+\s*[,，]\s*\d+\.\d+", text):
            nums = [float(x) for x in re.findall(r"\d+\.\d+", text)][:4]
            if len(nums) == 4:
                dl = await self._record_step(steps, "map.download_osm_by_bbox", mcp_manager.call_tool_async("map", "download_osm_by_bbox", {
                    "min_lon": nums[0], "min_lat": nums[1], "max_lon": nums[2], "max_lat": nums[3],
                }))
                if not dl.get("ok"):
                    return {"ok": False, "reply": f"下载 .osm 失败：{dl.get('error')}\n\n{json.dumps(dl.get('details', []), ensure_ascii=False)}", "steps": steps}
                conv = await self._record_step(steps, "map.osm_to_net", mcp_manager.call_tool_async("map", "osm_to_net", {"osm_path": dl["osm_path"]}))
                if not conv.get("ok"):
                    return {"ok": False, "reply": f".osm 转 SUMO 失败：{conv.get('error')}，日志：{conv.get('log_file')}", "steps": steps}
                from backend.state import update_state
                update_state(last_osm_path=dl["osm_path"], last_net_path=conv["net_path"], last_map_dir=dl["map_dir"], last_bbox=[nums[0], nums[1], nums[2], nums[3]])
                return {
                    "ok": True,
                    "reply": f"已从 Overpass 下载 .osm 并导入为 SUMO 路网！\n\n- `.osm`：`{dl['osm_path']}`\n- `.net.xml`：`{conv['net_path']}`\n- 路段数：{conv.get('edge_count')}，车道数：{conv.get('lane_count')}\n\n可直接发送「生成200辆车并启动仿真」。",
                    "steps": steps,
                    "net_path": conv["net_path"],
                }

        # 3. 控制类
        if "暂停" in text:
            r = await self._record_step(steps, "sumo.control_simulation", mcp_manager.call_tool_async("sumo", "control_simulation", {"action": "pause"}))
            return {"ok": r.get("ok", False), "reply": "已发送暂停指令。" if r.get("ok") else f"暂停失败：{r.get('error')}", "steps": steps}
        if any(k in text for k in ("继续", "恢复")):
            r = await self._record_step(steps, "sumo.control_simulation", mcp_manager.call_tool_async("sumo", "control_simulation", {"action": "resume"}))
            return {"ok": r.get("ok", False), "reply": "已继续仿真。" if r.get("ok") else f"恢复失败：{r.get('error')}", "steps": steps}
        if "停止" in text:
            r = await self._record_step(steps, "sumo.control_simulation", mcp_manager.call_tool_async("sumo", "control_simulation", {"action": "stop"}))
            return {"ok": r.get("ok", False), "reply": "已发送停止指令，SUMO 正在保存结果文件。", "steps": steps}

        # 4. 启动仿真（可带生成车流）
        if any(k in text for k in ("启动仿真", "开始仿真", "运行仿真", "开始跑", "跑仿真")) or ("生成" in text and ("并" in text or "启动" in text)):
            state = get_state()
            sumocfg = state.get("last_sumocfg_path", "")
            if (vc or dur) and state.get("last_net_path"):
                r = await self._ensure_net_and_routes(steps, vc, dur)
                sumocfg = r.get("sumocfg_path", "") if r else ""
            elif not sumocfg:
                r = await self._ensure_net_and_routes(steps, vc, dur)
                if not r or not r.get("ok"):
                    return {"ok": False, "reply": f"生成车流失败：{r.get('error') if r else ''}", "steps": steps}
                sumocfg = r["sumocfg_path"]
            sim = await self._record_step(steps, "sumo.start_simulation", mcp_manager.call_tool_async("sumo", "start_simulation", {
                "sumocfg_path": sumocfg,
                "duration": dur or float(cfg.get("default_sim_duration", 300)),
                "speed_factor": spd if spd is not None else float(cfg.get("default_speed_factor", 1.0)),
            }))
            if not sim.get("ok"):
                return {"ok": False, "reply": f"启动失败：{sim.get('error')}", "steps": steps}
            return {
                "ok": True,
                "reply": f"仿真已启动！运行编号 `{sim['run_id']}`，请到实时仿真画布查看车辆运行。",
                "steps": steps,
                "net_path": get_state().get("last_net_path", ""),
            }

        # 5. 生成车流（不启动）
        # 本地规则扩展：修正 OSM、查看推荐出发点
        if any(k in text for k in ("修正", "修复", "清洗", "优化路网")):
            st = get_state()
            osm_p = st.get("last_osm_path", "")
            if not osm_p:
                return {"ok": False, "reply": "当前没有原始 .osm 文件路径（演示网格路网无需修正）。请先在左侧地图「截图并导入 SUMO」或上传 .osm。", "steps": steps}
            r = await self._record_step(steps, "map.fix_and_rebuild_osm", mcp_manager.call_tool_async("map", "fix_and_rebuild_osm", {"osm_path": osm_p}, timeout=240))
            if not r.get("ok"):
                return {"ok": False, "reply": f"OSM 修正失败：{r.get('error')}", "steps": steps}
            from backend.state import update_state
            update_state(last_osm_path=osm_p, last_net_path=r["net_path"], last_map_dir=r["map_dir"], last_sumocfg_path="", last_route_path="")
            rep = r.get("repair_summary", {})
            return {
                "ok": True,
                "net_path": r["net_path"],
                "reply": f"已完成 OSM 智能修正并重建 SUMO 路网（当前路网已更新）！\n\n- 过滤非机动/低质道路：{rep.get('removed_ways')} 条\n- 补全缺失车道数：{rep.get('filled_lanes')} 条，补全限速：{rep.get('filled_maxspeed')} 条\n- 清理破损转向关系：{rep.get('removed_relations')} 个\n- 修正后小客车可通行路段：{r.get('passenger_edge_count')} 条，连通率：{r.get('connectivity_pct')}%，孤立片段：{r.get('isolated_edge_count')} 个\n- 识别到候选出发点 {r.get('candidate_count')} 个、红绿灯 {r.get('tls_count')} 处\n\n请切到左栏「出发点与车辆」页签在地图上点选出发点。",
                "steps": steps,
            }

        if any(k in text for k in ("出发点", "起点推荐", "在哪里发车")):
            st = get_state()
            if not st.get("last_net_path"):
                return {"ok": True, "reply": "请先在地图页导入路网或加载离线演示路网，我再为你分析候选出发点。", "steps": steps}
            r = await self._record_step(steps, "map.get_network_analysis", mcp_manager.call_tool_async("map", "get_network_analysis", {"net_path": st["last_net_path"]}))
            if not r.get("ok"):
                return {"ok": False, "reply": f"分析路网失败：{r.get('error')}", "steps": steps}
            cands = r.get("candidates", [])[:10]
            lines = [f"已分析当前路网：小客车可通行路段 {r.get('passenger_edge_count')} 条，连通率 {r.get('connectivity_pct')}%，红绿灯 {r.get('tls_count')} 处。",
                     f"共识别 {r.get('candidate_total')} 个候选出发点（已在地图和画布上标为圆点），前 {len(cands)} 个推荐如下："]
            for i, c in enumerate(cands, 1):
                lines.append(f"- #{i} {c['kind_label']}：路段 `{c['edge_id']}`（{c['lane_count']} 车道，长 {c['length_m']}m，限速 {c['speed_kmh']}km/h）")
            lines.append("\n也可直接在左栏开启「任意位置点选放车」，在地图上点击想要发车的位置。")
            return {"ok": True, "reply": "\n".join(lines), "steps": steps}

        if any(k in text for k in ("车流", "路线", "车辆", "生成车")) and "结果" not in text:
            r = await self._ensure_net_and_routes(steps, vc, dur)
            if not r or not r.get("ok"):
                return {"ok": False, "reply": f"生成车流失败：{r.get('error') if r else ''}", "steps": steps}
            from backend.state import update_state
            update_state(last_sumocfg_path=r["sumocfg_path"], last_route_path=r["route_path"], last_net_path=r["net_path"])
            return {
                "ok": True,
                "reply": f"已按选中路网生成车流（使用 duarouter 精确算路）！\n\n- 生成车辆总数：{r['generated_vehicle_count']} 辆（需求 {r['requested_vehicle_count']}）\n- 涉及出发点：{r.get('unique_origins')} 个\n- 各车型分布：{json.dumps(r.get('type_counts_actual', {}), ensure_ascii=False)}\n- 路线文件：`{r['route_path']}`\n- 仿真配置：`{r['sumocfg_path']}`\n\n发送「启动仿真」即可开始运行，或在左侧「出发点与车辆」面板点按钮一键启动。",
                "steps": steps,
            }

        # 6. 结果分析
        if any(k in text for k in ("结果", "指标", "统计", "分析", "效果")):
            m_run = re.search(r"20\d{6}_\d{6}_[a-fA-F0-9]{4,8}", text)
            rid = m_run.group(0) if m_run else ""
            r = await self._record_step(steps, "analysis.analyze_simulation_results", mcp_manager.call_tool_async("analysis", "analyze_simulation_results", {"run_id": rid} if rid else {}))
            if not r.get("ok"):
                return {"ok": False, "reply": f"暂未查询到仿真结果：{r.get('error')}", "steps": steps}
            lines = [
                f"最近一次仿真结果（运行编号 `{r['run_id']}`）：",
                "",
                f"- 完成行程车辆数：{r['completed_trips']} / 发车 {r['inserted_vehicles']} 辆（完成率 {r['completion_rate_pct']}%）",
                f"- 平均行程时间：{r['mean_duration_s']} s",
                f"- 平均等待时间：{r['mean_waiting_time_s']} s",
                f"- 平均时间损失：{r['mean_time_loss_s']} s",
                f"- 平均行驶速度：{r['mean_travel_speed_kmh']} km/h",
                f"- 平均出行距离：{r['mean_trip_length_m']} m",
                f"- Teleport 次数：{r['teleports']}，碰撞：{r['collisions']}",
                "",
                "**诊断建议：**",
                *[f"- {i}" for i in r.get("insights", [])],
            ]
            return {
                "ok": True,
                "reply": "\n".join(lines),
                "steps": steps,
                "open_results_run_id": r["run_id"],
            }

        # 7. 状态
        if any(k in text for k in ("状态", "进度", "在哪")):
            r = await self._record_step(steps, "sumo.get_simulation_status", mcp_manager.call_tool_async("sumo", "get_simulation_status", {}))
            return {"ok": True, "reply": f"当前仿真状态：`{r.get('state')}`，仿真时间：{r.get('sim_time')}s / {r.get('duration')}s，在线车辆：{r.get('live_stats', {}).get('active', 0)} 辆。", "steps": steps}

        # 默认帮助
        st = get_state()
        net_tip = f"当前已就绪路网：`{st.get('last_net_path')}`" if st.get("last_net_path") else "当前还未导入路网，可在地图页框选导入、上传 .osm 或生成离线演示路网。"
        return {
            "ok": True,
            "reply": (
                f"{net_tip}\n\n"
                "你可以直接告诉我：**下载某地名或经纬度范围的路网**、**生成多少辆车并发多少秒**、**启动/暂停/停止仿真**、或 **查看仿真结果**。\n\n"
                "若想自由对话、均衡分配 OD 或智能分析优化，可在右上角「设置」中填入大模型 API Key。"
            ),
            "steps": steps,
        }


agent = TrafficAgent()
