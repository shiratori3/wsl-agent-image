#!/usr/bin/env python3
"""本机上传完整三层种子，仅写入已核准的 ghcr.io/shiratori3/wsl-agent-image-seeds。"""

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import sys
import warnings


ROOT = Path(__file__).resolve().parents[1]
OCI = runpy.run_path(str(ROOT / "lib/seed_oci.py"))
Registry = runpy.run_path(str(ROOT / "lib/seed_registry.py"))["Registry"]


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数不正确，请用 --help 查看用法。令牌不得出现在命令行。\n")


def read_token(pipe):
    if pipe:
        if not stat.S_ISFIFO(os.fstat(0).st_mode):
            raise ValueError("令牌只允许通过管道传入")
        # 为 gh auth token 的单个行尾和超长检测预留空间，不剥除其他空白。
        token = sys.stdin.buffer.read(4099).decode("ascii")
        token = re.sub(r"\r?\n\Z", "", token)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("GitHub 令牌（写入私有包）：")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", token):
        raise ValueError("GitHub 令牌格式无效")
    return token


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--package-id", required=True, help="独立核准的私有包数字 ID")
    parser.add_argument("--distro", required=True, choices=("debian-13", "ubuntu-24.04"))
    parser.add_argument("--revision", required=True, help="当前源码 HEAD 的 40 位提交 SHA")
    parser.add_argument("--baseline", type=Path, required=True, help="仅含基线清单与系统归档的目录")
    parser.add_argument("--baseline-sha256", required=True, help="独立 baseline.json 摘要")
    parser.add_argument("--core", type=Path, required=True, help="对应产品的原名 Core 归档")
    parser.add_argument("--seed-sha256", required=True, help="独立 Core 归档摘要")
    parser.add_argument("--token-stdin", action="store_true", help="仅从管道读取单行令牌，可带一个末尾换行，默认隐藏输入")
    args = parser.parse_args()
    if (not sys.flags.isolated or not sys.flags.dont_write_bytecode or sys.version_info < (3, 11)
            or os.getuid() != os.geteuid() or os.getgid() != os.getegid()):
        raise ValueError("请以相同真实和有效身份运行 Python 3.11+，使用 -IB")
    os.umask(0o077)
    if not re.fullmatch(r"[1-9][0-9]{0,19}", args.package_id):
        raise ValueError("需要有效的私有包 ID")
    OCI["require_hash"](args.revision, 40)
    OCI["require_hash"](args.baseline_sha256)
    OCI["require_hash"](args.seed_sha256)
    head = subprocess.run(
        ["/usr/bin/git", "rev-parse", "--verify", "HEAD^{commit}"], cwd=ROOT,
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"},
        stdin=subprocess.DEVNULL, capture_output=True, check=True,
    )
    if head.stdout != (args.revision + "\n").encode():
        raise ValueError("源码提交不符")
    package = OCI["PACKAGE"]
    client = Registry(package, package.split("/")[0], read_token(args.token_stdin), write=True)
    record = OCI["publish"](client, args.distro, args.revision, args.baseline, args.baseline_sha256,
                            args.core, args.seed_sha256, local_package_id=int(args.package_id))
    print(json.dumps(record, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # 不回显第三方异常、令牌、请求或响应；中断后不能假定远端无变化。
        sys.exit("上传失败：请核对隔离模式、源码 HEAD、输入及摘要、私有包 ID 和授权。重试前先检查远端状态。")
