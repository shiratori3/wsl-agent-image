#!/usr/bin/python3 -I
"""以 agent 身份配置本地选项；首次设置与手动入口共用一把锁。"""

import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile


STATE = Path("/home/agent/.local/state/debian13-agent")
LIB = Path("/usr/local/lib/debian13-agent")
OPTIONS = {}


def configure(args):
    if not args:
        print("输入 windows 端口号 使用 Windows NAT 代理，或输入 none 关闭。")
        for key, label in OPTIONS.items():
            print(f"输入 {key} {label}。")
        args = input("回车跳过，稍后可用 just -g setup 调整：").split()
        if not args:
            return
    if len(args) == 1 and args[0] in OPTIONS:
        subprocess.run(["/usr/bin/python3", "-I", "-B", LIB / (args[0] + ".py")], check=True)
        return
    if args == ["none"]:
        port = 0
    elif len(args) == 2 and args[0] == "windows" and args[1].isascii() and args[1].isdecimal():
        port = int(args[1])
        if not 1 <= port <= 65535:
            raise ValueError("端口应为 1–65535")
    else:
        raise ValueError("未知配置，请运行 just -g help")
    # 只记录端口号。不接受代理 URL、认证信息或命令。
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        path = Path(tmp) / "windows-port"
        path.write_text(f"{port}\n")
        path.replace(STATE / "windows-port")
    print("代理配置将在新开的 Zsh 中生效。")


def main(args):
    if not os.getuid() == os.geteuid() == 1000:
        raise PermissionError("请以普通用户 agent 运行")
    if not args or args == ["--first"]:
        if not all(os.isatty(fd) and os.tcgetpgrp(fd) == os.getpgrp() for fd in range(3)):
            raise RuntimeError("请使用前台交互终端")
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True)
    marker = STATE / "configured"
    fd = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args == ["--first"] and marker.exists():
            return
        configure([] if args == ["--first"] else args)
        if not marker.exists():
            marker.touch(mode=0o600, exist_ok=False)
        print("常用命令：just -g list")
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (EOFError, KeyboardInterrupt, OSError, RuntimeError, ValueError, subprocess.CalledProcessError):
        sys.exit("未完成配置，请检查选项和当前终端，稍后用 just -g setup 重试。")
