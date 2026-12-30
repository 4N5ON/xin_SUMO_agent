"""FastAPI 主应用入口：挂载 API 路由、WebSocket、静态前端与运行时文件目录。"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from backend.api import routes_agent, routes_config, routes_map, routes_mcp, routes_sim
from backend.config.settings import DATA_DIR, PROJECT_ROOT, ensure_directories, get_config
from backend.core.mcp_manager import mcp_manager


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_directories()
    mcp_manager.start()
    if get_config()["agent"].get("auto_start_mcp", True):
        # 后台异步拉起 MCP 子进程，不阻塞 Web 服务启动
        asyncio.get_running_loop().run_in_executor(None, mcp_manager.sync_from_config)
    yield
    mcp_manager.shutdown()


app = FastAPI(title="SUMO 交通智能体平台", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(routes_config.router)
app.include_router(routes_mcp.router)
app.include_router(routes_map.router)
app.include_router(routes_sim.router)
app.include_router(routes_agent.router)


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
async def serve_index() -> HTMLResponse:
    """返回注入资源版本号的首页，确保前端 JS/CSS 修改后刷新页面即可生效（不受浏览器旧缓存影响）。"""
    import re
    fe = PROJECT_ROOT / "frontend"
    html = (fe / "index.html").read_text(encoding="utf-8")

    def _with_ver(m: "re.Match[str]") -> str:
        rel = m.group(1)
        f = fe / rel.lstrip("/")
        ver = int(f.stat().st_mtime) if f.exists() else 1
        return f'"{rel}?v={ver}"'

    html = re.sub(r'"(/(?:js|css)/[^"]+?\.(?:js|css))"', _with_ver, html)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, must-revalidate"})


DATA_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/data", StaticFiles(directory=str(DATA_DIR)), name="data")
app.mount("/", StaticFiles(directory=str(PROJECT_ROOT / "frontend"), html=True), name="frontend")


if __name__ == "__main__":
    port = int(get_config()["ui"].get("port", 8000))
    uvicorn.run("backend.main:app", host="127.0.0.1", port=port, reload=False)
