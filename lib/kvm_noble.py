"""断网客体只接收锁定原件；签名、索引和公钥环留在宿主侧复核。"""

import base64
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import lzma
import os
from pathlib import Path, PurePosixPath
import runpy
import stat
import subprocess
import tarfile


LIB = Path(__file__).resolve().parent
NOBLE = runpy.run_path(str(LIB / "noble_cache.py"))
TOOLS = runpy.run_path(str(LIB / "noble_tools.py"))
AUDIT = runpy.run_path(str(LIB / "base_audit.py"))
MATERIALS = runpy.run_path(str(LIB / "kvm_materials.py"))
TARGETS = NOBLE["TARGETS"]
SPEC = TARGETS["target"]("ubuntu-24.04")
BASE = TARGETS["NOBLE_BASE"]
CD = "843938DF228D22F7B3742BC0D94AA3F0EFE21092"
DOCKER = "9DC858229FC7DD38854AE2D88D81803C0EBFCD88"
DOCKER_SUBKEY = "D3306A018370199E527AE7997EA0A9C3F273FCD8"
ARCHIVE_SHA = "80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31"
KEYRING = "usr/share/keyrings/ubuntu-archive-keyring.gpg"
SUMS = {
    "SHA256SUMS": "728064ecf411f4ab702d9c3ca0a938ce672771424c028a1b52b2449f7eb5a068",
    "SHA256SUMS.gpg": "f9be4b4a527b63f14dde0387edcb7a02ba3ac43d537b1674a5aeae19c6f23827",
}
DOCKER_SHA = "a09e26b72228e330d55bf134b8eaca57365ef44bf70b8e27c5f55ea87a8b05e2"


def _require(ok):
    if not ok:
        raise ValueError("Noble 基线原件或签名证据不符")


def _rows():
    rows = [line.split() for line in TARGETS["system_lock"]("ubuntu-24.04")]
    _require(len(rows) == 554 and sum(row[4] != "-" for row in rows) == 214)
    return rows


def _sources():
    sources = {BASE: (TARGETS["NOBLE_SHA256"], SPEC["base_url"] + BASE),
               "system/docker.asc": (SPEC["docker_key"], "https://" + NOBLE["DOCKER"] + "/gpg")}
    for _, _, _, _, digest, url in _rows():
        if digest != "-":
            sources[f"system/{digest}.deb"] = digest, url
    for tool in TOOLS["LOCK"].values():
        sources["tools/" + tool.filename] = tool.archive_sha, tool.url
    _require(len(sources) == 218)
    return sources


def inventory():
    return {name: digest for name, (digest, _) in _sources().items()}


def _file(path, limit):
    _require(path.resolve() == path)
    return MATERIALS["_file"](path, limit)


def _signed(ring, primary, signature, data=None):
    # InRelease 只采用 gpgv 输出的已签明文，不能从滚动原文或签名块外匹配散列。
    args = [signature, data] if data else ["--output", "-", signature]
    result = subprocess.run(["/usr/bin/gpgv", "--keyring", ring, "--status-fd", "2", *args],
                            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "GNUPGHOME": "/nonexistent"},
                            stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    statuses = [line.split() for line in result.stderr.splitlines() if line.startswith(b"[GNUPG:] ")]
    valid = [row for row in statuses if row[1] == b"VALIDSIG"]
    signer = DOCKER_SUBKEY if primary == DOCKER else primary
    _require(result.returncode == 0 and len(valid) == 1 and len(valid[0]) == 12
             and valid[0][2] == signer.encode() and valid[0][-1] == primary.encode()
             and valid[0][9] in (b"8", b"9", b"10")
             and not any(row[1] in (b"EXPKEYSIG", b"EXPSIG", b"REVKEYSIG", b"BADSIG", b"ERRSIG")
                         for row in statuses))
    return result.stdout.decode("ascii").splitlines()


def _archive_ring(path):
    # 调用方已按静态锁核对 WSL。这里只借用其字节，信任锚仍是独立锁定的环摘要与签名指纹。
    ring = None
    with gzip.open(path) as stream, tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            if str(PurePosixPath(member.name)) != KEYRING:
                continue
            _require(ring is None and member.isfile() and 0 < member.size <= 1 << 20)
            with archive.extractfile(member) as entry:
                ring = entry.read()
    _require(ring is not None and hashlib.sha256(ring).hexdigest() == ARCHIVE_SHA)
    return ring


def _inherited(path, rows):
    with gzip.open(path) as stream:
        data = AUDIT["_scan"](stream, KEYRING)
    AUDIT["_check_release"](data, SPEC)
    AUDIT["_check_accounts"](data)
    status = data[AUDIT["STATUS"]]
    AUDIT["_packages"](status)
    installed = set()
    for paragraph in status.decode().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in paragraph.splitlines()
                      if not line.startswith((" ", "\t")) and ": " in line)
        if fields.get("Status") in ("install ok installed", "hold ok installed"):
            installed.add((fields["Package"], fields["Version"], fields["Architecture"]))
    inherited = {(n, v, a) for n, v, a, _, digest, url in rows if digest == url == "-"}
    _require(len(inherited) == 340 and inherited <= installed)


def _indexes():
    for site, suite, pin in NOBLE["INDEXES"]:
        docker = site == NOBLE["DOCKER"]
        components = ("stable",) if docker else ("main", "universe")
        suffix = "gz" if docker else "xz"
        names = [f"{component}/binary-amd64/Packages.{suffix}" for component in components]
        yield site, suite, pin, docker, names


def _index_path(meta, site, suite, name):
    return meta / "lists" / f"{site}/dists/{suite}/{name}".replace("/", "_")


def _packages(meta, archive, docker_ring, rows):
    pending = {(n, v, a, digest, url) for n, v, a, _, digest, url in rows if digest != "-"}
    for site, suite, pin, docker, names in _indexes():
        release = _file(_index_path(meta, site, suite, "InRelease"), 2 << 20)
        if docker:
            # Docker 没有对应日期快照。允许证据滚动，但不能更新任何锁定包的五元组。
            lines = _signed(docker_ring, DOCKER, release)
        else:
            NOBLE["checked"](release, pin)
            lines = _signed(archive, MATERIALS["ARCHIVE_SIGNER"], release)
        MATERIALS["_single"](lines, "Origin", "Docker" if docker else "Ubuntu")
        MATERIALS["_single"](lines, "Suite", suite)
        for name in names:
            index = _file(_index_path(meta, site, suite, name), 32 << 20)
            with index.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            MATERIALS["_binding"](lines, "SHA256", name, index.stat().st_size, digest)
            with (gzip.open if docker else lzma.open)(index) as stream:
                for pkg in NOBLE["records"](stream):
                    pending.discard((pkg["Package"], pkg["Version"], pkg["Architecture"], pkg["SHA256"],
                                     f"https://{site}/{pkg['Filename']}"))
    if pending:
        raise ValueError("签名索引未覆盖锁定包：" + ", ".join(sorted(row[0] for row in pending)))


def verify(cache):
    cache = cache.absolute()
    meta = cache / "metadata"
    archive = NOBLE["checked"](_file(meta / "archive.gpg", 1 << 20), ARCHIVE_SHA)
    docker = NOBLE["checked"](_file(meta / "docker.gpg", 1 << 20), DOCKER_SHA)
    for name, digest in SUMS.items():
        NOBLE["checked"](_file(meta / name, 1 << 20), digest)
    sums = meta / "SHA256SUMS"
    _signed(archive, CD, meta / "SHA256SUMS.gpg", sums)
    matches = [line for line in sums.read_text("ascii").splitlines() if line.endswith(BASE)]
    _require(matches == [f"{TARGETS['NOBLE_SHA256']} *{BASE}"])
    size = 0
    for name, digest in inventory().items():
        path = _file(cache / name, 512 << 20 if name == BASE else 256 << 20)
        size += path.stat().st_size
        _require(size <= 1 << 30)
        NOBLE["checked"](path, digest)
    rows = _rows()
    _inherited(cache / BASE, rows)
    _packages(meta, archive, docker, rows)
    TOOLS["verified"](cache / "tools")
    print(f"KVM_NOBLE inputs=218 bytes={size} inherited=340 deb=214", flush=True)


def locked_inputs(cache, fetch):
    """只下载并核对静态原件、制备证据；prepare_noble 投递前必须另调 verify 完整验签。"""
    cache = cache.absolute()
    info = cache.lstat()
    _require(cache.resolve() == cache and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
             and not info.st_mode & 0o077 and not any(cache.iterdir()))
    meta = cache / "metadata"
    for directory in (cache / "system", cache / "tools", meta, meta / "lists"):
        directory.mkdir(mode=0o700)
    for name, digest in SUMS.items():
        fetch(SPEC["base_url"] + name, meta / name, 1 << 20)
        NOBLE["checked"](_file(meta / name, 1 << 20), digest)
    for site, suite, pin, docker, names in _indexes():
        for name in ("InRelease", *names):
            dest = _index_path(meta, site, suite, name)
            limit = (2 if name == "InRelease" else 32) << 20
            fetch(f"https://{site}/dists/{suite}/{name}", dest, limit)
            _file(dest, limit)
            if not docker and name == "InRelease":
                NOBLE["checked"](dest, pin)

    def obtain(item):
        name, (digest, url) = item
        limit = 512 << 20 if name == BASE else 256 << 20
        fetch(url, cache / name, limit)
        NOBLE["checked"](_file(cache / name, limit), digest)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(obtain, _sources().items()))
    ring = _archive_ring(cache / BASE)
    with (meta / "archive.gpg").open("xb") as stream:
        stream.write(ring)
    # 仅解码已锁定的 ASCII 公钥；二进制环仍由 verify 独立核对摘要。
    armor = (cache / "system/docker.asc").read_bytes().splitlines()
    with (meta / "docker.gpg").open("xb") as stream:
        stream.write(base64.b64decode(b"".join(armor[2:-2]), validate=True))
    NOBLE["checked"](meta / "docker.gpg", DOCKER_SHA)
