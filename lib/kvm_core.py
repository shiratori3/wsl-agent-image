"""仅供同一断网 KVM 试验任务从 A 向 B 交接；不签核、不接收正式结果。"""

import json
import os
from pathlib import Path
import runpy
import shutil


LIB = Path(__file__).absolute().parent
BUILD = runpy.run_path(str(LIB / "mkosi_build.py"))
PLAN = BUILD["PLAN"]
require = BUILD["require"]
LIMIT = 256 << 20


def _private(path):
    with PLAN["directory"](path) as fd:
        require(not os.fstat(fd).st_mode & 0o077, "需要私有输入目录")
        return set(os.listdir(fd))


def _cache(cache, inventory):
    groups = {"apps", "components"}
    require(len(inventory) == 18 and _private(cache) == groups, "Core 缓存范围不符")
    for group in groups:
        with PLAN["directory"](cache / group) as fd:
            require({f"{group}/{name}" for name in os.listdir(fd)} ==
                    {name for name in inventory if name.startswith(group + "/")}, "Core 原件缺失或多余")


def _urls():
    builder = runpy.run_path(str(LIB / "app_inputs.py"))
    app = builder["app"]
    roles = app.selected_roles("core")
    urls = {"apps/" + builder["NAMES"][role]: builder["URLS"][role]
            for role in roles & app.UPSTREAM_SHA256.keys()}
    for role in (app.license_roles(roles) - {"node"}) | {"uv-apache"}:
        path, digest = builder["NOTICES"][role]
        urls[f"apps/license-{role}-{digest}.txt"] = f"https://raw.githubusercontent.com/{path}"
    for name, (path, _) in builder["SOURCES"].items():
        urls["apps/" + name] = f"https://github.com/romkatv/{path}"
    package = json.loads((LIB.parent / "components.lock.json").read_bytes())["packages"]["chezmoi"]
    urls["components/" + Path(package["url"]).name] = package["url"]
    for name, info in package["licenses"].items():
        urls["components/" + name] = info["url"]
    return urls


def locked_inputs(cache, fetch):
    PLAN["ordinary_user"]()
    cache = cache.absolute()
    require(not _private(cache), "Core 下载目录必须为空")
    PLAN["source_hashes"](PLAN["CORE"] + ("lib/native_inputs.py",))
    inventory = runpy.run_path(str(LIB / "native_inputs.py"))["inventory"]("core")
    urls = _urls()
    require(len(inventory) == 18 and urls.keys() == inventory.keys()
            and all(url.startswith("https://") for url in urls.values()), "Core 原件来源不符")
    for group in ("apps", "components"):
        (cache / group).mkdir(mode=0o700)
    left = PLAN["MAX_BYTES"]
    for name, digest in inventory.items():
        dest = cache / name
        limit = min(LIMIT, left)
        require(limit > 0, "Core 原件总量超限")
        previous = os.umask(0o077)
        try:
            fetch(urls[name], dest, limit)
        finally:
            os.umask(previous)
        info = BUILD["ordinary"](dest)
        require(info.st_uid == os.getuid() and 0 < info.st_size <= limit
                and BUILD["file_sha"](dest) == digest, "Core 原件大小或摘要不符")
        left -= info.st_size
    _cache(cache, inventory)


def _payload(raw, stage, pins):
    runpy.run_path(str(LIB / "mkosi_git.py"))["inspect_private"](raw, pins)
    (stage / "payload").mkdir()
    runpy.run_path(str(LIB / "mkosi_core.py"))["prepare"](raw, stage / "payload/inputs", pins)


def _check(stage, meta, expected):
    require(BUILD["record"](stage / BUILD["JOB"], expected) == meta, "试验清单变化")
    identity, sources = BUILD["recipe"]("core")
    require(identity == meta["recipe"] and identity["phase"] == "restore", "Core 配方变化")
    actual = BUILD["files"](stage)
    BUILD["check_layout"](actual, "core", sources)
    require(actual == meta["files"] and actual["base.tar.gz"] == meta["archive_sha256"]
            and actual["mkosi.conf"] == identity["config"]
            and actual["finalize.chroot"] == identity["sources"]["lib/mkosi-finalize.chroot"]
            and actual["payload/phase"] == BUILD["sha"](b"restore\n")
            and "payload/inputs/system" not in actual, "Core 试验工作包内容不符")
    for name in sources:
        require(actual[BUILD["build_path"](name)] == identity["sources"][name], "投递源码不符")


def prepare(job, archive, digest, cache, bundles, pins):
    """调用方负责同任务隔离、A 已关机和归档独立验收；这里只复制字节并核对摘要。"""
    PLAN["ordinary_user"]()
    BUILD["pin"](digest)
    job, archive, cache, bundles = (path.absolute() for path in (job, archive, cache, bundles))
    require(not BUILD["ordinary"](archive).st_mode & 0o222, "A 的归档必须只读")
    identity, sources = BUILD["recipe"]("core")
    inventory = identity["cache"]
    _cache(cache, inventory)
    names = runpy.run_path(str(LIB / "native_inputs.py"))["bundles"]()
    require(isinstance(pins, dict) and pins.keys() == names.keys()
            and _private(bundles) == {Path(name).name for name in names}, "需要两份独立锁定的 bundle")
    pins = {name: BUILD["pin"](value) for name, value in pins.items()}
    require(not any(job.is_relative_to(root) for root in (cache, bundles)), "工作包不能写入输入目录")
    with BUILD["new_output"](job) as (work, stage):
        base = stage / "base.tar.gz"
        BUILD["copy_archive"](archive, base)
        require(BUILD["file_sha"](base) == digest, "A 的归档摘要不符")
        raw = work / "raw"
        BUILD["write_snapshot"](cache, raw, inventory, pins, bundles)
        _payload(raw, stage, pins)
        (stage / "mkosi.conf").write_bytes(BUILD["config"]("core"))
        (stage / "payload/phase").write_bytes(b"restore\n")
        shutil.copyfile(LIB / "mkosi-finalize.chroot", stage / "finalize.chroot")
        for name in sources:
            dest = stage / BUILD["build_path"](name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(LIB.parent / name, dest)
        for path in stage.rglob("*"):
            require(not path.is_symlink() and (path.is_dir() or path.is_file()), "工作包路径异常")
            path.chmod(0o755 if path.is_dir() or path == stage / "finalize.chroot" else 0o644)
        # 沿用介质上的清单槽位，不生成正式父记录；正式入口必须拒绝此格式。
        meta = {"format": "wsl-agent-kvm-core-trial-v1", "stage": "trial-a-to-b",
                "approved": False, "publish": False, "recipe": identity, "archive_sha256": digest,
                "bundle_sha256": pins, "files": BUILD["files"](stage)}
        expected = PLAN["digest"](meta)
        with (stage / BUILD["JOB"]).open("xb") as out:
            out.write(PLAN["encode"](meta))
        _check(stage, meta, expected)
        return expected
