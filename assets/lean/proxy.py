"""仅在明确选择 Windows NAT 代理时为交互 Zsh 解析默认网关。"""

import ipaddress
import json
import os
from pathlib import Path
import subprocess
import sys


PORT = Path("/home/agent/.local/state/debian13-agent/windows-port")
PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def main(args):
    try:
        port = int(PORT.read_text())
    except FileNotFoundError:
        port = 0
    if not 0 <= port <= 65535:
        raise ValueError
    if args == ["mode"]:
        print("windows" if port else "none")
    elif args == ["shell", "windows"] and port and not any(key in os.environ for key in PROXIES):
        result = subprocess.run(["/usr/sbin/ip", "-j", "-4", "route", "show", "default"],
                                capture_output=True, check=True, timeout=3)
        route = min((r for r in json.loads(result.stdout) if r.get("gateway")), key=lambda r: r.get("metric", 0))
        gateway = ipaddress.IPv4Address(route["gateway"])
        for key in PROXIES:
            print(f"export {key}=http://{gateway}:{port}")
        if "NO_PROXY" not in os.environ and "no_proxy" not in os.environ:
            print("export NO_PROXY='localhost,127.0.0.1,::1' no_proxy='localhost,127.0.0.1,::1'")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, subprocess.SubprocessError):
        sys.exit("无法解析 Windows 代理，请核对默认路由或运行 just -g setup none。")
