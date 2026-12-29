"""锁定系统基线：外部摘要锚定规范清单，清单锚定系统归档与当前配方。"""

import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import zlib


LIB = Path(__file__).resolve().parent
PROJECT = LIB.parent
TARGETS = runpy.run_path(str(LIB / "targets.py"))
AUDIT = runpy.run_path(str(LIB / "base_audit.py"))
MANIFEST = "baseline.json"
ARCHIVE = "system.tar.gz"
EMPTY = ("dev", "proc", "sys", "run", "tmp", "var/tmp", "var/log", "var/cache/apt/archives")
EXCLUDE = (*(name + "/*" for name in EMPTY), "etc/shadow-", "etc/gshadow-", "etc/hostname", "etc/hosts")
DOCKER_KEY = "etc/apt/keyrings/docker.asc"
FORBIDDEN = (
    "etc/resolv.conf", "var/lib/systemd/random-seed", "var/lib/systemd/linger/agent",
    "root/.ssh", "root/.gnupg", "root/.bash_history", "root/.zsh_history",
    "root/.netrc", "root/.git-credentials", "root/.paseo", "root/.config/magpie",
    "root/.config/opencode", "root/.local/share/opencode", "root/.secrets",
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(stream):
    digest = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        digest.update(block)
    return digest.hexdigest()


def pinned(path, pattern):
    values = re.findall(pattern, path.read_text(), re.MULTILINE)
    if len(values) != 1:
        raise ValueError(f"无法唯一确定锁定输入：{path.name}")
    return values[0]


def manifest(distro, archive_sha):
    spec = TARGETS["target"](distro)
    TARGETS["system_lock"](distro)
    recipe = ["build.sh", "lib/base.sh", "lib/baseline.py", "lib/targets.py", "lib/base_audit.py",
              f"assets/base/{spec['id']}.sources", "assets/base/policy-rc.d"]
    if distro == TARGETS["UBUNTU"]:
        recipe.append("lib/noble_tools.py")
        base = TARGETS["NOBLE_SHA256"]
    else:
        base = pinned(PROJECT / "build.sh", r"^readonly DEFAULT_BASE_SHA256='([a-f0-9]{64})'$")
    assembly = pinned(LIB / "reproduce.sh", r"^ +local assembly=([\w./:-]+@sha256:[a-f0-9]{64})$")
    record = {
        "format": "wsl-agent-locked-system-v1", "distro": distro, "architecture": "amd64",
        "assembly": assembly, "base_sha256": base, "docker_key_sha256": spec["docker_key"],
        "system_lock_sha256": sha((LIB / spec["lock"]).read_bytes()),
        "recipe_sha256": {name: sha((PROJECT / name).read_bytes()) for name in recipe},
        "archive": ARCHIVE, "archive_sha256": archive_sha,
    }
    return (json.dumps(record, sort_keys=True, indent=2) + "\n").encode()


def check_packages(data, distro):
    installed = []
    for paragraph in data.decode().split("\n\n"):
        fields = {}
        for line in paragraph.splitlines():
            if not line or line[0].isspace():
                continue
            key, sep, value = line.partition(":")
            if not sep or key in fields:
                raise ValueError("dpkg status 字段异常")
            fields[key] = value.strip()
        if fields.get("Status", "").endswith(" installed"):
            installed.append((fields["Package"], fields["Version"], fields["Architecture"]))
    expected = [tuple(row.split()[:3]) for row in TARGETS["system_lock"](distro)]
    if sorted(installed) != sorted(expected):
        raise ValueError("基线已安装软件包与系统锁不符")


def safe_name(raw):
    path = PurePosixPath(raw)
    if not raw or path.is_absolute() or ".." in path.parts or "\0" in raw:
        raise ValueError(f"危险的基线路径：{raw!r}")
    return str(path)


def inspect_archive(stream, distro):
    """只接受按目录前序生成的归档；链接不能作为后续成员的父目录。"""
    dirs, files, seen = set(), set(), set()
    data = {}
    tools = {}
    if distro == TARGETS["UBUNTU"]:
        tools = runpy.run_path(str(LIB / "noble_tools.py"))["files"]()
    required = {"usr/lib/os-release", "etc/passwd", "etc/group", "etc/shadow", DOCKER_KEY,
                "etc/machine-id", "var/lib/dpkg/status", *tools}
    forbidden_prefixes = ("home/", "etc/ssh/ssh_host_", "etc/debian13-agent", "etc/ubuntu2404-agent",
                          *(p + "/" for p in EMPTY))
    with gzip.GzipFile(fileobj=stream, mode="rb") as compressed, tarfile.open(fileobj=compressed, mode="r|") as archive:
        for member in archive:
            name = safe_name(member.name)
            parent = str(PurePosixPath(name).parent)
            if name in seen or (name != "." and parent not in dirs):
                raise ValueError(f"重复路径、父目录缺失或经过链接：{name}")
            seen.add(name)
            if (name in FORBIDDEN or name in EXCLUDE or name.startswith(forbidden_prefixes)
                    or any(s in name.split("/") for s in ("debian13-agent", "ubuntu2404-agent"))):
                raise ValueError(f"基线包含非系统状态：{name}")
            if member.isdir():
                dirs.add(name)
            elif member.isfile():
                files.add(name)
            elif member.islnk():
                if safe_name(member.linkname) not in files:
                    raise ValueError(f"硬链接未指向先前普通文件：{name}")
            elif member.issym():
                # 绝对链接按 RootFS 内的路径解释（例如 /etc/alternatives）。
                depth = 0 if member.linkname.startswith("/") else len(PurePosixPath(parent).parts)
                for part in PurePosixPath(member.linkname).parts:
                    if part == "/":
                        continue
                    depth += -1 if part == ".." else 1
                    if depth < 0:
                        raise ValueError(f"符号链接越界：{name}")
            else:
                raise ValueError(f"基线不允许特殊文件：{name}")
            if name == "var/lib/dbus/machine-id":
                if not member.issym() or member.linkname != "/etc/machine-id":
                    raise ValueError("独立 D-Bus machine-id")
            if name == "etc/os-release" and member.issym():
                if member.linkname not in ("../usr/lib/os-release", "/usr/lib/os-release"):
                    raise ValueError("错误的 os-release 链接")
            elif name in required or name == "etc/os-release":
                if not member.isfile() or member.size > 32 * 1024 * 1024:
                    raise ValueError(f"关键项不是预期普通文件：{name}")
                with archive.extractfile(member) as source:
                    if name in tools:
                        digest, mode = tools[name]
                        if (file_sha(source), member.mode, member.uid, member.gid) != (digest, mode, 0, 0):
                            raise ValueError(f"Ubuntu 工具或许可不符：{name}")
                    else:
                        data[name] = source.read()
        # 读完 gzip 尾部，验证 CRC 与原始长度，不能只看 tar 结束块。
        while compressed.read(1024 * 1024):
            pass
    if missing := (required - files) | ({"etc/os-release"} - seen) | ({"etc", "tmp", "proc", "run", "dev"} - dirs):
        raise ValueError("基线缺少关键项：" + ", ".join(sorted(missing)))
    if data["etc/machine-id"]:
        raise ValueError("基线 machine-id 未清空")
    spec = TARGETS["target"](distro)
    if sha(data[DOCKER_KEY]) != spec["docker_key"]:
        raise ValueError("基线 Docker APT 公钥摘要不符")
    AUDIT["_check_release"](data, spec)
    AUDIT["_check_accounts"](data)
    accounts = set()
    for row in data["etc/shadow"].splitlines():
        fields = row.split(b":")
        if (len(fields) != 9 or not fields[0] or fields[0] in accounts
                or fields[0] in (b"agent", b"ubuntu") or fields[1] not in (b"!", b"!!", b"*", b"!*")):
            raise ValueError("基线存在异常账号或密码材料")
        accounts.add(fields[0])
    if b"root" not in accounts:
        raise ValueError("基线缺少 root 锁定记录")
    check_packages(data["var/lib/dpkg/status"], distro)


def independent(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise ValueError(f"基线文件不是独立普通文件：{name}")
    return os.fdopen(fd, "rb")


def verify(distro, path, digest, *, snapshot=None, path_only=False):
    if not re.fullmatch("[a-fA-F0-9]{64}", digest):
        raise ValueError("必须提供独立可信的基线 SHA-256")
    path = path.absolute()
    if path.resolve(strict=True) != path or any(c in str(path) for c in "\r\n,"):
        raise ValueError("基线目录不能经过链接或包含危险字符")
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if set(os.listdir(directory)) != {MANIFEST, ARCHIVE}:
            raise ValueError("基线目录只允许 baseline.json 与 system.tar.gz")
        with independent(directory, MANIFEST) as source:
            raw = source.read(65537)
        if len(raw) > 65536 or sha(raw) != digest.lower():
            raise ValueError("基线清单 SHA-256 不匹配")
        expected = json.loads(raw)["archive_sha256"]
        if not re.fullmatch("[a-f0-9]{64}", expected) or raw != manifest(distro, expected):
            raise ValueError("基线格式、目标、系统锁或配方不匹配")
        with independent(directory, ARCHIVE) as source:
            if path_only:
                return path
            if snapshot:
                with snapshot.open("xb") as dest:
                    shutil.copyfileobj(source, dest, 1024 * 1024)
            else:
                check_archive(source, expected, distro)
    finally:
        os.close(directory)
    if snapshot:
        with snapshot.open("rb") as source:
            check_archive(source, expected, distro)


def check_archive(source, expected, distro):
    if file_sha(source) != expected:
        raise ValueError("基线归档 SHA-256 不匹配")
    source.seek(0)
    inspect_archive(source, distro)


def remove_empty_ssh_skeleton(root):
    """两份官方归档都带空的 0700 目录。仅在私有 staging 中移除，不遍历或复制内容。"""
    try:
        parent = os.open(root / "root", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        try:
            info = os.stat(".ssh", dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return
        if (info.st_mode != (stat.S_IFDIR | 0o700) or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid()):
            raise ValueError("root/.ssh 不是预期的官方骨架目录")
        # rmdir 本身要求普通空目录；即使检查后被换成链接或写入内容也必须失败。
        os.rmdir(".ssh", dir_fd=parent)
    finally:
        os.close(parent)


def create(distro, root, directory):
    if not root.is_dir() or root.resolve() != root.absolute() or directory.resolve().is_relative_to(root.resolve()):
        raise ValueError("基线需要独立的普通 staging 目录")
    remove_empty_ssh_skeleton(root)
    directory.mkdir(mode=0o700)
    archive = directory / ARCHIVE
    subprocess.run(["tar", "--one-file-system", "--numeric-owner", "--xattrs", "--xattrs-include=*",
                    "--acls", *(f"--exclude=./{name}" for name in EXCLUDE),
                    "-czf", archive, "-C", root, "."], check=True, env={"PATH": "/usr/bin:/bin"})
    with archive.open("rb") as source:
        digest = file_sha(source)
        source.seek(0)
        inspect_archive(source, distro)
    raw = manifest(distro, digest)
    (directory / MANIFEST).write_bytes(raw)
    return sha(raw)


def main(distro, action, path, value, *extra):
    if action == "create" and not extra:
        print(create(distro, Path(path), Path(value)))
    elif action == "path" and not extra:
        print(verify(distro, Path(path), value, path_only=True))
    elif action == "verify" and not extra:
        verify(distro, Path(path), value)
        print(f"OK {distro} amd64 锁定系统基线；BASELINE_SHA256={value.lower()}")
    elif action == "snapshot" and len(extra) == 1:
        verify(distro, Path(path), value, snapshot=Path(extra[0]))
    else:
        raise ValueError("请通过 build.sh 操作基线")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, EOFError, zlib.error,
            subprocess.CalledProcessError) as exc:
        sys.exit(f"锁定系统基线失败：{exc}")
