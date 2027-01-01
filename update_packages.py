#!/usr/bin/env python3
"""在维护机核对官方发布记录，更新源码和现有交付目录中的安装包清单。"""

import argparse
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import tempfile
from urllib.request import urlopen
import zipfile


HERE = Path(__file__).resolve().parent
UPGRADE = runpy.run_path(str(HERE / "lib/upgrade_payload.py"))
PAYLOAD = UPGRADE["NAME"]
SCRIPT = "Prepare-WSL.ps1"
BAT = "Prepare-WSL.bat"
MANIFEST = "files/packages.json"
SUMS = "files/SHA256SUMS.txt"
ROOTFS = UPGRADE["target"]("debian-13")["archive"]
UBUNTU = UPGRADE["target"]("ubuntu-24.04")
PIN = re.compile(rb"(?m)^([ \t]*\$expectedPackagesHash = ')[0-9a-f]{64}(')\r?$")
VERSION = r"([0-9]+\.[0-9]+\.[0-9]+)"
WINC_NAME = rf"Winc-{VERSION}-windows-x64-portable\.zip"
WINC_FILES = {"LICENSE", "NOTICE", "OpenConsole.exe", "bin/winc", "bin/winc.cmd", "conpty.dll",
              "data/README.txt", "winc-pty.exe", "winc-server-Linux-x86_64", "winc.exe", "winc.ico"}
TERMINAL_NAME = r"Microsoft\.WindowsTerminal_(\d+\.\d+\.\d+\.\d+)_8wekyb3d8bbwe\.msixbundle"
WSL_NAME = rf"wsl\.{VERSION}\.0\.x64\.msi"
DASHBOARD_NAME = rf"WSLDashboard\.{VERSION}\.Portable\.x64\.zip"


def upstream(name):
    """换包预检和锁定下载共用上游仓库、标签及资产名，不从文件名推断摘要。"""
    if match := re.fullmatch(WSL_NAME, name):
        return "microsoft/WSL", match[1], name
    if match := re.fullmatch(DASHBOARD_NAME, name):
        return "owu/wsl-dashboard", "v" + match[1], name
    if match := re.fullmatch(TERMINAL_NAME, name):
        return "microsoft/terminal", "v" + match[1], name
    if match := re.fullmatch(WINC_NAME, name):
        return "DEEIX-AI/Winc", "v" + match[1], name
    raise ValueError(f"没有对应的官方发布资产：{name}")


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"需要普通文件：{path}")
    return path.read_bytes()


def release(repo, tag):
    with urlopen(f"https://api.github.com/repos/{repo}/releases/tags/{tag}", timeout=30) as response:
        return json.load(response)


def verify_asset(path, repo, tag, digest, *, asset_name=None):
    info = release(repo, tag)
    assets = [a for a in info["assets"] if a["name"] == (asset_name or path.name)]
    if (info["tag_name"] != tag or info["draft"] is not False or
            type(info["prerelease"]) is not bool or len(assets) != 1 or
            assets[0].get("digest") != "sha256:" + digest):
        raise ValueError(f"官方发布记录或 SHA-256 不匹配：{path.name}")
    print(f"OK {repo} {tag}：{path.name} SHA-256={digest}")
    return info["prerelease"]


def file_digest(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"安装包不是普通文件：{path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_upstream(path, digest):
    repo, tag, asset = upstream(path.name)
    return verify_asset(path, repo, tag, digest, asset_name=asset)


def dashboard_exe_hash(path):
    with zipfile.ZipFile(path) as archive:
        if archive.namelist() != [path.stem + ".exe"]:
            raise ValueError("Dashboard ZIP 结构变化，请核对解压逻辑")
        check_windows_entry(archive.infolist()[0])
        with archive.open(path.stem + ".exe") as exe:
            return hashlib.file_digest(exe, "sha256").hexdigest()


def check_windows_entry(info):
    # Windows PowerShell 5.1 使用 .NET Framework 的 ZipArchive，不支持 BZIP2/LZMA。
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or info.flag_bits & 1:
        raise ValueError(f"Windows 向导不支持此压缩或加密方式：{info.filename}")


def validate_winc(spec):
    if (not isinstance(spec, dict) or set(spec) != {"fileName", "sha256", "files"}
            or not re.fullmatch(WINC_NAME, spec["fileName"])
            or not isinstance(spec["files"], dict) or spec["files"].keys() != WINC_FILES
            or not all(re.fullmatch("[0-9a-f]{64}", h) for h in (spec["sha256"], *spec["files"].values()))):
        raise ValueError("Winc 便携版清单无效")


def inspect_winc(path, digest, *, online=False):
    # 对同一份快照核验整包、官方摘要及成员，避免换包期间被替换后签收其他内容。
    raw = read(path)
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("Winc ZIP 与可信 SHA-256 不匹配")
    if online and verify_upstream(path, digest):
        raise ValueError("Winc 仅接受正式版")
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        if sorted(archive.namelist()) != sorted(WINC_FILES):
            raise ValueError("Winc ZIP 结构或成员不匹配")
        for info in archive.infolist():
            check_windows_entry(info)
            if (info.orig_filename != info.filename
                    or info.external_attr & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT)
                    or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG)):
                raise ValueError(f"Winc 成员不是普通文件：{info.filename}")
            with archive.open(info) as stream:
                files[info.filename] = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(fileName=path.name, sha256=digest, files=dict(sorted(files.items())))


def scan(directory, default, trusted_winc=None, winc_sha256=None):
    packages = []
    dashboards = []
    winc = None
    terminal = None
    for path in sorted(directory.iterdir()):
        if path.name.lower().startswith("microsoft.windowsterminal_") and path.suffix.lower() == ".msixbundle":
            match = re.fullmatch(TERMINAL_NAME, path.name)
            if not match or terminal:
                raise ValueError("请只保留一个命名正确的 Windows Terminal 安装包")
            digest = file_digest(path)
            if verify_upstream(path, digest):
                print("注意：Windows Terminal 为预览版。")
            terminal = dict(fileName=path.name, sha256=digest)
            continue
        if path.name.lower().startswith("winc-") and path.suffix.lower() == ".zip":
            if not re.fullmatch(WINC_NAME, path.name) or winc:
                raise ValueError("请只保留一个命名正确的 Winc Windows x64 便携 ZIP")
            if winc_sha256 is None:
                if not trusted_winc or trusted_winc["fileName"] != path.name:
                    raise ValueError("更新 Winc 请显式指定 --winc-sha256")
                winc = inspect_winc(path, trusted_winc["sha256"], online=True)
                if winc != trusted_winc:
                    raise ValueError("Winc 成员与源码清单不符")
            else:
                winc = inspect_winc(path, winc_sha256, online=True)
            continue
        msi = re.fullmatch(WSL_NAME, path.name)
        dashboard = re.fullmatch(DASHBOARD_NAME, path.name)
        if not (msi or dashboard):
            if path.name.lower().startswith(("wsl.", "wsldashboard.")) and path.suffix.lower() in (".msi", ".zip"):
                raise ValueError(f"请核对安装包命名和架构：{path.name}")
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"安装包不是普通文件：{path}")
        if msi:
            version = msi[1]
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            preview = verify_upstream(path, digest)
            packages.append(dict(version=version, default=False, prerelease=preview, sha256=digest))
        else:
            dashboards.append((path, dashboard[1]))
    if not packages or len(dashboards) != 1:
        raise ValueError("需要至少一个 WSL x64 MSI 和恰好一个 Dashboard x64 便携 ZIP")
    packages.sort(key=lambda item: tuple(map(int, item["version"].split("."))))
    chosen = next((p for p in packages if p["version"] == default), None)
    if chosen is None:
        chosen = next((p for p in packages if not p["prerelease"]), None)
    if chosen is None:
        raise ValueError("仅找到预览版，请用 --default 明确指定版本")
    chosen["default"] = True
    packages.remove(chosen)
    packages.insert(0, chosen)
    path, version = dashboards[0]
    digest = file_digest(path)
    if verify_upstream(path, digest):
        print("注意：Dashboard 为预览版。")
    exe_hash = dashboard_exe_hash(path)
    data = dict(wsl=packages, dashboard=dict(version=version, zipSha256=digest, exeSha256=exe_hash))
    if winc_sha256 is not None and not winc:
        raise ValueError("指定 --winc-sha256 时必须提供 Winc ZIP")
    if winc or trusted_winc:
        data["winc"] = winc or trusted_winc
    if terminal:
        data["terminal"] = terminal
    return data


def assets(directory):
    return {p.name: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
            for p in directory.iterdir()
            if p.name == Path(ROOTFS).name or p.suffix.lower() in (".msi", ".zip", ".msixbundle")
            for s in (p.lstat(),)}


def publish_new(new, path):
    # 优先原子发布；共享盘不支持硬链接时也须独占创建，不能覆盖刚出现的文件。
    try:
        os.link(new, path)
        return
    except OSError as exc:
        if exc.errno not in (errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.ENOSYS, errno.EXDEV):
            raise
    data = new.read_bytes()
    identity = None
    try:
        with path.open("xb") as stream:
            identity = os.fstat(stream.fileno())
            stream.write(data)
    except BaseException:
        if identity and os.path.samestat(identity, path.lstat()) and data.startswith(read(path)):
            path.unlink()
        raise


def replace_files(changes, check_assets):
    # 在目标文件系统分别暂存，校验全部原文件后逐个替换，普通异常按相反顺序恢复。
    staged = []
    workspaces = []
    retained = []
    try:
        for path, (before, after) in changes.items():
            if before == after:
                continue
            tmp = Path(tempfile.mkdtemp(dir=path.parent, prefix=".packages-"))
            workspaces.append(tmp)
            new = tmp / "new"
            new.write_bytes(after)
            old = tmp / "old"
            if before is not None:
                old.write_bytes(before)
                mode = path.stat().st_mode & 0o777
                old.chmod(mode)
                new.chmod(mode)
            staged.append((path, before, new, old))
        done = []
        try:
            check_assets()
            for path, before, new, old in staged:
                if before is None:
                    try:
                        publish_new(new, path)
                    except FileExistsError as exc:
                        raise ValueError(f"目标已出现：{path}") from exc
                else:
                    if read(path) != before:
                        raise ValueError(f"文件已变动：{path}")
                    new.replace(path)
                done.append((path, before, old))
            for path, (_, after) in changes.items():
                if read(path) != after:
                    raise ValueError(f"写入复核失败：{path}")
            check_assets()
        except BaseException as failure:
            for path, before, old in reversed(done):
                try:
                    if read(path) != changes[path][1]:
                        raise ValueError("目标已被其他进程修改")
                    if before is None:
                        path.unlink()
                    else:
                        old.replace(path)
                except Exception as exc:
                    retained.append(old.parent)
                    print(f"需手动恢复：{path}；临时目录：{old.parent}；{exc}")
            if retained:
                raise RuntimeError(f"更新失败且未完全恢复：{retained}") from failure
            raise
    finally:
        for tmp in workspaces:
            if tmp not in retained:
                for name in ("old", "new"):
                    (tmp / name).unlink(missing_ok=True)
                tmp.rmdir()


def winc_document_changes(directory, source, data):
    # 只从源码渲染前后版本，不采信交付目录里的清单、模板或脚本。
    render = runpy.run_path(str(Path(__file__).resolve().parent / "lib/delivery_docs.py"))["render"]
    before = render(HERE, "debian-13", source)
    after = render(HERE, "debian-13", data)
    changes = {}
    for name, original in before.items():
        path = directory / name
        if not path.is_file() or path.is_symlink() or read(path) != original:
            raise ValueError(f"Winc 换版要求原说明齐全且与源码旧渲染一致，未覆盖：{name}")
        changes[path] = (original, after[name])
    return changes


def update(directory, default=None, apply=False, rootfs_sha256=None, winc_sha256=None):
    if directory.is_symlink() or not directory.is_dir() or directory.samefile(HERE):
        raise ValueError("请指定独立的现有交付目录")
    files = directory / "files"
    if files.is_symlink() or not files.is_dir() or files.samefile(HERE / "files"):
        raise ValueError("请指定含独立 files/ 子目录的交付根目录")
    current = read(directory / SCRIPT)
    if os.path.lexists(directory / UBUNTU["archive"]) or UBUNTU["slug"].encode() in current:
        raise ValueError("当前换包工具仅适用于 Debian 13，拒绝 Ubuntu 或混合交付目录")
    slug = UPGRADE["target"]("debian-13")["slug"]
    for profile in ("core", "agent"):
        if (f"{slug}-v1-{profile}".encode() in current
                or UPGRADE["lean_hash"]("debian-13", profile).encode() in current):
            raise ValueError(f"换包仅支持 Debian 13 Full，拒绝 {profile} 精简档")
    print(f"模式：{'更新' if apply else '预检'}；交付目录：{directory}")
    print("START 1/2 核对现有交付物和 GitHub 发布记录")
    old = read(HERE / MANIFEST)
    script = read(HERE / SCRIPT)
    payload = UPGRADE["bound"](script)
    bat = read(HERE / BAT)
    sums = read(directory / SUMS)
    baseline = assets(files)

    def check_assets():
        if baseline != assets(files):
            raise ValueError("更新期间归档或安装包发生变化，请重新核对")
        if read(HERE / BAT) != bat:
            raise ValueError("更新期间源码 BAT 发生变化，请重新核对")

    image = directory / ROOTFS
    if image.is_symlink() or not image.is_file():
        raise ValueError("缺少普通 RootFS 归档")
    with image.open("rb") as stream:
        root_hash = hashlib.file_digest(stream, "sha256").hexdigest()
    if rootfs_sha256 is not None and root_hash != rootfs_sha256.lower():
        raise ValueError("RootFS 与指定的可信摘要不符")
    print(f"RootFS SHA-256（沿用原交付值）：{root_hash}")
    first = f"{root_hash}  {ROOTFS}\n".encode()
    target = directory / MANIFEST
    previous = read(target) if os.path.lexists(target) else None
    launcher = directory / BAT
    old_bat = read(launcher) if os.path.lexists(launcher) else None
    upgrade = directory / PAYLOAD
    previous_payload = read(upgrade) if os.path.lexists(upgrade) else None
    expected = first + checksum(current, SCRIPT)
    if previous is not None:
        expected += checksum(previous, MANIFEST)
        if previous_payload is not None:
            pin = hashlib.sha256(previous_payload).hexdigest()
            if f"$expectedUpgradeHash = '{pin}'".encode() not in current:
                raise ValueError("原交付脚本未绑定此升级附件，未覆盖")
            expected += checksum(previous_payload, PAYLOAD)
        if old_bat is not None:
            expected += checksum(old_bat, BAT)
    elif old_bat is not None:
        raise ValueError("旧交付目录存在未绑定的 BAT，未覆盖")
    if ((previous_payload is None and b"$expectedUpgradeHash" in current)
            or (previous_payload is not None and previous is None)):
        raise ValueError("原交付升级附件或绑定不完整，未覆盖")
    if sums != expected:
        raise ValueError("原交付清单与归档、脚本或配置不符，未重新签收")
    source = json.loads(old)
    if previous is not None:
        # 候选清单只用于拒绝错位，不能据此决定可信版本或重渲染旧说明。
        candidate = json.loads(previous)
        registered = candidate.get("winc", {}) if isinstance(candidate, dict) else None
        if not isinstance(registered, dict) or registered.get("fileName") != source.get("winc", {}).get("fileName"):
            raise ValueError("候选与源码的 Winc 起始版本不一致，请使用同版候选副本")
    prior = next(p["version"] for p in source["wsl"] if p["default"])
    if winc_sha256 is not None and not re.fullmatch("[0-9a-f]{64}", winc_sha256):
        raise ValueError("--winc-sha256 需要已独立审核的 64 位小写十六进制摘要")
    data = scan(files, default or prior, source.get("winc"), winc_sha256)
    selected = data["wsl"][0]["version"]
    if default is not None and selected != default:
        raise ValueError("--default 指定的版本不存在")
    manifest = (json.dumps(data, indent=2) + "\n").encode()
    digest = hashlib.sha256(manifest).hexdigest().encode()
    updated, count = PIN.subn(lambda m: m[1] + digest + m[2], script)
    if count != 1 or hashlib.sha256(old).hexdigest().encode() not in PIN.search(script)[0]:
        raise ValueError("源码脚本与原清单未绑定，请先检查源码")
    print(f"OK 1/2 默认 WSL {selected}；Dashboard {data['dashboard']['version']}")
    print("START 2/2 生成清单及脚本摘要")
    changes = {
        HERE / MANIFEST: (old, manifest), HERE / SCRIPT: (script, updated),
        target: (previous, manifest), directory / SCRIPT: (current, updated),
        upgrade: (previous_payload, payload),
        launcher: (old_bat, bat),
        directory / SUMS: (sums, first + checksum(updated, SCRIPT) + checksum(manifest, MANIFEST)
                           + checksum(payload, PAYLOAD) + checksum(bat, BAT)),
    }
    if winc_sha256 is not None and data["winc"]["fileName"] != source.get("winc", {}).get("fileName"):
        changes.update(winc_document_changes(directory, source, data))
    for path, (before, after) in changes.items():
        if before != after:
            print(f"待更新：{path}")
    check_assets()
    if apply:
        replace_files(changes, check_assets)
    print("OK 2/2 " + ("已复核写入结果" if apply else "仅预检，未写入"))


def checksum(data, name):
    return f"{hashlib.sha256(data).hexdigest()}  {name}\n".encode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--default", help="指定默认 WSL 版本，例如 2.7.14")
    parser.add_argument("--rootfs-sha256", help="通过独立可信渠道取得的 RootFS 摘要")
    parser.add_argument("--winc-sha256", help="更新 Winc：指定独立复核的官方 Windows x64 便携 ZIP 摘要")
    parser.add_argument("--apply", action="store_true", help="更新源码和交付目录，默认只预检")
    args = parser.parse_args()
    try:
        update(args.directory.absolute(), args.default, args.apply, args.rootfs_sha256, args.winc_sha256)
    except Exception as exc:
        parser.exit(1, f"RESULT 失败：{exc}；请复查输出和临时目录。\n")
    print("RESULT 成功；无遗留临时目录。")
