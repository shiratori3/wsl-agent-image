"""仅接受仓库审阅过的两个目标。发行版选择不是任意文件、环境或下载地址。"""

import argparse
import hashlib
import os
from pathlib import Path
import runpy
import sys


DEBIAN = "debian-13"
UBUNTU = "ubuntu-24.04"
PROJECT = Path(__file__).resolve().parents[1]
NOBLE_BASE = "ubuntu-24.04.5-wsl-amd64.wsl"
NOBLE_SHA256 = "bb415d824822c4b878125729af451a5d18fb13d1cf5cbed9a7393ad64ac6039e"
NOBLE_LOCK_SHA256 = "76badb27715edf144f34b2545f0902c12dfcd46703f6576a7205c29b39fd8540"


def target(distro):
    if distro == DEBIAN:
        name, version, codename, lock = "Debian", "13", "trixie", "system.lock"
        base_url = "https://salsa.debian.org/debian/WSL/-/jobs/9606244/artifacts/raw/"
        docker_key = "1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570"
    elif distro == UBUNTU:
        name, version, codename, lock = "Ubuntu", "24.04", "noble", "system.ubuntu-24.04.lock"
        base_url = "https://releases.ubuntu.com/24.04.5/"
        # 从 Docker 的 Ubuntu 入口独立核对，当前与 Debian 使用同一把官方密钥。
        docker_key = "1500c1f56fa9e26b9b8f42452a553675796ade0807cdce11975eb98170b3a570"
    else:
        raise ValueError(f"未知发行版：{distro}")
    label = name + version.replace(".", "") + "-Agent"
    slug = label.lower()
    return dict(id=name.lower(), version=version, codename=codename, slug=slug, label=label,
                name=name, title=f"{name} {version} Agent", archive=f"files/{slug}.tar.gz",
                marker=f"etc/{slug}-image", lock=lock, cache=f".tmp/{slug}-reproduce",
                base_url=base_url, docker_key=docker_key, native_chromium=distro == DEBIAN)


def render(data, distro):
    """仅对受管文本模板的产品标识做单向展开，不碰密钥、下载制品、历史或用户文件。"""
    spec = target(distro)
    if distro == DEBIAN:
        return data
    prefix = spec["slug"].removesuffix("-agent")
    text = data.decode("utf-8")
    for old, new in (("debian13-agent", spec["slug"]), ("Debian13-Agent", spec["label"]),
                     ("DEBIAN13_AGENT", prefix.upper() + "_AGENT"),
                     ("_debian13_agent", "_" + prefix + "_agent"),
                     (".debian13-", "." + prefix + "-"), ("Debian 13", "Ubuntu 24.04"),
                     ("Debian", spec["name"]), ("#首次进入-debian", "#首次进入-ubuntu")):
        text = text.replace(old, new)
    return text.encode("utf-8")


def stage(work):
    # 仅对 namespace 内已复制的安装输入展开；team.py 自行渲染其管理的文件。
    if (not work or work.name != "debian13-agent-build" or work.parent.name != "tmp"
            or work.parent.parent.name != "rootfs" or not work.parent.parent.parent.name.startswith(".debian13-agent-build.")
            or work.resolve() != work or not (work / "base.sh").is_file()):
        raise ValueError("只允许在私有 staging 内展开 Ubuntu 模板")
    lock = work / target(UBUNTU)["lock"]
    if os.path.lexists(lock):
        system_lock(UBUNTU, directory=work)
    names = ["base/debian13-agent-" + name for name in
             ("bind-windows", "dnsmasq.service", "help", "init", "terminal")]
    names.extend(("base/zshrc", "base/zshenv", "apps/provision.py", "apps/dsh", "apps/paseo-password",
                  "apps/paseo.service", "apps/magpie-windows-web.service"))
    for name in names:
        source = work / "assets" / name
        if source.resolve() != source or not source.is_file() or source.stat().st_nlink != 1:
            raise ValueError(f"不是独立的安装模板：{source}")
        dest = source.with_name(name.split("/")[-1].replace("debian13-agent", target(UBUNTU)["slug"]))
        if dest != source and os.path.lexists(dest):
            raise ValueError(f"目标已存在：{dest}")
        data = render(source.read_bytes(), UBUNTU)
        source.write_bytes(data)
        if dest != source:
            source.rename(dest)


def system_lock(distro, *, directory=None):
    path = (directory or PROJECT / "lib") / target(distro)["lock"]
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise ValueError(f"缺少独立系统锁 lib/{path.name}")
    data = path.read_bytes()
    if distro == UBUNTU and hashlib.sha256(data).hexdigest() != NOBLE_LOCK_SHA256:
        raise ValueError(f"独立系统锁 lib/{path.name} 摘要不符")
    return data.decode("ascii").splitlines()


def blockers(distro, *, full=False):
    missing = []
    try:
        system_lock(distro)
    except ValueError as exc:
        missing.append(str(exc))
    if full:
        try:
            # 静态检查单独的产品绑定；实际七件原件留给 prepare / attach 逐件验收。
            windows = runpy.run_path(str(PROJECT / "lib/windows_assets.py"))
            windows["manifest"](distro)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            missing.append(f"{target(distro)['name']} Windows 附件清单无效：{exc}")
    return missing


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("stage", "check", "preflight", "base", "noble-base"))
    parser.add_argument("path", nargs="?", type=Path)
    parser.add_argument("--distro", choices=(DEBIAN, UBUNTU), default=DEBIAN)
    parser.add_argument("--sha256")
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    if args.action == "noble-base":
        if args.distro != UBUNTU:
            raise ValueError("仅 Ubuntu 使用 Canonical 基础归档")
        print(NOBLE_BASE, NOBLE_SHA256)
        return
    if args.action == "stage":
        stage(args.path)
        return
    spec = target(args.distro)
    print(f"模式={args.action} 完整附件={args.full} 目标={args.distro} amd64 产品={spec['label']} 目录={spec['slug']} "
          f"归档={spec['archive']} 缓存={spec['cache']} 系统锁=lib/{spec['lock']}", flush=True)
    if args.action == "base":
        if not args.path or not args.sha256 or not args.path.is_file():
            raise ValueError("需要普通文件 --base 和独立可信的 --base-sha256")
        print(f"START 只读检查基础归档：{args.path}", flush=True)
        audit = runpy.run_path(str(PROJECT / "lib/base_audit.py"))
        print("OK " + audit["inspect_base"](args.path, args.sha256, args.distro))
    else:
        print("START 检查目标发布前提（不检查网络或本机工具）", flush=True)
        print("浏览器：" + ("预装 Chromium 和沙箱" if spec["native_chromium"] else
                           "Windows Chrome 手动调试（F12），不预装 Linux 浏览器；保留 WSLg"), flush=True)
        if args.distro == UBUNTU:
            print(f"已登记 Canonical {NOBLE_BASE} SHA-256={NOBLE_SHA256}，独立工具锁：just 1.60.0、dust 1.2.8", flush=True)
        reasons = blockers(args.distro, full=args.full)
        if reasons:
            raise ValueError("；".join(reasons))
        print("OK 已登记发行版输入")
        if args.action == "preflight":
            return
    print("RESULT 成功；仅静态检查，未创建临时目录")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f"RESULT 失败：{exc}；未发布产物，临时目录由调用方管理")
