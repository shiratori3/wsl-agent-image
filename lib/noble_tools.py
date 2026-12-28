"""Ubuntu 独立工具锁。仅核对并复制指定字节，不执行下载的程序或展开整棵目录。"""

import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import sys
import tarfile
from typing import NamedTuple


class Tool(NamedTuple):
    repo: str
    tag: str
    license_id: str
    archive_sha: str
    binary_sha: str
    license_sha: str
    prefix: str

    @property
    def filename(self):
        return f"{self.repo.split('/')[1]}-{self.tag}-x86_64-unknown-linux-musl.tar.gz"

    @property
    def url(self):
        return f"https://github.com/{self.repo}/releases/download/{self.tag}/{self.filename}"


LOCK = {
    "just": Tool("casey/just", "1.60.0", "CC0-1.0",
                 "c8f0c3c43a4ad4061857a491dce23427f2828f24cff2ebb6dd8d8024ba79a131",
                 "ac08ccfbe85ec5098c9b0c2e303755993ceae1e869430728a4ac78c1170f32da",
                 "a2010f343487d3f7618affe54f789f5487602331c0a8d03f49e9a7c547cf0499", ""),
    "dust": Tool("bootandy/dust", "v1.2.8", "Apache-2.0",
                 "4480bb9a3936f23cd9a1d5681618821f7f431ae47af0794be99f2baa5a88a60f",
                 "a7fec1b3e1de5cfa82867da98d8ba250d40306b17edaa0b4197caf6b057f9055",
                 "aee6e2d13d3a55c7881630c09b41ca7b3b44bb1437b5d36695d22decc3655160",
                 "dust-v1.2.8-x86_64-unknown-linux-musl/"),
}


def files():
    result = {}
    for name, spec in LOCK.items():
        result[f"usr/bin/{name}"] = spec.binary_sha, 0o755
        result[f"usr/share/doc/{name}/LICENSE"] = spec.license_sha, 0o644
    return result


def verified(directory):
    result = {}
    for name, spec in LOCK.items():
        path = directory / spec.filename
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少普通工具归档：{path}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != spec.archive_sha:
            raise ValueError(f"工具归档 SHA-256 不符：{path}")
        wanted = {spec.prefix + name: f"usr/bin/{name}",
                  spec.prefix + "LICENSE": f"usr/share/doc/{name}/LICENSE"}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for member in archive:
                target = wanted.get(member.name)
                if target is None:
                    continue
                if target in result or not member.isfile():
                    raise ValueError(f"重复或非普通成员：{member.name}")
                result[target] = archive.extractfile(member).read()
    for target, (digest, _) in files().items():
        if target not in result or hashlib.sha256(result[target]).hexdigest() != digest:
            raise ValueError(f"缺少工具或许可，或摘要不符：{target}")
    return result


def prepare(inputs, cache, obtain):
    destination = inputs / "tools"
    destination.mkdir()
    for spec in LOCK.values():
        path = obtain(cache, spec.filename, spec.url, spec.archive_sha)
        shutil.copyfile(path, destination / spec.filename)
    verified(destination)


def install(directory):
    if (Path(__file__).resolve() != Path("/tmp/debian13-agent-build/lib/noble_tools.py")
            or os.environ.get("AGENT_DISTRO") != "ubuntu-24.04" or os.environ.get("SYSTEMD_OFFLINE") != "1"
            or directory != Path("/tmp/debian13-agent-inputs/tools") or os.path.samefile("/", "/proc/1/root")
            or os.geteuid() != 0 or platform.machine() != "x86_64"):
        raise ValueError("仅允许在 Ubuntu 24.04 amd64 构建 staging chroot 中安装")
    release = platform.freedesktop_os_release()
    if (release["ID"], release["VERSION_ID"], release["VERSION_CODENAME"]) != ("ubuntu", "24.04", "noble"):
        raise ValueError("目标不是 Ubuntu 24.04 noble")
    print(f"START Ubuntu 独立工具与许可：{directory}", flush=True)
    payload = verified(directory)
    for name in payload:
        path = Path("/") / name
        if path.resolve() != path or os.path.lexists(path):
            raise ValueError(f"工具安装位置冲突：{path}")
    for name, (_, mode) in files().items():
        path = Path("/") / name
        path.parent.mkdir(exist_ok=True, mode=0o755)
        with path.open("xb") as dest:
            dest.write(payload[name])
        path.chmod(mode)
    print("OK Ubuntu 独立工具与许可：" + "、".join(f"{n} {s.tag} ({s.license_id})" for n, s in LOCK.items()))


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3 or sys.argv[1] != "install":
            raise ValueError("noble_tools.py 仅供内部装配使用")
        install(Path(sys.argv[2]))
    except (OSError, ValueError, tarfile.TarError, KeyError) as exc:
        sys.exit(f"Ubuntu 独立工具安装失败：{exc}")
