"""独立 Linux KVM 测试机的 Debian 基线试点：只验材、制备介质和接收字节，不启动虚拟机。"""

import argparse
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile


LIB = Path(__file__).absolute().parent
BUILD = runpy.run_path(str(LIB / "mkosi_build.py"))
require, pin = BUILD["require"], BUILD["pin"]
GUEST = "debian-13-nocloud-amd64-20261217-2695.raw"
GUEST_SHA512 = ("ba009ebd5952c005f3b0fdf99b37562e4f275cd0ec202d7586f35369b658668d"
                "5f36576cb9e8a5541c72d43cde82592e62dcdcff082b9b1f2ef6e47d6b5ab0fa")
SOURCE = "mkosi_26.orig.tar.gz"
SOURCE_SHA256 = "3a906ad0bd8903638ff8979878b96897df5a0b0ac04b9f98360a460235c38276"
# 固定提交的递归 Git 树中，bin/mkosi 和 mkosi/ 下所有非目录项的规范清单。
COMMIT = "84af20892b61c8e177e391f997ded8b4cb5514f2"
RUNTIME_TREE = "1908da125b4681f0369594540458c6772c1c27f11c531fe8a09958416ecc0e5b"
GUEST_SCRIPT = LIB / "mkosi-pilot-guest.sh"
MEDIA_SIZE = 640 << 20
RETURN_SIZE = 2 << 30
CHUNK = 1 << 20


def copy_guest(path, dest, expected):
    """外部签核的 SHA-256 与 Debian 公布的 SHA-512 必须同时命中同一副本。"""
    pin(expected)
    size = BUILD["ordinary"](path).st_size
    require(0 < size <= 4 << 30, "客体原件大小异常")
    a, b = hashlib.sha256(), hashlib.sha512()
    with path.open("rb") as src, dest.open("xb") as out:
        while size:
            block = src.read(min(size, CHUNK))
            require(block, "客体原件提前结束")
            a.update(block)
            b.update(block)
            out.write(block)
            size -= len(block)
        require(not src.read(1) and a.hexdigest() == expected and b.hexdigest() == GUEST_SHA512,
                "客体原件未通过独立摘要和 Debian 摘要双重核对")
    dest.chmod(0o400)


def runtime_files(source, dest):
    """只复制匹配的普通文件字节，不使用包内路径解包，不执行安装器或包内代码。"""
    require(BUILD["ordinary"](source).st_size == 433914, "mkosi 源码大小不符")
    with source.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == SOURCE_SHA256, "mkosi 源码摘要不符")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r|gz") as tar:
            extract_runtime(tar, dest)


def extract_runtime(tar, dest):
    rows, total = [], 0
    for member in tar:
        if member.isdir():
            continue
        top, _, name = member.name.partition("/")
        if name != "bin/mkosi" and not name.startswith("mkosi/"):
            continue
        require(top == "mkosi-26" and member.isfile() and not member.issparse()
                and all(part not in ("", ".", "..") for part in name.split("/")), "mkosi 运行树条目不符")
        total += member.size
        require(0 <= member.size and total <= 8 << 20 and len(rows) < 197, "mkosi 运行树超限")
        with tar.extractfile(member) as src:
            data = src.read()
        mode = "100755" if member.mode & 0o100 else "100644"
        blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        rows.append(f"{mode} {blob} {name}\n")
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as out:
            out.write(data)
        target.chmod(0o755 if mode == "100755" else 0o644)
    require(BUILD["sha"]("".join(sorted(rows)).encode()) == RUNTIME_TREE, "运行树与 mkosi v26 上游提交不符")


def media(tree, dest, *, size=None):
    # 在新建普通文件上离线填充 ext4。不调用 mount、loop、sudo 或任何客体程序。
    if size is None:
        size = MEDIA_SIZE
    require(size in (MEDIA_SIZE, 2 << 30), "未知只读盘规格")
    with dest.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.truncate(size)
    subprocess.run(
        ["/usr/sbin/mke2fs", "-q", "-t", "ext4", "-O", "^has_journal", "-E", "no_copy_xattrs", "-m", "0",
         "-L", "WSL-PILOT", "-d", tree, dest],
        cwd=tree.parent, env={"PATH": "/usr/sbin:/usr/bin", "HOME": str(tree.parent), "LC_ALL": "C"},
        stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=180,
    )
    require(BUILD["ordinary"](dest).st_size == size, "只读介质大小异常")
    dest.chmod(0o400)


def identity(job_sha, guest_sha, input_sha):
    return {"format": "wsl-mkosi-kvm-baseline-v1", "job_sha256": pin(job_sha),
            "guest": GUEST, "guest_sha512": GUEST_SHA512, "guest_sha256": pin(guest_sha),
            "mkosi_commit": COMMIT, "source_sha256": SOURCE_SHA256, "tree_sha256": RUNTIME_TREE,
            "guest_script_sha256": BUILD["sha"](GUEST_SCRIPT.read_bytes()),
            "pilot_sha256": BUILD["sha"](Path(__file__).read_bytes()),
            "input_sha256": pin(input_sha), "return_size": RETURN_SIZE}


def prepare(job, job_sha, materials, guest_sha, output):
    BUILD["PLAN"]["ordinary_user"]()
    require(BUILD["UPSTREAM"] == COMMIT and BUILD["check"](job, job_sha) == "baseline",
            "仅接收固定版本 Debian 基线工作包")
    materials = materials.absolute()
    with BUILD["new_output"](output) as (work, stage):
        copy_guest(materials / GUEST, stage / "guest.raw", guest_sha)
        tree = work / "tree"
        shutil.copytree(job, tree / "job", symlinks=True)
        BUILD["check"](tree / "job", job_sha)
        runtime_files(materials / SOURCE, tree / "tools")
        shutil.copyfile(GUEST_SCRIPT, tree / "guest.sh")
        media(tree, stage / "input.raw")
        with (stage / "return.raw").open("xb") as out:
            out.truncate(RETURN_SIZE)
        meta = identity(job_sha, guest_sha, BUILD["file_sha"](stage / "input.raw"))
        (stage / "pilot.json").write_bytes(BUILD["PLAN"]["encode"](meta))
        return BUILD["PLAN"]["digest"](meta)


def verify(pilot, expected, *, blank=True):
    BUILD["PLAN"]["ordinary_user"]()
    pilot = pilot.absolute()
    with BUILD["PLAN"]["directory"](pilot) as fd:
        require(set(os.listdir(fd)) == {"guest.raw", "input.raw", "return.raw", "pilot.json"}, "试点目录范围不符")
    meta = BUILD["record"](pilot / "pilot.json", expected)
    require(meta == identity(meta["job_sha256"], meta["guest_sha256"], meta["input_sha256"]), "试点版本不符")
    for name, key, limit in (("guest.raw", "guest_sha256", 4 << 30), ("input.raw", "input_sha256", MEDIA_SIZE)):
        path = pilot / name
        info = BUILD["ordinary"](path)
        require(not info.st_mode & 0o222 and 0 < info.st_size <= limit and BUILD["file_sha"](path) == meta[key],
                "只读原件发生变化")
    target = pilot / "return.raw"
    info = BUILD["ordinary"](target)
    require(info.st_uid == os.getuid() and info.st_mode & 0o777 == 0o600 and info.st_size == RETURN_SIZE,
            "输出盘大小或权限不符")
    if blank:
        with target.open("rb") as src:
            zero_tail(src)
    return meta


def zero_tail(stream):
    zeros = bytes(CHUNK)
    while block := stream.read(CHUNK):
        require(block == zeros[:len(block)], "输出盘非空或有多余数据")


def receive(pilot, expected, job, length, archive_sha, output):
    """只在虚拟机完全停止后接收；不信任客体提供的文件名、文件系统或自报长度。"""
    pin(archive_sha)
    require(0 < length < RETURN_SIZE, "签核长度超限")
    meta = verify(pilot, expected, blank=False)
    require(BUILD["check"](job, meta["job_sha256"]) == "baseline", "工作包不是本次基线")
    with BUILD["new_output"](output) as (work, stage):
        target = stage / "baseline.tar.gz"
        with (pilot / "return.raw").open("rb") as src, target.open("xb") as dest:
            while length:
                block = src.read(min(CHUNK, length))
                require(block, "候选提前截断")
                dest.write(block)
                length -= len(block)
            zero_tail(src)
        require(BUILD["file_sha"](target) == archive_sha, "候选摘要与外部签核不符")
        BUILD["verify_archive"]("baseline", target, archive_sha)
        result = BUILD["result"]("baseline", meta["job_sha256"], archive_sha, meta["guest_sha256"],
                                 pilot_sha=expected)
        (stage / BUILD["RESULT"]).write_bytes(BUILD["PLAN"]["encode"](result))
        return BUILD["PLAN"]["digest"](result)


def main(args):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("prepare", "check", "receive"):
        sub = actions.add_parser(action, allow_abbrev=False)
        if action != "check":
            sub.add_argument("--job", type=Path, required=True)
            sub.add_argument("--output", type=Path, required=True)
        if action == "prepare":
            sub.add_argument("--job-sha256", required=True)
            sub.add_argument("--materials", type=Path, required=True)
            sub.add_argument("--guest-sha256", required=True)
        else:
            sub.add_argument("--pilot", type=Path, required=True)
            sub.add_argument("--pilot-sha256", required=True)
        if action == "receive":
            sub.add_argument("--archive-bytes", type=int, required=True)
            sub.add_argument("--archive-sha256", required=True)
    a = parser.parse_args(args)
    if a.action == "prepare":
        print("试点清单 SHA-256（未启动）：", prepare(a.job, a.job_sha256, a.materials, a.guest_sha256, a.output))
    elif a.action == "check":
        verify(a.pilot, a.pilot_sha256)
        print("只读原件和空白输出盘核对通过；未启动")
    else:
        print("候选清单 SHA-256：", receive(a.pilot, a.pilot_sha256, a.job, a.archive_bytes, a.archive_sha256, a.output))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, EOFError, subprocess.SubprocessError) as exc:
        sys.exit(f"试点拒绝：{exc}")
