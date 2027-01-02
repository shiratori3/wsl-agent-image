#!/usr/bin/env python3
"""在独占的普通用户 Colab 工作区装配 Debian 13，不导出、不安装。"""

import argparse
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
# 与 PUBLIC-CORE.md 中独立核准的登记摘要一致，不从下载结果选择种子。
RELEASE = "8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf"
PYTHON = (sys.executable, "-IBS")
IMAGE = (*PYTHON, "image.py")
WINDOWS = (*PYTHON, "lib/windows_assets.py")


def run(*command, cwd=ROOT, capture=False):
    print("执行：", *command, flush=True)
    return subprocess.run(command, cwd=cwd, check=True, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE if capture else None, text=True).stdout


def build_runtime(cache, runtime, allow_no_landlock):
    flags = ["--allow-no-landlock"] if allow_no_landlock else []
    log = run(*IMAGE, "build-runtime", "--cache", cache, "--output", runtime, *flags, capture=True)
    print(log, end="", flush=True)
    pins = [line.removeprefix("RUNTIME_SHA256=") for line in log.splitlines()
            if line.startswith("RUNTIME_SHA256=")]
    if len(pins) != 1 or not re.fullmatch("[0-9a-f]{64}", pins[0]):
        raise ValueError("运行层构建日志缺少唯一有效的 RUNTIME_SHA256")
    args = ["--runtime", runtime, "--runtime-sha256", pins[0]]
    run(*IMAGE, "verify-runtime", *args)
    return args


def assemble(work, args):
    cache = work / "cache"
    cache.mkdir(mode=0o700)
    verified = work / "verified"
    delivery = work / "delivery"
    target = ("--distro", "debian-13", "--profile", args.profile)
    run(*PYTHON, "scripts/pull_public_core.py", "--release-sha256", RELEASE, "--output", verified)
    prefetch = (*PYTHON, "scripts/prefetch_public.py", *target, "--cache", cache)
    run(*prefetch)
    run(*prefetch, "--check-only")
    windows = work / "windows"
    if args.include_windows_assets:
        run(*WINDOWS, "prepare", "--distro", "debian-13", "--cache", work / "windows-cache",
            "--output", windows)

    # 所有下载必须在运行层构建前结束，尤其是显式跳过 Landlock 时。
    runtime = []
    if args.profile == "full":
        runtime = build_runtime(cache, work / "runtime", args.allow_no_landlock)
    run(*IMAGE, "archive", *target, "--seed", verified / "debian13-public-seed.tar.gz",
        "--public-release-sha256", RELEASE, "--cache", cache, *runtime, "--output", delivery)

    if args.include_windows_assets:
        run(*WINDOWS, "attach", *target, "--source", windows, "--delivery", delivery)
        run(*WINDOWS, "verify", *target, delivery)
    else:
        # CLI 的 verify 只接受完整包；基础包复用 attach 补件前的同一套精确布局和清单校验。
        assets = runpy.run_path(str(ROOT / "lib/windows_assets.py"))
        assets["verify"](delivery, complete=False, distro="debian-13", profile=args.profile)

    if not args.skip_verify:
        run(*IMAGE, "verify", *target, delivery / "files/debian13-agent.tar.gz")
        run("sha256sum", "-c", "files/SHA256SUMS.txt", cwd=delivery)
    else:
        print("按要求跳过 image.py verify 和 sha256sum -c；未完成归档静态验收。")
    print(f"装配完成：{delivery}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", required=True, choices=("core", "agent", "full"))
    parser.add_argument("--include-windows-assets", action="store_true", help="附加并复验五件官方附件")
    parser.add_argument("--skip-verify", action="store_true", help="仅跳过最终归档验收和 sha256sum -c")
    parser.add_argument("--allow-no-landlock", action="store_true",
                        help="仅 Full 独占无敏感数据的临时环境：跳过 Landlock，仍强制 seccomp")
    args = parser.parse_args()
    if args.allow_no_landlock and args.profile != "full":
        parser.error("--allow-no-landlock 仅适用于 Full")
    if sys.version_info < (3, 11) or not (sys.flags.isolated and sys.flags.dont_write_bytecode
                                         and sys.flags.no_site):
        parser.error("需要 Python 3.11+，请用 python3 -IBS 启动")
    if (os.getuid() == 0 or os.getgid() == 0 or os.getuid() != os.geteuid()
            or os.getgid() != os.getegid() or Path.cwd() != ROOT):
        parser.error("请以普通用户在仓库根目录运行")
    os.umask(0o077)
    tmp = ROOT / ".tmp"
    if tmp.is_symlink():
        parser.error(".tmp 不得是符号链接")
    work = tmp / "colab"
    work.mkdir(mode=0o700, parents=True)
    assemble(work, args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"装配失败：{exc}")
