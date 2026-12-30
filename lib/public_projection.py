"""只在普通用户私有目录中将正式 Debian Core 投影为不可启动的单层种子。"""

import argparse
import fcntl
import os
from pathlib import Path
import runpy
import sys
import tempfile


LIB = Path(__file__).resolve().parent
BUILD = runpy.run_path(str(LIB / "mkosi_build.py"))
PLAN = BUILD["PLAN"]
TREE = runpy.run_path(str(LIB / "archive_tree.py"))
notices = runpy.run_path(str(LIB / "docker_notices.py"))["notices"]
NAME = "debian13-public-seed.tar.gz"
MARKER = "debian13-public-seed-v2\n"


def roots(image):
    if (image["DISTRO"], image["PROFILE"]) != ("debian-13", "core"):
        raise ValueError("只允许 Debian 13 Core 投影")
    return {*image["RUNTIME_DIRS"], image["APP_DOC"].rstrip("/"), *image["CHEZ_FILES"],
            *image["LEAN_LINKS"], *(image["AGENT"] + ".local/bin/" + role
                                     for role in ("mise", "bun", "uv", "uvx", "lightpanda"))}


def docker_recipe():
    inputs = runpy.run_path(str(LIB / "native_inputs.py"))
    baseline = runpy.run_path(str(LIB / "baseline.py"))
    # 复用锁定系统层身份和两种后端共用的 Core 模板，不把 mkosi 工作包伪作 Docker 输入。
    templates = runpy.run_path(str(LIB / "mkosi_core.py"))["SOURCES"]
    files = templates + PLAN["CORE"] + (
        "lib/reproduce.sh", "lib/reproduce.py", "lib/system.lock", "lib/delivery_docs.py",
        "lib/upgrade_payload.py", "lib/system-cache.sh", "lib/native_inputs.py",
    )
    identity = {
        "backend": "docker-locked", "stage": "core", "distro": "debian-13", "architecture": "amd64",
        "baseline": BUILD["sha"](baseline["manifest"]("debian-13", "0" * 64)),
        "sources": PLAN["source_hashes"](files), "system": inputs["inventory"]("baseline"),
        "apps": inputs["inventory"]("core"), "bundles": inputs["bundles"](),
    }
    return PLAN["digest"](identity), inputs["SYSTEM_SHA256"]


def docker_result(core_sha):
    """按受审源码复算 Docker Core 身份；构建出处由维护者在登记前另行核实。"""
    core_sha = BUILD["pin"](core_sha)
    locked, system_lock = docker_recipe()
    return dict(format="wsl-agent-docker-core-v1", backend="docker-locked", stage="core", distro="debian-13",
                recipe=locked, system_lock_sha256=system_lock, archive_sha256=core_sha)


def recipe(backend="mkosi-v26"):
    files = ("lib/public_projection.py",
             "lib/docker_notices.py", "lib/archive_tree.py", "lib/archive_backend.py")
    identity = {"format": MARKER, "sources": PLAN["source_hashes"](files),
                "notices": {k: BUILD["sha"](v) for k, v in notices().items()}}
    if backend == "mkosi-v26":
        identity.update(baseline=PLAN["digest"](BUILD["recipe"]("baseline")[0]),
                        core=PLAN["digest"](BUILD["recipe"]("core")[0]))
    elif backend == "docker-locked":
        checks = ("lib/mkosi_build.py", "lib/native_plan.py")
        identity.update(backend=backend, core=docker_recipe()[0], checks=PLAN["source_hashes"](checks))
    else:
        raise ValueError("未知 Core 后端")
    return PLAN["digest"](identity)


def image_module():
    return runpy.run_path(str(LIB.parent / "image.py"), init_globals={"DISTRO": "debian-13", "PROFILE": "core"})


def verify(path, digest):
    if BUILD["file_sha"](path) != BUILD["pin"](digest):
        raise ValueError("公开种子归档摘要不符")
    # 直接按归档摘要消费时没有发布登记，仍须核对仓库系统锁的固定摘要。
    runpy.run_path(str(LIB / "native_inputs.py"))["inventory"]("baseline")
    image_module()["verify_image"](path, locked=True, public_seed=True)
    BUILD["check_metadata"](path, "core")


def project(source, result_sha, output):
    PLAN["ordinary_user"]()
    result = BUILD["record"](source / BUILD["RESULT"], result_sha)
    if result != BUILD["result"]("core", result["job_sha256"], result["archive_sha256"], result["runtime_sha256"]):
        raise ValueError("需要正式 Debian Core 记录")
    return _project(source / "core.tar.gz", result, output)


def project_docker(core, core_sha, output):
    PLAN["ordinary_user"]()
    if not core.is_absolute() or core.name != "debian13-agent.tar.gz":
        raise ValueError("需要锁定 Debian Core 原名归档的绝对路径")
    return _project(core, docker_result(core_sha), output)


def _project(source, result, output):
    backend = result.get("backend", "mkosi-v26")
    projection = recipe(backend)
    with BUILD["new_output"](output) as (work, stage):
        core = work / "core.tar.gz"
        size = BUILD["ordinary"](source).st_size
        if not 0 < size <= 4 << 30:
            raise ValueError("Core 归档大小异常")
        runpy.run_path(str(LIB / "archive_backend.py"))["snapshot"](source, result["archive_sha256"], core, size=size)
        BUILD["verify_archive"]("core", core, result["archive_sha256"])
        image = image_module()
        entries = {name: (data, 0o644, 0, None) for name, data in notices().items()}
        entries[image["MARKER"]] = MARKER.encode(), 0o644, 0, None
        seed = stage / NAME
        TREE["rewrite"](core, seed, entries, roots(image) | entries.keys())
        digest = BUILD["file_sha"](seed)
        verify(seed, digest)
        size = seed.stat().st_size
    print(f"后端={backend} Core 配方={result['recipe']} 投影配方={projection} 种子 SHA-256={digest} 字节={size}")


def prefetch(cache):
    """显式联网阶段只补 Core 应用；离线装配本身始终不联网。"""
    PLAN["ordinary_user"]()
    cache = cache.absolute()
    inputs = runpy.run_path(str(LIB / "native_inputs.py"))
    inputs["inventory"]("baseline")
    files = inputs["inventory"]("core")
    bundles = inputs["bundles"]()
    reproduce = runpy.run_path(str(LIB / "reproduce.py"))
    with PLAN["directory"](cache) as fd, tempfile.TemporaryDirectory(dir=cache.parent) as tmp:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not os.path.samestat(cache.stat(), os.fstat(fd)):
            raise ValueError("缓存目录发生变化")
        work = Path(tmp)
        for group in ("apps", "components"):
            folder = cache / group
            folder.mkdir(mode=0o700, exist_ok=True)
            with PLAN["directory"](folder):
                pass
        for name in files.keys() | bundles.keys():
            path = cache / name
            if os.path.lexists(path):
                info = BUILD["ordinary"](path)
                if not info.st_size or info.st_uid != os.getuid():
                    raise ValueError(f"缓存原件为空或属主不符：{name}")
        backend = runpy.run_path(str(LIB / "archive_backend.py"))
        archive = runpy.run_path(str(LIB / "archive_apps.py"))
        with backend["isolated"](work):
            # 在 Git fetch 之前拒绝额外引用，避免预取命中离线端不接受的旧 bundle。
            with archive["_directory"](cache / "apps") as apps:
                for name, commit in bundles.items():
                    if (cache / name).exists():
                        with tempfile.TemporaryDirectory(dir=work) as scratch:
                            archive["_bundle"](apps, Path(scratch), Path(scratch) / "checked.bundle", commit)
            reproduce["build"](work, cache, None, None, profile="core", mode="apps")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    project_args = actions.add_parser("project", allow_abbrev=False)
    origin = project_args.add_mutually_exclusive_group(required=True)
    origin.add_argument("--source", type=Path, help="正式 mkosi v26 Core 结果目录")
    origin.add_argument("--core", type=Path, help="锁定 Docker Core 归档绝对路径")
    pin = project_args.add_mutually_exclusive_group(required=True)
    pin.add_argument("--result-sha256", help="独立可信的 mkosi 结果记录摘要")
    pin.add_argument("--core-sha256", help="独立可信的 Docker Core 归档摘要")
    project_args.add_argument("--output", type=Path, required=True)
    actions.add_parser("prefetch", allow_abbrev=False).add_argument("--cache", type=Path, required=True)
    args = parser.parse_args()
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site):
        parser.error("须使用 python3 -IBS")
    os.umask(0o077)
    if args.action == "project":
        if (args.core is None) != (args.core_sha256 is None):
            parser.error("--core 只配 --core-sha256；--source 只配 --result-sha256")
        if args.core is not None:
            project_docker(args.core, args.core_sha256, args.output)
        else:
            project(args.source.absolute(), args.result_sha256, args.output)
    else:
        prefetch(args.cache)
