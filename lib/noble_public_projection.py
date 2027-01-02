"""仅在普通用户私有目录内投影锁定的 Ubuntu 24.04 Docker Core，不启动归档。"""

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import sys
import tarfile


LIB = Path(__file__).resolve().parent
BUILD = runpy.run_path(str(LIB / "mkosi_build.py"))
PLAN = BUILD["PLAN"]
TREE = runpy.run_path(str(LIB / "archive_tree.py"))
DOCKER = runpy.run_path(str(LIB / "noble_docker_notices.py"))
AUDIT = runpy.run_path(str(LIB / "kvm_noble_audit.py"))
BASELINE = runpy.run_path(str(LIB / "baseline.py"))
TOOLS = runpy.run_path(str(LIB / "noble_tools.py"))
notices = DOCKER["notices"]
DISTRO = "ubuntu-24.04"
NAME = "ubuntu2404-public-seed.tar.gz"
MARKER = "ubuntu2404-public-seed-v2\n"
SOURCE_DIR = "etc/apt/sources.list.d"
# build.sh 的锁定阶段强制 official；不接受 base.sh 在滚动构建中使用的镜像源。
DOCKER_SOURCES = b"""Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: noble
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc 9DC858229FC7DD38854AE2D88D81803C0EBFCD88
"""
APT_FILES = {
    BASELINE["DOCKER_KEY"]: (DOCKER["TARGETS"]["target"](DISTRO)["docker_key"], 0o644),
    SOURCE_DIR + "/ubuntu.sources": (BUILD["sha"]((LIB.parent / "assets/base/ubuntu.sources").read_bytes()), 0o644),
    SOURCE_DIR + "/docker.sources": (BUILD["sha"](DOCKER_SOURCES), 0o644),
}
APT_DIRS = {"etc", "etc/apt", SOURCE_DIR, "etc/apt/keyrings", "etc/apt/auth.conf.d", "etc/apt/apt.conf.d"}


def roots(image):
    if (image["DISTRO"], image["PROFILE"]) != (DISTRO, "core"):
        raise ValueError("只允许 Ubuntu 24.04 Core 投影")
    return {*image["RUNTIME_DIRS"], image["APP_DOC"].rstrip("/"), *image["CHEZ_FILES"],
            *image["LEAN_LINKS"], *(image["AGENT"] + ".local/bin/" + role
                                     for role in ("mise", "bun", "uv", "uvx", "lightpanda"))}


def docker_recipe():
    inputs = runpy.run_path(str(LIB / "native_inputs.py"))
    templates = runpy.run_path(str(LIB / "mkosi_core.py"))["SOURCES"]
    files = templates + PLAN["CORE"] + (
        "lib/reproduce.sh", "lib/reproduce.py", BUILD["NOBLE_LOCK"], "lib/kvm_noble_audit.py",
        "lib/system-cache.sh", "lib/native_inputs.py", "lib/noble_cache.py",
        "lib/kvm_noble.py", "lib/kvm_materials.py", "lib/mkosi_core.py", "lib/archive_apps.py",
    )
    # 只使用 Noble 的原件清单，不引用试构建的工作包、配置或结果。
    identity = {
        "backend": "docker-locked", "stage": "core", "distro": DISTRO, "architecture": "amd64",
        "baseline": BUILD["sha"](BASELINE["manifest"](DISTRO, "0" * 64)),
        "sources": PLAN["source_hashes"](files),
        "system": runpy.run_path(str(LIB / "kvm_noble.py"))["inventory"](),
        "apps": inputs["inventory"]("core"), "bundles": inputs["bundles"](),
    }
    return PLAN["digest"](identity), DOCKER["TARGETS"]["NOBLE_LOCK_SHA256"]


def docker_result(core_sha):
    core_sha = BUILD["pin"](core_sha)
    locked, system_lock = docker_recipe()
    return dict(format="wsl-agent-docker-core-v1", backend="docker-locked", stage="core", distro=DISTRO,
                recipe=locked, system_lock_sha256=system_lock, archive_sha256=core_sha)


def recipe(backend="docker-locked"):
    if backend != "docker-locked":
        raise ValueError("Ubuntu 投影只支持锁定 Docker Core")
    files = ("lib/noble_public_projection.py", "lib/noble_docker_notices.py", "lib/docker_notices.py",
             "lib/archive_tree.py", "lib/archive_backend.py", "lib/kvm_noble_audit.py",
             "lib/mkosi_build.py", "lib/native_plan.py")
    return PLAN["digest"]({"format": MARKER, "backend": backend, "core": docker_recipe()[0],
                           "sources": PLAN["source_hashes"](files),
                           "notices": {k: BUILD["sha"](v) for k, v in notices().items()}})


def image_module():
    return runpy.run_path(str(LIB.parent / "image.py"), init_globals={"DISTRO": DISTRO, "PROFILE": "core"})


def _check_apt(archive, item, name):
    if name in APT_DIRS:
        if not item.isdir() or item.uid or item.gid or item.mode & 0o7022:
            raise ValueError(f"APT 父目录类型、属主或权限不符：{name}")
        return
    if not name.startswith("etc/apt/"):
        return
    if (name in ("etc/apt/sources.list", "etc/apt/apt.conf") or name.startswith("etc/apt/auth.conf")
            or name.startswith(SOURCE_DIR + "/") and name not in APT_FILES
            or name.startswith("etc/apt/keyrings/") and name not in APT_FILES):
        raise ValueError(f"发现额外 APT 源、密钥或认证配置：{name}")
    if name.startswith("etc/apt/apt.conf.d/"):
        # 保留发行版配置片段，但不允许重定向源或认证文件、引入外部配置或带凭据的代理。
        if not item.isfile() or item.uid or item.gid or item.mode & 0o7022 or item.size > 1 << 20:
            raise ValueError(f"APT 配置片段元数据不符：{name}")
        with archive.extractfile(item) as stream:
            data = stream.read()
        if re.search(rb'(?i)\b(?:sourcelist|sourceparts|netrc|netrcparts)\b|#include|://[^/\s"]+@'
                     rb'|\b(?:dir|etc|rootdir)\s+"', data):
            raise ValueError(f"APT 配置片段包含源或认证覆盖：{name}")


def check_metadata(path, *, original=False):
    """原 Core 尚未补入七份通知；种子和三个档位的装配结果均须完整保留。"""
    AUDIT["check_metadata"](path, "core")
    files = TOOLS["files"]()
    files.update(APT_FILES)
    files[DOCKER["COPYRIGHT"]] = DOCKER["COPYRIGHT_SHA256"], 0o644
    if not original:
        files.update({name: (BUILD["sha"](data), 0o644) for name, data in notices().items()})
    status = "var/lib/dpkg/status"
    pending = {*files, status}
    protected = pending | {AUDIT["STATES"]}
    with tarfile.open(path, "r|gz") as archive:
        for item in archive:
            name = str(PurePosixPath(item.name))
            _check_apt(archive, item, name)
            if item.islnk() and str(PurePosixPath(item.linkname)) in protected:
                raise ValueError(f"系统文件存在额外硬链接：{name}")
            if name not in files and name != status:
                continue
            if (name not in pending or not item.isfile() or item.uid != 0 or item.gid != 0
                    or not 0 < item.size <= 32 << 20 or item.mode & 0o7022):
                raise ValueError(f"系统文件重复或元数据不符：{name}")
            pending.remove(name)
            with archive.extractfile(item) as stream:
                if name == status:
                    try:
                        BASELINE["check_packages"](stream.read(), DISTRO)
                    except (KeyError, ValueError) as exc:
                        raise ValueError("dpkg status 与 Ubuntu 系统锁不符") from exc
                else:
                    digest, mode = files[name]
                    if item.mode != mode or hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                        kind = "APT" if name in APT_FILES else "系统"
                        raise ValueError(f"{kind}文件权限或摘要不符：{name}")
    if pending:
        raise ValueError("缺少 Ubuntu 系统文件：" + ", ".join(sorted(pending)))


def verify(path, digest, *, seed_input=False):
    if BUILD["file_sha"](path) != BUILD["pin"](digest):
        raise ValueError("Ubuntu 公开种子归档摘要不符")
    # 公开种子分支还会调用本模块的 check_metadata，避免在此重复扫描大归档。
    image_module()["verify_image"](path, locked=True, public_seed=True, seed_input=seed_input)


def project_docker(core, core_sha, output):
    PLAN["ordinary_user"]()
    if not core.is_absolute() or core.name != "ubuntu2404-agent.tar.gz":
        raise ValueError("需要锁定 Ubuntu Core 原名归档的绝对路径")
    result = docker_result(core_sha)
    projection = recipe()
    with BUILD["new_output"](output) as (work, stage):
        source = work / "core.tar.gz"
        size = BUILD["ordinary"](core).st_size
        if not 0 < size <= 4 << 30:
            raise ValueError("Core 归档大小异常")
        runpy.run_path(str(LIB / "archive_backend.py"))["snapshot"](core, core_sha, source, size=size)
        image = image_module()
        image["verify_image"](source, locked=True)
        check_metadata(source, original=True)
        entries = {name: (data, 0o644, 0, None) for name, data in notices().items()}
        entries[image["MARKER"]] = MARKER.encode(), 0o644, 0, None
        seed = stage / NAME
        TREE["rewrite"](source, seed, entries, roots(image) | entries.keys())
        digest = BUILD["file_sha"](seed)
        verify(seed, digest)
        size = seed.stat().st_size
    print(f"后端=docker-locked Core 配方={result['recipe']} 投影配方={projection} 种子 SHA-256={digest} 字节={size}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    project = actions.add_parser("project", allow_abbrev=False)
    project.add_argument("--core", type=Path, required=True)
    project.add_argument("--core-sha256", required=True)
    project.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site):
        parser.error("须使用 python3 -IBS")
    os.umask(0o077)
    project_docker(args.core, args.core_sha256, args.output)
