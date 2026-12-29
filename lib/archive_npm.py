"""仅从锁定的原始源码和按内容寻址的只读缓存装配 Full 的 npm 运行层。"""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import uuid


LIB = Path(__file__).resolve().parent
INPUTS = runpy.run_path(str(LIB / "app_inputs.py"))
CACHE = runpy.run_path(str(LIB / "archive_apps.py"))
APP = INPUTS["app"]
CONTENT = Path("_cacache/content-v2/sha512")
PACKAGE = r"(?:@[a-zA-Z0-9_.-]+/)?[a-zA-Z0-9_.-]+"
NATIVE = {
    "paseo": ("@msgpackr-extract/msgpackr-extract-linux-x64/node.napi.glibc.node",
              "@esbuild/linux-x64/bin/esbuild"),
    "dsh": ("@koromix/koffi-linux-x64/linux_x64/koffi.node",
            "@deepseek-ai/node-addon-system-linux-x64/bin/glibc/system.node",
            "node-addon-require-builtin-linux-x64-gnu/prebuilt/linux-x64-gnu-napi-v9.node",
            "@img/sharp-linux-x64/lib/sharp-linux-x64-0.35.5.node",
            "@img/sharp-libvips-linux-x64/lib/libvips-cpp.so.8.18.7", "@vscode/ripgrep-linux-x64/bin/rg"),
}


def _packages(packages):
    """按当前锁只选 Linux x64 glibc 生产闭包，不依赖 npm 缓存的索引或元数据。"""
    INPUTS["_check_registry"](packages)
    selected = {}
    for key, item in packages.items():
        if not key:
            continue
        APP.check(re.fullmatch(rf"(?:node_modules/{PACKAGE}/)*node_modules/{PACKAGE}", key)
                  and not {"..", "."}.intersection(key.split("/"))
                  and re.fullmatch(r"[0-9][a-zA-Z0-9_.+-]*", item["version"]), f"npm 锁路径或版本异常：{key}")
        name = key.rsplit("node_modules/", 1)[1]
        leaf = name.rsplit("/", 1)[-1]
        url = f"https://registry.npmjs.org/{name}/-/{leaf}-{item['version']}.tgz"
        APP.check(item["resolved"] == url and not item.get("link"), f"npm 来源不匹配：{key}")
        if item.get("dev"):
            continue
        # DSH 锁中的两个间接可选包仅由 FreeBSD 和 WebContainers 的 sharp 引入。
        if item.get("optional") and key in ("node_modules/@img/sharp-wasm32", "node_modules/@emnapi/runtime"):
            continue
        if any(field in item and value not in item[field]
               for field, value in (("os", "linux"), ("cpu", "x64"), ("libc", "glibc"))):
            APP.check(item.get("optional"), f"必需 npm 包不支持 Linux x64 glibc：{key}")
            continue
        selected[key] = item
    return {key: item for key, item in selected.items()
            if all(parent.as_posix() not in packages or parent.as_posix() in selected
                   for parent in Path(key).parents)}


def _snapshot(cache, private, selected):
    seen = set()
    for key, item in selected.items():
        digest = base64.b64decode(item["integrity"].removeprefix("sha512-"), validate=True).hex()
        if digest in seen:
            continue
        relative = CONTENT / digest[:2] / digest[2:4]
        dest = private / relative / digest[4:]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with CACHE["_directory"](cache / relative) as fd:
            CACHE["_copy"](fd, dest.name, dest, None)
        with dest.open("rb") as stream:
            APP.check(hashlib.file_digest(stream, "sha512").hexdigest() == digest, f"npm 制品 SHA-512 不符：{key}")
        seen.add(digest)


def _elf(path):
    APP.check(path.resolve(strict=True) == path and path.is_file(), f"需要普通原生模块：{path}")
    with path.open("rb") as stream:
        header = stream.read(64)
    APP.check(len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01" and header[18:20] == b">\0"
              and header[16:18] in (b"\x02\0", b"\x03\0"), f"不是 Linux x64 ELF：{path}")
    if path.suffix not in (".node", ".so") and ".so." not in path.name:
        APP.check(os.access(path, os.X_OK), f"运行入口不可执行：{path}")


def _bins(directory, key, item):
    # npm 的 bin-links 需要对任意路径调用 chmod。沙箱内保持禁止，退出后仅按锁创建入口。
    modules = directory / key.rsplit("node_modules/", 1)[0] / "node_modules"
    for name, leaf in item.get("bin", {}).items():
        APP.check(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", name) and not Path(leaf).is_absolute()
                  and ".." not in Path(leaf).parts, f"npm 命令路径异常：{key}")
        target = directory / key / leaf
        APP.check(target.resolve(strict=True) == target and target.is_file() and target.stat().st_nlink == 1,
                  f"npm 命令不是独立普通文件：{key}")
        folder = modules / ".bin"
        folder.mkdir(exist_ok=True)
        APP.check(folder.resolve(strict=True) == folder, "npm 命令目录经过链接")
        target.chmod(0o755)
        (folder / name).symlink_to(os.path.relpath(target, folder))


def _ci(cache, work, directory, sdk, run):
    lock = json.loads((directory / "package-lock.json").read_bytes())
    selected = _packages(lock["packages"])
    private = work / "npm-cache" / directory.name
    _snapshot(cache / "npm", private, selected)
    node = sdk / "bin/node"
    cli = sdk / "lib/node_modules/npm/bin/npm-cli.js"
    env = dict(PATH=str(sdk / "bin"), HOME=str(work), LANG="C.UTF-8", TMPDIR=str(work),
               npm_config_cache=str(private), npm_config_userconfig=str(work / "user.npmrc"),
               npm_config_globalconfig=str(work / "global.npmrc"), npm_config_update_notifier="false",
               npm_config_registry="https://registry.npmjs.org", npm_config_ignore_scripts="true",
               npm_config_offline="true")
    run(directory, env, str(node), str(cli), "ci", "--omit=dev", "--ignore-scripts", "--offline",
        "--no-audit", "--no-fund", "--no-bin-links")
    for key, item in selected.items():
        manifest = directory / key / "package.json"
        APP.check(manifest.resolve(strict=True) == manifest, f"npm 安装路径经过链接：{key}")
        installed = json.loads(manifest.read_bytes())
        APP.check((installed["name"], installed["version"]) ==
                  (key.rsplit("node_modules/", 1)[1], item["version"]), f"npm 安装版本不符：{key}")
        _bins(directory, key, item)


def _plugin(cache, work, sdk, run):
    filename = INPUTS["BETTER_SOURCE"] + ".tar.gz"
    with CACHE["_directory"](cache) as fd:
        source = CACHE["_copy"](fd, filename, work / filename, INPUTS["BETTER_SHA256"])
    APP.unpack(source, work / "plugin")
    staging = work / "better-paseo"
    directory = staging / "plugins/.staging" / str(uuid.uuid4()) / "checkout"
    directory.parent.mkdir(parents=True)
    (work / "plugin" / INPUTS["BETTER_SOURCE"]).rename(directory)
    manifest = APP.better_paseo_metadata(directory)
    APP.check(manifest["build"] == INPUTS["BETTER_BUILD"], "Better Paseo 构建步骤未审核")
    lock = json.loads((directory / "package-lock.json").read_bytes())
    package = json.loads((directory / "package.json").read_bytes())
    APP.check(lock["lockfileVersion"] == 3 and lock["packages"][""]["dependencies"] == package["dependencies"],
              "Better Paseo 根依赖不符")
    _ci(cache, work, directory, sdk, run)
    _elf(directory / "node_modules/@esbuild/linux-x64/bin/esbuild")
    # 上游安装构建只有这一条已审核命令，不用 npm run，也不允许它访问其余工作树。
    node = staging / "node"
    shutil.copy(sdk / "bin/node", node)
    env = dict(PATH=str(staging), HOME=str(staging), TMPDIR=str(staging), LANG="C.UTF-8")
    run(directory, env, str(node), *INPUTS["BETTER_BUILD"][1][1:], scope=staging)
    APP.check(directory.resolve(strict=True) == directory, "Better Paseo 暂存目录异常")
    APP.check_better_paseo(directory)
    return directory


def build(cache: Path, work: Path, run) -> tuple[Path, Path]:
    work = work.absolute()
    APP.check(os.geteuid() != 0 and work.resolve(strict=True) == work and work.stat().st_uid == os.geteuid()
              and not work.stat().st_mode & 0o077 and not any(work.iterdir())
              and not work.is_relative_to(cache.resolve(strict=True)), "需要缓存外独立的私有空目录")
    apps = cache.absolute() / "apps"
    tree = work / "npm-apps"
    tree.mkdir()
    for config in ("user", "global"):
        (work / f"{config}.npmrc").touch()
    sdks = {}
    for name, (package, version, role, node_version) in INPUTS["NPM"].items():
        filename = INPUTS["NAMES"][role]
        with CACHE["_directory"](apps) as fd:
            source = CACHE["_copy"](fd, filename, work / filename, APP.UPSTREAM_SHA256[role])
        APP.unpack(source, work / role)
        sdk = sdks[role] = APP.node_tree(work / role, node_version)
        directory = tree / name
        directory.mkdir()
        originals = {leaf: (INPUTS["LOCKS"] / name / leaf).read_bytes()
                     for leaf in ("package.json", "package-lock.json")}
        for leaf, data in originals.items():
            (directory / leaf).write_bytes(data)
        INPUTS["_check_lock"](directory, package, version)
        _ci(apps, work, directory, sdk, run)
        APP.only_entries(directory, (*originals, "node_modules"))
        for leaf, data in originals.items():
            APP.check((directory / leaf).read_bytes() == data, f"{name} 的 {leaf} 被修改")
        modules = directory / "node_modules"
        for path in ("node-pty/prebuilds/linux-x64/pty.node", "sherpa-onnx-linux-x64/sherpa-onnx.node",
                     *NATIVE[name]):
            _elf(modules / path)
        command = modules / ".bin" / name
        APP.check(command.resolve(strict=True).is_relative_to(modules / package)
                  and os.access(command, os.X_OK), f"npm 入口异常：{name}")
    return tree, _plugin(apps, work, sdks["node"], run)
