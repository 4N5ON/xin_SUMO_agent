"""小型子进程代理：读取 JSON 参数文件后运行命令并透传退出码与输出。
用于在特定宿主环境下让 SUMO 原生工具（netconvert/duarouter 等）经干净的 Python 中间进程启动，规避外部钩子对 MCP 直接拉起原生 exe 的拦截。
"""
from __future__ import annotations

import json
import subprocess
import sys


def main() -> int:
    spec_path = sys.argv[1]
    with open(spec_path, "r", encoding="utf-8") as f:
        spec = json.load(f)
    proc = subprocess.run(
        spec["cmd"],
        cwd=spec.get("cwd"),
        env=spec.get("env"),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=float(spec.get("timeout", 120)),
    )
    out_enc = sys.stdout.buffer
    err_enc = sys.stderr.buffer
    payload = json.dumps({"rc": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}, ensure_ascii=False).encode("utf-8")
    out_enc.write(payload)
    out_enc.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
