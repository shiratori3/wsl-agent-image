#!/usr/bin/python3
import argparse
import contextlib
import fcntl
import getpass
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path


GATEWAY = "127.0.0.1:3426"
WEB = "127.0.0.1:3431"
WINDOWS_SCRIPT = (
    '$ErrorActionPreference="Stop"; '
    '$link=[Console]::In.ReadToEnd().Trim(); '
    'try { Start-Process $link } catch { exit 1 }'
)


def check_private(info, kind, mode):
    if not kind(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != mode:
        raise ValueError(f"Magpie Web 私有文件或目录的类型、属主或权限无效（应为 {mode:04o}）")


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd) as stream:
        check_private(os.fstat(stream.fileno()), stat.S_ISREG, 0o600)
        return stream.read()


def write_private(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".web-key-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(data)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def validate_key(key):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
        raise ValueError("Magpie Web Key 不能为空，只能包含英文字母、数字、下划线和短横线")
    return key


def read_web_key(directory):
    check_private(directory.stat(follow_symlinks=False), stat.S_ISDIR, 0o700)
    return validate_key(read_private(directory / "web-key").removesuffix("\n"))


@contextlib.contextmanager
def locked(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_private(directory.stat(follow_symlinks=False), stat.S_ISDIR, 0o700)
    fd = os.open(directory / ".init.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "w") as lock:
        check_private(os.fstat(lock.fileno()), stat.S_ISREG, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def ensure_key(directory):
    if not os.path.lexists(directory / "web-key"):
        write_private(directory / "web-key", secrets.token_urlsafe(32) + "\n")
    return read_web_key(directory)


def initialize_web_key(directory):
    with locked(directory):
        return ensure_key(directory)


def prompt_key():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        key = getpass.getpass("新 Magpie Web Key：")
        if key != getpass.getpass("再次输入新 Key："):
            raise ValueError("两次输入不一致")
    return validate_key(key)


def password(directory, mode, tty):
    if mode != "hide" and not tty:
        if mode == "first":
            return
        raise ValueError("请在交互式终端运行 just -g passwd magpie show 查看或 just -g passwd magpie change 修改，不要使用管道或重定向")
    replacement = prompt_key() if mode == "change" else None
    with locked(directory):
        hidden = directory / ".web-key-hidden"
        if os.path.lexists(hidden):
            read_private(hidden)
            if mode == "first":
                return
        elif mode in ("hide", "change"):
            # 先禁止自动回显，避免写入新 Key 后中断导致下次登录泄露。
            write_private(hidden, "")
        if mode == "hide":
            return
        if mode != "change":
            print(f"Magpie Web Key：{ensure_key(directory)}")
            return
        target = directory / "web-key"
        if os.path.lexists(target):
            read_web_key(directory)
        write_private(target, replacement + "\n")
    try:
        subprocess.run(["/usr/bin/systemctl", "--user", "restart", "magpie-windows-web.service"], check=True)
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt) as exc:
        raise RuntimeError("新 Key 已保存，重启未确认；请执行 just -g service magpie restart") from exc
    print("Magpie Web Key 已更新，已重启 magpie-windows-web.service")


def redact(line, key):
    return re.sub(r"([?&]k=)[^\s<>\"']+", r"\1[REDACTED]", line.replace(key, "[REDACTED]"))


def serve(binary, key):
    # 不快照或补写代理设置；服务直接继承用户管理器的环境。
    env = dict(os.environ, MAGPIE_ADDR=GATEWAY, MAGPIE_WEB_KEY=key,
               MAGPIE_NO_STATS="1", MAGPIE_OTEL_ENABLED="0", OTEL_SDK_DISABLED="true")
    # 单独捕获应用输出，将 key 从 journal 和终端输出中移除。
    with subprocess.Popen(
        [str(binary), "serve", f"--web={WEB}"], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    ) as child:
        stopping = False

        def stop(*_):
            nonlocal stopping
            stopping = True
            child.terminate()

        previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            for line in child.stdout:
                print(redact(line, key), end="", flush=True)
            status = child.wait()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
        if not stopping:
            raise RuntimeError(f"Magpie 退出，状态：{status}")


def open_browser(key):
    validate_key(key)
    powershell = "/usr/local/bin/powershell.exe"
    if not os.access(powershell, os.X_OK):
        raise RuntimeError("Windows 目录尚未绑定或 PowerShell 不可用，请返回 Windows 向导选 3，或按排障文档手动绑定")
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", WINDOWS_SCRIPT],
        input=f"http://localhost:3431/?k={key}\n", text=True,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
    )
    if result.returncode:
        raise RuntimeError("Windows 浏览器启动失败")


def main():
    parser = argparse.ArgumentParser(description="本副本的 Magpie Web 启动与浏览器入口", allow_abbrev=False)
    parser.add_argument("action", choices=("serve", "open", "password"))
    modes = parser.add_mutually_exclusive_group()
    for mode in ("first", "hide", "change"):
        modes.add_argument("--" + mode, action="store_const", const=mode, dest="mode")
    if any(arg not in ("serve", "open", "password", "--first", "--hide", "--change", "-h", "--help")
           for arg in sys.argv[1:]):
        parser.error("不接受额外参数")
    args = parser.parse_args()
    if args.mode and args.action != "password":
        parser.error("仅 password 支持密码选项")
    try:
        home = Path.home()
        directory = home / ".config/magpie-windows-web"
        if args.action == "serve":
            serve(home / ".local/bin/magpie", initialize_web_key(directory))
        elif args.action == "password":
            password(directory, args.mode or "show", sys.stdin.isatty() and sys.stdout.isatty())
        else:
            try:
                key = read_web_key(directory)
            except FileNotFoundError as exc:
                raise RuntimeError("Magpie Web Key 尚未初始化；请先启动本实例的 Magpie Web 服务") from exc
            open_browser(key)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Magpie Web：已取消或无法安全输入 Key", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Magpie Web：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
