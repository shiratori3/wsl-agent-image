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


def lean_hash(distro, profile):
    """只返回独立审核后登记的值，不能以待封包的程序计算信任锚。"""
    hashes = {
        ("debian-13", "core"): "22643a64c8a7a765b286f43e83011752d4d58b45255a2f19a9f4b5bd5d90f3ff",
        ("debian-13", "agent"): "a44246d97f394475981a1a8bbe62c3ecca8470ff7f35c500dc0b0615f7f136ff",
        ("ubuntu-24.04", "core"): "00eb35abe0e130c307e91bf00646fd8097a1df8dd44c9e52385cf9bbd76ad3b9",
        ("ubuntu-24.04", "agent"): "83a00eeb0ef36eb1afdf7f4a6befcd5f0da5d570b5d3bf57fe7a89affcce83af",
    }
    try:
        return hashes[distro, profile]
    except KeyError:
        raise ValueError("未登记精简升级附件摘要") from None


def _lean(distro, profile, spec):
    if profile not in ("core", "agent"):
        raise ValueError(f"未知镜像档位：{profile}")
    team = runpy.run_path(str(HERE / "lib/team.py"), init_globals={"DISTRO": distro, "PROFILE": profile})
    items = team["payload"]()
    slug = spec["slug"]
    # 只更新系统命令，不触碰 init、个人配方、凭据、系统包和绑定特定离线包的安装模块。
    allowed = {
        f"usr/local/share/{slug}/instance.just": 0o644,
        f"usr/local/lib/{slug}/proxy.py": 0o644,
        **{BIN + slug + "-" + name: 0o755 for name in ("help", "terminal", "setup")},
    }
    files = {}
    for path, mode in allowed.items():
        data, actual, uid = items[path]
        if not data or (actual, uid) != (mode, 0):
            raise ValueError(f"精简系统命令内容或权限异常：{path}")
        files[path] = None, data, mode, uid

    # 仅在精简附件内调整旧事务的身份输入；复用原版账号、目录、标记和系统版本检查。
    program = (HERE / "lib/upgrade_commands.py").read_text(encoding="utf-8")
    for old, new in (
        ('SOURCE = HOME + "/.local/share/chezmoi"', f'SOURCE = "usr/local/share/{slug}"'),
        ('f"{PROJECT_SLUG}-v1\\n"', 'f"{PROJECT_SLUG}-v1-{PROFILE}\\n"'),
        ('(READY, None, b""),\n                                  (CONFIGURED, 0o600, b"")', '(READY, None, b"")'),
    ):
        if program.count(old) != 1:
            raise ValueError("升级事务身份检查已变化，请复审精简版适配")
        program = program.replace(old, new)
    fixed = spec["id"], spec["version"], slug
    header = f"DISTRO = {distro!r}\nPROFILE = {profile!r}\n_UPGRADE_TARGET = {fixed!r}\n"
    extension = (HERE / "lib/lean_upgrade.py").read_text(encoding="utf-8")
    return (header + program + "\n" + extension + f"\nmain({files!r}, {{}})\n").encode()


def build(distro="debian-13", profile="full"):
    spec = target(distro)
    if profile != "full":
        return _lean(distro, profile, spec)
    team = TEAM if distro == "debian-13" else runpy.run_path(
        str(HERE / "lib/team.py"), init_globals={"DISTRO": distro})
    files, checks = manifest(team, spec["slug"])
    fixed = spec["id"], spec["version"], spec["slug"]
    header = f"DISTRO = {distro!r}\n_UPGRADE_TARGET = {fixed!r}\n".encode()
    program = b"\n".join((HERE / "lib" / name).read_bytes() for name in
                         ("official_history.py", "upgrade_commands.py", "upgrade_policy.py", "upgrade_init.py"))
    return header + program + f"\nmain({files!r}, {checks!r}, {release(team)!r})\n".encode()


def bound(script, distro="debian-13", profile="full"):
    data = build(distro, profile)
    actual = sha(data)
    if profile != "full" and actual != lean_hash(distro, profile):
        raise ValueError("精简升级附件与已审摘要不匹配，请复核命令模板和事务程序")
    if script.count(f"$expectedUpgradeHash = '{actual}'".encode()) != 1:
        raise ValueError("准备脚本与命令升级附件不匹配，请复核模板和摘要")
    return data
