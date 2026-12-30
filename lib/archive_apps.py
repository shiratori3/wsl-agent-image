"""从只读缓存和可选的已验证运行时装配归档成员；文件引用由调用方保留至封包结束。"""

from contextlib import contextmanager
import gzip
from itertools import chain
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib


LIB = Path(__file__).resolve().parent
COMPONENTS = runpy.run_path(str(LIB.parent / "prepare_components.py"))
PIN = "refs/heads/image-pin"


@contextmanager
def _directory(path):
    """逐级打开目录；缓存路径在校验与复制之间被替换也不能改指链接。"""
    fd = os.open("/", os.O_DIRECTORY)
    try:
        for part in path.absolute().parts[1:]:
            if part == "..":
                raise ValueError(f"缓存路径不能包含上级目录：{path}")
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _copy(fd, name, dest, digest):
    if Path(name).name != name or name in ("", ".."):
        raise ValueError(f"缓存文件名无效：{name}")
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    with os.fdopen(source, "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise ValueError(f"缓存不是独立非空普通文件：{name}")
        with dest.open("xb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
    if digest is not None:
        COMPONENTS["check"](dest, digest)
    return dest


def _git(directory, *args):
    # 不继承宿主配置、代理、Git 参数或身份；空模板、禁用钩子，不允许网络协议。
    env = dict(PATH="/usr/bin:/bin", HOME=str(directory), LANG="C.UTF-8",
               GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_ATTR_NOSYSTEM="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_CEILING_DIRECTORIES=str(directory.parent))
    return subprocess.check_output(
        ["/usr/bin/git", "-c", "core.hooksPath=/dev/null", "-c", "core.logAllRefUpdates=false",
         "-c", "init.templateDir=", "-c", "init.defaultBranch=main", *args],
        cwd=directory, env=env, stdin=subprocess.DEVNULL,
    )


def _bundle(fd, scratch, target, commit):
    # bundle 没有独立的上游文件摘要。只接收指定提交的完整历史，重打包排除夹带的无关对象。
    source = _copy(fd, commit + ".bundle", scratch / (commit + ".bundle"), None)
    repo = scratch / commit
    repo.mkdir()
    _git(repo, "init", "--quiet", "--bare")
    if _git(repo, "bundle", "unbundle", str(source)).splitlines() != [f"{commit} {PIN}".encode()]:
        raise ValueError(f"Git bundle 提交或引用不符：{target.name}")
    _git(repo, "fsck", "--no-dangling", commit)
    _git(repo, "update-ref", PIN, commit)
    _git(repo, "bundle", "create", str(target), PIN)


def _checkout(source, directory, commit, repos):
    directory.mkdir()
    _git(directory, "init", "--quiet")
    _git(directory, "bundle", "unbundle", str(source))
    _git(directory, "checkout", "--quiet", "--detach", commit)
    _git(directory, "update-ref", "refs/remotes/origin/image-pin", commit)
    _git(directory, "remote", "add", "origin", f"https://github.com/{repos[source.name]}.git")


def _pack(directory, target):
    # 本地生成的许可和模型包不记录宿主文件名或当前时间，避免干扰 SHA256SUMS。
    with target.open("xb") as output, gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as gz, \
            tarfile.open(fileobj=gz, mode="w") as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_dir():
                continue
            entry = tarfile.TarInfo(path.relative_to(directory).as_posix())
            entry.size = path.stat().st_size
            with path.open("rb") as src:
                archive.addfile(entry, src)


def _runtime(runtime, inputs, names):
    # 两份归档的独立摘要由上层验证；这里不接受其他来源或运行时的额外文件。
    with _directory(runtime) as fd:
        info = os.fstat(fd)
        expected = {names["npm-apps"], names["better-paseo"]}
        if info.st_uid != os.geteuid() or info.st_mode & 0o077 or set(os.listdir(fd)) != expected:
            raise ValueError("Full 需要只包含两个已验证归档的私有运行时目录")
        for name in sorted(expected):
            _copy(fd, name, inputs / name, None)


def _full_sources(fd, scratch, inputs, builder):
    app, names = builder["app"], builder["NAMES"]
    models = scratch / "models"
    for leaf, digest in app.MODEL_SHA256.items():
        dest = models / leaf
        dest.parent.mkdir(parents=True, exist_ok=True)
        _copy(fd, f"astrlink-{digest}-{dest.name}", dest, digest)
    _pack(models, inputs / names["models"])

    # 只为复用原许可装配器补齐三个固定文件，不运行 npm 或重复解包整个运行时。
    for role, leaf in (("node", f"node-v{app.NODE}-linux-x64/LICENSE"),
                       ("node-dsh", f"node-v{app.NODE_DSH}-linux-x64/LICENSE"),
                       ("npm-apps", "dsh/node_modules/@deepseek-ai/dsh/LICENSE")):
        dest = scratch / ("npm-apps" if role == "npm-apps" else "") / leaf
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(inputs / names[role], "r|*") as source:
            for member in source:
                if Path(member.name) == Path(leaf):
                    app.check(member.isfile() and member.size, f"缺少普通许可文件：{leaf}")
                    with source.extractfile(member) as src, dest.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    break
            else:
                raise ValueError(f"归档缺少许可：{leaf}")


def _apps(cache, scratch, raw, stage, roles, runtime):
    # 每次独立加载，离线检出只替换本次装配实例的回调，不改变 chroot 的发布行为。
    builder = runpy.run_path(str(LIB / "app_inputs.py"))
    app = builder["app"]
    app.check(tomllib.loads((app.ASSETS / "mise.toml").read_text())["tools"] ==
              {"node": app.NODE, "pnpm": app.PNPM}, "程序版本与 mise.toml 不一致")
    inputs = scratch / "inputs"
    inputs.mkdir()
    if runtime is not None:
        _runtime(runtime, inputs, builder["NAMES"])

    def obtain(fd, name, url, digest):
        return _copy(fd, name, scratch / name, digest)

    with _directory(cache / "apps") as fd:
        for role in sorted(roles & app.UPSTREAM_SHA256.keys()):
            name = builder["NAMES"][role]
            _copy(fd, name, inputs / name, app.UPSTREAM_SHA256[role])
        for role, commit in app.COMMITS.items():
            _bundle(fd, scratch, inputs / builder["NAMES"][role], commit)
        if runtime is not None:
            _full_sources(fd, scratch, inputs, builder)
        notes = builder["_licenses"](scratch, fd, obtain, inputs, roles)
    _pack(notes, inputs / builder["NAMES"]["licenses"])
    builder["_manifest"](inputs, roles)
    app.snapshot(inputs, raw, roles)
    # Full 的 npm 和双 Node 归档较大，校验完私有副本即释放中间输入再展开。
    shutil.rmtree(inputs)

    def checkout(source, directory, commit, stage):
        _checkout(source, directory, commit, builder["REPOS"])

    app.checkout = checkout
    runtimes = app.prepare(raw, stage, roles)
    return app.destinations(raw, stage, runtimes, roles)


def _components(cache, scratch, work, team, plan):
    lock = json.loads(team["LOCK"].read_bytes())
    packages = {name: lock["packages"][name] for name in sorted(plan["packages"])}
    clash = {} if team["LEAN"] else lock["clash_assets"]
    private = scratch / "components"
    private.mkdir()
    with _directory(cache / "components") as fd:
        for package in packages.values():
            name = Path(package["url"]).name
            _copy(fd, name, private / name, package["download_sha256"])
            for leaf, info in package.get("licenses", {}).items():
                _copy(fd, leaf, private / leaf, info["sha256"])
        for name, info in clash.items():
            leaf = Path(name).name
            _copy(fd, leaf, private / leaf, info["sha256"])
    COMPONENTS["prepare"](work, packages, offline=True, verify_agy=not team["LEAN"], clash_assets=clash, cache=private)
    return team["installation"](work / "out")


def _skills(cache, scratch, team):
    private = scratch / "skills"
    private.mkdir()
    with _directory(cache / "skills") as fd:
        commits = {spec["commit"]: spec["source_sha256"] for spec in team["SKILLS"].values()}
        for commit, digest in commits.items():
            leaf = commit + ".tar.gz"
            _copy(fd, leaf, private / leaf, digest)
    # 原技能封包器依赖 GNU gzip；固定命令搜索路径并隔离宿主环境。
    subprocess.run([sys.executable, "-IB", str(LIB.parent / "prepare_skills.py"), str(scratch),
                    "--cache", str(private), "--offline"], check=True, stdin=subprocess.DEVNULL,
                   env=dict(PATH="/usr/bin:/bin", HOME=str(scratch), TMPDIR=str(scratch), LANG="C.UTF-8"))
    return team["skill_payload"](scratch)


def _tree(root, name):
    for path in chain((root,), root.rglob("*")):
        key = (Path(name) / path.relative_to(root)).as_posix()
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            target = os.readlink(path)
            if os.path.isabs(target) or not path.resolve().is_relative_to(root):
                raise ValueError(f"运行时链接越界：{key}")
            yield key, (None, 0o777, 1000, target)
        elif stat.S_ISDIR(mode) or stat.S_ISREG(mode):
            yield key, (None if stat.S_ISDIR(mode) else path, mode & 0o777, 1000, None)
        else:
            raise ValueError(f"不支持的运行时文件：{key}")


def _full_user_entries(items, team):
    for name, link in team["skill_links"]().items():
        items[name] = None, 0o777, 1000, link
    # provision 的私有目录及 team 在完整档新建的用户配置树，不能按公共祖先的 0755 补齐。
    home = team["HOME"]
    private = (team["SOURCE"], home + ".paseo/", home + ".config/magpie/",
               home + ".config/opencode/", home + ".config/" + team["SLUG"] + "/")
    for name in tuple(items):
        if name.startswith(private):
            for parent in Path(name).parents:
                if not (parent.as_posix() + "/").startswith(private):
                    break
                items.setdefault(parent.as_posix(), (None, 0o700, 1000, None))


def prepare(cache: Path, work: Path, distro: str, profile: str, runtime: Path | None = None
            ) -> dict[str, tuple[Path | bytes | None, int, int, str | None]]:
    plan = runpy.run_path(str(LIB / "profiles.py"))["plan"](profile)
    if (profile == "full" and not isinstance(runtime, Path)) or (profile != "full" and runtime is not None):
        raise ValueError("仅 Full 必须提供已验证的私有运行时目录")
    work, cache = work.absolute(), cache.absolute()
    if (os.geteuid() == 0 or work.resolve() != work or work.stat().st_uid != os.geteuid()
            or work.stat().st_mode & 0o077 or any(work.iterdir()) or work.is_relative_to(cache)
            or cache.resolve() != cache):
        raise ValueError("需要非 root 用户和缓存外独立的私有空目录")
    team = runpy.run_path(str(LIB / "team.py"), init_globals={"DISTRO": distro, "PROFILE": profile})
    raw, stage = work / "raw", work / "stage"
    raw.mkdir()
    stage.mkdir()
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        scratch = Path(tmp)
        entries = _apps(cache, scratch, raw, stage, plan["roles"], runtime)
        payload = _components(cache, scratch, work, team, plan)
        if not team["LEAN"]:
            payload.update(_skills(cache, scratch, team))
        items = {name: (*item, None) for name, item in payload.items()}
    if not team["LEAN"]:
        _full_user_entries(items, team)
    for source, target, mode in entries:
        name = team["runtime_name"](target.relative_to("/").as_posix())
        # chroot 在装配前展开这些模板；归档后端不修改源码或二进制输入。
        if source.parent == team["ASSETS"] / "apps":
            data = source.read_bytes()
            if source.name in ("paseo.service", "magpie-windows-web.service", "dsh", "paseo-password"):
                data = team["runtime"](data)
            source = data
        if name in items:
            # 包源和 mise 配置也由项目模板管理，两条路径必须完全一致。
            data = source if isinstance(source, bytes) else source.read_bytes()
            if items[name] != (data, mode, 1000, None):
                raise ValueError(f"项目模板与应用装配冲突：{name}")
        elif mode == "link":
            items[name] = None, 0o777, 1000, team["runtime_name"](str(source))
        elif mode is None:
            items.update(_tree(source, name))
        else:
            items[name] = source, mode, 1000, None
    return items
