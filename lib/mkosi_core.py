"""只在普通用户的私有工作目录内制备 Debian 13 Core 的 restore 输入。"""

import json
import os
from pathlib import Path
import re
import runpy
import tempfile


LIB = Path(__file__).resolve().parent
NATIVE = runpy.run_path(str(LIB / "native_inputs.py"))
ARCHIVE = runpy.run_path(str(LIB / "archive_apps.py"))
BUILDER = runpy.run_path(str(LIB / "app_inputs.py"))

# base.sh 和 system.lock 单独投递；provision-apps.sh 在目标中移到构建目录根。
SOURCES = (
    "components.lock.json", "lib/provision-apps.sh", "lib/team.py", "lib/profiles.py",
    "lib/official_history.py",
    "assets/apps/provision.py", "assets/apps/magpie-plugins.lock.json",
    "assets/apps/mise.toml", "assets/apps/npmrc", "assets/apps/bunfig.toml",
    "assets/apps/uv.toml", "assets/apps/pip.conf",
    "assets/base/debian13-agent-init", "assets/base/debian13-agent-terminal",
    "assets/base/debian13-agent-bind-windows", "assets/base/debian13-agent-dnsmasq.service",
    "assets/base/dnsmasq.conf", "assets/base/wsl.conf", "assets/base/resolv.conf",
    "assets/base/wslg-restart", "assets/base/zshenv", "assets/base/zshrc", "assets/base/diagnostics.py",
    "assets/base/p10k.zsh", "assets/base/tmux.conf",
    "assets/base/zsh/00.helper.sh", "assets/base/zsh/01.core.sh", "assets/base/zsh/10.path.sh",
    "assets/base/zsh/11.proxy-wsl.sh", "assets/base/zsh/20.mise.sh",
    "assets/base/zsh/40.mise-pnpm.sh", "assets/base/zsh/80.completion.sh",
    "assets/base/zsh/90.theme.zshrc",
    "assets/lean/build.py", "assets/lean/finish.py", "assets/lean/terminal.py",
    "assets/lean/instance.just", "assets/lean/help.txt", "assets/lean/setup.py", "assets/lean/proxy.py",
)


def _verify(raw, private, expected):
    with ARCHIVE["_directory"](raw) as root:
        if set(os.listdir(root)) != {"apps", "components"}:
            raise ValueError("Core 原件目录只允许 apps、components")
    for group in ("apps", "components"):
        files = {Path(key).name: digest for key, digest in expected.items() if key.startswith(group + "/")}
        directory = private / group
        directory.mkdir()
        with ARCHIVE["_directory"](raw / group) as fd:
            if set(os.listdir(fd)) != files.keys():
                raise ValueError(f"Core 原件缺失或多余：{group}")
            for name, digest in files.items():
                ARCHIVE["_copy"](fd, name, directory / name, digest)


def _assemble(work, stage):
    app, names = BUILDER["app"], BUILDER["NAMES"]
    roles = app.selected_roles("core")
    apps = work / "apps"
    for role in sorted(roles & app.UPSTREAM_SHA256.keys()):
        (apps / names[role]).rename(stage / names[role])

    def obtain(fd, name, url, digest):
        return ARCHIVE["_copy"](fd, name, work / name, digest)

    with ARCHIVE["_directory"](apps) as fd:
        for role, commit in app.COMMITS.items():
            ARCHIVE["_bundle"](fd, work, stage / names[role], commit)
        notes = BUILDER["_licenses"](work, fd, obtain, stage, roles)
    ARCHIVE["_pack"](notes, stage / names["licenses"])
    BUILDER["_manifest"](stage, roles)
    components = ARCHIVE["COMPONENTS"]
    package = json.loads(components["LOCK"].read_bytes())["packages"]["chezmoi"]
    components["prepare"](work, {"chezmoi": package}, offline=True, verify_agy=False, cache=work / "components")
    (work / "out").rename(stage / "components")


def prepare(raw: Path, inputs: Path, pins: dict[str, str]) -> None:
    """仅接受调用方独立提供的两个 bundle 字节摘要；全部核准后才处理归档。"""
    if os.geteuid() == 0:
        raise PermissionError("不能以 root 准备 Core 输入")
    if not isinstance(pins, dict) or pins.keys() != NATIVE["bundles"]().keys() or not all(
            isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) for value in pins.values()):
        raise ValueError("需要两个独立可信的 Core bundle SHA-256")
    if inputs.exists() or inputs.is_symlink():
        raise FileExistsError(f"不覆盖既有输入：{inputs}")
    with tempfile.TemporaryDirectory(dir=inputs.absolute().parent) as temp:
        work = Path(temp)
        _verify(raw, work, NATIVE["inventory"]("core") | pins)
        stage = work / "inputs"
        stage.mkdir()
        _assemble(work, stage)
        stage.rename(inputs)
