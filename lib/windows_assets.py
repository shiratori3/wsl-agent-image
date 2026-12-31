"""完整包专用。按源码清单获取、复核附件；不执行安装包，不修改清单或脚本。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
DOCS = runpy.run_path(str(PROJECT / "lib/delivery_docs.py"))
PACKAGES = DOCS["PACKAGES"]
read = PACKAGES["read"]
sha = PACKAGES["file_digest"]
BASE = tuple(PACKAGES[key] for key in ("ROOTFS", "SCRIPT", "MANIFEST", "PAYLOAD", "BAT"))
DOCUMENTS = DOCS["DOCUMENTS"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def directory(path):
    require(not path.is_symlink() and path.is_dir(), f"需要普通目录：{path}")


def ubuntu_portable(zed):
    # 只允许两份文本与整包不同。锁住共享程序、许可、安装包及服务端，
    # 但 Debian 仅重新压缩而改变整包摘要时，不影响 Ubuntu。
    raw = read(PROJECT / "files/zed.ubuntu-24.04.json")
    require(hashlib.sha256(raw).hexdigest() == "f399a1cebb515953d6ca617dd1ded82cacc31a320ca335c595185d4272b96fea",
            "Ubuntu Zed 审核记录摘要不符")
    lock = json.loads(raw)
    require(isinstance(zed.get("portable"), dict), "Ubuntu 需要已审核的便携 Zed 共享清单")
    base = zed["portable"]
    shared = {**zed, "portable": {k: v for k, v in base.items() if k != "sha256"}}
    canonical = json.dumps(shared, sort_keys=True, separators=(",", ":")).encode()
    require(hashlib.sha256(canonical).hexdigest() == lock["sourceZedSha256"]
            and sha(PROJECT / "assets/zed/settings.json") == lock["settingsSha256"],
            "Zed 共享输入已变更，请独立复审 Ubuntu 便携版")
    return dict(fileName=lock["fileName"], sha256=lock["sha256"], files={**base["files"], **lock["files"]})


def manifest(distro="debian-13"):
    raw = read(PROJECT / PACKAGES["MANIFEST"])
    script = read(PROJECT / PACKAGES["SCRIPT"])
    pins = list(PACKAGES["PIN"].finditer(script))
    require(len(pins) == 1 and hashlib.sha256(raw).hexdigest().encode() in pins[0][0],
            "向导未绑定当前 packages.json")
    data = json.loads(raw)
    wsl, dashboard, zed, terminal = (data[key] for key in ("wsl", "dashboard", "zed", "terminal"))
    if distro == "ubuntu-24.04":
        zed["portable"] = ubuntu_portable(zed)
    require(len(wsl) == 2 and all(type(p["default"]) is bool and type(p["prerelease"]) is bool
                                  for p in wsl) and sum(p["default"] for p in wsl) == 1,
            "完整模式需要恰好两个 WSL 版本及唯一默认项")
    portable, server = zed["portable"], zed["server"]
    version = PACKAGES["zed_version"](portable, server, distro=distro)
    match = re.fullmatch(PACKAGES["ZED_NAME"], zed["fileName"])
    require(match and match[1] == version, "Zed 安装包与便携版、服务端版本不匹配")
    require(re.fullmatch(PACKAGES["TERMINAL_NAME"], terminal["fileName"]), "Terminal 文件名或版本无效")
    # 先检查全部名称和摘要再接触缓存。上游映射与换包预检一致，不接受任意下载地址。
    assets = {}
    items = [(f"wsl.{p['version']}.0.x64.msi", p["sha256"]) for p in wsl]
    items.append((f"WSLDashboard.{dashboard['version']}.Portable.x64.zip", dashboard["zipSha256"]))
    items.extend((s["fileName"], s["sha256"]) for s in (terminal, zed, server, portable))
    for name, digest in items:
        require(name not in assets and re.fullmatch("[0-9a-f]{64}", digest), "重复的附件名或无效摘要")
        url = None
        if name != portable["fileName"]:
            repo, tag, upstream = PACKAGES["upstream"](name, version)
            url = f"https://github.com/{repo}/releases/download/{tag}/{upstream}"
        assets[name] = digest, url
    return data, assets


def verify_portable(path, portable):
    PACKAGES["verify_portable"](path, portable, PROJECT)


def check(path, digest, data, distro="debian-13"):
    zed = data["zed"]
    if path.name == PACKAGES["ZED_SERVER"]:
        PACKAGES["verify_zed_server"](path, zed["portable"], zed["server"], online=False, distro=distro)
        return
    require(sha(path) == digest, f"附件 SHA-256 不匹配：{path.name}")
    if path.name == zed["portable"]["fileName"]:
        verify_portable(path, zed["portable"])
    elif path.name.startswith("WSLDashboard."):
        require(PACKAGES["dashboard_exe_hash"](path) == data["dashboard"]["exeSha256"],
                "Dashboard 内部 EXE SHA-256 不匹配")


def download(url, path):
    subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                    "--max-time", "600", "-o", str(path), url], check=True)


def publish(source, target):
    # 两者在同一文件系统。GNU mv 的 -n 遇到同名目标也可能返回零。
    subprocess.run(["mv", "-nT", "--", source, target], check=True)
    require(not os.path.lexists(source), f"输出已被占用，未覆盖：{target}")


def prepare(cache, output, offline=False, *, distro="debian-13"):
    data, assets = manifest(distro)
    require(not os.path.lexists(output), f"不覆盖已有输出：{output}")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory(cache)
    missing = [name for name in assets if not os.path.lexists(cache / name)]
    portable = data["zed"]["portable"]["fileName"]
    hint = (f"请将已授权且与清单一致的 {portable} 放入 {cache}；"
            "没有官方便携 ZIP。自行制作请先阅读 BUILD.md，使用 scripts/make_zed_portable.py，"
            "新摘要须按对应发行版独立复审和绑定。")
    if offline and missing:
        raise ValueError("离线缓存缺少附件：" + "、".join(missing) + ("。" + hint if portable in missing else ""))
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".windows-") as temp:
        stage = Path(temp) / "windows"
        stage.mkdir()
        for name, (digest, url) in assets.items():
            cached = cache / name
            if name in missing:
                require(url, hint)
                print(f"下载 {name}：{url}", flush=True)
                with tempfile.TemporaryDirectory(dir=cache, prefix=".download-") as tmp:
                    part = Path(tmp) / name
                    download(url, part)
                    check(part, digest, data, distro)
                    publish(part, cached)
            else:
                print(f"复核缓存：{name}", flush=True)
                check(cached, digest, data, distro)
            shutil.copyfile(cached, stage / name)
            require(sha(stage / name) == digest, f"复制期间附件已变动：{name}")
        publish(stage, output)


def verify(delivery, *, complete=True, distro="debian-13", profile="full"):
    data, assets = manifest(distro)
    directory(delivery)
    directory(delivery / "files")
    base = (PACKAGES["UPGRADE"]["target"](distro)["archive"], *BASE[1:])
    required = {*base, *DOCUMENTS, PACKAGES["SUMS"]}
    if complete:
        required.update("files/" + name for name in assets)
    actual = {p.name for p in delivery.iterdir() if p.name != "files"}
    actual.update("files/" + p.name for p in (delivery / "files").iterdir())
    require(actual == required, "交付目录文件集合不匹配：" + "、".join(sorted(actual ^ required)))
    if distro == "ubuntu-24.04" or profile != "full":
        image = runpy.run_path(str(PROJECT / "image.py"), init_globals={"DISTRO": distro, "PROFILE": profile})
        expected = image["delivery_files"]()
    else:
        expected = {name: read(PROJECT / name) for name in (PACKAGES["SCRIPT"], PACKAGES["MANIFEST"])}
        expected.update(DOCS["render"](PROJECT, distro, data))
    expected[PACKAGES["BAT"]] = read(PROJECT / PACKAGES["BAT"])
    for name, content in expected.items():
        require(read(delivery / name) == content, f"交付文件与源码不符：{name}")
    payload = PACKAGES["UPGRADE"]["bound"](read(delivery / PACKAGES["SCRIPT"]), distro, profile)
    require(read(delivery / PACKAGES["PAYLOAD"]) == payload, "升级附件与源码绑定不匹配")
    sums = "".join(f"{sha(delivery / name)}  {name}\n" for name in base)
    require(read(delivery / PACKAGES["SUMS"]) == sums.encode(), "交付 SHA-256 清单不匹配")
    if complete:
        for name, (digest, _) in assets.items():
            check(delivery / "files" / name, digest, data, distro)
            print(f"OK {name} SHA-256={digest}")


def attach(source, delivery, *, distro="debian-13", profile="full"):
    # 只在未发布的 staging 内补件。复验全部内容后才由外层发布。
    directory(source)
    data, assets = manifest(distro)
    require({p.name for p in source.iterdir()} == assets.keys(), "附件目录文件集合不匹配")
    verify(delivery, complete=False, distro=distro, profile=profile)
    with tempfile.TemporaryDirectory(dir=delivery.parent, prefix=".attach-") as tmp:
        for name, (digest, _) in assets.items():
            check(source / name, digest, data, distro)
            shutil.copyfile(source / name, Path(tmp) / name)
        created = {}
        try:
            for name in assets:
                target = delivery / "files" / name
                created[target] = (Path(tmp) / name).stat()
                publish(Path(tmp) / name, target)
            verify(delivery, distro=distro, profile=profile)
        except BaseException:
            for target, before in created.items():
                if os.path.lexists(target) and os.path.samestat(before, target.lstat()):
                    target.unlink()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    fetch = commands.add_parser("prepare", help="准备独立的附件目录")
    fetch.add_argument("--cache", required=True, type=Path)
    fetch.add_argument("--output", required=True, type=Path)
    fetch.add_argument("--offline", action="store_true", help="只接受本地缓存，禁止下载附件")
    copy = commands.add_parser("attach", help="仅用于未发布的交付暂存目录")
    copy.add_argument("--source", required=True, type=Path)
    copy.add_argument("--delivery", required=True, type=Path)
    audit = commands.add_parser("verify", help="离线复核完整交付目录；RootFS 内部另用 image.py verify")
    audit.add_argument("delivery", type=Path)
    for command in (copy, audit):
        command.add_argument("--profile", choices=("core", "agent", "full"), default="full")
    for command in (fetch, copy, audit):
        command.add_argument("--distro", choices=("debian-13", "ubuntu-24.04"), default="debian-13")
    args = parser.parse_args()
    print(f"模式={args.mode} 参数={vars(args)}", flush=True)
    try:
        print("START 复核清单绑定与 Windows 附件", flush=True)
        if args.mode == "prepare":
            prepare(args.cache, args.output, args.offline, distro=args.distro)
        elif args.mode == "attach":
            attach(args.source, args.delivery, distro=args.distro, profile=args.profile)
        else:
            verify(args.delivery, distro=args.distro, profile=args.profile)
        print("OK Windows 附件")
    except (OSError, ValueError, KeyError, TypeError, EOFError, subprocess.CalledProcessError,
            zipfile.BadZipFile, KeyboardInterrupt) as exc:
        raise SystemExit(f"RESULT 失败：{exc}；请核对临时目录和缓存") from None
    print("RESULT 成功；临时目录已清理或未创建")


if __name__ == "__main__":
    main()
