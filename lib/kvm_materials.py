"""普通用户核对 KVM 试构建的签名材料。网络由调用方提供；不启动或安装制品。"""

import hashlib
import io
from itertools import chain
import json
import lzma
import os
from pathlib import Path
import stat
import subprocess
import tarfile


CD = "https://cdimage.debian.org/debian-cd/13.8.0-live/amd64/iso-hybrid/"
# https://www.debian.org/CD/verify 公布的 Debian CD 主密钥；不以下载的公钥自证身份。
CD_KEY = "https://www.debian.org/CD/key-DA87E80D6294BE9B.txt"
CD_SIGNER = "DF9B9C49EAA9298432589D76DA87E80D6294BE9B"
ISO = "debian-live-13.8.0-amd64-standard.iso"
ISO_SHA256 = "fc9822eea307a45ad3ff0ab4649c977658710c681cadbf2ae5efef4347c67394"
UBUNTU = "https://archive.ubuntu.com/ubuntu/"
RESOLUTE = UBUNTU + "dists/resolute/"
ARCHIVE_KEYRING = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
# 与 noble_cache.py 验证 Ubuntu InRelease 的固定主指纹一致。
ARCHIVE_SIGNER = "F6ECB3762474EDA9D21B7022871920D1991BC93C"
INDEX = "universe/source/Sources.xz"
INDEX_SIZE = 13374880
INDEX_SHA256 = "9c732321580ae2824f7d8cb936e12cca435a60a252d0654b8cc2a0011dc82903"
POOL = "pool/universe/m/mkosi"
ORIG = "mkosi_26.orig.tar.gz"
ORIG_SIZE = 433914
ORIG_SHA256 = "3a906ad0bd8903638ff8979878b96897df5a0b0ac04b9f98360a460235c38276"
PACKAGES = "universe/binary-amd64/Packages.xz"
PACKAGES_SIZE = 15960824
PACKAGES_SHA256 = "1587be86d66d38542325215e0e109f75bd695c8f24d793ace2762038a6ad581e"
KEYRING_DEB = "pool/universe/d/debian-keyring/debian-keyring_2026.03.25_all.deb"
KEYRING_SIZE = 33406180
KEYRING_SHA256 = "9ee111802aae599e6cf243df45906f69c53a563de231aabc4d3945b445007c58"
DEVELOPER = "A9EA9081724FFAE0484C35A1A81CEA22BC8C7E2E"
SIGNING_KEY = "AC24AAC7DDC420F18ECA6B91286BF7EFCD77241E"
TAG = "ebd488899176524f08c3767cdea3224db0016c34"
COMMIT = "84af20892b61c8e177e391f997ded8b4cb5514f2"
TAG_URL = "https://api.github.com/repos/systemd/mkosi/git/tags/" + TAG
# 快照标识只用于定位 .dsc，可信性由开发者签名和已审源码摘要共同确定。
DSC_URL = "https://snapshot.debian.org/file/d754ca4fb32e4b3a8375cd88a6e092be99b4e0a5"


def _require(ok):
    if not ok:
        raise ValueError("KVM material rejected")


def _file(path, limit):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
             and 0 < info.st_size <= limit)
    return path


def _check(path, digest, size=None):
    with path.open("rb") as stream:
        _require(size is None or os.fstat(stream.fileno()).st_size == size)
        _require(hashlib.file_digest(stream, "sha256").hexdigest() == digest)


def _run(work, *args):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "GNUPGHOME": str(work), "LC_ALL": "C"}
    return subprocess.run(args, cwd=work, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True, timeout=30).stdout


def _signature(work, ring, signer, signature, data=None):
    # InRelease 只解析 gpgv 输出的已验明文，不在原文件中查找可能未被签名的字段。
    developer = signer == DEVELOPER
    plaintext = work / ("mkosi.dsc.txt" if developer else "Release")
    args = [signature, data] if data else ["--output", plaintext, signature]
    status = _run(work, "/usr/bin/gpgv", "--keyring", ring, "--status-fd", "1", *args)
    valid = [line.split() for line in status.splitlines() if line.startswith(b"[GNUPG:] VALIDSIG ")]
    # CD 和 Ubuntu 均要求主密钥直接签署。只有开发者签名要求指定的签发子钥。
    signing = SIGNING_KEY if developer else signer
    _require(len(valid) == 1 and len(valid[0]) == 12 and valid[0][2] == signing.encode()
             and valid[0][-1] == signer.encode()
             and valid[0][9] in (b"8", b"9", b"10"))
    _require(not any(line.startswith((b"[GNUPG:] " + item + b" ")) for line in status.splitlines()
                     for item in (b"EXPKEYSIG", b"EXPSIG", b"REVKEYSIG", b"BADSIG", b"ERRSIG")))
    if data is None:
        return _file(plaintext, 1 << 20)


def _single(lines, field, value):
    _require([line for line in lines if line.startswith(field + ":")] == [field + ": " + value])


def _binding(lines, section, name, size, digest):
    _require(lines.count(section + ":") == 1)
    matches = []
    for line in lines[lines.index(section + ":") + 1:]:
        if not line.startswith((" ", "\t")):
            break
        fields = line.split()
        if fields and fields[-1] == name:
            matches.append(fields)
    _require(matches == [[digest, str(size), name]])


def _release(path, *, packages=False):
    lines = path.read_text(encoding="ascii").splitlines()
    for key, value in (("Origin", "Ubuntu"), ("Suite", "resolute"), ("Codename", "resolute"), ("Version", "26.04")):
        _single(lines, key, value)
    if packages:
        _binding(lines, "SHA256", PACKAGES, PACKAGES_SIZE, PACKAGES_SHA256)
    else:
        _binding(lines, "SHA256", INDEX, INDEX_SIZE, INDEX_SHA256)


def _record(path, package, digest, size):
    # 仅解压已通过独立固定摘要及签名索引双重校验的固定版本元数据。
    _check(path, digest, size)
    found = None
    marker = f"Package: {package}\n".encode()
    with lzma.open(path, "rb") as stream:
        block = []
        for line in chain(stream, [b"\n"]):
            if line != b"\n":
                block.append(line)
                continue
            if marker in block:
                _require(found is None)
                found = b"".join(block).decode("utf-8").splitlines()
                _single(found, "Package", package)
            block.clear()
    _require(found is not None)
    return found


def _source_index(path):
    fields = _record(path, "mkosi", INDEX_SHA256, INDEX_SIZE)
    _single(fields, "Version", "26-3")
    _single(fields, "Directory", POOL)
    _binding(fields, "Checksums-Sha256", ORIG, ORIG_SIZE, ORIG_SHA256)


def _getter(work, fetch):
    uid = os.getuid()
    _require(uid == os.geteuid() != 0 and os.getgid() == os.getegid() != 0)
    _require(work.is_absolute() and work.resolve(strict=True) == work)
    info = work.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o077
             and not any(work.iterdir()))

    def get(url, name, limit):
        path = work / name
        fetch(url, path, limit)
        return _file(path, limit)

    return get


def _prepare(work, fetch):
    get = _getter(work, fetch)
    print("KVM_MATERIAL DEBIAN_SIGNATURE", flush=True)
    key = get(CD_KEY, "cd.asc", 256 << 10)
    ring = work / "cd.gpg"
    _run(work, "/usr/bin/gpg", "--no-options", "--batch", "--no-tty", "--output", ring, "--dearmor", key)
    _file(ring, 256 << 10)
    sums = get(CD + "SHA256SUMS", "SHA256SUMS", 1 << 20)
    sign = get(CD + "SHA256SUMS.sign", "SHA256SUMS.sign", 64 << 10)
    _signature(work, ring, CD_SIGNER, sign, sums)
    rows = [line.split() for line in sums.read_text(encoding="ascii").splitlines()]
    _require([row for row in rows if row and row[-1].lstrip("*") == ISO] == [[ISO_SHA256, ISO]])

    print("KVM_MATERIAL UBUNTU_SIGNATURE", flush=True)
    release = get(RESOLUTE + "InRelease", "InRelease", 1 << 20)
    _release(_signature(work, ARCHIVE_KEYRING, ARCHIVE_SIGNER, release))
    print("KVM_MATERIAL MKOSI_INDEX", flush=True)
    _source_index(get(RESOLUTE + INDEX, "Sources.xz", INDEX_SIZE))
    print("KVM_MATERIAL MKOSI_SOURCE", flush=True)
    orig = get(UBUNTU + POOL + "/" + ORIG, ORIG, ORIG_SIZE)
    _check(orig, ORIG_SHA256, ORIG_SIZE)
    print("KVM_MATERIAL DEBIAN_ISO", flush=True)
    iso = get(CD + ISO, ISO, 4 << 30)
    _check(iso, ISO_SHA256)
    return iso, orig


def prepare(work: Path, fetch) -> tuple[Path, Path]:
    """调用方独占、回收本轮空目录，并提供禁止覆盖且限制大小和超时的 HTTPS 获取函数。"""
    try:
        return _prepare(work, fetch)
    except Exception:
        # 不向 CI 日志传播下载器、外部程序或材料中的未审文本。
        raise ValueError("KVM material verification failed") from None


def _developer_ring(work, get):
    release = get(RESOLUTE + "InRelease", "InRelease", 1 << 20)
    _release(_signature(work, ARCHIVE_KEYRING, ARCHIVE_SIGNER, release), packages=True)
    packages = get(RESOLUTE + PACKAGES, "Packages.xz", PACKAGES_SIZE)
    fields = _record(packages, "debian-keyring", PACKAGES_SHA256, PACKAGES_SIZE)
    for key, value in (("Version", "2026.03.25"), ("Architecture", "all"), ("Filename", KEYRING_DEB),
                       ("Size", str(KEYRING_SIZE)), ("SHA256", KEYRING_SHA256)):
        _single(fields, key, value)
    deb = get(UBUNTU + KEYRING_DEB, "debian-keyring.deb", KEYRING_SIZE)
    _check(deb, KEYRING_SHA256, KEYRING_SIZE)
    # 只读数据区；不同后缀的兼容链接不跟随，也不落盘任何包内路径。
    data = _run(work, "/usr/bin/dpkg-deb", "--fsys-tarfile", deb)
    ring = work / "debian-keyring.gpg"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        keys = [entry for entry in archive if entry.name.removeprefix("./") in
                ("usr/share/keyrings/debian-keyring.gpg", "usr/share/keyrings/debian-keyring.pgp")
                and entry.isfile()]
        _require(len(keys) == 1 and not keys[0].issparse() and 0 < keys[0].size <= 40 << 20)
        with archive.extractfile(keys[0]) as stream, ring.open("xb") as out:
            _require(out.write(stream.read()) == keys[0].size)
    return ring


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _tag(work, ring, path):
    tag = json.loads(path.read_bytes().decode("utf-8"), object_pairs_hook=_unique)
    _require(tag["sha"] == TAG and tag["tag"] == "v26" and tag["object"]["type"] == "commit"
             and tag["object"]["sha"] == COMMIT)
    # 不信任 API 的 verified 布尔值。保留原始 payload 字节，核对签名覆盖的对象和标签名。
    payload = tag["verification"]["payload"].encode("utf-8")
    signature = tag["verification"]["signature"].encode("ascii")
    head, sep, _ = payload.partition(b"\n\n")
    lines = head.split(b"\n")
    _require(sep and len(lines) == 4 and lines[:3] == [b"object " + COMMIT.encode(), b"type commit", b"tag v26"]
             and lines[3].startswith(b"tagger ") and b"\0" not in payload and payload.endswith(b"\n"))
    _require(signature.startswith(b"-----BEGIN PGP SIGNATURE-----\n")
             and signature.rstrip(b"\n").endswith(b"-----END PGP SIGNATURE-----"))
    # GitHub 有时省略签名末尾的 LF；仅在完整 Git 对象精确命中固定 ID 时接受。
    if not signature.endswith(b"\n"):
        signature += b"\n"
    body = payload + signature
    _require(hashlib.sha1(f"tag {len(body)}\0".encode() + body).hexdigest() == TAG)
    sig, message = work / "v26.asc", work / "v26.payload"
    with sig.open("xb") as out:
        out.write(signature)
    with message.open("xb") as out:
        out.write(payload)
    _signature(work, ring, DEVELOPER, sig, message)


def verify_tag(work: Path, fetch) -> None:
    """在独立私有空目录验签 v26 及 Debian 26-1 源码声明，不复用 prepare 的目录。"""
    try:
        get = _getter(work, fetch)
        print("KVM_MATERIAL DEVELOPER_KEYRING", flush=True)
        ring = _developer_ring(work, get)
        print("KVM_MATERIAL MKOSI_TAG", flush=True)
        _tag(work, ring, get(TAG_URL, "v26.json", 256 << 10))
        print("KVM_MATERIAL MKOSI_DSC", flush=True)
        dsc = get(DSC_URL, "mkosi_26-1.dsc", 2476)
        fields = _signature(work, ring, DEVELOPER, dsc).read_text(encoding="utf-8").splitlines()
        _single(fields, "Source", "mkosi")
        _single(fields, "Version", "26-1")
        _binding(fields, "Checksums-Sha256", ORIG, ORIG_SIZE, ORIG_SHA256)
    except Exception:
        raise ValueError("KVM tag verification failed") from None
