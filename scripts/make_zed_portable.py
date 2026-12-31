"""制作候选 Zed 便携 ZIP。使用已提取文件或显式选择隔离静态提取，不运行安装程序。"""

import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import tempfile
import tarfile
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
TARGETS = runpy.run_path(str(PROJECT / "lib/targets.py"))
DEBIAN, UBUNTU = TARGETS["DEBIAN"], TARGETS["UBUNTU"]
WINDOWS = runpy.run_path(str(PROJECT / "lib/windows_assets.py"))
EXTRACT = runpy.run_path(str(PROJECT / "lib/zed_extract.py"))
require = WINDOWS["require"]
sha = WINDOWS["sha"]
SETTINGS = WINDOWS["PACKAGES"]["SETTINGS"]
ROOTS = ("{app}", "{code_GetInstallDir}")
TERMS = "licenses/Zed-Terms.rtf"
LAUNCHER = "Start-Zed.cmd"
UBUNTU_TEXT = json.loads((PROJECT / "files/zed.ubuntu-24.04.json").read_bytes())["files"]


def ordinary(path, *, directory=False):
    info = path.lstat()
    if directory:
        require(stat.S_ISDIR(info.st_mode), f"需要普通目录：{path}")
    else:
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"需要非链接普通文件：{path}")


def checked_path(path):
    # 沿原路径逐级检查，不用 resolve() 隐去链接。
    path = path.absolute()
    for parent in reversed(path.parents):
        ordinary(parent, directory=True)
    return Path(os.path.normpath(path))


def collect(extracted, licenses, portable):
    assets = checked_path(PROJECT / "assets/zed")
    ordinary(assets, directory=True)
    sources = {
        "README.md": assets / "README.md",
        LAUNCHER: assets / LAUNCHER,
        SETTINGS: assets / "settings.json",
        TERMS: extracted / "embedded/englishLicense.rtf",
        "licenses/Apache-2.0.txt": licenses / "Apache-2.0",
        "licenses/GPL-3.txt": licenses / "GPL-3",
    }
    expected = set(portable["files"])
    require(sources.keys() - {SETTINGS} <= expected and "Zed.exe" in expected,
            "清单缺少程序、说明、启动器或许可")
    payload = expected - sources.keys()
    require(len({name.casefold() for name in expected}) == len(expected)
            and all(name.split("/")[0].casefold() not in {"data", "licenses"} for name in payload),
            "清单中有冲突或非程序成员")
    require({p.name for p in extracted.iterdir()} == {*ROOTS, "embedded"},
            "提取根目录只应含 {app}、{code_GetInstallDir} 和 embedded")
    ordinary(extracted / "embedded", directory=True)
    require(list((extracted / "embedded").iterdir()) == [sources[TERMS]],
            "embedded 只应含 englishLicense.rtf")

    def merge(root, folder):
        for path in folder.iterdir():
            name = path.relative_to(root).as_posix()
            require(not set(name) & {"\\", ":"} and not name.endswith((" ", ".")),
                    f"非法提取路径：{path}")
            if stat.S_ISDIR(path.lstat().st_mode):
                require(any(key.startswith(name + "/") for key in payload), f"未绑定目录：{path}")
                merge(root, path)
            else:
                require(name in payload and name not in sources, f"未绑定或重复的文件：{path}")
                sources[name] = path

    for name in ROOTS:
        ordinary(extracted / name, directory=True)
        merge(extracted / name, extracted / name)
    require(sources.keys() == expected | {SETTINGS}, f"提取内容缺少：{sorted(expected - sources.keys())}")
    for name, path in sources.items():
        ordinary(path)
        if name in (LAUNCHER, "README.md"):
            content = path.read_bytes()
            if name == LAUNCHER:
                content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            elif portable["files"][name] == "661b0b5af812e711907083e31da521cb749aa0be39961cc5384fab8242d9eddb":
                # 仅复现已审的 1.29.3 历史成员；新版本直接使用项目说明，仍逐项核对摘要。
                content = content.replace("这是本项目整理的启动包".encode(), "这是团队整理的启动包".encode(), 1)
            sources[name] = content
            digest = hashlib.sha256(content).hexdigest()
        elif name == SETTINGS:
            continue  # 固定来自源码，成包后由 verify_portable 对照源码复核。
        else:
            digest = sha(path)
        require(digest == portable["files"][name], f"成员 SHA-256 不匹配：{name}")
    return sources


def ubuntu_candidate(sources, portable):
    # 先由 collect 核对 Debian 原件，再独立核对两项派生文本；不继承整包摘要。
    slug = TARGETS["target"](UBUNTU)["slug"]
    for name, expected in UBUNTU_TEXT.items():
        content = TARGETS["render"](sources[name], UBUNTU)
        if name == "README.md":
            content = content.replace(
                "推荐在 `Prepare-WSL.ps1` 中选 `3 → 3`，由向导校验、解压并打开 `/home/agent`。也可以自行核对 ZIP 的 SHA-256，".encode(),
                "这是未接入部署向导的 Ubuntu 候选包。仅在获得授权并独立核对 ZIP 的 SHA-256 后，".encode())
        require(hashlib.sha256(content).hexdigest() == expected, f"Ubuntu 文本 SHA-256 不匹配：{name}")
        sources[name] = content
    return {"fileName": f"{portable['fileName'].removesuffix('.zip')}-{slug}.zip",
            "files": {**portable["files"], **UBUNTU_TEXT}}


def build(args):
    print("START 核对源码绑定、安装包和静态提取内容", flush=True)
    data, _ = WINDOWS["manifest"]()
    zed = data["zed"]
    portable = zed["portable"]
    installer, licenses, output = map(checked_path, (args.installer, args.licenses, args.output))
    ordinary(installer)
    ordinary(licenses, directory=True)
    require(not os.path.lexists(output), f"不覆盖已有输出：{output}")
    require(not any(output.is_relative_to(root) for root in (licenses, PROJECT / "assets/zed")),
            "输出目录必须独立于输入目录")
    require(sha(installer) == zed["sha256"], "安装包 SHA-256 不匹配")
    if args.extract_inno:
        root = checked_path(args.pe_work_root)
        ordinary(root, directory=True)
        cache = checked_path(args.tool_cache) if args.tool_cache else None
        if cache:
            ordinary(cache, directory=True)
            require(not output.is_relative_to(cache) and not root.is_relative_to(cache),
                    "工具缓存只读，输出和提取目录必须独立")
    else:
        extracted = checked_path(args.extracted)
        ordinary(extracted, directory=True)
        require(not output.is_relative_to(extracted), "输出目录必须独立于输入目录")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".zed-") as tmp, ExitStack() as inputs:
        if args.extract_inno:
            extracted = inputs.enter_context(EXTRACT["extract"](installer, zed, root, cache, Path(tmp)))
        sources = collect(extracted, licenses, portable)
        if args.distro == UBUNTU:
            portable = ubuntu_candidate(sources, portable)
        print("OK 输入校验")
        print("START 制作并复核候选 ZIP", flush=True)
        stage = Path(tmp) / "portable"
        stage.mkdir(mode=0o700)
        candidate = stage / portable["fileName"]
        with zipfile.ZipFile(candidate, "x") as archive:
            for name, source in sorted(sources.items()):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o600 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                if isinstance(source, bytes):
                    archive.writestr(info, source)
                else:
                    with source.open("rb") as stream, archive.open(info, "w") as member:
                        shutil.copyfileobj(stream, member)
        WINDOWS["verify_portable"](candidate, portable)
        inputs.close()  # 清理并复核提取目录成功后才允许发布。
        digest = sha(candidate)
        if args.distro == UBUNTU:
            review = stage / (candidate.name + ".review.sha256")
            review.write_bytes(f"{digest}  {candidate.name}\n".encode("ascii"))
        WINDOWS["publish"](stage, output)
    print(f"OK {output / candidate.name} SHA-256={digest}")
    if args.distro == UBUNTU:
        print(f"Ubuntu 待审摘要：{output / review.name}；不得用于 Debian 换包或自动绑定")
    elif digest == portable["sha256"]:
        print("与当前清单一致")
    else:
        print("与当前清单不同，不得直接替换。独立审查后用 update_packages.py "
              "<交付根目录> --portable-sha256 <已审摘要> 预检。")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--distro", choices=(DEBIAN, UBUNTU), default=DEBIAN)
    parser.add_argument("--confirm-license", required=True, action="store_true", help="确认已核对许可并有权制作")
    parser.add_argument("--installer", required=True, type=Path, help="清单已锁定的官方安装包")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--extracted", type=Path, help="仅含 {app}、{code_GetInstallDir}、embedded")
    source.add_argument("--extract-inno", action="store_true", help="使用锁定工具和 bwrap 断网静态提取")
    parser.add_argument("--pe-work-root", type=Path, help="静态提取必须指定的已批准临时根目录")
    parser.add_argument("--tool-cache", type=Path, help="只读工具归档目录；不指定则静态提取前联网获取锁定工具")
    parser.add_argument("--output", required=True, type=Path, help="不存在的独立输出目录，父目录须存在")
    parser.add_argument("--licenses", type=Path, default=Path("/usr/share/common-licenses"),
                        help="含 Apache-2.0 和 GPL-3 的目录")
    args = parser.parse_args()
    if args.extract_inno != bool(args.pe_work_root) or (args.tool_cache and not args.extract_inno):
        parser.error("--extract-inno 必须与 --pe-work-root 同用；--tool-cache 仅用于此模式")
    print(f"模式=制作候选 ZIP 参数={vars(args)}", flush=True)
    try:
        build(args)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, zipfile.LargeZipFile,
            tarfile.TarError, subprocess.CalledProcessError, KeyboardInterrupt) as exc:
        raise SystemExit(f"RESULT 失败：{exc}；请核对输出及其父目录下的 .zed- 临时目录") from None
    print("RESULT 成功；临时目录已清理，未修改清单或交付物")


if __name__ == "__main__":
    main()
