<div align="center">

# 🚦 SUMO 交通智能体平台

**基于 MCP 与大模型的全网页 SUMO 交通仿真工作台 —— 从地图框选到仿真分析，无需打开 SUMO GUI**

🌐 **本项目为完全开源项目（Fully Open Source）**：所有前后端源码、三个 MCP 服务与核心算法全部开放，基于 MIT 协议可自由学习、使用、修改与二次分发。

![Open Source](https://img.shields.io/badge/Open_Source-100%25-ff6b35?style=flat-square)
![Python](https://img.shields.io/badge/Python-3.10%2B-4a90d9?style=flat-square)
![SUMO](https://img.shields.io/badge/SUMO-1.29-1e3a5f?style=flat-square)
![MCP](https://img.shields.io/badge/MCP-stdio%20%C3%97%203-ff6b35?style=flat-square)
![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-a0c4e8?style=flat-square)
![License](https://img.shields.io/badge/License-MIT-4a90d9?style=flat-square)

</div>

## ✨ 核心特性

- **网页全闭环**：截图获取 OSM 路网 → 清洗/手改 → OD 布点 → 车辆配置 → 红绿灯配时 → 实时仿真与结果分析，六步流水线自由回退。
- **三独立 MCP 架构**：地图 MCP、仿真 MCP、结果分析 MCP 各自独立进程（stdio 通信），职责清晰、可单独重启与调试。
- **手动 + 大模型双驱动**：路段点选删改/画线新建与撤销版本历史；大模型均衡分配 OD、按真实校园边界布点、自然语言调灯改路网。
- **实时宏观画布**：60fps 平滑插值、运行中热切换倍速与红绿灯相位、按限速比例的红黄绿路况染色、可叠加 OSM 建筑物轮廓。
- **纯前端可视化**：纯 HTML/JS 原生实现零 npm 构建，配置全部在网页「设置」里完成，无需手写配置文件。

## 🚀 快速开始

**前置要求**：Python 3.10+ · [Eclipse SUMO 1.29](https://sumo.dlr.de/docs/Downloads.php)（含 `sumo.exe`、`netconvert.exe`、`duarouter.exe`）

```bash
# 1. 克隆并安装依赖（注意：请保持 mcp<2，不要升级到 mcp 2.x）
git clone https://github.com/4N5ON/xin_SUMO_agent.git
cd xin_SUMO_agent
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. 放置 SUMO：把官方 SUMO 解压到项目的 runtime/sumo 目录（使 runtime/sumo/bin/sumo.exe 存在）
#    已有本机 SUMO 也可跳过这一步，启动后在网页「设置 → SUMO 配置」填写你的 SUMO 路径。

# 3. 启动（Windows 直接双击 start.bat 亦可，会自动等就绪后打开浏览器）
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

浏览器打开 **`http://127.0.0.1:8000`** 即可开始。首次运行会自动生成默认配置（API Key 为空）；在右上角 **「设置」** 中填入任意 OpenAI 兼容大模型接口（DeepSeek / 通义千问 / Kimi / Ollama 等）即可解锁全部智能体功能。未配 Key 时也能用本地规则完成建网、放车和仿真。

## 🧭 六步工作流

```text
1 截图获取路网  →  2 修改编辑路网  →  3 确认 OD 点  →  4 车辆配置  →  5 信号灯配置  →  6 启动仿真
```

## 🏗 项目结构

```text
├── backend/            # FastAPI 主后端：API / WebSocket 转发、MCP 连接管理、智能体对话循环
├── mcp_servers/        # 三个独立 MCP 进程
│   ├── map_server.py   # 地图 MCP（OSM 下载/转换、清洗修正、版本快照、OD 规划、信号灯）
│   ├── sumo_server.py  # 仿真 MCP（TraCI 后台驱动 + HTTP/WebSocket sidecar 实时帧）
│   └── analysis_server.py # 结果分析 MCP（指标统计与诊断对比）
├── frontend/           # 纯 HTML/CSS/JS 前端与本地内置 Leaflet
├── config/             # 配置模板（真实本地配置 app_config.json 已被 gitignore）
├── requirements.txt    # Python 依赖
└── start.bat           # Windows 一键启动脚本
```

## 📖 更多文档

完整的操作规则、OSM 清洗参数、红绿灯配时机制、OD 分配策略、MCP 工具清单、配置恢复与排障指南，请参阅：

👉 **[详细使用与开发指南（docs/GUIDE.md）](docs/GUIDE.md)**

## 🔐 隐私说明

网页「设置」中保存的大模型 API Key 与个人路径仅写入本地 `config/app_config.json`，该文件已加入 `.gitignore`，不会随代码提交到 Git 仓库。

## 📄 开源协议

本项目是**完全开源（Fully Open Source）**项目：仓库包含全部前后端源码与三个 MCP 服务的完整实现（不区分开源版/闭源版，无商业功能阉割），采用 **[MIT License](LICENSE)** 协议授权，任何人都可以免费获取、运行、修改并二次分发（保留版权声明即可）。

第三方组件说明：
- **Leaflet**（已内置在 `frontend/vendor/leaflet/`）：遵循 BSD-2-Clause 协议（许可文件已随附在该目录下）。
- **Eclipse SUMO**：遵循 EPL-2.0 协议，仅作为外部独立仿真程序通过命令行/TraCI 调用，其二进制不包含在本仓库中，请从官方渠道获取。

## 🙏 致谢

[Eclipse SUMO](https://github.com/eclipse-sumo/sumo) · [Model Context Protocol](https://github.com/modelcontextprotocol/python-sdk) · [Leaflet](https://leafletjs.com/) · [OpenStreetMap](https://www.openstreetmap.org/)
