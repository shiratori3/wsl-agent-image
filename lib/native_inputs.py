"""原生 Debian 13 amd64 的原始缓存选材；只读仓库，不接触缓存。"""

import hashlib
import json
from pathlib import Path
import re
import runpy


LIB = Path(__file__).resolve().parent
SYSTEM_SHA256 = "4ec0643d64320495966476bf0d92d09d1f20fe18fceb76eda5004753f742c3c0"
BASE = "Debian_WSL_AMD64_v1.26.0.0.wsl"
BASE_SHA256 = "5ec7dc68216e75d1d4d4761474e99d8461a98d316537110314b137122a879e0f"
DOCKER = {"containerd.io", "docker-buildx-plugin", "docker-ce", "docker-ce-cli", "docker-compose-plugin"}
DOCKER_POOL = "https://download.docker.com/linux/debian/dists/trixie/pool/stable/amd64/"


def _add(files, directory, name, digest):
    path = f"{directory}/{name}"
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", name) or name.endswith(".bundle")
            or path in files or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError(f"原件路径或摘要无效，或路径重复：{path}")
    files[path] = digest


def _debs(data):
    files = {}
    names = set()
    sources = set()
    for number, line in enumerate(data.decode("ascii").splitlines(), 1):
        fields = line.split(" ")
        if len(fields) != 6:
            raise ValueError(f"系统锁第 {number} 行必须为六列")
        name, version, arch, mark, digest, url = fields
        if (not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", name) or name in names
                or not re.fullmatch(r"(?:[0-9]+:)?[0-9][a-zA-Z0-9.+~-]*", version)
                or arch not in ("amd64", "all") or mark not in ("manual", "auto")):
            raise ValueError(f"系统锁第 {number} 行包名重复或元数据错误")
        names.add(name)
        if name in DOCKER:
            expected = f"{DOCKER_POOL}{name}_{version.split(':')[-1]}_amd64.deb"
            if arch != "amd64" or url != expected:
                raise ValueError(f"Docker 包来源或架构错误：{name}")
        elif digest == url == "-":
            continue
        elif not re.fullmatch(r"https://snapshot\.debian\.org/file/[0-9a-f]{40}", url):
            raise ValueError(f"Debian 包来源错误：{name}")
        if url in sources:
            raise ValueError(f"系统包来源重复：{name}")
        sources.add(url)
        _add(files, "system", digest + ".deb", digest)
    return files


def _baseline():
    lock = LIB / "system.lock"
    if lock.is_symlink() or not lock.is_file():
        raise ValueError("需要独立的 Debian 系统锁")
    data = lock.read_bytes()
    if hashlib.sha256(data).hexdigest() != SYSTEM_SHA256:
        raise ValueError("Debian 系统锁与已审摘要不符")
    spec = runpy.run_path(str(LIB / "targets.py"))["target"]("debian-13")
    files = _debs(data)
    files[BASE] = BASE_SHA256
    _add(files, "system", "docker.asc", spec["docker_key"])
    return files


def _core():
    plan = runpy.run_path(str(LIB / "profiles.py"))["plan"]("core")
    inputs = runpy.run_path(str(LIB / "app_inputs.py"))
    app = inputs["app"]
    roles = plan["roles"]
    upstream = {"mise", "node", "pnpm", "bun", "uv", "lightpanda", "gitstatusd"}
    if roles != upstream | {"zinit", "p10k", "licenses"} or plan["packages"] != {"chezmoi"}:
        raise ValueError("Core 选材已变化，需要复核")
    files = {}
    for role in upstream:
        _add(files, "apps", inputs["NAMES"][role], app.UPSTREAM_SHA256[role])
    # Node 许可在主归档内，uv 的两份原件在制备时才合并。
    notices = app.license_roles(roles)
    if notices != roles - {"licenses"} or set(inputs["SOURCES"]) != {
            "gitstatus-v1.5.4-source.tar.gz", app.LIBGIT2_SOURCE, app.LIGHTPANDA_SOURCE}:
        raise ValueError("Core 许可或对应源码已变化，需要复核")
    for role in (notices - {"node"}) | {"uv-apache"}:
        digest = inputs["NOTICES"][role][1]
        _add(files, "apps", f"license-{role}-{digest}.txt", digest)
    for name, (_, digest) in inputs["SOURCES"].items():
        _add(files, "apps", name, digest)
    package = json.loads((LIB.parent / "components.lock.json").read_bytes())["packages"]["chezmoi"]
    if set(package["licenses"]) != {"chezmoi.LICENSE"}:
        raise ValueError("chezmoi 许可已变化，需要复核")
    _add(files, "components", Path(package["url"]).name, package["download_sha256"])
    for name, info in package["licenses"].items():
        _add(files, "components", name, info["sha256"])
    return files


def inventory(stage: str) -> dict[str, str]:
    """返回相对 debian13-agent-reproduce 的原件路径及仓库锁定的字节摘要。"""
    if stage == "baseline":
        files = _baseline()
    elif stage == "core":
        files = _core()
    else:
        raise ValueError("仅支持 baseline 或 core")
    return dict(sorted(files.items()))


def bundles() -> dict[str, str]:
    """提交号只标识预期版本，不证明缓存 bundle 的字节可信。"""
    commits = runpy.run_path(str(LIB / "app_inputs.py"))["app"].COMMITS
    if (set(commits) != {"zinit", "p10k"} or len(set(commits.values())) != 2
            or not all(re.fullmatch("[0-9a-f]{40}", rev) for rev in commits.values())):
        raise ValueError("Core Git 提交锁错误")
    return {f"apps/{rev}.bundle": rev for rev in sorted(commits.values())}
