"""从可信本地输入生成 Full 共享运行层；消费时只认独立传入的清单摘要。"""

import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import tarfile


LIB = Path(__file__).resolve().parent
ROOT = LIB.parent
BUILDER = runpy.run_path(str(LIB / "app_inputs.py"))
APP = BUILDER["app"]
FILES = {role: BUILDER["NAMES"][role] for role in ("npm-apps", "better-paseo")}
BACKEND = runpy.run_path(str(LIB / "archive_backend.py"))
APPS = runpy.run_path(str(LIB / "archive_apps.py"))
TREE = runpy.run_path(str(LIB / "archive_tree.py"))
LOCKS = BUILDER["LOCKS"]
MANIFEST = "runtime.json"
# 两套原始缓存按仓库锁分别离线生成并对照的成员清单，含内容、模式和链接，不取自成品。
TREES = {
    "npm-apps": "59ba2eaec99c58d345b26b7c8e2d2a897b8ec15e0fe8aa947e942538d2c584e1",
    "better-paseo": "99313ba8405b3aa36fa2407702b37d498532ccb701796ceba22a3b3c2da26bc0",
}
RECIPE = ("lib/archive_runtime.py", "lib/archive_sandbox.py", "lib/archive_npm.py",
          "lib/archive_apps.py", "lib/archive_tree.py", "lib/app_inputs.py", "assets/apps/provision.py")
# 来自两个 package-lock 中 SHA-512 锁定的 Linux x64 包，不从待验运行层获得。
PTY = "123792d8f22f36d519b21dfb6f4b716f9b18b9e579085ea2840d0773d88d35fd"
SHERPA = "d8f1181559e7aecaa99493e8c441c16a4d51a18a1f3fcdf48fd7884e510f3767"
NATIVE = {
    **{f"{name}/node_modules/node-pty/prebuilds/linux-x64/pty.node": PTY for name in ("paseo", "dsh")},
    **{f"{name}/node_modules/sherpa-onnx-linux-x64/sherpa-onnx.node": SHERPA for name in ("paseo", "dsh")},
    "paseo/node_modules/@esbuild/linux-x64/bin/esbuild":
        "bab29b2ca7a9e89b67cf720b77b2d743f9f31f5cf0d5bd74ee8c8de30ced7014",
    "paseo/node_modules/@msgpackr-extract/msgpackr-extract-linux-x64/node.napi.glibc.node":
        "5461c63ebb663d423aa50ff5adf7f43ed78a888310783354c4c8a391783f1a4f",
    "dsh/node_modules/@koromix/koffi-linux-x64/linux_x64/koffi.node":
        "df687b8c68598c3ee83d06dcbc1d72fca032475e62b6108c4badfb5e43a3e7ff",
    "dsh/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/glibc/system.node":
        "54a9c25c05186c17520f6b7a5ced5f005752c08044c3eb76524cd517287600bc",
    "dsh/node_modules/@img/sharp-linux-x64/lib/sharp-linux-x64-0.35.5.node":
        "cf896cc1b7f3ae9c3e8eb3d7b2b198b8de2824ff7d0681d684bab5a825def335",
    "dsh/node_modules/@img/sharp-libvips-linux-x64/lib/libvips-cpp.so.8.18.7":
        "4aa73553408c3964071728f4a231a8e86918e39bc49f1fbae75355f7ea933ea9",
    "dsh/node_modules/@vscode/ripgrep-linux-x64/bin/rg":
        "193906679498de4d939345b937fa24e0e69a03c244bd70c859f5e41232713f21",
    "dsh/node_modules/node-addon-require-builtin-linux-x64-gnu/prebuilt/linux-x64-gnu-napi-v9.node":
        "23048ee9bb5ee3bc20bce334b2fc7d3b5ad9c6b17028d0d40c2c54e199f0b826",
}


def check_native(name, data):
    APP.check(hashlib.sha256(data).hexdigest() == NATIVE[name] and data[:6] == b"\x7fELF\x02\x01"
              and data[18:20] == b"\x3e\x00" and (not name.endswith(".node") or b"napi_register_module_v1" in data),
              f"原生运行件内容或 ABI 不符：{name}")


def metadata(artifacts):
    record = {
        "format": "wsl-agent-full-runtime-v1",
        "platform": "linux-x64-glibc", "targets": ["debian-13", "ubuntu-24.04"],
        "node": {role: {"version": version, "modules": abi, "napi": 10,
                        "url": BUILDER["URLS"][role], "sha256": APP.UPSTREAM_SHA256[role]}
                 for role, version, abi in (("node", APP.NODE, 127), ("node-dsh", APP.NODE_DSH, 137))},
        "npm": {"registry": "https://registry.npmjs.org/", "lifecycle": False,
                "locks": {f"{name}/{leaf}": APP.digest(LOCKS / name / leaf)
                          for name in BUILDER["NPM"] for leaf in ("package.json", "package-lock.json")}},
        "better_paseo": {"source": BUILDER["BETTER_URL"], "sha256": BUILDER["BETTER_SHA256"],
                         "tree": APP.BETTER_PASEO_TREE, "build": BUILDER["BETTER_BUILD"]},
        "magpie": {role: {"url": BUILDER["URLS"][role], "sha256": APP.UPSTREAM_SHA256[role]}
                   for role in ("magpie", "magpie-plugins")},
        "model": {"url": BUILDER["MODEL"], "files": APP.MODEL_SHA256},
        "native_sha256": NATIVE, "trees": TREES, "recipe": {name: APP.digest(ROOT / name) for name in RECIPE},
        "artifacts": artifacts,
    }
    return (json.dumps(record, sort_keys=True, indent=2) + "\n").encode()


def pack(root, output):
    # 独立文件而非宿主硬链接，消除绝对路径、时间、构建机 UID 与遍历顺序。
    with output.open("xb") as dst, gzip.GzipFile(filename="", mode="wb", fileobj=dst, mtime=0,
                                                compresslevel=1) as raw, tarfile.open(fileobj=raw, mode="w|") as tar:
        for path in sorted(root.rglob("*")):
            name = TREE["_path"](path.relative_to(root).as_posix())
            info = tarfile.TarInfo(name)
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                info.type, info.mode, info.linkname = tarfile.SYMTYPE, 0o777, os.readlink(path)
                APP.check(not info.linkname.startswith("/") and path.resolve(strict=True).is_relative_to(root),
                          f"运行层链接越界：{name}")
            elif stat.S_ISDIR(mode):
                info.type, info.mode = tarfile.DIRTYPE, 0o755
            elif stat.S_ISREG(mode):
                info.mode = 0o644 | (mode & 0o111 if mode & 0o100 else 0)
                with path.open("rb") as src:
                    info.size = os.fstat(src.fileno()).st_size
                    tar.addfile(info, src)
                continue
            else:
                raise ValueError(f"运行层含特殊成员：{name}")
            tar.addfile(info)


def inspect(path, role):
    kinds, links, hashes = {}, {}, {}
    tree = hashlib.sha256()
    with gzip.open(path, "rb") as src:
        while (block := TREE["_read"](src, 512)) != TREE["ZERO"]:
            name, info, _, extra = TREE["_member"](src, block)
            APP.check(name not in kinds and name != "." and name == info.name.rstrip("/")
                      and info.uid == info.gid == info.mtime == 0 and not extra
                      and all(kinds.get(p) == b"5" for p in TREE["_parents"](name)),
                      f"运行层路径或元数据异常：{name}")
            kinds[name] = info.type
            if info.issym():
                APP.check(role == "npm-apps" and info.mode == 0o777 and not info.linkname.startswith("/"),
                          f"运行层软链接异常：{name}")
                links[name] = info.linkname
            elif info.isfile():
                APP.check(info.mode in (0o644, 0o754, 0o755), f"运行层文件权限异常：{name}")
                h = hashlib.sha256()
                if name in NATIVE:
                    APP.check(info.size <= 64 << 20, f"原生运行件过大：{name}")
                    data = TREE["_read"](src, info.size)
                    check_native(name, data)
                    h.update(data)
                else:
                    left = info.size
                    while left:
                        chunk = TREE["_read"](src, min(left, 1024 * 1024))
                        h.update(chunk)
                        left -= len(chunk)
                APP.check(not any(TREE["_read"](src, -info.size % 512)), "运行层填充异常")
                hashes[name] = h.hexdigest()
            else:
                APP.check(info.isdir() and info.mode == 0o755, f"运行层不允许特殊成员或硬链接：{name}")
            TREE["_record"](tree, name, info.mode, 0, links.get(name), info.size, hashes.get(name))
        APP.check(TREE["_read"](src, 512) == TREE["ZERO"] and not src.read(10241).strip(b"\0")
                  and not src.read(1), "运行层尾部不合法")
    TREE["_validate_tree"](kinds, links, set())
    if role == "better-paseo":
        APP.check(APP.better_paseo_hashes(hashes) == APP.BETTER_PASEO_TREE, "Better Paseo 运行时摘要不符")
    else:
        APP.check(NATIVE.keys() <= hashes.keys(), "缺少 Linux x64 原生运行件")
        for name in BUILDER["NPM"]:
            for leaf in ("package.json", "package-lock.json"):
                APP.check(hashes.get(f"{name}/{leaf}") == APP.digest(LOCKS / name / leaf), "npm 锁或清单不符")
            APP.check(f"{name}/node_modules/.bin/{name}" in links, f"缺少 npm 命令：{name}")
        APP.check("paseo/node_modules/@getpaseo/server/dist/server/web-ui/index.html" in hashes,
                  "缺少 Paseo Web UI")
    APP.check(tree.hexdigest() == TREES[role], f"运行层成员偏离已审完整树：{role}")
    return {"sha256": APP.digest(path), "bytes": path.stat().st_size, "tree": tree.hexdigest(),
            "members": len(kinds)}


def verify(directory, expected, dest):
    APP.check(re.fullmatch("[0-9a-f]{64}", expected), "必须提供独立可信的运行层 SHA-256")
    dest.mkdir(mode=0o700)
    with APPS["_directory"](directory) as fd:
        APP.check(set(os.listdir(fd)) == {MANIFEST, *FILES.values()}, "运行层文件集合不符")
        info = os.stat(MANIFEST, dir_fd=fd, follow_symlinks=False)
        APP.check(stat.S_ISREG(info.st_mode) and info.st_size <= 65536, "运行层清单类型或长度异常")
        record = APPS["_copy"](fd, MANIFEST, dest / MANIFEST, expected)
        raw = record.read_bytes()
        record.unlink()
        artifacts = json.loads(raw)["artifacts"]
        APP.check(set(artifacts) == set(FILES.values()) and raw == metadata(artifacts),
                  "运行层平台、来源、锁或配方不符")
        for role, name in FILES.items():
            digest = artifacts[name]["sha256"]
            APP.check(re.fullmatch("[0-9a-f]{64}", digest), "运行件摘要无效")
            private = APPS["_copy"](fd, name, dest / name, digest)
            APP.check(inspect(private, role) == artifacts[name], f"运行层内容清单不符：{name}")
    print(f"OK 运行层静态复验 linux-x64-glibc RUNTIME_SHA256={expected}", flush=True)
    return dest


def generate(args, image):
    cache, out = BACKEND["output_paths"](args.cache, args.output)
    initial = metadata({})
    with BACKEND["workspace"](out.parent) as work, BACKEND["isolated"](work):
        build = runpy.run_path(str(LIB / "archive_npm.py"))["build"]
        private = work / "build"
        private.mkdir(mode=0o700)
        runner = runpy.run_path(str(LIB / "archive_sandbox.py"))["runner"]
        run = runner(private, allow_no_landlock=args.allow_no_landlock)
        npm, plugin = build(cache, private, run)
        product = work / "runtime"
        product.mkdir(mode=0o700)
        artifacts = {}
        for role, root in (("npm-apps", npm), ("better-paseo", plugin)):
            APP.check(root.resolve(strict=True) == root and root.is_relative_to(private) and root.is_dir(),
                      "运行树不在私有目录")
            name = FILES[role]
            pack(root, product / name)
            artifacts[name] = inspect(product / name, role)
            print(f"OK {role} {artifacts[name]}", flush=True)
        manifest = product / MANIFEST
        data = metadata(artifacts)
        APP.check(metadata({}) == initial, "生成期间运行层配方或锁发生变化，拒绝发布")
        manifest.write_bytes(data)
        sha = APP.digest(manifest)
        image["publish"](product, out)
        print(f"RUNTIME_SHA256={sha}", flush=True)
