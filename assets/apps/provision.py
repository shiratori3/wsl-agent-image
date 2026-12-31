import hashlib
import json
import os
import platform
import pwd
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath


ASSETS = Path(__file__).parent
HOME = Path("/home/agent")
MISE = HOME / ".local/share/mise"
ZINIT = HOME / ".local/share/zinit"
MAGPIE = HOME / ".config/magpie"
UNITS = HOME / ".config/systemd/user"
P10K = "romkatv---powerlevel10k"
NODE = "22.23.1"
NODE_DSH = "24.22.2"
PNPM = "11.15.1"
LIGHTPANDA_VERSION = "1.0.11"
LIGHTPANDA_REV = "6e6e18813f52794f00bf1809cd60f4798e3e4992"
LIGHTPANDA_SOURCE = f"lightpanda-{LIGHTPANDA_VERSION}-source.tar.gz"
LIGHTPANDA_SOURCE_SHA256 = "77d9fbbff88815ed3ab9313607482cde7a778990014d716826ef6a700f117ffd"
LIGHTPANDA_LICENSE_SHA256 = "8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef"
PASEO = "0.22.4"
OPENCODE_VERSION = "2.6.7"
MAGPIE_VERSION = "0.1.7897"
OPENCODE_CLIENT = "2.0.10"
DSH = "0.2.2-rc.5"
BETTER_PASEO_REV = "85f2cca528d281c00c7e39e11c1b0c07668a0817"
BETTER_PASEO_VERSION = "1.12.0"
BETTER_PASEO_ID = "better-paseo"
BETTER_PASEO_DIR = HOME / ".local/share/paseo-plugins" / BETTER_PASEO_ID
BETTER_PASEO_TREE = "eee48c88483582029590844f6575e215d22bf6648a9096c5c2a58b676706ce39"
MAGPIE_PLUGINS = json.loads((ASSETS / "magpie-plugins.lock.json").read_text())
MAGPIE_PLUGINS_REV = MAGPIE_PLUGINS["revision"]
MODEL_REV = "7216b6a3b897"
FILES = {
    "mise-v2026.7.3-linux-x64": "mise",
    f"node-v{NODE}-linux-x64.tar.xz": "node",
    f"node-v{NODE_DSH}-linux-x64.tar.xz": "node-dsh",
    f"pnpm-{PNPM}-linux-x64.tar.gz": "pnpm",
    "bun-v1.4.2-linux-x64-baseline.zip": "bun",
    "uv-0.11.28-x86_64-unknown-linux-gnu.tar.gz": "uv",
    f"lightpanda-{LIGHTPANDA_VERSION}-x86_64-linux": "lightpanda",
    "rtk-v1.3.0-x86_64-unknown-linux-musl.tar.gz": "rtk",
    f"opencode-v{OPENCODE_VERSION}-linux-x64.tar.gz": "opencode",
    f"magpie-v{MAGPIE_VERSION}-cli-linux-amd64": "magpie",
    "gitstatusd-v1.5.4-linux-x86_64.tar.gz": "gitstatusd",
    "zinit-8682ebe.bundle": "zinit",
    "powerlevel10k-v1.20.0.bundle": "p10k",
    "npm-apps.tar.gz": "npm-apps",
    f"better-paseo-{BETTER_PASEO_REV}-runtime.tar.gz": "better-paseo",
    f"magpie-community-plugins-{MAGPIE_PLUGINS_REV}.tar.gz": "magpie-plugins",
    "magpie-models.tar.gz": "models",
    "licenses.tar.gz": "licenses",
}
COMMITS = {
    "zinit": "8682ebe560c5c88c0f30e266fc4a6770b06bba77",
    "p10k": "35833ea15f14b71dbcebc7e54c104d8d56ca5268",
}
UPSTREAM_SHA256 = {
    "mise": "06088e84e4514b59fd2b6b17927bcc37aa0ab10020a270868871fb010b92069b",
    "node": "9749e988f437343b7fa832c69ded82a312e41a03116d766797ac14f6f9eee578",
    "node-dsh": "48cc0e21e048790e54c0cf5749c2725005313d652651c40b7a21feb9697aaf75",
    "pnpm": "0c1373b6390f6b89ff8b896d3647c9826577ddc49173a2f732da69b36569f9e0",
    "bun": "c678040f14fe0440eb839d37cbd0ce4c051a32da72806ac97de6a6aab6bf728f",
    "uv": "e490a6464492183c5d4534a5527fb4440f7f2bb2f228162ad7e4afe076dc0224",
    "lightpanda": "8734662871929c56651670a4ce382d5a08e8aa701db5cff333fff8296a1ec120",
    "rtk": "cdef84131115926a1a9c42aa4ec24cdadfac430d757f90424d3c07876aa83163",
    "opencode": "528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217",
    "magpie": "cc0d77a6a7ce4ded8d98188e05e9cd344d18c989b9555de855019bcabc7f4277",
    "gitstatusd": "9633816e7832109e530c9e2532b11a1edae08136d63aa7e40246c0339b7db304",
    "magpie-plugins": MAGPIE_PLUGINS["sha256"],
}
MODEL_SHA256 = {
    "model_int8.onnx": "0a070d3113615e33ba3b84d6bd486f663a377c04c4b056e7381732179f51832a",
    "model_int8.onnx_data": "0ba34216ceead01e0ae2dfd8e46d52b67e7aee80b04f722d9b758613a91c0067",
    "tokenizer.json": "0cf3b235ef125658015a6c8026a5fe6f28088bf825101a990ec18a10200feef4",
    "LICENSE": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
    "MODEL-CARD.md": "6297e3fa782da73f41a5e3de89beea010c3791e86a2489c8fdb236270ff34d32",
    "licenses/MiniLM-MIT.txt": "904dc4d8749877f1dba1cda48200d2462dccbeb7c134d5e4ef6fa75e0198c8fe",
}
NPM_INTEGRITY = {
    "@opencode/client": "sha512-Pz4FD6jVtfZYX97AghVTM+cedi3HfI+U6gg/we5Luf08L85TewKsSXR4jHOZTCvggl0vACTquz1/hOjsJWE0Sg==",
    "@getpaseo/cli": "sha512-KdJSkaNmq9Rv38AgjMu/k5fkDy+UXzla3c9IertKiYiJn+vNSGlP/n3RTGUOnyX4z54gux7V1z/DkW9kwFtB1A==",
    "@deepseek-ai/dsh": "sha512-cNbp12tLYLUTXaVli7zwwMjzmmEVCD1PRldg4oKtXM4+lFYckcaliMS2PU/FoThB4iAN/fKOSID0nrtRZU4Gjw==",
}
LICENSE_ROLES = ("mise", "node", "pnpm", "bun", "uv", "lightpanda", "rtk", "opencode",
                 "magpie", "gitstatusd", "zinit", "p10k", "paseo", "dsh")
LIBGIT2_SOURCE = "libgit2-tag-2ecf33948a4df9ef45a66c68b8ef24a5e60eaac6.tar.gz"
LIBGIT2_SHA256 = "4ce11d71ee576dbbc410b9fa33a9642809cc1fa687b315f7c23eeb825b251e93"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def selected_roles(profile):
    # 旧版完整装配环境只挂载应用脚本和插件锁。
    profiles = ASSETS.parents[1] / "lib/profiles.py"
    if profile == "full" and not profiles.exists():
        return set(FILES.values())
    roles = runpy.run_path(str(profiles))["plan"](profile)["roles"]
    check(roles <= set(FILES.values()), "所选应用缺少制品声明")
    return roles


def license_roles(roles):
    selected = set(LICENSE_ROLES) & roles
    if "npm-apps" in roles:
        selected.update(("paseo", "dsh"))
    return selected


def snapshot(source, stage, roles=None):
    """校验实际供装配使用的副本，避免在校验后重新打开外部输入。"""
    files = {name: role for name, role in FILES.items() if roles is None or role in roles}
    manifest = source / "SHA256SUMS"
    check(manifest.is_file() and not manifest.is_symlink(), "缺少普通文件 SHA256SUMS")
    entries = {}
    text = manifest.read_text(encoding="ascii")
    for line in text.splitlines():
        m = re.fullmatch(r"([a-f0-9]{64}) [ *]([A-Za-z0-9._-]+)", line)
        check(m, "SHA256SUMS 包含无效行")
        digest, name = m.groups()
        check(name in files and name not in entries, f"SHA256SUMS 包含多余或重复项：{name}")
        entries[name] = digest
    missing = [name for name in files if name not in entries or not (source / name).is_file()]
    check(not missing, f"缺少必需输入：{', '.join(missing)}")
    for name, role in files.items():
        if role in UPSTREAM_SHA256:
            check(entries[name] == UPSTREAM_SHA256[role], f"SHA256SUMS 与固定上游制品不符：{name}")
    for name, role in files.items():
        fd = os.open(source / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as src, (stage / role).open("xb") as dst:
            check(stat.S_ISREG(os.fstat(src.fileno()).st_mode), f"输入不是普通文件：{name}")
            h = hashlib.sha256()
            while chunk := src.read(1024 * 1024):
                h.update(chunk)
                dst.write(chunk)
        check(h.hexdigest() == entries[name], f"SHA256 不匹配：{name}")
    (stage / "SHA256SUMS").write_text(text, encoding="ascii")


def unpack(source, target):
    """除 tarfile 的 data filter 外，在写入前禁止路径重复和穿过链接父目录。"""
    target.mkdir()
    with tarfile.open(source) as archive:
        members = {}
        for entry in archive:
            name = PurePosixPath(entry.name)
            check(not name.is_absolute() and ".." not in name.parts and name not in members,
                  f"{source.name}：归档成员路径无效或重复：{entry.name}")
            check(entry.isdir() or entry.isfile() or entry.issym() or entry.islnk(),
                  f"{source.name}：不支持的成员类型：{entry.name}")
            members[name] = entry
        for name, entry in members.items():
            check(all(parent not in members or members[parent].isdir() for parent in name.parents),
                  f"{source.name}：成员的父路径不是目录：{name}")
            if entry.islnk():
                target_name = PurePosixPath(entry.linkname)
                check(target_name in members and members[target_name].isfile(),
                      f"{source.name}：硬链接必须指向归档内的普通文件：{name}")
        archive.extractall(target, members.values(), filter="data")
    for path in target.rglob("*"):
        if path.is_symlink():
            check(path.resolve(strict=True).is_relative_to(target),
                  f"{source.name}：归档中的链接超出范围：{path.relative_to(target)}")


def require_file(path):
    check(path.is_file() and path.stat().st_size > 0, f"装配输入缺少非空文件：{path}")
    return path


def digest(path):
    with require_file(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def only_entries(directory, names):
    check({p.name for p in directory.iterdir()} == set(names),
          f"{directory.name} 的顶层必须恰为 {', '.join(names)}")


def checkout(source, directory, commit, stage):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(stage), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-c", "init.templateDir=", "-c", "init.defaultBranch=main", "clone", "--quiet",
                    "--no-checkout", str(source), str(directory)], env=env, check=True)
    subprocess.run(["git", "-C", str(directory), "checkout", "--quiet", "--detach", commit],
                   env=env, check=True)
    subprocess.run(["git", "-C", str(directory), "remote", "set-url", "origin",
                    {"zinit": "https://github.com/zdharma-continuum/zinit.git",
                     "p10k": "https://github.com/romkatv/powerlevel10k.git"}[source.name]],
                   env=env, check=True)


def node_tree(tree, version):
    node = tree / f"node-v{version}-linux-x64"
    only_entries(tree, (node.name,))
    for name in ("bin/node", "bin/npm", "bin/npx", "LICENSE"):
        require_file(node / name)
    return node


def unique_member(tree, name):
    matches = [path for path in tree.rglob(name) if path.is_file() and not path.is_symlink()]
    check(len(matches) == 1, f"{tree.name}：应当包含唯一的普通文件 {name}")
    return require_file(matches[0])


def better_paseo_metadata(directory):
    manifest = json.loads(require_file(directory / "paseo-plugin.json").read_text())
    package = json.loads(require_file(directory / "package.json").read_text())
    check(manifest["id"] == BETTER_PASEO_ID and manifest["requirements"]["paseo"] == ">=0.20.0"
          and tuple(map(int, PASEO.split("."))) >= (0, 20, 0),
          "Better Paseo 插件标识或 Paseo 兼容要求不符")
    check(package["name"] == BETTER_PASEO_ID and package["version"] == BETTER_PASEO_VERSION
          and package["license"] == "MIT", "Better Paseo 包名、版本或许可不符")
    return manifest


def better_paseo_hashes(hashes):
    # 固定运行时的相对路径和内容，不让 tar 时间戳、属主或压缩器版本影响校验。
    sums = "".join(f"{hashes[name]}  {name}\n" for name in sorted(hashes, key=PurePosixPath))
    return hashlib.sha256(sums.encode()).hexdigest()


def better_paseo_digest(directory):
    hashes = {}
    for path in directory.rglob("*"):
        check(not path.is_symlink(), f"Better Paseo 不应包含链接：{path.name}")
        if not path.is_dir():
            hashes[path.relative_to(directory).as_posix()] = digest(path)
    return better_paseo_hashes(hashes)


def check_better_paseo(directory):
    better_paseo_metadata(directory)
    for name in ("index.client.ts", "index.server.ts", "server/tasks-chunk.ts", "server/highlight-worker-source.ts",
                 "server/highlight-dependencies.ts", "server/locale-packs.ts", "THIRD-PARTY-NOTICES.txt", "LICENSE"):
        require_file(directory / name)
    check(better_paseo_digest(directory) == BETTER_PASEO_TREE, "Better Paseo 运行时摘要不符")


def magpie_files(slug, spec):
    check(re.fullmatch(r"[a-z0-9-]+", slug), f"Magpie 插件目录异常：{slug}")
    files = ("package.json", *spec["files"], *spec["notices"], "LICENSE")
    for name in files:
        check(isinstance(name, str) and re.fullmatch(r"(?:LICENSES/)?[A-Za-z0-9][A-Za-z0-9_.-]*", name)
              and name != "LICENSES", f"Magpie 插件路径异常：{name}")
    check(len(set(files)) == len(files) and {"index.mjs", "opencode.mjs", "opencode2.mjs"} <= set(spec["files"]),
          f"Magpie 插件清单重复或缺少入口：{slug}")
    return files


def check_magpie_package(pkg, spec):
    # 上游 files 可声明整个 LICENSES 目录，实际只取锁中逐项批准的许可。
    expected = {name.split("/")[0] for name in (*spec["files"], *spec["notices"])}
    check(isinstance(pkg, dict) and pkg.get("name") == spec["name"] and pkg.get("version") == spec["version"]
          and pkg.get("license") == "MIT" and pkg.get("type") == "module"
          and pkg.get("main") == "./opencode.mjs" and pkg.get("exports") == {".": "./opencode2.mjs"}
          and isinstance(pkg.get("files"), list) and len(pkg["files"]) == len(expected)
          and all(name in pkg["files"] for name in expected)
          and not any(pkg.get(key) for key in ("dependencies", "optionalDependencies", "peerDependencies")),
          f"Magpie 插件版本、许可、入口、文件或运行依赖与锁定合同不符：{spec['name']}")


def magpie_defaults():
    """活动配置和受管来源共用同一份出厂清单。停用与禁止自动更新是两个独立开关。"""
    plugins = [{"spec": str(HOME / MAGPIE_PLUGINS["directory"] / slug), "autoUpdate": "off", "off": True}
               for slug in MAGPIE_PLUGINS["packages"]]
    return (json.dumps({"plugins": plugins}, indent=2) + "\n").encode()


def prepare_magpie_plugins(source, stage):
    # 只读上游归档中的明确文件；不解包其余插件、工具、测试和开发数据。
    target = stage / "magpie-plugins"
    upstream = f"plugins-{MAGPIE_PLUGINS_REV}"
    packages = MAGPIE_PLUGINS["packages"]
    sources = {}
    for slug, spec in packages.items():
        for name in magpie_files(slug, spec):
            sources[f"{slug}/{name}"] = (f"{upstream}/LICENSE" if name == "LICENSE"
                                        else f"{upstream}/packages/{slug}/{name}")
    members = set(sources.values())
    parents = {str(parent) for name in members for parent in PurePosixPath(name).parents}
    with tarfile.open(source, mode="r|gz") as archive:
        contents = {}
        directories = set()
        for item in archive:
            path = PurePosixPath(item.name)
            check(not path.is_absolute() and ".." not in path.parts and str(path) == item.name
                  and "\\" not in item.name, f"Magpie 插件归档路径异常：{item.name}")
            if item.name in parents:
                check(item.isdir() and item.name not in directories, f"Magpie 插件目录异常：{item.name}")
                directories.add(item.name)
                continue
            if item.name not in members:
                continue
            check(item.name not in contents and item.isfile() and 0 < item.size <= 4 * 1024 * 1024,
                  f"Magpie 插件文件类型、大小或数量异常：{item.name}")
            with archive.extractfile(item) as stream:
                contents[item.name] = stream.read()
    check(contents.keys() == members, "Magpie 社区插件缺少必要文件或许可")
    for slug, spec in packages.items():
        check_magpie_package(json.loads(contents[sources[f"{slug}/package.json"]]), spec)
    target.mkdir()
    for name, source_name in sources.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents[source_name])
    (stage / "magpie-plugins.json").write_bytes(magpie_defaults())


def prepare(raw, stage, roles=None):
    if roles is None:
        roles = selected_roles("full")
    for role in ("node", "node-dsh", "pnpm", "uv", "rtk", "opencode", "gitstatusd", "npm-apps", "models", "licenses", "better-paseo"):
        if role in roles:
            unpack(raw / role, stage / role)
    node = node_tree(stage / "node", NODE)
    with zipfile.ZipFile(raw / "bun") as archive:
        with archive.open("bun-linux-x64-baseline/bun") as src, (stage / "bun").open("xb") as out:
            shutil.copyfileobj(src, out)
    for role, dir_name in (("zinit", "zinit.git"), ("p10k", P10K)):
        checkout(raw / role, stage / dir_name, COMMITS[role], stage)
    require_file(stage / "zinit.git/zinit.zsh")
    require_file(stage / P10K / "powerlevel10k.zsh-theme")
    gitstatus = stage / P10K / "gitstatus/usrbin/gitstatusd"
    gitstatus.parent.mkdir(exist_ok=True)
    shutil.copyfile(unique_member(stage / "gitstatusd", "gitstatusd-linux-x86_64"), gitstatus)
    gitstatus.chmod(0o755)

    notes = stage / "licenses"
    required = {f"{name}.txt" for name in license_roles(roles)}
    required.update(("gitstatus-v1.5.4-source.tar.gz", LIBGIT2_SOURCE, LIGHTPANDA_SOURCE))
    if "npm-apps" not in roles:
        only_entries(notes, required)
    for name in required:
        require_file(notes / name)
    check(digest(notes / LIBGIT2_SOURCE) == LIBGIT2_SHA256,
          "gitstatusd 对应的 libgit2 源码归档校验失败")
    check(digest(notes / LIGHTPANDA_SOURCE) == LIGHTPANDA_SOURCE_SHA256,
          "Lightpanda 源码归档校验失败")
    check(digest(notes / "lightpanda.txt") == LIGHTPANDA_LICENSE_SHA256,
          "Lightpanda 许可校验失败")
    shutil.copyfile(raw / "SHA256SUMS", notes / "SHA256SUMS")
    if "npm-apps" not in roles:
        return node, None

    node_dsh = node_tree(stage / "node-dsh", NODE_DSH)
    npm = stage / "npm-apps"
    only_entries(npm, ("paseo", "dsh"))
    for app in ("paseo", "dsh"):
        only_entries(npm / app, ("package.json", "package-lock.json", "node_modules"))
    for app, package, version in (("paseo", "@getpaseo/cli", PASEO), ("paseo", "@getpaseo/server", PASEO),
                                  ("paseo", "@opencode/client", OPENCODE_CLIENT),
                                  ("dsh", "@deepseek-ai/dsh", DSH)):
        packages = json.loads(require_file(npm / app / "package-lock.json").read_text())["packages"]
        package_path = npm / app / "node_modules" / package
        installed = json.loads(require_file(package_path / "package.json").read_text())
        locked = packages[f"node_modules/{package}"]
        check((installed["name"], installed["version"], locked["version"]) == (package, version, version),
              f"已安装和锁定的包均须为 {package}@{version}")
        if package in NPM_INTEGRITY:
            check(locked["integrity"] == NPM_INTEGRITY[package], f"{package} 锁定来源与上游不符")
    for name in ("paseo", "dsh"):
        check(os.access(require_file(npm / name / "node_modules/.bin" / name), os.X_OK),
              f"npm 应用入口不可执行：{name}")
    require_file(npm / "paseo/node_modules/@getpaseo/server/dist/server/web-ui/index.html")
    require_file(npm / "paseo/node_modules/@opencode/client/dist/promise/service.js")
    require_file(npm / "dsh/node_modules/@deepseek-ai/dsh/lib/bin.js")
    npm_paseo = npm / "paseo/node_modules"
    check(any(p.is_file() and p.stat().st_size for p in (npm_paseo / "node-pty").rglob("pty.node")),
          "Paseo 闭包缺少 node-pty 的本地模块")

    models = stage / "models"
    only_entries(models, [name for name in MODEL_SHA256 if "/" not in name] + ["licenses"])
    only_entries(models / "licenses", ("MiniLM-MIT.txt",))
    for name, expected in MODEL_SHA256.items():
        check(digest(models / name) == expected, f"AstrLink Guard 固定修订校验失败：{name}")
    check_better_paseo(stage / "better-paseo")
    prepare_magpie_plugins(raw / "magpie-plugins", stage)
    return node, node_dsh


def destinations(raw, stage, runtimes, roles=None):
    if roles is None:
        roles = selected_roles("full")
    npm_home = HOME / ".local/share/pnpm"
    bindir = HOME / ".local/bin"
    libdir = HOME / ".local/lib"
    entries = []

    def place(source, target, mode=None):
        entries.append((source, target, mode))

    node, node_dsh = runtimes
    if "npm-apps" in roles:
        for unit in ("paseo.service", "magpie-windows-web.service"):
            place(ASSETS / unit, UNITS / unit, 0o644)
            place(Path("..") / unit, UNITS / "default.target.wants" / unit, "link")
        place(ASSETS / "paseo.json", HOME / ".paseo/config.json", 0o600)
        place(stage / "better-paseo", BETTER_PASEO_DIR)
        for command in ("paseo-password", "magpie-password", "magpie-open"):
            place(ASSETS / command, bindir / command, 0o755)
        place(ASSETS / "bridge.py", libdir / "magpie-windows-web/bridge.py", 0o755)
        place(ASSETS / "magpie-settings.json", MAGPIE / "settings.json", 0o600)
        place(stage / "magpie-plugins.json", MAGPIE / "plugins.json", 0o600)
        place(stage / "magpie-plugins", HOME / MAGPIE_PLUGINS["directory"])
        place(stage / "models", HOME / ".local/share/magpie/models/astrlink-guard" / MODEL_REV)
        place(node_dsh, libdir / "dsh/node")
        place(stage / "npm-apps", npm_home / "debian13-agent-apps")
        place(Path("../debian13-agent-apps/paseo/node_modules/.bin/paseo"), npm_home / "bin/paseo", "link")
        place(ASSETS / "dsh", bindir / "dsh", 0o755)
        place(raw / "magpie", bindir / "magpie", 0o755)
    place(ASSETS / "mise.toml", HOME / ".config/mise/config.toml", 0o644)
    # 仅为副本预置公开包源，不把构建机的认证状态或代理带入镜像。
    place(ASSETS / "npmrc", HOME / ".npmrc", 0o600)
    place(ASSETS / "bunfig.toml", HOME / ".bunfig.toml", 0o600)
    place(ASSETS / "uv.toml", HOME / ".config/uv/uv.toml", 0o600)
    place(ASSETS / "pip.conf", HOME / ".config/pip/pip.conf", 0o600)
    place(node, MISE / "installs/node" / NODE)
    pnpm = unique_member(stage / "pnpm", "pnpm")
    place(pnpm.parent, MISE / "installs/pnpm" / PNPM)
    for name in ("node", "npm", "npx", "pnpm"):
        place(Path("../../../bin/mise"), MISE / "shims" / name, "link")
    place(raw / "mise", bindir / "mise", 0o755)
    place(stage / "bun", bindir / "bun", 0o755)
    place(raw / "lightpanda", bindir / "lightpanda", 0o755)
    place(Path("bun"), bindir / "bunx", "link")
    if "opencode" in roles:
        place(unique_member(stage / "opencode", "opencode"), bindir / "opencode", 0o755)
    for name in ("uv", "uvx"):
        place(unique_member(stage / "uv", name), bindir / name, 0o755)
    if "rtk" in roles:
        rtk_dir = HOME / ".local/libexec/rtk"
        for name, mode in (("rtk", 0o755), ("LICENSE", 0o644), ("LICENSE-ENGINE", 0o644)):
            place(unique_member(stage / "rtk", name), rtk_dir / name, mode)
        place(Path("../libexec/rtk/rtk"), bindir / "rtk", "link")
    place(stage / "zinit.git", ZINIT / "zinit.git")
    place(stage / P10K, ZINIT / "plugins" / P10K)
    place(stage / "licenses", HOME / ".local/share/doc/debian13-agent-apps")
    return entries


def publish(raw, stage, runtimes, uid, gid, roles=None):
    entries = destinations(raw, stage, runtimes, roles)
    private = {HOME / ".paseo", MAGPIE}
    for _, target, _ in entries:
        check(not os.path.lexists(target), f"镜像目标已存在：{target}")
        for parent in target.parents:
            check(not parent.is_symlink() and (not parent.exists() or parent.is_dir()),
                  f"镜像目标的父路径不是普通目录：{parent}")
            if parent in private and parent.exists():
                info = parent.stat(follow_symlinks=False)
                check(info.st_uid == uid and stat.S_IMODE(info.st_mode) == 0o700,
                      f"镜像中的私有目录须属于 agent 且权限为 0700：{parent}")

    def parents(path):
        if path != HOME and not path.exists():
            parents(path.parent)
            path.mkdir(mode=0o700 if path in private else 0o755)
            os.chown(path, uid, gid)

    old_mask = os.umask(0o022)
    try:
        for source, target, mode in entries:
            parents(target.parent)
            if mode == "link":
                target.symlink_to(source)
            elif mode is None:
                shutil.move(source, target)
                for child in target.rglob("*"):
                    os.chown(child, uid, gid, follow_symlinks=False)
            else:
                shutil.copyfile(source, target)
                target.chmod(mode)
            os.chown(target, uid, gid, follow_symlinks=False)
    finally:
        os.umask(old_mask)


def check_target(distro):
    targets = {
        "debian-13": ("debian", "13", "trixie"),
        "ubuntu-24.04": ("ubuntu", "24.04", "noble"),
    }
    check(distro in targets, f"未知发行版：{distro}")
    info = platform.freedesktop_os_release()
    identity = tuple(info.get(key) for key in ("ID", "VERSION_ID", "VERSION_CODENAME"))
    check(os.geteuid() == 0 and identity == targets[distro] and os.uname().machine == "x86_64"
          and subprocess.check_output(["/usr/bin/dpkg", "--print-architecture"], text=True).strip() == "amd64",
          f"需要 {distro} amd64 root chroot")
    account = pwd.getpwnam("agent")
    check(account.pw_uid == account.pw_gid == 1000 and account.pw_dir == str(HOME)
          and not HOME.is_symlink() and HOME.is_dir(), "需要已建好的 agent（UID/GID 1000）普通 home 目录")
    return account


def main(source):
    distro = os.environ.get("AGENT_DISTRO", "debian-13")
    profile = os.environ.get("AGENT_PROFILE", "full")
    print(f"模式：{distro} {profile} amd64 离线应用装配；输入：{source}；目标：{HOME}", flush=True)
    temp = None
    error = None
    try:
        roles = selected_roles(profile)
        account = check_target(distro)
        check(tomllib.loads((ASSETS / "mise.toml").read_text())["tools"] == {"node": NODE, "pnpm": PNPM},
              "程序版本与 mise.toml 不一致")
        temp = Path(tempfile.mkdtemp(prefix="debian13-agent-apps-"))
        print(f"START 1/3 校验完整输入；workspace={temp}", flush=True)
        raw = temp / "raw"
        raw.mkdir()
        snapshot(source, raw, roles)
        print("OK 1/3 已校验全部 SHA256", flush=True)
        print("START 2/3 离线装配应用", flush=True)
        stage = temp / "stage"
        stage.mkdir()
        runtimes = prepare(raw, stage, roles)
        print("OK 2/3 应用与许可证已就绪", flush=True)
        print("START 3/3 安装所选应用至镜像", flush=True)
        publish(raw, stage, runtimes, account.pw_uid, account.pw_gid, roles)
        print("OK 3/3 未运行应用或 systemd 服务", flush=True)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile, subprocess.CalledProcessError, KeyError) as exc:
        error = str(exc)
        print(f"错误：{error}", file=sys.stderr)
    finally:
        cleanup = "未创建"
        if temp is not None:
            try:
                shutil.rmtree(temp)
                cleanup = "已清理"
            except OSError as exc:
                cleanup = f"清理失败：{temp}"
                error = str(exc)
        print(f"RESULT {'失败' if error is not None else '成功'}；workspace={cleanup}", flush=True)
    return int(error is not None)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]).resolve()))
