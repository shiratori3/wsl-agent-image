"""公开瘦种子只允许从两个已审入口中选择，不从发行版参数拼接路径。"""

import argparse
import os
from pathlib import Path
import runpy
import stat


LIB = Path(__file__).resolve().parent
DISTROS = ("debian-13", "ubuntu-24.04")
TARGETS = runpy.run_path(str(LIB / "targets.py"))
CACHE = runpy.run_path(str(LIB / "public_cache.py"))
DEBIAN_BASE = runpy.run_path(str(LIB / "native_inputs.py"))["BASE"]


class InvalidInput(ValueError):
    """仅报告本地清单中的名称，不转发网络或子进程异常。"""


def check_layout(cache, distro):
    product = TARGETS["target"](distro)
    ubuntu = distro == TARGETS["UBUNTU"]
    base = TARGETS["NOBLE_BASE"] if ubuntu else DEBIAN_BASE
    marker = f".prefetch-{distro}"
    other = TARGETS["DEBIAN"] if ubuntu else TARGETS["UBUNTU"]
    other_root = Path(TARGETS["target"](other)["cache"]).name
    error = f"请选择空目录或独立的 {product['name']} {product['version']} 应用缓存"
    names = cache.entries()
    allowed = {"apps", "components", "skills", "system", base, marker}
    if ubuntu:
        allowed.update(("metadata", "tools"))
        # 没有产品标记的纯应用目录属于旧 Debian 预取；Ubuntu 构建缓存须带对应基包。
        if names and marker not in names and base not in names:
            raise InvalidInput(error)
    if names - allowed or any(part.startswith((other_root, ".prefetch-"))
                              or "-reproduce-windows" in part or "-reproduce-root-windows" in part
                              for part in cache.path.parts):
        raise InvalidInput(error)
    try:
        root = cache._root()
        if base in names:
            info = os.stat(base, dir_fd=root, follow_symlinks=False)
            CACHE["_safe"](info)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise InvalidInput(error)
        for name in names - {base}:
            with CACHE["_walk"]((name,), root) as fd:
                if fd is None or (name == marker and
                                  (stat.S_IMODE(os.fstat(fd).st_mode) != 0o700 or os.listdir(fd))):
                    raise InvalidInput(error)
        # 首次下载前绑定空目录；只读预取和装配都不能写入。
        if not names and not cache.check_only:
            os.mkdir(marker, 0o700, dir_fd=root)
            os.fsync(root)
    except (OSError, ValueError):
        raise InvalidInput(error) from None


class _Distro(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, "_distro_selected", False):
            parser.error("不能重复指定发行版")
        namespace._distro_selected = True
        setattr(namespace, self.dest, values)


def add_distro(parser):
    parser.add_argument("--distro", choices=DISTROS, action=_Distro, default="debian-13",
                        help="默认 debian-13；Ubuntu 尚未开放发布和下载")


def public_seed(distro):
    if distro == "debian-13":
        return runpy.run_path(str(LIB / "public_seed.py"))
    if distro == "ubuntu-24.04":
        return runpy.run_path(str(LIB / "noble_public_seed.py"))
    raise ValueError("不支持的公开种子目标")
