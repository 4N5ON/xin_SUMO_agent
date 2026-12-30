# 交通智能体 · SUMO 仿真平台

基于 **Eclipse SUMO（TraCI）+ MCP（Model Context Protocol）+ 大模型智能体** 的全网页可视化交通仿真平台。

所有建网、清洗修正、手动编辑路网、选点放车、红绿灯调配、仿真运行、实时观看与结果分析都在浏览器网页中完成，**无需打开 SUMO GUI**；功能模块按职责拆分为独立 MCP 进程与解耦的前后端模块，方便二次开发与问题排查。

---

## 核心特性

- **六步可回退流水线**（顶栏步骤条支持鼠标药型框跟随与任意步骤跳转）：
  1. **截图获取路网**：Leaflet 地图框选/地名搜索/坐标解析，支持「截图并导入 SUMO」一键生成地图截图与 SUMO 路网，也支持上传本地 `.osm`；地名搜索无需大模型（坐标解析 + 离线词典 + Photon 地理编码）。
  2. **修改编辑路网**：路段点选删除、改限速、画线新建路段；「一键清洗修正」（固定只保留机动车道）或大模型修正；全部修改自动存档版本历史，支持**撤销 / 重做 / 任意版本回退**，编辑后画布缩放与视野不跳动。
  3. **确认 OD 点**：开启选起点 / 选终点按钮点选、列表逐条删除与高亮定位；支持**大模型均衡分配 OD**（由大模型分析道路等级与空间分布决策，不使用本地启发式均衡算法），也支持「给某个学校/区域添加 OD」（自动查询该校区的真实多边形边界范围，在校园范围内选点；校区不在当前路网时回地图框出真实范围交由用户确认导入）。
  4. **车辆配置**：小汽车、公交车、货车、电动车数量与快捷配比，发车时长、发车方式（均匀/随机/高峰）、随机种子，高级参数可调各车型时速、车长、加速度。
  5. **信号灯配置**：默认只使用 OSM 文件原有的路口信号灯（不自动猜设、不把人行横道信号混入）；支持手动按钮点选路口添加红绿灯、编辑相位时长、相位预设、立即热更新到运行中的仿真、保存默认配时；也可直接在智能体对话框用自然语言调配。
  6. **启动仿真与产物**：一键生成车流并启动仿真；运行中支持实时倍速切换（`1x / 2x / 5x / 10x / 全速` 快捷按钮热切换）、暂停/继续/停止；实时绘制**宏观路况染色**（按「车速/该车道限速」比例染成红黄绿）与醒目车辆圆点；结束后可打开「仿真结果与产物」查看指标、历史运行与下载原始 XML 产物。
- **三个独立 MCP 服务**（独立 Python 子进程，stdio 通信，独立日志，解耦易排查）：
  - **地图 MCP**（`mcp_servers/map_server.py`）：Overpass 按经纬度框下载 `.osm`（建筑数据另存 `buildings.osm` 供画布叠加显示，不混入 `netconvert` 输入）、`netconvert` 转 SUMO 路网、OSM 体检与清洗重建、区域/校区边界解析与 OD 工具、手动路网编辑与版本快照、路口红绿灯增删与默认配时保存、路线生成（`duarouter` 多路径分散）。
  - **仿真 MCP**（`mcp_servers/sumo_server.py`）：独立后台线程用 TraCI 驱动 SUMO，内置 HTTP / WebSocket sidecar（`127.0.0.1:18762`）实时推送车辆位置与红绿灯状态，支持暂停/停止/实时倍速与红绿灯相位热修改。
  - **结果分析 MCP**（`mcp_servers/analysis_server.py`）：解析 `tripinfo.xml` / `edgedata.xml` 等产物，给出完成率、平均行程/等待时间、平均车速与拥堵诊断建议，支持多次仿真对比。
- **实时画布体验**：60fps 帧间平滑插值渲染；可开关 OSM **建筑物轮廓叠加层**；支持手动缩放平移、「适应窗口」、右下角比例尺；点击画布上的 OD 点或红绿灯图标自动跳转到对应步骤面板。
- **网页内完成所有配置**：右上角「设置」统一管理大模型接口、智能体参数与系统提示词、SUMO 安装路径、三个 MCP 的命令/启停/热重启/日志与工具调试台。
- **无 API Key 也能跑基础流程**：未配置大模型 Key 时，智能体自动进入本地规则模式，依然真实调用 MCP 完成下载建网、生成车流、启动仿真和查看结果。
- **交互与界面**：五色品牌主题（白 `#ffffff`、深蓝 `#1e3a5f`、品牌蓝 `#4a90d9`、暖橙 `#ff6b35`、浅蓝 `#a0c4e8`），微软雅黑字体；操作板与智能体面板均支持左右停靠互换、展开/收起并记忆布局。

---

## 技术架构

```text
┌─────────────────────────────────────────────────────────────┐
│ 浏览器前端（纯 HTML / CSS / 原生 JS，无 npm 构建依赖）        │
│  Leaflet 选区地图 + 路网实时画布 + 六步操作板 + 智能体对话框  │
└──────────────────────────┬──────────────────────────────────┘
                           │ HTTP REST / WebSocket (/ws/sim)
┌──────────────────────────▼──────────────────────────────────┐
│ FastAPI 主后端 (backend/)                                   │
│  API 路由 · MCP 长连接管理器 · LLM 工具调用循环 · 本地规则兜底 │
└───────────────┬──────────────────┬──────────────────────────┘
                │ MCP stdio        │ MCP stdio
   ┌────────────▼──────────┐  ┌────▼─────────────────────────┐
   │ 地图 MCP (map_server) │  │ 仿真 MCP (sumo_server)        │
   │ OSM / netconvert      │  │  ├─ TraCI 仿真工作线程        │
   │ 编辑 / 版本 / OD 规划 │  │  └─ Sidecar (127.0.0.1:18762) │
   └───────────────────────┘  │     HTTP + WebSocket 实时帧    │
   ┌───────────────────────┐  └────┬─────────────────────────┘
   │ 结果分析 MCP          │       │ TraCI 协议
   │ (analysis_server)     │  ┌────▼─────────────────────────┐
   └───────────────────────┘  │ Eclipse SUMO (sumo.exe 等)    │
                              └──────────────────────────────┘
```

---

## 目录结构

```text
├── backend/
│   ├── main.py                 # FastAPI 入口，挂载 API、WebSocket 与前端静态文件
│   ├── state.py                # 轻量会话状态（记录最近导入的路网等，存于本地 data/）
│   ├── config/settings.py      # 配置默认值合并与自动初始化
│   ├── api/                    # routes_map / routes_sim / routes_agent / routes_config / routes_mcp
│   └── core/                   # mcp_manager / llm_client / agent / open_when_ready
├── mcp_servers/                # 三个独立 MCP 服务与内部纯 Python 路网工具
│   ├── map_server.py           # 地图 MCP
│   ├── sumo_server.py          # 仿真 MCP（含内置 sidecar）
│   ├── analysis_server.py      # 结果分析 MCP
│   ├── network_tools.py        # 路网解析、OSM 清洗、路线生成、手动编辑与版本快照核心
│   ├── result_utils.py         # 仿真结果 XML 容错解析
│   ├── common.py               # SUMO 路径解析与日志工具
│   └── subproc_runner.py       # 子进程运行辅助
├── frontend/
│   ├── index.html              # 页面主结构
│   ├── css/style.css           # 五色主题样式与交互动效
│   ├── js/                     # 模块化前端脚本（地图、编辑、OD、红绿灯、仿真、聊天等）
│   └── vendor/leaflet/         # 本地内置 Leaflet 库（无需外部 CDN）
├── config/
│   └── app_config.example.json # 脱敏配置模板（真实本地配置 app_config.json 已被 gitignore）
├── runtime/sumo/               # 独立 SUMO 目录（自行下载放置，已被 gitignore）
├── data/                       # 运行时自动生成（地图、截图、仿真结果、日志、版本快照，已被 gitignore）
├── requirements.txt            # Python 依赖清单
├── start.bat                   # Windows 一键启动脚本（就绪后再自动打开浏览器）
└── README.md
```

---

## 快速开始

### 1. 环境要求

- **操作系统**：Windows 10 / 11（`start.bat` 为 Windows 脚本；核心后端为 Python/FastAPI，跨平台可自行调整可执行文件后缀运行）。
- **Python**：建议 3.10 ~ 3.12。
- **Eclipse SUMO**：推荐 **1.29.0**（需要包含 `sumo.exe`、`netconvert.exe`、`duarouter.exe` 以及 `tools/`、`data/` 目录）。

### 2. 克隆与安装依赖

```bash
git clone <你的仓库地址>
cd <仓库目录>

python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

> 注意：`requirements.txt` 中的 `mcp` 固定为 1.x 主版本（`<2.0.0`）。请勿升级到 `mcp 2.x`，因为 2.x 把 `FastMCP` 重命名为了 `MCPServer` 且接口不兼容。

### 3. 准备 SUMO（二进制不提交进 Git 仓库）

- **方式一（推荐，项目独立 SUMO）**：从 Eclipse SUMO 官方发行版下载解压，将 `bin`、`tools`、`data` 等目录放入本项目的 `runtime/sumo/` 下，使 `runtime/sumo/bin/sumo.exe` 存在。
- **方式二（使用本机已安装的 SUMO）**：无需复制文件，启动平台后在网页右上角 **「设置」→ SUMO 配置** 中填写你的本机 SUMO 安装路径（`sumo_home` 或 `binary_dir`），保存即可生效。

### 4. 启动平台

直接双击 `start.bat`，或手动执行：

```bash
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

`start.bat` 会在后台等待服务真正就绪后再自动打开浏览器，地址为：**`http://127.0.0.1:8000`**。如果端口 8000 已经在运行，双击 `start.bat` 只会打开浏览器页签而不会重复启动服务。

首次启动时，程序会根据 `settings.py` 的默认值**自动生成** `config/app_config.json`（API Key 默认为空，MCP 路径自动指向当前项目目录），无需手动创建配置文件。仓库中的 `config/app_config.example.json` 仅作为配置结构参考展示。

---

## 配置大模型与 MCP（全在网页「设置」里操作）

点击网页右上角 **「设置」**：

1. **大模型配置**：支持任意 **OpenAI 兼容接口**（如 DeepSeek、通义千问 DashScope 兼容模式、Kimi、OpenAI、本地 Ollama 等）。填写 `base_url`、`api_key`、`model` 后点击测试连接验证，确认模型支持 `tool_calls` 工具调用后保存。
   - 对带推理过程的模型（如带 reasoning 的 flash 系列模型）已做多轮上下文兼容；「大模型均衡分配 OD」走专用快速通道，后端预取候选后直接由模型拍板一次写入。
2. **SUMO 配置**：指定 `sumo_home`（SUMO 根目录）或 `binary_dir`（可执行文件目录）。
3. **MCP 管理**：查看 3 个 MCP 在线状态、单独重启、查看实时调用记录、手动调用调试工具和查看日志。

> **安全提示**：你在网页「设置」中保存的 API Key 和个人路径，都写入本地文件 `config/app_config.json`。该文件已写入 `.gitignore`，**不会被 Git 追踪或提交到 GitHub**。推送前也建议执行 `git status` 复查确认它不在待提交列表中。

### 重新部署 / 换电脑 / 重新 clone 后如何快速配回配置

`config/app_config.json` 属于个人私密配置，不随仓库分发。如果你以后换了电脑或重新 clone 了本项目，按以下任一方式即可配回：

- **方式 A（最简单，推荐）**：启动平台后打开网页右上角 **「设置」**，把大模型 `base_url`、`api_key`、`model` 和 SUMO 路径按原值填好保存即可，程序会自动创建 `config/app_config.json`。
- **方式 B（手动写文件）**：参考仓库里的 `config/app_config.example.json` 的完整字段结构，**另存为** `config/app_config.json` 并填入自己的 `api_key` 与路径（注意不要直接修改或提交 `app_config.example.json` 再 push 上去泄露 Key）。仓库 `.gitignore` 已确保 `app_config.json` 永远不会被误提交。
- **方式 C（保留你自己的本地私密备份）**：平时可将 `config/app_config.json` 复制到项目目录之外的安全位置（如自己的云盘或私有 U 盘）保存；恢复时把其中的 `llm` 段和 `sumo` 段拷回新环境的 `config/app_config.json` 即可（MCP 的绝对路径请保持新环境程序自动生成的值，不要照搬旧电脑的盘符路径）。

---

## 日常使用流程与说明

1. **获取路网**：在地图页框选目标区域（可用搜索框定位地名或粘贴经纬度），点「截图并导入 SUMO」。若想换一片区域，重新截图导入会**立即停止上一次仿真并清空旧的 OD 与 KPI 数据**。
2. **清洗与编辑**：默认只保留 OSM 原始路口信号灯，校内/园区 `service` 支路允许小车低速行驶。若只想保留机动车道，点第 2 步「一键清洗修正」；想自定义特殊规则（如删某等级道路、保留特定支路），直接在智能体对话框说明即可。改坏了随时用「撤销」或下拉版本回退。
3. **选 OD 与车辆**：第 3 步手动点选起点/终点，或点「大模型均衡分配 OD」；若想让指定校园/区域布点，直接在智能体对话里输入「给 XX 学校添加 OD 点」即可（不在当前路网时会回地图框出真实边界等你确认框选导入，不会未经确认自动下载替换路网）。第 4 步设置各车型数量与发车时长。
4. **配灯与仿真**：第 5 步按需添加红绿灯和调相位（可立即热更新到运行中的仿真，保存默认配时后每次仿真自动安全加载）；第 6 步点击「生成车流并启动仿真」，可切换倍速和宏观路况染色。
5. **查看结果**：仿真结束后点击第 6 步「查看仿真结果与产物」查看统计指标与下载文件，或点「让大模型分析最近一次结果」。

### 外部网络依赖

- **Overpass API**：用于下载 OSM 道路/校园边界数据（公开免费接口，偶尔繁忙超时属正常现象，缩小范围或稍后重试即可）。
- **Photon 地理编码**（`photon.komoot.io`）：用于地名搜索（不需要 API Key）。
- **地图瓦片**：默认 OSM 德国镜像（WGS84 无偏移、支持跨域 Canvas 截图合成）；也可在底图下拉框切换其他镜像或卫星影像。

---

## 常见问题排查

- **双击 `start.bat` 提示找不到 `.venv`**：说明还没创建虚拟环境，按「快速开始第 2 步」执行即可。
- **提示端口 8000 被占用**：已有实例在运行；如果想重启，先结束占用 8000 端口的 `python.exe` 进程再重新启动。
- **修改了后端 Python 代码或 MCP 工具不生效**：重启 `uvicorn` 主进程（重启会自动拉起新的 MCP 子进程）；仅修改前端 HTML/JS/CSS 时，刷新浏览器页面即可（服务端已给静态资源加了文件修改时间版本号防缓存）。
- **未配大模型 Key 时点击「大模型均衡分配 OD / 大模型修正」**：这两项必须由大模型完成，请在「设置 → 大模型配置」填入有效的 API Key。
- **排查 MCP 异常**：网页「设置」→ MCP 管理页可单独重启某个 MCP、查看调用历史预览；详细日志位于本地 `data/logs/`（运行后自动生成）。

---

## 开源组件致谢

- [Eclipse SUMO](https://github.com/eclipse-sumo/sumo)（EPL-2.0）
- [Model Context Protocol (Python SDK)](https://github.com/modelcontextprotocol/python-sdk)
- [Leaflet](https://leafletjs.com/)（BSD-2-Clause）
- [OpenStreetMap](https://www.openstreetmap.org/) 数据贡献者（ODbL）
