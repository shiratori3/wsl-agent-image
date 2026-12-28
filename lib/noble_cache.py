"""离线复核 Noble 系统锁及其签名证据，不读取宿主 APT 配置，不执行包内程序。"""

import gzip
import hashlib
import lzma
from pathlib import Path
import runpy
import subprocess
import sys


TARGETS = runpy.run_path(str(Path(__file__).with_name("targets.py")))
SNAPSHOT = "snapshot.ubuntu.com/ubuntu/20261224T000000Z"
DOCKER = "download.docker.com/linux/ubuntu"
INDEXES = (
    ("archive.ubuntu.com/ubuntu", "noble", "cdb2f31d809f589719a53c6ad15f255b27569c4059542ada282aaa21b8e164b0"),
    (SNAPSHOT, "noble-updates", "565eea2bbc7292091ca3d5d39bb588976dbce23a1e98e4e334ce066820dff4fa"),
    (SNAPSHOT, "noble-security", "6aad3708a43cc394affe57d89464ae8584e5cb14948101be95ef9180d3a56125"),
    (DOCKER, "noble", "d742116a9b4d646b73b8a14a2d69d3ab8e75ab9aa1ac3a2dbbee3cdc3ae9d191"),
)


def checked(path, expected):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"缺少普通文件：{path}")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"SHA-256 不符：{path}")
    return path


def signature(keyring, primary, *files):
    result = subprocess.run(["gpgv", "--keyring", keyring, "--status-fd", "1", *files],
                            capture_output=True, text=True)
    signers = [line.split()[-1] for line in result.stdout.splitlines() if line.startswith("[GNUPG:] VALIDSIG ")]
    if result.returncode or signers != [primary]:
        raise ValueError(f"签名或主密钥指纹不符：{files[0]}")


def records(stream):
    fields = {}
    for line in stream:
        if line == b"\n":
            yield fields
            fields = {}
        elif line.startswith((b"Package: ", b"Architecture: ", b"Version: ", b"Filename: ", b"SHA256: ")):
            k, v = line.decode("ascii").strip().split(": ", 1)
            fields[k] = v
    if fields:
        yield fields


def verify(cache):
    rows = TARGETS["system_lock"]("ubuntu-24.04")
    meta = cache / "metadata"
    system = cache / "system"
    print("START 核对 Canonical 签名、基础归档与 Docker 密钥", flush=True)
    archive = checked(meta / "archive.gpg", "80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31")
    sums = checked(meta / "SHA256SUMS", "728064ecf411f4ab702d9c3ca0a938ce672771424c028a1b52b2449f7eb5a068")
    sig = checked(meta / "SHA256SUMS.gpg", "f9be4b4a527b63f14dde0387edcb7a02ba3ac43d537b1674a5aeae19c6f23827")
    signature(archive, "843938DF228D22F7B3742BC0D94AA3F0EFE21092", sig, sums)
    base, digest = TARGETS["NOBLE_BASE"], TARGETS["NOBLE_SHA256"]
    if f"{digest} *{base}" not in sums.read_text().splitlines():
        raise ValueError("签名清单未绑定基础归档")
    checked(cache / base, digest)
    checked(system / "docker.asc", TARGETS["target"]("ubuntu-24.04")["docker_key"])
    docker = checked(meta / "docker.gpg", "a09e26b72228e330d55bf134b8eaca57365ef44bf70b8e27c5f55ea87a8b05e2")
    print(f"OK {base}；系统锁 {len(rows)} 项\nSTART 核对签名索引与下载包", flush=True)
    pending = set()
    for row in rows:
        name, version, arch, _, digest, url = row.split()
        if digest != "-":
            checked(system / (digest + ".deb"), digest)
            pending.add((name, version, arch, digest, url))
    count = len(pending)
    for site, suite, pin in INDEXES:
        prefix = site.replace("/", "_") + "_dists_" + suite + "_"
        release = checked(meta / "lists" / (prefix + "InRelease"), pin)
        if site == DOCKER:
            signature(docker, "9DC858229FC7DD38854AE2D88D81803C0EBFCD88", release)
            components, suffix, opener = ("stable",), "gz", gzip.open
        else:
            signature(archive, "F6ECB3762474EDA9D21B7022871920D1991BC93C", release)
            components, suffix, opener = ("main", "universe"), "xz", lzma.open
        hashes = {parts[2]: parts[0] for line in release.read_text().splitlines()
                  if len(parts := line.split()) == 3 and len(parts[0]) == 64}
        for component in components:
            rel = f"{component}/binary-amd64/Packages.{suffix}"
            path = checked(meta / "lists" / (prefix + rel.replace("/", "_")), hashes[rel])
            with opener(path, "rb") as stream:
                for pkg in records(stream):
                    pending.discard((pkg["Package"], pkg["Version"], pkg["Architecture"], pkg["SHA256"],
                                     f"https://{site}/{pkg['Filename']}"))
    if pending:
        raise ValueError(f"签名索引未覆盖：{sorted(item[0] for item in pending)}")
    print(f"OK {len(INDEXES)} 份 InRelease、{count} 个下载包，未执行安装", flush=True)
    print("START 核对 Ubuntu 独立工具归档、程序和许可", flush=True)
    runpy.run_path(str(Path(__file__).with_name("noble_tools.py")))["verified"](cache / "tools")
    print("OK just 1.60.0、dust 1.2.8", flush=True)


if __name__ == "__main__":
    root = Path(sys.argv[1]).absolute()
    print(f"模式=只读系统缓存核验 目标=ubuntu-24.04 路径={root}", flush=True)
    try:
        verify(root)
    except (OSError, ValueError, KeyError, EOFError, lzma.LZMAError) as exc:
        sys.exit(f"RESULT 失败：{exc}；未创建临时目录")
    print("RESULT 系统缓存核验通过；非产品验收，未创建临时目录")
