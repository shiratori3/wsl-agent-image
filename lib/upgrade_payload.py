"""把固定升级范围、可信模板历史和事务程序装配为独立附件。"""

import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parents[1]
target = runpy.run_path(str(HERE / "lib/targets.py"))["target"]
TEAM = runpy.run_path(str(HERE / "lib/team.py"))
NAME = "files/upgrade-commands.py"
LIB = TEAM["LIB"]
BIN = "usr/local/bin/"
LOCAL = "home/agent/.local/"


def _system(slug, lib):
    # 仅这些项目专属程序允许覆盖不同旧内容。绝不按目录、前缀或 Git 工作树推断权限。
    return (
        f"usr/local/share/{slug}/instance.just",
        *(BIN + slug + "-" + name for name in ("opencode", "memory", "terminal", "help", "setup")),
        lib + "managed.py", lib + "proxy.py", lib + "clash_runtime.py", lib + "instance_commands.py",
        lib + "memory_policy.py", lib + "memory_report.py",
        f"etc/systemd/user-generators/60-{slug}-memory",
    )


SYSTEM = _system(target("debian-13")["slug"], LIB)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def manifest(team=TEAM, slug=target("debian-13")["slug"]):
    items = team["payload"]()
    lib = team["LIB"]
    targets = list(_system(slug, lib))
    for key in team["versions"]()[-1][1]:
        targets.extend((team["HOME"] + "." + key[4:], team["SOURCE"] + key))
    files = {path: (None, *items[path]) for path in targets}
    # 运行时只静态检查直接引用的接口，绝不导入实例内的 Python 模块。
    checks = {
        lib + "optional.py": ("clash_root", "mihomo_installed", "install", "status", "coding"),
        lib + "input_method.py": ("install",),
        lib + "clash_install.py": ("ready", "stage"),
    }
    for name in ("bin/opencode", "share/mise/installs/node/22.23.1/bin/node",
                 f"share/pnpm/{slug}-apps/paseo/node_modules/@opencode/client/dist/promise/service.js"):
        checks[LOCAL + name] = ()
    return files, checks


def release(team=TEAM):
    versions = team["versions"]()
    legacy = team["versions"]("legacyZsh")
    if (tuple(v for v, _ in legacy) != tuple(v for v, tree in versions if "dot_zshrc" not in tree)
            or any(tree.keys() != team["HISTORY"]["_LEGACY_ZSH"] for _, tree in legacy)):
        raise ValueError("旧版 Zsh 出厂基线缺失或范围不符")
    return versions, team["HISTORY"]["official_build"](versions), legacy


def build(distro="debian-13"):
    spec = target(distro)
    team = TEAM if distro == "debian-13" else runpy.run_path(
        str(HERE / "lib/team.py"), init_globals={"DISTRO": distro})
    files, checks = manifest(team, spec["slug"])
    fixed = spec["id"], spec["version"], spec["slug"]
    header = f"DISTRO = {distro!r}\n_UPGRADE_TARGET = {fixed!r}\n".encode()
    program = b"\n".join((HERE / "lib" / name).read_bytes() for name in
                         ("official_history.py", "upgrade_commands.py", "upgrade_policy.py", "upgrade_init.py"))
    return header + program + f"\nmain({files!r}, {checks!r}, {release(team)!r})\n".encode()


def bound(script, distro="debian-13"):
    data = build(distro)
    if script.count(f"$expectedUpgradeHash = '{sha(data)}'".encode()) != 1:
        raise ValueError("准备脚本与命令升级附件不匹配，请复核模板和摘要")
    return data
