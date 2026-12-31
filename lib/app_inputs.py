"""在一次性 Debian amd64 环境中以普通用户构建应用输入。"""

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid


LIB = Path(__file__).resolve().parent
LOCKS = LIB / "app-locks"
_spec = importlib.util.spec_from_file_location("provision", LIB.parent / "assets/apps/provision.py")
app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app)
NAMES = {role: name for name, role in app.FILES.items()}
RELEASE = "https://github.com/{}/releases/download/{}"
URLS = {
    "mise": RELEASE.format("jdx/mise", f"v2026.7.3/{NAMES['mise']}"),
    "node": f"https://nodejs.org/dist/v{app.NODE}/{NAMES['node']}",
    "node-dsh": f"https://nodejs.org/dist/v{app.NODE_DSH}/{NAMES['node-dsh']}",
    "pnpm": RELEASE.format("pnpm/pnpm", f"v{app.PNPM}/pnpm-linux-x64.tar.gz"),
    "bun": RELEASE.format("oven-sh/bun", "bun-v1.4.2/bun-linux-x64-baseline.zip"),
    "uv": RELEASE.format("astral-sh/uv", "0.11.28/uv-x86_64-unknown-linux-gnu.tar.gz"),
    "lightpanda": RELEASE.format("lightpanda-io/browser", f"{app.LIGHTPANDA_VERSION}/lightpanda-x86_64-linux"),
    "rtk": RELEASE.format("rtk-ai/rtk", "v1.3.0/rtk-x86_64-unknown-linux-musl.tar.gz"),
    "opencode": RELEASE.format("anomalyco/opencode", f"v{app.OPENCODE_VERSION}/opencode-linux-x64.tar.gz"),
    "magpie": RELEASE.format("yetone/magpie", f"v{app.MAGPIE_VERSION}/magpie-cli-linux-amd64"),
    "gitstatusd": RELEASE.format("romkatv/gitstatus", "v1.5.4/gitstatusd-linux-x86_64.tar.gz"),
    "magpie-plugins": f"https://codeload.github.com/magpie-community/plugins/tar.gz/{app.MAGPIE_PLUGINS_REV}",
}
BETTER_SOURCE = f"better-paseo-{app.BETTER_PASEO_REV}"
BETTER_URL = f"https://codeload.github.com/RoundRedDot/better-paseo/tar.gz/{app.BETTER_PASEO_REV}"
BETTER_SHA256 = "321b1ea92e72094faf5b40a2df699d7a1c4917f941ddd522d3ec13adf9e1df91"
BETTER_BUILD = [["npm", "ci", "--omit=dev", "--ignore-scripts"], ["node", "scripts/build-client.mjs", "--install"]]
REPOS = {"zinit": "zdharma-continuum/zinit", "p10k": "romkatv/powerlevel10k"}
MODEL = "https://huggingface.co/QuantumNous/astrlink-guard/resolve/7216b6a3b897ef903d4b1ba367ae6fb95b0fa5e4"
MODEL_PATHS = {
    "model_int8.onnx": "int8/model_int8.onnx",
    "model_int8.onnx_data": "int8/model_int8.onnx_data",
    "tokenizer.json": "int8/tokenizer.json",
    "MODEL-CARD.md": "README.md",
}
NPM = {
    "paseo": ("@getpaseo/cli", app.PASEO, "node", app.NODE),
    "dsh": ("@deepseek-ai/dsh", app.DSH, "node-dsh", app.NODE_DSH),
}
NOTICES = {
    "lightpanda": (f"lightpanda-io/browser/{app.LIGHTPANDA_REV}/LICENSE", app.LIGHTPANDA_LICENSE_SHA256),
    "mise": ("jdx/mise/v2026.7.3/LICENSE", "4d22d6f9222adef0a45ef895bfdd6f71d6394b1784b1001a4bebb4298b8ddc69"),
    "pnpm": (f"pnpm/pnpm/v{app.PNPM}/LICENSE", "4b8e2a57502758b2d034ece9cabf19dd098c5609003ed8dbdafd085274f25bd9"),
    "bun": ("oven-sh/bun/bun-v1.4.2/LICENSE.md", "b9caf52728691b4057e371232c221a132883198be2f3d2ddf92c90404c984b1a"),
    "uv": ("astral-sh/uv/0.11.28/LICENSE-MIT", "860e3d7a86b84e6a7012c7a635fc64df475cebc6cce34dfeb73a5982ec58176c"),
    "uv-apache": ("astral-sh/uv/0.11.28/LICENSE-APACHE", "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"),
    "rtk": ("rtk-ai/rtk/v1.3.0/LICENSE", "33f694a31d9f9df3e292a9413a3cdb0113fa72698e2c719f657ff6b53165dcc4"),
    "opencode": (f"anomalyco/opencode/v{app.OPENCODE_VERSION}/LICENSE", "625f0f619133f89bbbb2abe37369613dfa1885eba1e50d02170deb62bb42cb6b"),
    "magpie": ("yetone/magpie/a065bc80e89a375c905cd16ce381a4b368d0b320/LICENSE",
               "79d2c8444715d4bc453ec4f8a0aaf2051a4c1ee5ac08f5bd2e5848aef87c7572"),
    "gitstatusd": ("romkatv/gitstatus/v1.5.4/LICENSE", "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986"),
    "zinit": (f"{REPOS['zinit']}/{app.COMMITS['zinit']}/LICENSE",
              "9d47ab1d2f16d2f6cc9931b41ff1b72528e612fa09a5d89b5356ea4c5d5a4e10"),
    "p10k": (f"{REPOS['p10k']}/{app.COMMITS['p10k']}/LICENSE",
             "4fb6c63d7d7ece6d4a68c9a8cc42d3c6a5c7e1303f0b501f68aa6b470270aec6"),
    "paseo": (f"getpaseo/paseo/v{app.PASEO}/LICENSE",
              "79d5aedce6aa0adc547336dc1bd34c5cc9308ba110fac7079ed97515ee573ad3"),
}
SOURCES = {
    "gitstatus-v1.5.4-source.tar.gz": ("https://github.com/romkatv/gitstatus/archive/refs/tags/v1.5.4.tar.gz",
                                      "23215748fe413b5537e7ce71ea9eae2075bfa43ff0fbe0ed451d1688f6d5c415"),
    app.LIBGIT2_SOURCE: ("https://github.com/romkatv/libgit2/archive/" + app.LIBGIT2_SOURCE.removeprefix("libgit2-"),
                         app.LIBGIT2_SHA256),
    app.LIGHTPANDA_SOURCE: (f"https://codeload.github.com/lightpanda-io/browser/tar.gz/{app.LIGHTPANDA_REV}",
                            app.LIGHTPANDA_SOURCE_SHA256),
}
DSH_LICENSE_SHA256 = "ebb4f09972aee8608be255debaf78451a68e95c290f55c240dec2ecfa16ea6be"


def _run(cwd, env, *args):
    subprocess.run(args, cwd=cwd, env=env, check=True, stdin=subprocess.DEVNULL)


def _pack(source, output):
    # 只打包实际交付目录，不包含临时 HOME、配置或 npm 缓存。
    subprocess.run(["tar", "-C", source, "-czf", output, "--", *sorted(p.name for p in source.iterdir())],
                   check=True)


def _check_lock(directory, package, version):
    manifest = json.loads((directory / "package.json").read_bytes())
    lock = json.loads((directory / "package-lock.json").read_bytes())
    packages = lock["packages"]
    expected = {package: version}
    app.check(lock["lockfileVersion"] == 3 and manifest["dependencies"] == packages[""]["dependencies"] == expected,
              f"{package} 根依赖不符")
    root = packages[f"node_modules/{package}"]
    app.check(root["version"] == version and root["integrity"] == app.NPM_INTEGRITY[package],
              f"{package} 上游版本或摘要不符")
    _check_registry(packages)


def _check_registry(packages):
    for name, item in packages.items():
        if name:
            app.check(item.get("resolved", "").startswith("https://registry.npmjs.org/")
                      and re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", item.get("integrity", "")),
                      f"npm 依赖缺少固定公共来源或完整性：{name}")


def _prepare_better_paseo(work, staging, source, sdk, npm_env):
    # 使用独立的上游安装布局。只有这种布局才会生成高亮 worker、第三方声明并裁剪开发文件。
    archive = work / "plugin.tar.gz"
    shutil.copyfile(source, archive)
    app.check(app.digest(archive) == BETTER_SHA256, "Better Paseo 源码摘要不符")
    app.unpack(archive, work / "plugin")
    directory = staging / "plugins/.staging" / str(uuid.uuid4()) / "checkout"
    directory.parent.mkdir(parents=True)
    (work / "plugin" / BETTER_SOURCE).rename(directory)
    manifest = app.better_paseo_metadata(directory)
    app.check(manifest["build"] == BETTER_BUILD, "Better Paseo 构建步骤未审核")
    lock = json.loads((directory / "package-lock.json").read_bytes())
    package = json.loads((directory / "package.json").read_bytes())
    app.check(lock["lockfileVersion"] == 3 and lock["packages"][""]["dependencies"] == package["dependencies"],
              "Better Paseo 根依赖不符")
    _check_registry(lock["packages"])
    shutil.copy(sdk / "bin/node", staging / "node")
    _run(directory, npm_env, *BETTER_BUILD[0], "--no-audit", "--no-fund")


def _checkout(staging):
    directory, = (staging / "plugins/.staging").glob("*/checkout")
    app.check(directory.resolve() == directory and directory.is_dir(), "Better Paseo 暂存目录异常")
    return directory


def compile_plugin(staging):
    """仅挂载插件自己的暂存目录，不让上游构建进程接触其他交付制品。"""
    env = dict(PATH=f"{staging}:/usr/bin:/bin", HOME=str(staging), LANG="C.UTF-8")
    _run(_checkout(staging), env, *BETTER_BUILD[1])


def finish(inputs):
    """上游构建容器退出后，独立验收运行时并生成整套输入清单。"""
    directory = _checkout(inputs.parent / "better-paseo")
    app.check_better_paseo(directory)
    _pack(directory, inputs / NAMES["better-paseo"])
    _manifest(inputs, app.selected_roles("full"))


def _manifest(inputs, roles):
    sums = "".join(f"{app.digest(inputs / name)}  {name}\n" for name in sorted(app.FILES)
                   if app.FILES[name] in roles)
    (inputs / "SHA256SUMS").write_text(sums, encoding="ascii")


def _npm(work, inputs, cache, env, plugin):
    tree = work / "npm-apps"
    tree.mkdir()
    for config in ("user", "global"):
        (work / f"{config}.npmrc").touch()
    for name, (package, version, role, node) in NPM.items():
        directory = tree / name
        directory.mkdir()
        for leaf in ("package.json", "package-lock.json"):
            shutil.copyfile(LOCKS / name / leaf, directory / leaf)
        _check_lock(directory, package, version)
        sdk = work / f"node-v{node}-linux-x64"
        _run(work, env, "tar", "-xJf", inputs / NAMES[role])
        # 官方 Python 镜像的解释器在 /usr/local/bin，兼顾 node-gyp 和直接调用 python3 的脚本。
        npm_env = dict(env, PATH=f"{sdk}/bin:{Path(sys.executable).parent}:/usr/bin:/bin",
                       npm_config_python=sys.executable, npm_config_cache=str(cache / "npm"),
                       npm_config_userconfig=str(work / "user.npmrc"), npm_config_globalconfig=str(work / "global.npmrc"),
                       npm_config_registry="https://registry.npmjs.org", npm_config_nodedir=str(sdk))
        _run(directory, npm_env, "npm", "ci", "--omit=dev", "--foreground-scripts", "--no-audit", "--no-fund")
        for leaf in ("package.json", "package-lock.json"):
            app.check((directory / leaf).read_bytes() == (LOCKS / name / leaf).read_bytes(), f"{name} 的 {leaf} 被修改")
        app.only_entries(directory, ("package.json", "package-lock.json", "node_modules"))
        if name == "paseo":
            _prepare_better_paseo(work, inputs.parent / "better-paseo", plugin, sdk, npm_env)
            _run(directory, npm_env, "node", "-e", 'require("node-pty"); require("esbuild")')
            app.require_file(directory / "node_modules/@getpaseo/server/dist/server/web-ui/index.html")
        else:
            _run(directory, npm_env, "node", "--check", "node_modules/@deepseek-ai/dsh/lib/bin.js")
    _pack(tree, inputs / NAMES["npm-apps"])


def _bundle(work, cache, output, env, url, commit):
    repo = work / f"{commit}.git"
    bundle = cache / f"{commit}.bundle"
    pin = "refs/heads/image-pin"
    _run(work, env, "git", "init", "--quiet", "--bare", repo)
    # 缓存只保存 bundle；每次都在空仓库重新取出完整历史并验证目标提交。
    source, ref = (bundle, pin) if bundle.exists() else (url, commit)
    _run(repo, env, "git", "-c", "fetch.fsckObjects=true", "fetch", "--no-tags", source, ref)
    _run(repo, env, "git", "update-ref", pin, commit)
    _run(repo, env, "git", "bundle", "create", output, pin)
    _run(repo, env, "git", "bundle", "verify", output)
    if not bundle.exists():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            copy = Path(tmp) / bundle.name
            shutil.copyfile(output, copy)
            copy.replace(bundle)


def _licenses(work, cache, obtain, inputs, roles):
    notes = work / "licenses"
    notes.mkdir()
    notices = {}
    selected = app.license_roles(roles)
    for role, (path, digest) in NOTICES.items():
        if role.removesuffix("-apache") not in selected:
            continue
        notices[role] = obtain(cache, f"license-{role}-{digest}.txt", f"https://raw.githubusercontent.com/{path}", digest)
    apache = notices.pop("uv-apache")
    for role, source in notices.items():
        shutil.copyfile(source, notes / f"{role}.txt")
    with (notes / "uv.txt").open("ab") as out:
        out.write(apache.read_bytes())
    if "npm-apps" in roles:
        with (notes / "node.txt").open("xb") as out:
            for version in (app.NODE, app.NODE_DSH):
                out.write((work / f"node-v{version}-linux-x64/LICENSE").read_bytes())
        dsh = work / "npm-apps/dsh/node_modules/@deepseek-ai/dsh/LICENSE"
        app.check(app.digest(dsh) == DSH_LICENSE_SHA256,
                  "DSH 包内许可与固定源码许可不一致")
        shutil.copyfile(dsh, notes / "dsh.txt")
    else:
        # 精简档位不运行 npm，只从已校验的主 Node 归档读取许可。
        with tarfile.open(inputs / NAMES["node"], "r:xz") as archive:
            member = archive.getmember(f"node-v{app.NODE}-linux-x64/LICENSE")
            app.check(member.isfile() and member.size, "Node 归档缺少许可")
            with archive.extractfile(member) as src, (notes / "node.txt").open("xb") as dst:
                shutil.copyfileobj(src, dst)
    for name, (url, digest) in SOURCES.items():
        shutil.copyfile(obtain(cache, name, url, digest), notes / name)
    return notes


def build(inputs: Path, cache: Path, obtain, profile="full"):
    """调用方提供尚无应用制品的输入目录、独立缓存和按 SHA-256 校验的下载函数。"""
    inputs, cache = inputs.resolve(), cache.resolve()
    roles = app.selected_roles(profile)
    with tempfile.TemporaryDirectory(dir=inputs) as tmp:
        work = Path(tmp)
        (work / "home").mkdir()
        env = {k: v for k, v in os.environ.items() if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
        env.update(HOME=str(work / "home"), PATH="/usr/bin:/bin", GIT_CONFIG_GLOBAL="/dev/null",
                   GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file:https",
                   LANG="C.UTF-8")
        for role, digest in app.UPSTREAM_SHA256.items():
            if role not in roles:
                continue
            name = NAMES[role]
            shutil.copyfile(obtain(cache, name, URLS[role], digest), inputs / name)
        if "npm-apps" in roles:
            plugin = obtain(cache, BETTER_SOURCE + ".tar.gz", BETTER_URL, BETTER_SHA256)
            _npm(work, inputs, cache, env, plugin)
        for role, commit in app.COMMITS.items():
            _bundle(work, cache, inputs / NAMES[role], env, f"https://github.com/{REPOS[role]}.git", commit)
        if "models" in roles:
            for name, digest in app.MODEL_SHA256.items():
                target = work / "model" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                url = f"{MODEL}/{MODEL_PATHS.get(name, name)}"
                shutil.copyfile(obtain(cache, f"astrlink-{digest}-{target.name}", url, digest), target)
            _pack(work / "model", inputs / NAMES["models"])
        _pack(_licenses(work, cache, obtain, inputs, roles), inputs / NAMES["licenses"])
        if "better-paseo" not in roles:
            _manifest(inputs, roles)


if __name__ == "__main__":
    if sys.argv[1:] == ["compile-plugin"]:
        compile_plugin(Path("/work"))
    elif sys.argv[1:] == ["finish"]:
        finish(Path("/work/inputs"))
    else:
        sys.exit("需要 compile-plugin 或 finish")
