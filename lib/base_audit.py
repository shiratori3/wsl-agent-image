"""只读核对基础归档的指定元数据，不验证上游来源，也不保证归档可安全解包。"""

from contextlib import nullcontext
import gzip
import hashlib
from pathlib import Path, PurePosixPath
import re
import runpy
import tarfile
import zlib


target = runpy.run_path(str(Path(__file__).resolve().with_name("targets.py")))["target"]
RELEASE = "usr/lib/os-release"
ETC_RELEASE = "etc/os-release"
STATUS = "var/lib/dpkg/status"


class _DigestReader:
    """在解压之前对实际读取的字节计算摘要。"""

    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size):
        data = self.source.read(size)
        self.digest.update(data)
        return data


def _scan(stream, keyring):
    # Debian 13 的 .gpg 可以是指向同目录 .pgp 的兼容链接。
    pgp = keyring.removesuffix(".gpg") + ".pgp"
    required = {RELEASE, ETC_RELEASE, STATUS, "etc/passwd", "etc/group", keyring}
    markers = {f"etc/{target(name)['slug']}-image" for name in ("debian-13", "ubuntu-24.04")}
    watched = required | markers | {pgp}
    parents = {str(p) for name in watched for p in PurePosixPath(name).parents}
    seen = set()
    data = {}
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"归档路径不明确：{member.name!r}")
            name = str(path)
            if name in parents and not member.isdir():
                raise ValueError(f"关键路径祖先不是目录：{name}")
            if name not in watched:
                continue
            if name in markers:
                raise ValueError(f"基础归档含产品标记：{name}")
            if name in seen:
                raise ValueError(f"重复关键项：{name}")
            seen.add(name)
            if member.issym():
                if name == ETC_RELEASE and member.linkname in ("../" + RELEASE, "/" + RELEASE):
                    continue
                if name == keyring and member.linkname in (PurePosixPath(pgp).name, "/" + pgp):
                    required.add(pgp)
                    continue
            if not member.isfile() or not member.size:
                raise ValueError(f"关键项不是非空普通文件：{name}")
            if name not in (keyring, pgp):
                with archive.extractfile(member) as entry:
                    data[name] = entry.read()
    if missing := required - seen:
        raise ValueError("缺少关键项：" + ", ".join(sorted(missing)))
    return data


def _check_release(data, spec):
    if data.get(ETC_RELEASE, data[RELEASE]) != data[RELEASE]:
        raise ValueError("两份 os-release 不一致")
    lines = data[RELEASE].decode().splitlines()
    for field, key in (("ID", "id"), ("VERSION_ID", "version"), ("VERSION_CODENAME", "codename")):
        values = [line.strip().split("=", 1)[1] for line in lines if line.strip().startswith(field + "=")]
        expected = spec[key]
        if len(values) != 1 or values[0] not in (expected, f'"{expected}"', f"'{expected}'"):
            raise ValueError(f"os-release 的 {field} 应为 {expected}")


def _check_accounts(data):
    for name, width in (("etc/passwd", 7), ("etc/group", 4)):
        for line in data[name].decode().splitlines():
            if not line or line.startswith("#"):
                continue
            fields = line.split(":")
            ids = fields[2:4] if width == 7 else fields[2:3]
            if len(fields) != width or not all(i.isdecimal() for i in ids):
                raise ValueError(f"{name} 格式异常")
            if fields[0] in ("agent", "ubuntu") or 1000 in map(int, ids):
                raise ValueError(f"{name} 账户或 UID/GID 1000 冲突：{fields[0]!r}")


def _packages(status):
    installed = set()
    for paragraph in status.decode().split("\n\n"):
        fields = {}
        for line in paragraph.splitlines():
            if not line or line[0].isspace():
                continue
            key, sep, value = line.partition(":")
            key = key.lower()
            if not sep or key in fields:
                raise ValueError("dpkg status 字段异常")
            fields[key] = value.strip()
        if fields.get("status") not in ("install ok installed", "hold ok installed"):
            continue
        if fields.get("architecture") in ("amd64", "all"):
            installed.add((fields.get("package"), fields["architecture"]))
    if ("dpkg", "amd64") not in installed:
        raise ValueError("未找到已安装的 amd64 dpkg")
    return {name for name, _ in installed}


def inspect_base(path: Path, digest: str, distro: str) -> str:
    """顺序读取 tar 或 gzip，摘要覆盖整个文件，包括 tar 结束块后的字节。"""
    spec = target(distro)
    if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        raise ValueError("需要可信的 SHA-256")
    keyring = f"usr/share/keyrings/{spec['id']}-archive-keyring.gpg"
    try:
        with path.open("rb") as source:
            raw = _DigestReader(source)
            compressed = source.peek(2).startswith(b"\x1f\x8b")
            with (gzip.GzipFile(fileobj=raw, mode="rb") if compressed else nullcontext(raw)) as stream:
                data = _scan(stream, keyring)
                while stream.read(1024 * 1024):
                    pass
    except (OSError, tarfile.TarError, EOFError, zlib.error) as exc:
        raise ValueError(f"无法读取基础归档：{exc}") from exc
    if raw.digest.hexdigest() != digest.lower():
        raise ValueError("基础归档 SHA-256 不匹配")
    _check_release(data, spec)
    _check_accounts(data)
    packages = _packages(data[STATUS])
    check_browser_packages(packages)
    return f"{distro} {spec['codename']} amd64，SHA-256={digest.lower()}，{keyring} 存在"


def check_browser_packages(packages):
    removed = {"chromium", "chromium-common", "chromium-sandbox", "chromium-browser", "libopenh264-8"}
    if unexpected := packages & removed:
        raise ValueError("含已移除的浏览器包：" + ", ".join(sorted(unexpected)))
