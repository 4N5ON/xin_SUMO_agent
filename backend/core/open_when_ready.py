"""由 start.bat 后台调用：轮询等待本地服务 HTTP 200 后再自动打开默认浏览器，避免过早打开出现「无法访问此网站」。"""
from __future__ import annotations

import sys
import time
import urllib.request
import webbrowser


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000/"
    timeout_s = float(sys.argv[2]) if len(sys.argv) > 2 else 40.0
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if 200 <= resp.status < 400:
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.4)


if __name__ == "__main__":
    main()
