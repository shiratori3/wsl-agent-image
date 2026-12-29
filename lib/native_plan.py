"""普通用户离线审计 Debian 原生构建输入。没有安装、交接或发布入口。"""

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys


ROOT = Path(__file__).absolute().parents[1]
CACHE = ROOT / ".tmp/debian13-agent-reproduce"
NOBLE_CACHE = ROOT / ".tmp/ubuntu2404-agent-reproduce"
SYSTEM = (
    "lib/native_inputs.py", "lib/native_plan.py", "lib/native_probe.py", "lib/native_probe_inner.py",
    "lib/system.lock", "lib/targets.py", "lib/base.sh", "lib/base_audit.py", "lib/baseline.py",
    "assets/base/debian.sources", "assets/base/policy-rc.d",
)
CORE = (
    "lib/app_inputs.py", "lib/profiles.py", "lib/provision-apps.sh", "lib/team.py",
    "lib/official_history.py", "components.lock.json", "prepare_components.py", "image.py",
    "assets/apps/provision.py", "assets/apps/magpie-plugins.lock.json",
)
# Linux UAPI。旧内核不支持不可执行封印时拒绝，不退回具名暂存文件。
NOEXEC = getattr(os, "MFD_NOEXEC_SEAL", 0x0008)
EXEC_SEAL = getattr(fcntl, "F_SEAL_EXEC", 0x0020)
MAX_BYTES = 1 << 30
BUNDLE_LIMIT = 128 << 20


def require(ok):
    if not ok:
        raise ValueError("原生输入审计拒绝")


def ordinary_user():
    require(os.getuid() == os.geteuid() != 0 and os.getgid() == os.getegid() != 0)


def source_hashes(files):
    # 入口本身和检出必须已经过审且不允许并发写。先核对全部依赖，再加载仓库代码。
    paths = {name: ROOT / name for name in files}
    for path in paths.values():
        require(path.resolve(strict=True) == path and path.is_file() and path.stat().st_nlink == 1)
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}


def encode(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def digest(record):
    return hashlib.sha256(encode(record)).hexdigest()


def draft(stage):
    """核对选材的草案身份，不是可复用基线配方；没有可信运行时前不能补全。"""
    ordinary_user()
    require(stage in ("baseline", "core"))
    core = stage == "core"
    files = SYSTEM + CORE if core else SYSTEM
    sources = source_hashes(files)
    inputs = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
    inventory = inputs["inventory"](stage)
    bundles = inputs["bundles"]() if core else {}
    baseline = digest(draft("baseline")) if core else None
    require(source_hashes(files) == sources)
    return {
        "format": "wsl-agent-native-input-draft-v1", "distro": "debian-13", "architecture": "amd64",
        "stage": stage, "source_sha256": sources, "cache_sha256": inventory,
        "unverified_bundles": bundles, "baseline_draft_sha256": baseline,
        "runtime_sha256": None, "executable": False,
    }


@contextmanager
def directory(path):
    require(path.is_absolute() and ".." not in path.parts)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and not info.st_mode & 0o022)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def bundle_directory(source, expected, cache):
    """独立来源只含两个固定提交的原件；与缓存分开打开，不接受其子目录。"""
    source = source.absolute()
    require(source.anchor == "/" and not any(source.is_relative_to(p) for p in (cache.absolute(), CACHE, NOBLE_CACHE)))
    with directory(source) as fd:
        require(set(os.listdir(fd)) == expected)
        yield fd


def copy_one(root, name, dest, budget, *, external_bundle=False):
    """限定缓存根下一层子目录；先以 O_PATH 排除设备、链接和管道，再打开同一对象。"""
    require(re.fullmatch(r"(?:(?:system|apps|components|tools)/)?[a-zA-Z0-9][a-zA-Z0-9.+_-]*", name))
    if external_bundle:
        require(re.fullmatch(r"[0-9a-f]{40}\.bundle", name))
        budget = min(budget, BUNDLE_LIMIT)
    else:
        require(not name.endswith(".bundle"))
    parent, _, leaf = name.rpartition("/")
    folder = os.open(parent or ".", os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
    try:
        info = os.fstat(folder)
        require(info.st_uid == os.getuid() and not info.st_mode & 0o022)
        ref = os.open(leaf, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=folder)
    finally:
        os.close(folder)
    try:
        info = os.fstat(ref)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                and not info.st_mode & 0o022 and 0 < info.st_size <= budget)
        with open(f"/proc/self/fd/{ref}", "rb", buffering=0) as src:
            require(os.path.samestat(info, os.fstat(src.fileno())))
            left = info.st_size
            while left:
                block = src.read(min(left, 1 << 20))
                require(block and dest.write(block) == len(block))
                left -= len(block)
            require(not src.read(1))
        return info.st_size
    finally:
        os.close(ref)


@contextmanager
def snapshot(path, inventory, *, bundle_pins=None, bundle_source=None):
    """单个匿名数据区按固定顺序串接原件，封印后逐段复核；退出作用域销毁。"""
    ordinary_user()
    if not hasattr(os, "memfd_create") or not hasattr(fcntl, "F_ADD_SEALS"):
        raise ValueError("需要支持 Linux memfd 和文件封印的 Python，请检查 /usr/bin/python3")
    require((bundle_pins is None) == (bundle_source is None))
    if bundle_pins is not None:
        expected = runpy.run_path(str(ROOT / "lib/native_inputs.py"))["bundles"]()
        require(bundle_pins.keys() == expected.keys() and not inventory.keys() & expected.keys())
        require(all(re.fullmatch("[0-9a-f]{64}", value) for value in bundle_pins.values()))
    manifest = inventory | (bundle_pins or {})
    require(0 < len(manifest) <= 512)
    fd = os.memfd_create("native-inputs", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING | NOEXEC)
    with os.fdopen(fd, "w+b", buffering=0) as data:
        offsets = {}
        with directory(path) as root:
            for name, expected in sorted(inventory.items()):
                require(re.fullmatch("[0-9a-f]{64}", expected))
                start = data.tell()
                size = copy_one(root, name, data, MAX_BYTES - start)
                offsets[name] = (start, size)
        if bundle_pins is not None:
            with bundle_directory(bundle_source, {Path(key).name for key in bundle_pins}, path) as root:
                for name in sorted(bundle_pins):
                    start = data.tell()
                    size = copy_one(root, Path(name).name, data, MAX_BYTES - start, external_bundle=True)
                    offsets[name] = (start, size)
        required = fcntl.F_SEAL_WRITE | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SEAL
        fcntl.fcntl(fd, fcntl.F_ADD_SEALS, required)
        seals = fcntl.fcntl(fd, fcntl.F_GET_SEALS)
        require(seals & (required | EXEC_SEAL) == required | EXEC_SEAL)
        require(not os.get_inheritable(fd) and not os.fstat(fd).st_mode & 0o111)
        data.seek(0)
        for name, (start, size) in offsets.items():
            require(data.tell() == start)
            check = hashlib.sha256()
            left = size
            while left:
                block = data.read(min(left, 1 << 20))
                require(block)
                check.update(block)
                left -= len(block)
            require(check.hexdigest() == manifest[name])
        require(not data.read(1))
        yield fd, offsets


def main(args):
    if args not in (["plan"], ["audit"]):
        sys.exit("用法：python3 -IBS lib/native_plan.py plan|audit")
    for stage in ("baseline", "core"):
        record = draft(stage)
        files = record["cache_sha256"]
        if args == ["audit"]:
            with snapshot(CACHE, files) as (fd, offsets):
                print(f"{stage} 已封印并复核 {len(offsets)} 件，{os.fstat(fd).st_size} 字节")
        print(f"{stage} 选材草案 SHA-256={digest(record)}；待独立核准的 bundle：{len(record['unverified_bundles'])}")
    print("仅核对选材，未授权执行：缺少受审运行时、身份映射、隔离导出及 Core 原件证明")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception:
        sys.exit("原生选材审计失败：检查源码、缓存身份、容量、封印及独立摘要")
