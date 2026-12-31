"""从仓库锁推导公开原件清单，不访问缓存、不下载或运行上游代码。"""

import base64
import hashlib
import io
import json
from pathlib import Path
import re
import runpy
import tarfile


LIB = Path(__file__).resolve().parent
NATIVE = runpy.run_path(str(LIB / "native_inputs.py"))
NPM = runpy.run_path(str(LIB / "archive_npm.py"))
INPUTS = NPM["INPUTS"]
APP = INPUTS["app"]
TEAM = runpy.run_path(str(LIB / "team.py"))
SKILLS = TEAM["SKILLS"]
BETTER_PATH = f"apps/{INPUTS['BETTER_SOURCE']}.tar.gz"
LOCK_LIMIT = 1 << 20
COUNTS = {"core": 21, "agent": 28, "full": 62}


def _add(files, directory, name, url, digest):
    if not re.fullmatch(r"https://(?:github\.com|raw\.githubusercontent\.com|codeload\.github\.com|"
                        r"nodejs\.org|huggingface\.co)/[a-zA-Z0-9._+/-]+", url) or ".." in url.split("/"):
        raise ValueError(f"原件来源无效：{name}")
    NATIVE["_add"](files, directory, name, digest)
    files[f"{directory}/{name}"] = url, digest


def _full(files, lock):
    _add(files, "apps", Path(BETTER_PATH).name, INPUTS["BETTER_URL"], INPUTS["BETTER_SHA256"])
    for leaf, digest in APP.MODEL_SHA256.items():
        url = f"{INPUTS['MODEL']}/{INPUTS['MODEL_PATHS'].get(leaf, leaf)}"
        _add(files, "apps", f"astrlink-{digest}-{Path(leaf).name}", url, digest)
    for name, info in lock["clash_assets"].items():
        leaf = Path(name).name
        APP.check(name in (leaf, f"licenses/{leaf}"), f"Clash 附件路径无效：{name}")
        _add(files, "components", leaf, info["url"], info["sha256"])

    # 同一快照可供应多个技能，但不能用同名文件覆盖另一份来源或摘要。
    APP.check(len(SKILLS) == 28, "技能选材已变化，需要复核")
    snapshots = {}
    for skill in SKILLS.values():
        commit = skill["commit"]
        APP.check(skill["bundle"] is True and re.fullmatch("[0-9a-f]{40}", commit), "技能锁错误")
        source = f"https://codeload.github.com/{skill['repo']}/tar.gz/{commit}", skill["source_sha256"]
        APP.check(snapshots.setdefault(commit, source) == source, "技能快照锁冲突")
    for commit, source in snapshots.items():
        _add(files, "skills", commit + ".tar.gz", *source)


def inventory(profile: str) -> dict[str, tuple[str, str]]:
    plan = runpy.run_path(str(LIB / "profiles.py"))["plan"](profile)
    roles = plan["roles"]
    files = {}
    for role in roles & APP.UPSTREAM_SHA256.keys():
        _add(files, "apps", INPUTS["NAMES"][role], INPUTS["URLS"][role], APP.UPSTREAM_SHA256[role])
    # Node 和 DSH 的许可来自已选归档，uv 则需要两份独立原件。
    for role in (APP.license_roles(roles) - {"node", "dsh"}) | {"uv-apache"}:
        path, digest = INPUTS["NOTICES"][role]
        _add(files, "apps", f"license-{role}-{digest}.txt", f"https://raw.githubusercontent.com/{path}", digest)
    for name, source in INPUTS["SOURCES"].items():
        _add(files, "apps", name, *source)
    lock = json.loads(TEAM["LOCK"].read_bytes())
    for name in plan["packages"]:
        package = lock["packages"][name]
        url = package["url"]
        _add(files, "components", Path(url).name, url, package["download_sha256"])
        for leaf, info in package.get("licenses", {}).items():
            _add(files, "components", leaf, info["url"], info["sha256"])
    if profile == "full":
        _full(files, lock)
    APP.check(len(files) == COUNTS[profile], "公开原件选材已变化，需要复核")
    return dict(sorted(files.items()))


def bundles() -> dict[str, tuple[str, str]]:
    """提交标识不是 bundle 的字节摘要。"""
    repos = {commit: INPUTS["REPOS"][role] for role, commit in APP.COMMITS.items()}
    return {name: (f"https://github.com/{repos[commit]}.git", commit)
            for name, commit in NATIVE["bundles"]().items()}


def _better_lock(source):
    APP.check(hashlib.sha256(source).hexdigest() == INPUTS["BETTER_SHA256"],
              "Better Paseo 源码 SHA-256 不符")
    target = INPUTS["BETTER_SOURCE"] + "/package-lock.json"
    data = None
    with tarfile.open(fileobj=io.BytesIO(source), mode="r|gz") as archive:
        for member in archive:
            if member.name != target:
                continue
            APP.check(data is None and member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                      and not member.issparse() and 0 < member.size <= LOCK_LIMIT, "Better Paseo 锁文件异常或重复")
            with archive.extractfile(member) as stream:
                data = stream.read()
    APP.check(data is not None, "缺少 Better Paseo 锁文件")
    lock = json.loads(data)
    APP.check(isinstance(lock, dict) and lock.get("lockfileVersion") == 3
              and isinstance(lock.get("packages"), dict) and "" in lock["packages"], "Better Paseo 锁格式错误")
    root = lock["packages"][""]
    APP.check(isinstance(root, dict) and root.get("name") == APP.BETTER_PASEO_ID
              and root.get("version") == APP.BETTER_PASEO_VERSION, "Better Paseo 锁定的包名或版本错误")
    return lock["packages"]


def npm_inventory(source: bytes) -> dict[str, tuple[str, str]]:
    """三份锁沿用离线装配器的 Linux x64 glibc 生产依赖筛选。"""
    locks = [_better_lock(source)]
    for name, (package, version, _, _) in INPUTS["NPM"].items():
        directory = INPUTS["LOCKS"] / name
        INPUTS["_check_lock"](directory, package, version)
        locks.append(json.loads((directory / "package-lock.json").read_bytes())["packages"])
    files = {}
    for packages in locks:
        for item in NPM["_packages"](packages).values():
            encoded = item["integrity"].removeprefix("sha512-")
            raw = base64.b64decode(encoded, validate=True)
            APP.check(len(raw) == 64 and base64.b64encode(raw).decode() == encoded, "npm SHA-512 编码异常")
            digest = raw.hex()
            path = f"apps/npm/{NPM['CONTENT'].as_posix()}/{digest[:2]}/{digest[2:4]}/{digest[4:]}"
            files.setdefault(path, (item["resolved"], digest))
    APP.check(len(files) == 882, "npm 选材已变化，需要复核")
    return dict(sorted(files.items()))
