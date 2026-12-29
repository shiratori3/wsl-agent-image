"""仅供 Noble 试构建：校验目录导入前后的能力属性及宿主所收原始归档。"""

import hashlib
import os
from pathlib import Path, PurePosixPath
import runpy
import stat
import sys
import tarfile


LIB = Path(__file__).resolve().parent
KEYRING = "usr/share/keyrings/ubuntu-archive-keyring.gpg"
RING_SHA = "80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31"
STATES = "var/lib/apt/extended_states"
CAP = "SCHILY.xattr.security.capability"
# 仅这三个程序带能力。分别绑定原始 WSL 和升级后的锁定 deb 字节，不修补、不授予能力。
CAPS = {
    "usr/bin/ping": (
        "0100000200200000000000000000000000000000",
        "2369424506d87f336f41e6df9ebb07cee14e93dfff9b526f04c55bd1aebc937f",
        "2369424506d87f336f41e6df9ebb07cee14e93dfff9b526f04c55bd1aebc937f"),
    "usr/lib/snapd/snap-confine": (
        "00000002cf002c01000000000000000000000000",
        "784730e7e59dc5616f10a641f05ef7dc2b69888af8f9681facd297a666c39d50",
        "cdb872950ed8b03c328328bffec737f648e56b91d401a5837f659043e2abbafd"),
    "usr/lib/x86_64-linux-gnu/gstreamer1.0/gstreamer-1.0/gst-ptp-helper": (
        "0100000200148000000000000000000000000000",
        "b29f66a95a5a99cfa956120c86409550a1c43a9a38dffe9faaa5b8313900a945",
        "e34cc3defd9a0aac2c5d7c19ed94d7cc69640cf20ce7bf9dfc00aff57a710f3a"),
}


def require(ok):
    if not ok:
        raise ValueError("Noble 元数据与独立锁不符")


def expected(stage):
    require(stage in ("wsl", "baseline", "core"))
    items = {name: (0o755, before if stage == "wsl" else after, bytes.fromhex(cap))
             for name, (cap, before, after) in CAPS.items()}
    items[KEYRING] = (0o644, RING_SHA, None)
    return items


def check_tree(root, stage):
    """仅在客体内检查展开树与 mkosi 复制后的实际字节，不启动其中的程序。"""
    for name, (mode, digest, cap) in expected(stage).items():
        path = root / name
        info = path.lstat()
        require(path.resolve(strict=True) == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == mode)
        with path.open("rb") as stream:
            require(hashlib.file_digest(stream, "sha256").hexdigest() == digest)
        if cap is not None:
            require(os.getxattr(path, "security.capability", follow_symlinks=False) == cap)


def check_marks(data, rows):
    # apt 对 Architecture: all 的原生安装也使用 amd64；仅接受锁中的单架构、唯一包名。
    marks = {name: mark for name, _, _, mark, _, _ in (row.split() for row in rows)}
    require(len(marks) == len(rows) and set(marks.values()) == {"auto", "manual"})
    automatic = set()
    for block in data.decode("ascii").rstrip("\n").split("\n\n"):
        fields = {}
        for line in block.splitlines():
            key, sep, value = line.partition(": ")
            require(sep and key not in fields)
            fields[key] = value
        name = fields.get("Package")
        require(name not in automatic and fields == {"Package": name, "Architecture": "amd64", "Auto-Installed": "1"})
        automatic.add(name)
    require(automatic == {n for n, mark in marks.items() if mark == "auto"})
    require(marks.keys() - automatic == {n for n, mark in marks.items() if mark == "manual"})


def check_metadata(path, stage):
    pending = expected(stage)
    owners, groups = set(), set()
    states = None
    with tarfile.open(path, "r|gz") as archive:
        for item in archive:
            name = str(PurePosixPath(item.name))
            owners.add(item.uid)
            groups.add(item.gid)
            if item.islnk():
                # 普通硬链接头本身不带 PAX 属性，仍会继承目标 inode 的文件能力。
                target = PurePosixPath(item.linkname)
                require(not target.is_absolute() and ".." not in target.parts
                        and str(target) not in CAPS and str(target) != KEYRING)
            require(not any(key != CAP and any(s in key.lower() for s in ("xattr", "selinux", "acl"))
                            for key in item.pax_headers))
            if CAP in item.pax_headers:
                require(name in CAPS and name in pending)
            if name in CAPS or name == KEYRING:
                require(name in pending)
                mode, digest, cap = pending.pop(name)
                require(item.isfile() and item.uid == item.gid == 0 and item.mode == mode and 0 < item.size < 16 << 20)
                if cap is not None:
                    require(item.pax_headers.get(CAP, "").encode("utf-8", "surrogateescape") == cap)
                with archive.extractfile(item) as stream:
                    require(hashlib.file_digest(stream, "sha256").hexdigest() == digest)
            if name == STATES and stage != "wsl":
                require(states is None and item.isfile() and item.uid == item.gid == 0 and not item.mode & 0o022
                        and 0 < item.size <= 1 << 20)
                with archive.extractfile(item) as stream:
                    states = stream.read()
            require(name not in ("usr/bin/chromium", "usr/bin/chromium-browser", "usr/lib/chromium/chrome-sandbox",
                                 "snap/bin/chromium") and not name.startswith("var/lib/snapd/snaps/chromium_"))
    require(not pending and 0 in owners and 0 in groups and len(owners) > 1 and len(groups) > 1)
    if stage != "wsl":
        require(states is not None)
        rows = runpy.run_path(str(LIB / "targets.py"))["system_lock"]("ubuntu-24.04")
        check_marks(states, rows)


if __name__ == "__main__":
    require(len(sys.argv) == 3 and sys.argv[1] in ("/", "/var/tmp/wsl-mkosi/base") and os.geteuid() == 0)
    check_tree(Path(sys.argv[1]), sys.argv[2])
