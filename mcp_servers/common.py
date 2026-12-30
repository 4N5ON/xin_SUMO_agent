"""MCP 服务公共工具：独立读取配置、定位 SUMO 可执行文件、统一日志（写文件 + stderr，绝不污染 stdout）。"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config" / "app_config.json"
DATA_DIR = PROJECT_ROOT / "data"
LOG_DIR = DATA_DIR / "logs"


def load_raw_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get_sumo_home() -> Path:
    cfg = load_raw_config().get("sumo", {})
    sh = cfg.get("sumo_home") or str(PROJECT_ROOT / "runtime" / "sumo")
    p = Path(sh)
    if not p.is_absolute():
        p = (PROJECT_ROOT / p).resolve()
    return p


def get_sumo_binary(tool: str = "sumo") -> str:
    cfg = load_raw_config().get("sumo", {})
    exe = f"{tool}.exe" if os.name == "nt" else tool
    bin_dir = (cfg.get("binary_dir") or "").strip()
    if bin_dir:
        c = Path(bin_dir) / exe
        if c.exists():
            return str(c)
    return str(get_sumo_home() / "bin" / exe)


def sumo_env() -> dict[str, str]:
    """给 SUMO 子进程的环境：继承已净化的当前进程环境并设置 SUMO_HOME（不把 SUMO/bin 放进 PATH 防 DLL 冲突）。"""
    env = dict(os.environ)
    env["SUMO_HOME"] = str(get_sumo_home())
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def setup_logger(name: str) -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
        fh = logging.FileHandler(LOG_DIR / f"{name}.log", encoding="utf-8")
        fh.setFormatter(fmt)
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(fh)
        logger.addHandler(sh)
    return logger
