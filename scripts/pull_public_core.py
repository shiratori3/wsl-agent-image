#!/usr/bin/env python3
"""按登记记录摘要匿名拉取并核验瘦种子；不解包、不执行、不发布。"""

import argparse
import os
from pathlib import Path
import runpy
import sys


TARGETS = runpy.run_path(str(Path(__file__).resolve().parents[1] / "lib/public_targets.py"))


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数错误；只接受公开签核摘要和输出路径，不接受凭据。\n")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    TARGETS["add_distro"](parser)
    parser.add_argument("--release-sha256", required=True, help="独立核准的登记记录 SHA-256，不是归档摘要")
    parser.add_argument("--output", required=True, type=Path, help="私有目录（0700）下尚不存在的输出目录绝对路径")
    args = parser.parse_args()
    if (not sys.flags.isolated or not sys.flags.dont_write_bytecode or not sys.flags.no_site
            or sys.version_info < (3, 11) or os.getuid() != os.geteuid() or os.getgid() != os.getegid()):
        raise ValueError("需要隔离解释器和一致的真实、有效身份")
    os.umask(0o077)
    public = TARGETS["public_seed"](args.distro)
    if args.distro == "ubuntu-24.04" and not public["APPROVED_RELEASES"]:
        sys.exit("Ubuntu 尚无公开签核登记，未联网。")
    digest = public["fetch"](args.release_sha256, args.output)
    label = "Debian 13" if args.distro == "debian-13" else "Ubuntu 24.04"
    print(f"已核验 {label} 瘦种子，未解包，不可直接导入。SHA-256:", digest)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("公开 Core 拉取失败。请检查 -IBS、签核登记、独立摘要、路径和网络；不会尝试私有认证。")
