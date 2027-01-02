#!/usr/bin/env python3
"""从已批准的私有 GHCR 按摘要只取 Core。无 Docker、不解包、不上传。"""

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import time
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
        # 为 gh auth token 的单个行尾和超长检测预留空间，不剥除其他空白。
        token = sys.stdin.buffer.read(4099).decode("ascii")
        token = re.sub(r"\r?\n\Z", "", token)
    else:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("GitHub 令牌（读取私有包）：")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", token):
        raise ValueError("GitHub 令牌格式无效")
    return token


def issue_grant(client, package_id, digest):
    """仅由本机可信调用者使用。返回值只能经保密管道交付，不能打印或落盘。"""
    OCI["require_digest"](digest)
    if not client.private() or client.package_id != package_id or client._repository != OCI["PACKAGE"]:
        raise ValueError("签发端私有包身份不符")
    # 仅向注册表申请指定仓库的 pull，不把 GitHub 账号令牌交给运行时。
    bearer = client._auth()["Authorization"].removeprefix("Bearer ")
    return json.dumps([OCI["PACKAGE"], package_id, digest, int(time.time()), bearer]).encode("ascii")


def delegated_reader(registry, package_id, digest):
    # 由可信本机在管道另一端核验 REST 元数据；管道本身必须已认证并加密。
    if not stat.S_ISFIFO(os.fstat(0).st_mode):
        raise ValueError("临时拉取授权只允许通过管道传入")
    data = sys.stdin.buffer.read(8193)
    if len(data) > 8192:
        raise ValueError("临时授权过长")
    package, number, pin, issued, bearer = json.loads(data)
    if (package != OCI["PACKAGE"] or type(number) is not int or number != package_id or pin != digest
            or type(issued) is not int or not -30 <= time.time() - issued <= 180
            or not isinstance(bearer, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}=*", bearer)):
        raise ValueError("临时拉取授权与目标不符或已过期")

    class Reader(registry):
        def private(self):
            # 接收端不能拿 GHCR bearer 调 GitHub API，只接受签发端刚核过的包。
            if not -30 <= time.time() - issued <= 180:
                raise ValueError("请从可信本机重新取得临时授权")
            return True

        def _auth(self, *, push=False):
            if push:
                raise ValueError("临时拉取授权不可用于写入")
            self.private()
            return {"Authorization": "Bearer " + bearer}

    reader = Reader(package, package.split("/")[0], "unused", readonly_pat=True)
    reader._package_id = number
    return reader


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--distro", required=True, choices=("debian-13", "ubuntu-24.04"))
    parser.add_argument("--revision", required=True, help="已审批的种子来源提交 SHA（40 位）")
    parser.add_argument("--digest", required=True, help="独立 OCI 清单摘要 sha256:…")
    parser.add_argument("--baseline-sha256", required=True, help="独立 baseline.json 摘要")
    parser.add_argument("--seed-sha256", required=True, help="独立 Core 归档摘要")
    parser.add_argument("--publisher", required=True, choices=("local", "workflow"), help="独立核准的发布来源")
    parser.add_argument("--recipe-sha256", required=True, help="发布回执的 recipe，不是当前源码配方")
    parser.add_argument("--system-sha256", help="仅 local 必填，发布回执的 system_sha")
    parser.add_argument("--package-id", type=int, required=True, help="独立核准的私有包数字 ID")
    parser.add_argument("--output", type=Path, required=True, help="私有父目录下不存在的子目录")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--token-stdin", action="store_true", help="仅从管道读取单行令牌，可带一个末尾换行，默认隐藏输入")
    mode.add_argument("--grant-stdin", action="store_true", help="仅从可信本机的加密通道接收已核验包身份的临时拉取授权")
    args = parser.parse_args()
    if (not sys.flags.isolated or not sys.flags.dont_write_bytecode or sys.version_info < (3, 11)
            or os.getuid() != os.geteuid() or os.getgid() != os.getegid()):
        raise ValueError("请以相同真实和有效身份运行 Python 3.11+，使用 -IB")
    os.umask(0o077)
    OCI["private_parent"](args.output)
    OCI["require_digest"](args.digest)
    OCI["require_hash"](args.revision, 40)
    OCI["require_hash"](args.baseline_sha256)
    receipt = OCI["CoreReceipt"](args.publisher, args.recipe_sha256, args.seed_sha256, args.system_sha256)
    if args.package_id <= 0:
        raise ValueError("需要有效的私有包 ID")
    registry = runpy.run_path(str(LIB / "seed_registry.py"))["Registry"]
    owner = OCI["PACKAGE"].split("/")[0]
    client = (delegated_reader(registry, args.package_id, args.digest) if args.grant_stdin else
              registry(OCI["PACKAGE"], owner, read_token(args.token_stdin), readonly_pat=True))
    if client.private() is not True or type(client.package_id) is not int or client.package_id != args.package_id:
        raise ValueError("包 ID 与独立审批记录不符")
    OCI["fetch"](client, args.distro, args.revision, args.digest, args.baseline_sha256,
                 args.output, receipt=receipt)
    print(f"OK 已静态核验 {args.distro} Core：{args.output / OCI['core_name'](args.distro)}")
    if os.getuid() == 0:
        print("当前是 root，仅完成拉取；archive 必须另用普通用户和该用户可读的私有副本。")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # 不把 HTTP 返回体、请求、令牌、重定向签名或第三方异常带回笔记本。
        sys.exit("拉取失败：请检查隔离模式、路径、只读授权、私有包、网络、来源及各项独立摘要。")
