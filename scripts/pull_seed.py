#!/usr/bin/env python3
"""从已批准的私有 GHCR 按摘要只取 Core。无 Docker、不解包、不上传。"""

import argparse
import getpass
import os
from pathlib import Path
import runpy
import stat
import sys
import warnings


LIB = Path(__file__).resolve().parents[1] / "lib"
OCI = runpy.run_path(str(LIB / "seed_oci.py"))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数不正确，请用 --help 查看用法。令牌不得出现在命令行。\n")


def read_token(pipe):
    if pipe:
        if not stat.S_ISFIFO(os.fstat(0).st_mode):
            raise ValueError("令牌只允许通过管道传入")
        token = sys.stdin.buffer.read(257).decode("ascii")
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("专用 GitHub classic PAT（仅 read:packages）：")
    if not token.startswith("ghp_") or not 5 <= len(token) <= 256 or not token[4:].isascii() or not token[4:].isalnum():
        raise ValueError("需要专用 classic PAT")
    return token


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--distro", required=True, choices=("debian-13", "ubuntu-24.04"))
    parser.add_argument("--revision", required=True, help="已审批的种子来源提交 SHA（40 位）")
    parser.add_argument("--digest", required=True, help="独立 OCI 清单摘要 sha256:…")
    parser.add_argument("--baseline-sha256", required=True, help="独立 baseline.json 摘要")
    parser.add_argument("--seed-sha256", required=True, help="独立 Core 归档摘要")
    parser.add_argument("--package-id", type=int, required=True, help="独立核准的私有包数字 ID")
    parser.add_argument("--output", type=Path, required=True, help="私有父目录下不存在的子目录")
    parser.add_argument("--token-stdin", action="store_true", help="仅从管道读取无换行令牌，默认隐藏输入")
    args = parser.parse_args()
    if (not sys.flags.isolated or not sys.flags.dont_write_bytecode or sys.version_info < (3, 11)
            or os.getuid() != os.geteuid() or os.getgid() != os.getegid()):
        raise ValueError("请以相同真实和有效身份运行 Python 3.11+，使用 -IB")
    os.umask(0o077)
    OCI["private_parent"](args.output)
    OCI["require_digest"](args.digest)
    OCI["require_hash"](args.revision, 40)
    OCI["require_hash"](args.baseline_sha256)
    OCI["require_hash"](args.seed_sha256)
    if args.package_id <= 0:
        raise ValueError("需要有效的私有包 ID")
    registry = runpy.run_path(str(LIB / "seed_registry.py"))["Registry"]
    owner = OCI["PACKAGE"].split("/")[0]
    client = registry(OCI["PACKAGE"], owner, read_token(args.token_stdin), readonly_pat=True)
    client.private()
    if client.package_id != args.package_id:
        raise ValueError("包 ID 与独立审批记录不符")
    OCI["fetch"](client, args.distro, args.revision, args.digest, args.baseline_sha256,
                 args.output, core_sha=args.seed_sha256)
    print(f"OK 已静态核验 {args.distro} Core：{args.output / OCI['core_name'](args.distro)}")
    if os.getuid() == 0:
        print("当前是 root，仅完成拉取；archive 必须另用普通用户和该用户可读的私有副本。")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # 不把 HTTP 返回体、请求、令牌、重定向签名或第三方异常带回笔记本。
        sys.exit("拉取失败：请检查隔离模式、路径、只读授权、私有包、网络、来源及各项独立摘要。")
