"""托管预检：按已有 Noble 签名索引私有解包 QEMU，不安装、不执行包维护脚本。"""

import hashlib
import lzma
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
NOBLE = runpy.run_path(str(ROOT / "lib/noble_cache.py"))
KEYRING = "/usr/share/keyrings/ubuntu-archive-keyring.gpg"
SIGNER = "F6ECB3762474EDA9D21B7022871920D1991BC93C"
VERSION = "1:8.2.2+ds-0ubuntu1.20"
# 主程序、运行数据、固件和最小服务器环境中可能缺失的动态库。其余使用受信 Runner 系统库。
PACKAGES = frozenset("""
qemu-system-x86 qemu-system-common qemu-system-data seabios
libaio1t64 libbpf1 libfdt1 libfuse3-3 libibverbs1 libjpeg-turbo8 libnuma1 libpixman-1-0
libpmem1 librdmacm1t64 libsasl2-2 libslirp0 liburing2 libndctl6 libdaxctl1 libnl-3-200
libnl-route-3-200 libbrlapi0.8 libcacard0 libusbredirparser1t64 libcap-ng0
""".split())
ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}


def require(condition):
    if not condition:
        raise ValueError


def fetch(url, path, limit):
    require(url.startswith("https://") and limit > 0)
    with path.open("xb") as stream:
        try:
            subprocess.run(("/usr/bin/curl", "--disable", "--silent", "--fail", "--location", "--proto", "=https",
                            "--proto-redir", "=https", "--max-redirs", "4", "--connect-timeout", "12",
                            "--max-time", "240", "--max-filesize", str(limit),
                            "--write-out", "%{stderr}%{response_code}", "--", url),
                           stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.PIPE,
                           cwd=path.parent, env=ENV, check=True, timeout=250)
        except subprocess.CalledProcessError as exc:
            # 只记录退出码与三位 HTTP 状态；不回显远端正文、重定向地址或响应头。
            status = exc.stderr.decode("ascii") if re.fullmatch(rb"[0-9]{3}", exc.stderr or b"") else "unknown"
            print(f"KVM_QEMU fetch_rc={exc.returncode} http={status}", flush=True)
            raise
    require(0 < path.stat().st_size <= limit)


def packages(work):
    selected = {}
    for site, suite, pin in NOBLE["INDEXES"][:2]:
        require(site in ("archive.ubuntu.com/ubuntu", NOBLE["SNAPSHOT"]) and suite in ("noble", "noble-updates"))
        base = f"https://{site}/dists/{suite}/"
        print(f"KVM_QEMU verify={suite}", flush=True)
        release = work / (suite + ".InRelease")
        fetch(base + "InRelease", release, 2 << 20)
        NOBLE["checked"](release, pin)
        result = subprocess.run(("/usr/bin/gpgv", "--keyring", KEYRING, "--status-fd", "1", release),
                                env=ENV, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True)
        require([line.split()[-1] for line in result.stdout.decode().splitlines()
                 if line.startswith("[GNUPG:] VALIDSIG ")] == [SIGNER])
        relative = "main/binary-amd64/Packages.xz"
        hashes = [row[0] for line in release.read_text().splitlines()
                  if len(row := line.split()) == 3 and row[2] == relative and len(row[0]) == 64]
        require(len(hashes) == 1)
        index = work / (suite + ".xz")
        fetch(base + relative, index, 32 << 20)
        NOBLE["checked"](index, hashes[0])
        with lzma.open(index) as stream:
            for package in NOBLE["records"](stream):
                name = package.get("Package")
                if name in PACKAGES and package["Architecture"] in ("amd64", "all"):
                    require(re.fullmatch(r"pool/main/[-a-zA-Z0-9.+_/~]+\.deb", package["Filename"])
                            and ".." not in package["Filename"] and re.fullmatch("[a-f0-9]{64}", package["SHA256"]))
                    selected[name] = ("https://" + site + "/" + package["Filename"], package["SHA256"], package["Version"])
    require(selected.keys() == PACKAGES and all(selected[k][2] == VERSION for k in PACKAGES if k.startswith("qemu-")))
    return selected


def prepare(work):
    records = packages(work)
    lock = hashlib.sha256()
    tools = work / "tools"
    tools.mkdir(mode=0o755)
    print("KVM_QEMU indexes=2 signer=ubuntu2018 verified=1", flush=True)
    for name, (url, digest, version) in sorted(records.items()):
        deb = work / (name + ".deb")
        try:
            fetch(url, deb, 32 << 20)
            NOBLE["checked"](deb, digest)
            lock.update(f"{name} {version} {digest} {url}\n".encode())
            subprocess.run(("/usr/bin/dpkg-deb", "--extract", deb, tools), cwd=work, env=ENV,
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=True)
        except Exception:
            print(f"KVM_QEMU package_failed={name}", flush=True)
            raise
    for filename in ("usr/bin/qemu-system-x86_64", "usr/share/seabios/bios-256k.bin"):
        path = tools / filename
        require(path.resolve(strict=True) == path and path.is_file() and not path.stat().st_mode & 0o6022)
    print(f"KVM_QEMU packages={len(records)} package_set_sha256={lock.hexdigest()}", flush=True)


def trial(source, launch, job_sha="", expected=None, *, distro="debian-13"):
    require(os.geteuid() != 0)
    require(distro == "debian-13" or (distro == "ubuntu-24.04" and job_sha and expected is not None))
    scratch = ROOT / ".tmp"
    scratch.mkdir(mode=0o700)
    try:
        with tempfile.TemporaryDirectory(prefix="kvm-", dir=scratch) as tmp:
            work = Path(tmp)
            prepare(work)
            # 仅继承该工作目录；不可沿私有父目录访问工作区。解包内容由原普通用户拥有。
            work.chmod(0o711)
            status, code = launch(source, qemu_dir=work)
            print("KVM_QEMU " + status, flush=True)
            if code == 0 and job_sha:
                work.chmod(0o700)
                live = runpy.run_path(str(ROOT / "lib/kvm_live.py"))
                return live["baseline"](work, fetch, source, launch, job_sha, expected, distro=distro)
            return code
    finally:
        scratch.rmdir()
        print("KVM_QEMU cleanup=ok", flush=True)
