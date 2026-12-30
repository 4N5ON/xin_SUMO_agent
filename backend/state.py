"""后端轻量会话状态：记录最近一次导入的路网、生成的车流、sumocfg 路径，供前端与智能体共享。"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from backend.config.settings import DATA_DIR

STATE_PATH = DATA_DIR / "session_state.json"
_lock = threading.RLock()

_DEFAULTS: dict[str, Any] = {
    "last_osm_path": "",
    "last_net_path": "",
    "last_sumocfg_path": "",
    "last_route_path": "",
    "last_map_dir": "",
    "last_orig_boundary": None,
    "last_bbox": None,
    "last_screenshot": "",
}


def get_state() -> dict[str, Any]:
    with _lock:
        data = dict(_DEFAULTS)
        if STATE_PATH.exists():
            try:
                data.update(json.loads(STATE_PATH.read_text(encoding="utf-8")))
            except Exception:
                pass
        return data


def update_state(**kwargs: Any) -> dict[str, Any]:
    with _lock:
        cur = get_state()
        for k, v in kwargs.items():
            if v is not None:
                cur[k] = v
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        return cur
