# 详细使用与开发指南

本文档收纳 SUMO 交通智能体平台的详细规则、配置说明、MCP 工具清单与排障指南。快速上手指南请返回 [README.md](../README.md)。

---

## 目录

- [1. 六步流水线详细说明](#1-六步流水线详细说明)
- [2. 路网清洗与修正规则](#2-路网清洗与修正规则)
- [3. 红绿灯与配时规则](#3-红绿灯与配时规则)
- [4. 实时画布与路况染色](#4-实时画布与路况染色)
- [5. 大模型对话与 OD 分配逻辑](#5-大模型对话与-od-分配逻辑)
- [6. 配置说明与隐私恢复](#6-配置说明与隐私恢复)
- [7. MCP 工具与模块清单](#7-mcp-工具与模块清单)
- [8. 常见问题排查](#8-常见问题排查)

---

## 1. 六步流水线详细说明

### 第 1 步：截图获取路网
- **地图框选与定位**：Leaflet 地图默认使用 WGS84 无偏移的 OSM 德国镜像瓦片（`tile.openstreetmap.de`，支持跨域 Canvas 截图），也可切换 OSM 备用镜像、ArcGIS 卫星影像或高德瓦片（高德有 GCJ-02 偏移，仅供参考）。
- **地名搜索（无需大模型）**：支持坐标正则解析（`lat,lon` 或 `lon,lat` 自动识别）、内置常用城市/地标离线词典、Photon 地理编码（自动城市分词偏置，排除境外同名汉字地）与 Overpass 精确名称兜底。
- **导入动作**：点击「截图并导入 SUMO」会：
  1. 先停止后台正在运行或暂停的旧仿真，清空旧的 OD、画布车辆、KPI 和进度条；
  2. 将选框范围合成 PNG 截图保存到本地 `data/screenshots/`；
  3. 按经纬度 bbox 从 Overpass 下载 `.osm`（仅下载道路与转向关系；建筑另存 `buildings.osm` 供画布显示，不影响 `netconvert`），用本地 `netconvert` 转为 `.net.xml`。
- **本地 .osm 上传**：也支持上传在 openstreetmap.org 手动导出的 `.osm` 文件直接转换。
- **区域范围确认**：当你说一个地名但范围不明确时，智能体只回地图画出蓝色虚线参考框让你确认，不会擅自下载或替换路网。

### 第 2 步：修改和编辑路网
- **手动编辑**：点击「开启路段点选」后在画布上点选路段（橙色高亮，可多选），执行删除选中路段或修改选中路段限速；也可「创建新路段」在画布上点两个位置画线新建道路（靠近路口自动吸附到路口节点）。所有手动修改通过 `netconvert` 合并后保留原有红绿灯与连接关系。
- **版本历史与撤销**：每次手动编辑或「一键清洗修正」前都会生成只读快照，写入当前工作文件 `current_edited.net.xml`。支持「撤销」「重做」以及下拉列表跳转到任意历史版本。编辑刷新时保留当前缩放与中心视野，不跳动。
- **一键清洗修正 / 大模型修正**：详细规则见下文「路网清洗与修正规则」。特殊情况（如删除特定等级道路、调整某些支路保留策略）可直接在智能体对话框提出。

### 第 3 步：确认 OD 点
- **手动点选**：「开启选起点」「开启选终点」和「关闭点选」三个独立开关按钮。在路网画布上点击任意道路即可吸附并添加/取消起点或终点（非小客车默认道路也会给出提示，绝不静默无反应）。
- **列表管理**：起点和终点分别逐条完整列出所有已选点，每条带「删除」按钮和独立数量配置（每点发车数，0 表示均摊）。点击列表某一行，会在路网上居中高亮定位该点。
- **大模型均衡分配 OD**：由大模型自行决策（系统不使用本地启发式均衡算法），均衡结果直接写入起点/终点列表并在画布标出。

### 第 4 步：车辆配置
- **车型与配比**：小汽车、公交车、货车、电动车四类独立数量输入，提供「纯小汽车」「客货混」「高峰公交」「含电动车」快捷配比。
- **发车参数**：发车时长（秒）、发车方式（均匀发车 / 随机到达 / 前段高峰）、随机种子。
- **高级参数**：可折叠展开修改各车型的时速（km/h）、车长（m）和加速度（m/s²）。路线通过 `duarouter` 计算（开启 `--weights.random-factor` 实现多路径分散，不挤在单一路径上）。

### 第 5 步：信号灯配置
- **位置来源与增删**：默认只使用 OSM 原始路口信号灯。点击「添加红绿灯」在画布路口点选添加（自动吸附有车流通行的路口，自动跳过断头路并校验是否真的生成了灯控连接），也可点击灯列表删除某个灯。
- **相位编辑**：查看/编辑各相位灯色串与秒数，支持相位增删、快捷预设（绿灯 ×1.5、绿灯 ×0.7、均分 90 秒、恢复原始）以及全选批量套用。
- **热更新与默认保存**：
  - 「立即热更新配时」：通过 TraCI 线程安全队列在工作线程执行 `setProgramLogic`，运行中或暂停中都立即生效，无需重启。
  - 「保存默认配时」：写成独立的 `programID`（如 `custom_tls`）的 additional 文件，避免与 `.net.xml` 原有 `programID` 冲突；下次「生成车流并启动」会自动校验并加载。

### 第 6 步：启动仿真与产物
- **控制项**：点击「生成车流并启动仿真」一键算路并后台启动 SUMO。支持暂停/继续/停止。
- **实时倍速**：使用 `1x / 2x / 5x / 10x / 全速` 快捷按钮或倍速接口，运行中切换立即热生效（后台按约 40ms 现实时间动态批量步进，前端 60fps 插值平滑播放）。
- **仿真结果与产物**：点击「查看仿真结果与产物」打开弹窗，查看运行历史、核心 KPI（完成率、平均行程/等待/损失时间、平均车速、teleport 等）、时序曲线、车辆明细，并直接下载 `tripinfo.xml`、`edgedata.xml`、`scenario.sumocfg` 等产物。点击「让大模型分析最近一次结果」会调用结果分析 MCP 给出诊断建议。

---

## 2. 路网清洗与修正规则

平台中「不删路直接导入」「一键清洗修正」「大模型修正」三者的规则如下：

| 规则项 | 第 1 步直接导入 | 第 2 步一键清洗修正 | 第 2 步大模型修正 |
| --- | --- | --- | --- |
| 基础数据来源 | 原始下载的 `map.osm` | 原始下载的 `map.osm`（非手改后文件） | 原始下载的 `map.osm` |
| 道路 way 保留 | 全量保留（含 footway/service） | **只保留机动车道**（见下） | 默认只保留机动车道，也可按用户对话定制 |
| `service` 支路 | 保留并放行小车 | 保留并放行小车 | 保留并放行小车 |
| 残缺 way / 坏节点引用 | 不处理 | 删除有效节点 < 2 的残缺 way | 同左 |
| 缺失车道数补全 | 不补 | 按道路等级补（见下表） | 同左 |
| 缺失限速补全 | 不补 | 按道路等级补（见下表） | 同左 |
| 破损转向关系 | 不处理 | 引用已删道路的 relation 整条剔除 | 同左 |
| 孤立路段 | 不主动删除 | `netconvert --remove-edges.isolated` 剔除 | 同左 |
| 信号灯 | 仅剥除人行横道信号标签，保留路口灯 | 同左 | 同左 |
| 是否进版本撤销链 | 全新初始化版本链 | 写入当前版本链（可撤销） | 输出新路网文件并自动切换 |

**「一键清洗修正（只保留机动车道）」具体参数**
- 排除的 highway 类型：`footway`、`cycleway`、`path`、`pedestrian`、`steps`、`track`、`bridleway`、`corridor`、`construction`。
- 保留 `service`：园区、校园、小区内可通行机动车的内部道路保留，并在自定义类型表 `car_osm.typ.xml` 中设为 `disallow` 仅排除轨道/船舶等（允许小客车 `passenger`），1 车道、默认限速约 30 km/h。
- 非机动车映射表不开启步行道小车放行（`include_footways=False`）。

**缺失标签补全默认值**

| 道路等级 highway | 补全车道数 lanes | 补全限速 maxspeed (km/h) |
| --- | --- | --- |
| motorway | 3 | 100 |
| trunk | 3 | 80 |
| primary | 3 | 60 |
| secondary | 2 | 50 |
| tertiary | 2 | 40 |
| unclassified | 2 | 40 |
| residential | 1 | 30 |
| service | 1 | 20 |
| living_street | 1 | 10 |
| footway / pedestrian（若手动保留） | 1 | 15 |

> 补全规则只针对未显式设置 `lanes` / `maxspeed` 标签的道路，不会覆盖 OSM 里已有的值。

---

## 3. 红绿灯与配时规则

- **只用 OSM 原有灯**：`netconvert` 不开启 `--tls.guess`，不自动猜测新灯；同时剥离 `crossing=traffic_signals`（未同时标 `highway=traffic_signals`）的标签，避免人行横道信号灯被当作机动车红绿灯放进路网。
- **避免重复 programID 冲突**：SUMO 不允许 additional 文件中出现与 `.net.xml` 完全相同的 `(id, programID)`（否则报 `Another logic ... exists` 直接退出）。平台保存配时时会自动使用独立 `programID`（如 `custom_tls`）并让 SUMO 激活它。
- **加载前自动清洗兜底**：每次启动仿真合并附加文件时，会校验配时文件中的灯是否存在于当前路网、相位 `state` 长度是否与 link 数一致（增删路段后自动补齐 `'r'` 或截断）、是否有重复 `programID`，并自动修复旧格式文件，避免 SUMO 启动崩溃。
- **当 SUMO 启动即退出**：前端错误信息会自动带出 `sumo_process.log` 中的真实 `Error:` 原因，方便定位。

---

## 4. 实时画布与路况染色

- **路网绘制**：中近距离绘制真实铺装路面、路口多边形与内部连接车道；缩小时自动切换为道路中心线骨架模式，避免近邻道路糊成一片。左下角比例尺实时显示当前比例。
- **建筑物叠加**：左上角「建筑物：关/开」按钮开启后，浅蓝色半透明建筑轮廓绘制在道路下层。若早期下载的地图本地没有 `buildings.osm`，第一次开启会自动从 Overpass 补拉该区域建筑数据。
  - 注：建筑轮廓多少取决于 OpenStreetMap 原始数据中该区域带 `building` 标签的数量，部分郊区/校园 OSM 本身建筑标注较少。
- **宏观路况染色与车辆圆点颜色**：
  - 按 **「车辆实际车速 / 该车道限速」的比值** 判定，而不是固定绝对车速，因此低限速校内道路正常跑满限速时也会显示为绿色畅通。
  - **绿色**：车速达到限速的 58% 及以上（畅通）。
  - **黄色**：车速为限速的 25% ~ 58%（缓行）。
  - **红色**：车速低于限速的 25%（拥堵/停滞）。
  - 道路染色可在第 6 步操作板的「宏观路况染色」按钮开启或关闭。
- **选中联动**：点击画布上的 OD 标记点跳回第 3 步并高亮定位；点击信号灯图标跳到第 5 步并选中该灯。第 2 步开启路段点选、第 5 步加灯点选等模式均由操作板按钮控制，画布上不弹浮动提示条。

---

## 5. 大模型对话与 OD 分配逻辑

### 大模型均衡分配 OD
- 点击「大模型均衡分配 OD」（或在对话里要求均衡分配）会走 `agent.plan_balanced_od` 专用快速通道：
  1. 后端预取路网代表性候选路段（含道路等级、中心经纬度、是否边界入口、能否做终点）并连同经纬度范围一次性提供给模型；
  2. 只挂载 `map.apply_od_plan` 一个工具让模型直接决策提交（避免通用多工具循环浪费轮数或超时），若模型只输出 JSON 文本也会自动解析兜底写入；
  3. `apply_od_plan` 自动去重、剔除起终点重合路段、通过邻接图 BFS 剔除完全无法到达所选终点的孤立起点，返回完整坐标供前端填入列表并标注。
- **区域/学校 OD**：对话中说「给 XX 学校添加 OD 点」时：
  1. 大模型调用 `get_area_od_candidates`，后端先用 Photon 地理编码拿中心点，再向 Overpass 批量查询校园面要素（`amenity=university|college`）的真实多边形边界框；
  2. 若该校在当前已导入路网范围内（通常自动匹配当前地图所在校区，并列出同名其他校区供提示），则在范围内筛出候选路段并传 `scope_bbox` 提交 `apply_od_plan`（后端兜底剔除任何落在范围外的点），支持「追加」模式合并旧点；
  3. 若目标校区不在当前路网内，**不会自动下载替换路网**，而是回第 1 步地图画出该校区真实范围蓝框，由你确认后点击「截图并导入 SUMO」，导入后回复「继续」即可自动补 OD。

### 本地规则模式（未配置 API Key）
未填 API Key 时，常规指令仍直接通过 MCP 执行：如「下载路网 116.39,39.90,116.40,39.91」「生成 200 辆车」「启动仿真 时长 300 秒 5 倍速」「暂停 / 继续 / 停止」「查看结果」等。「大模型均衡分配 OD」与「大模型修正」必须由大模型完成，需先填 Key。

---

## 6. 配置说明与隐私恢复

### 配置在哪里改
所有配置都在网页右上角 **「设置」** 中完成：
1. **大模型配置**：任意 OpenAI 兼容接口（DeepSeek、通义千问 DashScope 兼容模式、Kimi、OpenAI、本地 Ollama 等）。填 `base_url`、`api_key`、`model` 后可点测试连接。客户端已兼容带回传 `reasoning_content` 的思考模型。
2. **SUMO 配置**：默认 `runtime/sumo`，可改为本机已安装的 SUMO 目录（`sumo_home` 或 `binary_dir`）。
3. **智能体配置**：系统提示词、默认车辆数/时长/倍速、最大工具调用轮数、本地规则兜底开关。
4. **MCP 配置与管理**：三个 MCP 的命令、参数、启停、单独热重启、手动调用调试工具（自动填充参数模板）、查看调用记录与日志。

### 文件位置与隐私
- 网页保存的配置写入项目本地 `config/app_config.json`。该文件已被 `.gitignore` 排除，**不会被 Git 提交或推送到 GitHub**。
- 仓库中的 `config/app_config.example.json` 是完整的脱敏结构参考（`api_key` 为空、路径相对）。

### 换电脑 / 重新 clone 后如何快速配回
- **网页填写**：直接启动平台在「设置」里填入原来的 `base_url`、`api_key`、`model` 和 SUMO 路径保存即可。
- **手动写文件**：复制 `config/app_config.example.json` 为 `config/app_config.json` 后填入自己的 `api_key` 和路径。
- **本地私密备份恢复**：平时把 `config/app_config.json` 复制一份保存在项目目录之外的安全位置（如云盘、U 盘）。换机恢复时只把备份中的 `llm` 段和 `sumo` 相对路径/默认参数合并进新环境自动生成的 `app_config.json`（MCP 绝对路径保持新环境自动生成的值，不要直接照搬旧电脑的盘符路径）。程序自带的 `backend/config/settings.py` 在 `app_config.json` 缺失时会自动初始化默认配置。

---

## 7. MCP 工具与模块清单

### 地图 MCP（`mcp_servers/map_server.py`）
- OSM 获取与转换：`download_osm_by_bbox`、`search_place`、`preview_place_extent`、`osm_to_net`、`get_building_polygons`、`get_network_geometry`
- 体检与清洗：`inspect_osm_quality`、`fix_and_rebuild_osm`
- 路网分析与选点：`get_network_analysis`、`pick_point_on_network`
- 路线与场景生成：`generate_routes`（支持 `origins` / `destinations` / `type_counts` / `extra_vtype_params` / `depart_mode` 等参数）
- 手动编辑与版本历史：`edit_network_manually`、`create_road_segment`、`get_network_edit_history`、`change_network_version`
- 红绿灯：`update_network_tls`、`save_tls_program_file`
- OD 智能规划：`get_od_candidates`、`get_area_od_candidates`、`apply_od_plan`

### 仿真 MCP（`mcp_servers/sumo_server.py`）
`start_simulation`、`get_simulation_status`、`control_simulation`（pause/resume/stop/speed/set_speed）、`list_simulation_runs`、`get_simulation_result`、`get_runtime_traffic_lights`、`update_traffic_light_phases`、`set_traffic_light_manual_state`。
- 内置 sidecar 监听 `127.0.0.1:18762`，提供 HTTP `/status`、`/control`、`/tls` 与 WebSocket `/ws` 实时帧推送，主后端再通过 `/ws/sim` 转发给浏览器。

### 结果分析 MCP（`mcp_servers/analysis_server.py`）
`list_runs`、`analyze_simulation_results`、`compare_simulation_runs`（基于 `result_utils.py` 容错解析截断或未写完的 XML 产物）。

### 开发排查注意事项
- **MCP SDK 版本**：固定使用 `mcp<2`（1.x 的 `FastMCP`）。不要升级到 `mcp>=2`（接口已改为 `MCPServer`）。
- **子进程环境隔离**：项目故意不把 `runtime/sumo/bin` 注入 `PATH`，避免 SUMO 目录下的 `libexpat.dll`、`bz2.dll` 等污染 Python 子进程引发静默失败。外部 `netconvert` / `duarouter` 子进程统一 `stdin=DEVNULL` 防句柄继承挂起，并通过 `subproc_runner.py` 兜底处理个别环境下原生程序静默退出（`rc=5`）的问题。
- **SUMO 与 TraCI 进程**：使用 `traci.start(..., label=..., doSwitch=False)` 隔离连接标签，所有 TraCI 操作只在仿真工作线程内执行（红绿灯热修改通过队列 `_tls_queue` 传递），杜绝多线程跨连接串扰。

---

## 8. 常见问题排查

- **点击启动脚本报错找不到 Python**：确认已在项目根目录创建虚拟环境 `.venv` 并用 `.venv` 里的 pip 安装 `requirements.txt`。
- **端口 8000 已被占用**：`start.bat` 检测到 8000 已在监听时会直接打开浏览器。如需重启后端，先结束占用的进程再启动。
- **新改动没生效**：修改了后端或 `mcp_servers/` 代码需重启 `uvicorn` 主进程（会重新拉起 MCP 子进程）；只改前端页面资源刷新浏览器即可（服务端自动给 JS/CSS 注入文件修改时间版本号防浏览器缓存）。
- **Overpass 下载失败或超时**：Overpass 公开服务器偶发繁忙，可换时间重试，或去 openstreetmap.org 手动导出 `.osm` 后使用「上传 .osm 导入」。
- **仿真提前停止**：仿真由 TraCI 控制，除非达到设定时长、手动点击停止、重新导入路网，或引用的附加文件导致 SUMO 退出，否则不会自动中断。可在本地 `data/runs/<run_id>/sumo_process.log` 与 `data/logs/mcp_sumo.log` 查看完整记录。
- **日志位置**：各 MCP 日志位于 `data/logs/mcp_<name>.log`（业务）与 `mcp_<name>.stderr.log`（标准错误）；单次转换日志位于 `data/maps/<目录>/netconvert.log`。
