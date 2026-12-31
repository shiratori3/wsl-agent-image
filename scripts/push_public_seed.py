#!/usr/bin/env python3
"""按摘要上传已审核的 Debian 13 瘦种子；不设置标签、可见性或登记记录。"""

import argparse
import getpass
import os
from pathlib import Path
import runpy
import stat
import sys
import warnings


PUSH = runpy.run_path(str(Path(__file__).resolve().parents[1] / "lib/public_seed_push.py"))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数错误，请用 --help 查看用法。禁止在命令行传入令牌或指定仓库。\n")


def read_token(pipe):
    if pipe:
        if not stat.S_ISFIFO(os.fstat(0).st_mode):
            raise ValueError("只允许从管道输入令牌")
        return sys.stdin.buffer.read(4098).decode("ascii").removesuffix("\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("shiratori3 专用 GHCR 写入令牌：")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--seed", type=Path, required=True, help="已审核的 debian13-public-seed.tar.gz 路径")
    parser.add_argument("--seed-sha256", required=True, help="独立核准的瘦种子归档 SHA-256")
    parser.add_argument("--revision", required=True, help="已审核的完整来源提交 SHA")
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--core-sha256", help="锁定 Docker Core 原始归档 SHA-256")
    origin.add_argument("--result", type=Path, help="正式 mkosi Core 结果文件")
    parser.add_argument("--result-sha256", help="与 --result 配套的独立 SHA-256")
    parser.add_argument("--chunk-mib", type=int, choices=PUSH["CHUNK_MIB"], default=4, help="每块 1–4 MiB，默认 4")
    parser.add_argument("--timeout", type=int, default=60, help="单次套接字超时 1–600 秒，默认 60")
    parser.add_argument("--retries", type=int, default=3, help="每个对象最多恢复 0–10 次，默认 3")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--token-stdin", action="store_true", help="仅从管道读取；默认终端隐藏输入")
    mode.add_argument("--dry-run", action="store_true", help="只核验并输出计划，不读取令牌或联网")
    args = parser.parse_args()
    if (args.result is None) != (args.result_sha256 is None):
        parser.error("结果文件与摘要必须配套")
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site
            and sys.version_info >= (3, 11)):
        raise ValueError("需要 Python 3.11+ -IBS")
    os.umask(0o077)
    PUSH["push"](args, lambda: read_token(args.token_stdin))


if __name__ == "__main__":
    try:
        main()
    except PUSH["PushError"] as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt):
        sys.exit("公开种子上传中止，请检查 -IBS、普通用户、输入、独立摘要及授权。")
