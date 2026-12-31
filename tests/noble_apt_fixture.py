"""合成 Noble APT 公钥，源文件仍按锁定模板及 base.sh 的原文生成。"""

from hashlib import sha256
from pathlib import Path


KEY = b"fixture: Docker APT public key\n"
KEY_PATH = "etc/apt/keyrings/docker.asc"
UBUNTU = "etc/apt/sources.list.d/ubuntu.sources"
DOCKER = "etc/apt/sources.list.d/docker.sources"


def patch_apt(projection):
    """每次 runpy 加载投影器后调用；仅替换本次加载的公钥摘要。"""
    projection["APT_FILES"][KEY_PATH] = sha256(KEY).hexdigest(), 0o644


def add_apt(fixture, projection):
    patch_apt(projection)
    files = {
        KEY_PATH: KEY,
        UBUNTU: (Path(__file__).resolve().parents[1] / "assets/base/ubuntu.sources").read_bytes(),
        DOCKER: b"Types: deb\nURIs: https://download.docker.com/linux/ubuntu\n"
                b"Suites: noble\nComponents: stable\nArchitectures: amd64\n"
                b"Signed-By: /etc/apt/keyrings/docker.asc 9DC858229FC7DD38854AE2D88D81803C0EBFCD88\n",
    }
    for name, data in files.items():
        fixture.put(name, data)
        (fixture.root / name).chmod(0o644)
    return files
