"""普通用户制备、核验 mkosi v26 离线工程，接收已签核的客体输出；不启动客体或 mkosi。"""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile


ROOT = Path(__file__).absolute().parents[1]
DISTRO = "debian-13"
NOBLE = "ubuntu-24.04"
NOBLE_LOCK = "lib/system.ubuntu-24.04.lock"
NOBLE_TEMPLATES = (
    "assets/base/debian13-agent-init", "assets/base/debian13-agent-terminal",
    "assets/base/debian13-agent-bind-windows", "assets/base/debian13-agent-dnsmasq.service",
    "assets/base/zshrc", "assets/base/zshenv", "assets/apps/provision.py",
)
UPSTREAM = "84af20892b61c8e177e391f997ded8b4cb5514f2"
JOB = "mkosi-job.json"
RESULT = "mkosi-result.json"
COMMON = ("lib/base.sh", "lib/system.lock")
SYSTEM = ("assets/base/debian.sources", "assets/base/policy-rc.d")
BACKEND = ("lib/mkosi_build.py", "lib/mkosi-finalize.chroot", "lib/native_plan.py",
           "lib/native_inputs.py", "lib/base_audit.py", "lib/baseline.py", "lib/targets.py")
APP = ("lib/mkosi_core.py", "lib/mkosi_git.py", "lib/archive_apps.py", "lib/app_inputs.py", "prepare_components.py",
       "image.py", "lib/delivery_docs.py", "lib/upgrade_payload.py")
PLAN_PATH = ROOT / "lib/native_plan.py"
if PLAN_PATH.resolve(strict=True) != PLAN_PATH or not PLAN_PATH.is_file() or PLAN_PATH.stat().st_nlink != 1:
    raise ValueError("输入审计模块必须是独立源码文件")
PLAN = runpy.run_path(str(PLAN_PATH))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def pin(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "需要独立可信的 SHA-256")
    return value


def sha(data):
    return hashlib.sha256(data).hexdigest()


def ordinary(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and path.resolve(strict=True) == path
            and not info.st_mode & 0o7022, f"需要独立、无链接且权限受控的文件：{path.name}")
    return info


def file_sha(path):
    ordinary(path)
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def record(path, expected):
    pin(expected)
    require(ordinary(path).st_size <= 256 * 1024, "清单过大")
    raw = path.read_bytes()
    require(sha(raw) == expected, "清单摘要不符")
    result = json.loads(raw)
    require(isinstance(result, dict) and PLAN["encode"](result) == raw, "清单编码不规范")
    return result


@contextmanager
def new_output(dest):
    # 只在维护者独占、不可被其他用户改写的父目录中操作，不覆盖任何已有路径。
    dest = dest.absolute()
    with PLAN["directory"](dest.parent):
        require(not os.path.lexists(dest), "输出必须是尚不存在的新目录")
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".mkosi-") as tmp:
            work = Path(tmp)
            stage = work / "stage"
            stage.mkdir(mode=0o700)
            previous = os.umask(0o077)
            try:
                yield work, stage
            finally:
                os.umask(previous)
            require(not os.path.lexists(dest), "输出目录已出现")
            stage.rename(dest)


def config(stage, distro=DISTRO):
    require(distro in (DISTRO, NOBLE), "未知 mkosi 试验发行版")
    distribution, release = ("ubuntu", "noble") if distro == NOBLE else ("debian", "trixie")
    # Canonical 原件含文件能力；仅允许从客体已保真展开并复核的目录导入。
    tree = "/var/tmp/wsl-mkosi/base" if distro == NOBLE else "base.tar.gz"
    # 工作包是客体中的只读介质，全部可写目录只属于本次客体。
    return f"""[Config]
MinimumVersion=26

[Distribution]
Distribution={distribution}
Release={release}
Architecture=x86-64

[Output]
Format=tar
Output={stage}
CompressOutput=gz
OutputDirectory=/var/tmp/wsl-mkosi/out
Overlay=no

[Content]
BaseTrees={tree}
Bootable=no
CleanPackageMetadata=no
SELinuxRelabel=no
FinalizeScripts=finalize.chroot

[Build]
ToolsTree=no
CacheOnly=always
CacheDirectory=/var/tmp/wsl-mkosi/cache
PackageCacheDirectory=/var/tmp/wsl-mkosi/packages
WorkspaceDirectory=/var/tmp/wsl-mkosi/work
UseSubvolumes=no
Incremental=no
WithNetwork=no
BuildSources=payload:job
BuildSourcesEphemeral=no
""".encode()


def recipe(stage):
    require(stage in ("baseline", "core"), "未知 mkosi 阶段")
    core = stage == "core"
    fixed = BACKEND + (APP if core else ())
    PLAN["source_hashes"](fixed + (PLAN["CORE"] if core else ()))
    inputs = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
    sources = runpy.run_path(str(ROOT / "lib/mkosi_core.py"))["SOURCES"] if core else SYSTEM
    source_hashes = PLAN["source_hashes"](fixed + COMMON + sources)
    raw = inputs["inventory"](stage)
    require(source_hashes["lib/system.lock"] == inputs["SYSTEM_SHA256"], "系统锁变化")
    identity = {
        "backend": "mkosi-v26", "commit": UPSTREAM, "distro": DISTRO, "release": "trixie",
        "architecture": "amd64", "stage": stage, "sources": source_hashes, "cache": raw,
        "config": sha(config(stage)), "phase": "restore" if core else "baseline",
    }
    return identity, COMMON + sources


def trial_recipe(stage, distro):
    """正式 recipe 始终只认 Debian；Ubuntu 试验不生成可恢复的正式父记录。"""
    if distro == DISTRO:
        return recipe(stage)
    require(distro == NOBLE and stage in ("baseline", "core"), "未知 mkosi 试验配方")
    core = stage == "core"
    # 目录展开和能力校验发生在工作包之外；保真路径变化也必须重新审核输入摘要。
    fixed = BACKEND + ("lib/kvm-live-guest.sh", "lib/kvm_live.py", "lib/kvm_materials.py")
    fixed += APP + ("lib/kvm_core.py", "lib/kvm_git.py") if core else ("lib/kvm_noble.py", "lib/noble_cache.py")
    common = ("lib/base.sh", NOBLE_LOCK, "lib/noble_tools.py", "lib/kvm_noble_audit.py")
    PLAN["source_hashes"](fixed + common + (PLAN["CORE"] if core else ()))
    targets = runpy.run_path(str(ROOT / "lib/targets.py"))
    targets["system_lock"](NOBLE)
    if core:
        sources = common + ("lib/targets.py",) + runpy.run_path(str(ROOT / "lib/mkosi_core.py"))["SOURCES"]
        inventory = runpy.run_path(str(ROOT / "lib/native_inputs.py"))["inventory"]("core")
    else:
        sources = common + ("assets/base/ubuntu.sources", "assets/base/policy-rc.d")
        inventory = runpy.run_path(str(ROOT / "lib/kvm_noble.py"))["inventory"]()
    hashes = PLAN["source_hashes"](fixed + sources)
    require(hashes[NOBLE_LOCK] == targets["NOBLE_LOCK_SHA256"], "Ubuntu 系统锁变化")
    return {
        "backend": "mkosi-v26", "commit": UPSTREAM, "distro": NOBLE, "release": "noble",
        "architecture": "amd64", "stage": stage, "sources": hashes, "cache": inventory,
        "config": sha(config(stage, NOBLE)), "phase": "restore" if core else "baseline",
    }, sources


def deb_names(lock="lib/system.lock"):
    names = {}
    for line in (ROOT / lock).read_text().splitlines():
        name, _, _, _, digest, _ = line.split(" ")
        if digest != "-":
            names[f"system/{digest}.deb"] = f"system/{name}.deb"
    names["system/docker.asc"] = "system/docker.asc"
    return names


def write_snapshot(cache, dest, raw, pins, bundle_source=None):
    with PLAN["snapshot"](cache, raw, bundle_pins=pins, bundle_source=bundle_source) as (fd, offsets):
        for name, (start, size) in offsets.items():
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as out:
                while size:
                    data = os.pread(fd, min(size, 1 << 20), start)
                    require(data, "封印原件被截断")
                    out.write(data)
                    start += len(data)
                    size -= len(data)


def baseline_inputs(raw, job, inventory):
    inputs = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
    base = job / "base.tar.gz"
    (raw / inputs["BASE"]).rename(base)
    runpy.run_path(str(ROOT / "lib/base_audit.py"))["inspect_base"](base, inputs["BASE_SHA256"], DISTRO)
    check_metadata(base, "wsl")
    names = deb_names()
    require(names.keys() == inventory.keys() - {inputs["BASE"]}, "系统输入与锁不匹配")
    (job / "payload/inputs/system").mkdir(parents=True)
    for src, dest in names.items():
        (raw / src).rename(job / "payload/inputs" / dest)


def verify_archive(stage, path, expected, distro=DISTRO):
    require(distro in (DISTRO, NOBLE) and stage in ("baseline", "core"), "未知归档产品或阶段")
    if stage == "baseline":
        with path.open("rb") as src:
            runpy.run_path(str(ROOT / "lib/baseline.py"))["check_archive"](src, expected, distro)
    else:
        require(file_sha(path) == expected, "Core 归档摘要不符")
        image = runpy.run_path(str(ROOT / "image.py"), init_globals={"DISTRO": distro, "PROFILE": "core"})
        image["verify_image"](path, locked=True)
    if distro == NOBLE:
        runpy.run_path(str(ROOT / "lib/kvm_noble_audit.py"))["check_metadata"](path, stage)
    else:
        check_metadata(path, stage)


def check_metadata(path, stage):
    # v26 非 root 导出会压平属主；其 tar 恢复未指定 --xattrs-include=*。
    # 本版不猜测缺失的属性，也不把无法保真恢复的系统层交给下一阶段。
    owners, groups = set(), set()
    with tarfile.open(path, "r|gz") as archive:
        for member in archive:
            owners.add(member.uid)
            groups.add(member.gid)
            if stage in ("wsl", "baseline"):
                require(not any("xattr" in key.lower() or "selinux" in key.lower()
                                for key in member.pax_headers), "v26 不能保证基础树扩展属性无损恢复")
    if stage != "wsl":
        require(0 in owners and 0 in groups and len(owners) > 1 and len(groups) > 1,
                "拒绝丢失数值属主或组的归档")


def result(stage, job_sha, archive_sha, runtime_sha, *, pilot_sha=None):
    meta = {"format": "wsl-agent-mkosi-result-v1", "recipe": PLAN["digest"](recipe(stage)[0]),
            "job_sha256": pin(job_sha), "stage": stage, "distro": DISTRO,
            "runtime_sha256": pin(runtime_sha), "archive_sha256": pin(archive_sha)}
    if pilot_sha is not None:
        require(stage == "baseline", "KVM 试点仅支持基线")
        meta.update(format="wsl-agent-mkosi-kvm-result-v1", pilot_sha256=pin(pilot_sha))
    return meta


def check_baseline_record(meta, digest):
    require(isinstance(meta, dict) and PLAN["digest"](meta) == pin(digest)
            and meta == result("baseline", meta["job_sha256"], meta["archive_sha256"], meta["runtime_sha256"],
                               pilot_sha=meta.get("pilot_sha256")),
            "不是本配方的 mkosi 基线")


def restore(directory, digest, target):
    directory = directory.absolute()
    require(directory.resolve(strict=True) == directory and
            {p.name for p in directory.iterdir()} == {RESULT, "baseline.tar.gz"}, "需要独立 mkosi 基线")
    meta = record(directory / RESULT, digest)
    check_baseline_record(meta, digest)
    copy_archive(directory / "baseline.tar.gz", target)
    verify_archive("baseline", target, meta["archive_sha256"])
    return meta


def copy_archive(source, target):
    require(0 < ordinary(source).st_size <= 4 << 30, "归档大小异常")
    with source.open("rb") as src, target.open("xb") as dest:
        shutil.copyfileobj(src, dest, 1 << 20)


def files(job):
    # 连空的自动发现目录也计入，拒绝链接、设备、额外脚本和执行位变化。
    require({p.name for p in job.iterdir()} - {JOB} ==
            {"base.tar.gz", "mkosi.conf", "finalize.chroot", "payload"}, "工作包顶层路径不符")
    entries = {}
    for path in job.rglob("*"):
        name = path.relative_to(job).as_posix()
        if name == JOB:
            continue
        info = path.lstat()
        if stat.S_ISDIR(info.st_mode):
            require(not info.st_mode & 0o0022, "工作包目录可被其他用户改写")
            entries[name] = "directory"
        else:
            require(stat.S_IMODE(info.st_mode) == (0o755 if name == "finalize.chroot" else 0o644),
                    "工作包文件权限异常")
            entries[name] = file_sha(path)
    return entries


def build_path(name, distro=DISTRO):
    leaf = Path(name).name if name in (*COMMON, NOBLE_LOCK, "lib/provision-apps.sh") else name
    if distro == NOBLE and name in NOBLE_TEMPLATES:
        leaf = leaf.replace("debian13-agent", "ubuntu2404-agent")
    return "payload/build/" + leaf


def trial_sources(job, identity, sources, *, write=False):
    # 只展开 targets.stage 中 Core 使用的模板；其余素材由 team.py 在目标中渲染。
    distro = identity["distro"]
    render = runpy.run_path(str(ROOT / "lib/targets.py"))["render"] if distro == NOBLE else None
    for name in sources:
        data = (ROOT / name).read_bytes()
        require(sha(data) == identity["sources"][name], "试验源码发生变化")
        if render and name in NOBLE_TEMPLATES:
            data = render(data, distro)
        dest = job / build_path(name, distro)
        if write:
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                out.write(data)
        else:
            require(file_sha(dest) == sha(data), "投递源码不符")


def stage_trial(job, identity, sources, configuration):
    (job / "mkosi.conf").write_bytes(configuration)
    (job / "payload/phase").write_bytes((identity["phase"] + "\n").encode())
    shutil.copyfile(ROOT / "lib/mkosi-finalize.chroot", job / "finalize.chroot")
    trial_sources(job, identity, sources, write=True)
    for path in job.rglob("*"):
        require(not path.is_symlink() and (path.is_dir() or path.is_file()), "工作包路径异常")
        path.chmod(0o755 if path.is_dir() or path == job / "finalize.chroot" else 0o644)


def check_layout(actual, stage, sources, distro=DISTRO):
    names = {"base.tar.gz", "mkosi.conf", "finalize.chroot", "payload/phase"}
    names.update(build_path(name, distro) for name in sources)
    if stage == "baseline":
        inputs = set(noble_names().values() if distro == NOBLE else deb_names().values())
    else:
        app = runpy.run_path(str(ROOT / "lib/app_inputs.py"))["app"]
        roles = app.selected_roles("core")
        inputs = {name for name, role in app.FILES.items() if role in roles}
        inputs.update(("SHA256SUMS", "components/chezmoi", "components/licenses/chezmoi.LICENSE"))
    names.update("payload/inputs/" + name for name in inputs)
    directories = {str(parent) for name in names for parent in Path(name).parents if parent != Path(".")}
    require(actual.keys() == names | directories and
            {name for name, value in actual.items() if value == "directory"} == directories,
            "工作包投递范围不符")


def noble_names():
    tools = runpy.run_path(str(ROOT / "lib/noble_tools.py"))["LOCK"]
    return deb_names(NOBLE_LOCK) | {f"tools/{tool.filename}": f"tools/{tool.filename}" for tool in tools.values()}


def noble_record(identity, entries):
    return {"format": "wsl-agent-kvm-noble-baseline-trial-v1", "approved": False, "publish": False,
            "recipe": identity, "files": entries}


def prepare_noble(job, cache):
    PLAN["ordinary_user"]()
    job, cache = job.absolute(), cache.absolute()
    require(not job.is_relative_to(cache), "工作包不能写入输入目录")
    identity, sources = trial_recipe("baseline", NOBLE)
    runpy.run_path(str(ROOT / "lib/kvm_noble.py"))["verify"](cache)
    targets = runpy.run_path(str(ROOT / "lib/targets.py"))
    names = noble_names()
    require(identity["cache"].keys() == names.keys() | {targets["NOBLE_BASE"]}, "Ubuntu 输入与锁不符")
    with new_output(job) as (work, stage):
        raw = work / "raw"
        write_snapshot(cache, raw, identity["cache"], None)
        base = stage / "base.tar.gz"
        (raw / targets["NOBLE_BASE"]).rename(base)
        inputs = stage / "payload/inputs"
        for name, dest in names.items():
            (inputs / dest).parent.mkdir(parents=True, exist_ok=True)
            (raw / name).rename(inputs / dest)
        runpy.run_path(str(ROOT / "lib/noble_tools.py"))["verified"](inputs / "tools")
        stage_trial(stage, identity, sources, config("baseline", NOBLE))
        meta = noble_record(identity, files(stage))
        (stage / JOB).write_bytes(PLAN["encode"](meta))
        digest = PLAN["digest"](meta)
        check_noble(stage, digest)
        return digest


def check_noble(job, sha):
    PLAN["ordinary_user"]()
    job = job.absolute()
    require(job.resolve(strict=True) == job and not job.stat().st_mode & 0o022, "工作包目录不安全")
    meta = record(job / JOB, sha)
    identity, sources = trial_recipe("baseline", NOBLE)
    actual = files(job)
    check_layout(actual, "baseline", sources, NOBLE)
    require(PLAN["encode"](meta) == PLAN["encode"](noble_record(identity, actual))
            and actual["mkosi.conf"] == identity["config"]
            and actual["finalize.chroot"] == identity["sources"]["lib/mkosi-finalize.chroot"]
            and (job / "payload/phase").read_bytes() == b"baseline\n", "Ubuntu 试验工作包内容不符")
    trial_sources(job, identity, sources)
    targets = runpy.run_path(str(ROOT / "lib/targets.py"))
    names = noble_names()
    inventory = identity["cache"]
    require(inventory.keys() == names.keys() | {targets["NOBLE_BASE"]}
            and actual["base.tar.gz"] == inventory[targets["NOBLE_BASE"]] == targets["NOBLE_SHA256"],
            "Ubuntu 基础归档不符")
    for name, dest in names.items():
        require(actual["payload/inputs/" + dest] == inventory[name], "Ubuntu 锁定原件不符")
    base = job / "base.tar.gz"
    runpy.run_path(str(ROOT / "lib/base_audit.py"))["inspect_base"](base, targets["NOBLE_SHA256"], NOBLE)
    runpy.run_path(str(ROOT / "lib/kvm_noble_audit.py"))["check_metadata"](base, "wsl")
    return "baseline"


def prepare(stage, output, *, baseline=None, baseline_sha=None, pins=None, bundle_source=None):
    PLAN["ordinary_user"]()
    identity, sources = recipe(stage)
    inventory = identity["cache"]
    if stage == "core":
        require(baseline and pins and bundle_source, "Core 需要 mkosi 基线、--bundle-source 和两个 bundle 独立摘要")
        pin(baseline_sha)
        for digest in pins.values():
            pin(digest)
    else:
        require(baseline is baseline_sha is pins is bundle_source is None, "基线阶段不能指定恢复输入")
    with new_output(output) as (work, job):
        raw = work / "raw"
        parent = restore(baseline, baseline_sha, job / "base.tar.gz") if stage == "core" else None
        write_snapshot(PLAN["CACHE"], raw, inventory, pins, bundle_source)
        if stage == "baseline":
            baseline_inputs(raw, job, inventory)
        else:
            runpy.run_path(str(ROOT / "lib/mkosi_git.py"))["inspect_private"](raw, pins)
            (job / "payload").mkdir()
            runpy.run_path(str(ROOT / "lib/mkosi_core.py"))["prepare"](raw, job / "payload/inputs", pins)
        (job / "mkosi.conf").write_bytes(config(stage))
        (job / "payload/phase").write_text(identity["phase"] + "\n")
        shutil.copyfile(ROOT / "lib/mkosi-finalize.chroot", job / "finalize.chroot")
        for name in sources:
            dest = job / build_path(name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, dest)
            require(file_sha(dest) == identity["sources"][name], "源码发生变化")
        for path in job.rglob("*"):
            require(not path.is_symlink() and (path.is_dir() or path.is_file()), "工作包不能含链接或特殊文件")
            path.chmod(0o755 if path.is_dir() or path == job / "finalize.chroot" else 0o644)
        meta = {"format": "wsl-agent-mkosi-job-v1", "recipe": identity, "baseline_sha256": baseline_sha,
                "baseline_result": parent, "bundle_sha256": pins, "files": files(job)}
        (job / JOB).write_bytes(PLAN["encode"](meta))
        digest = PLAN["digest"](meta)
        check(job, digest)
        return digest


def check(job, digest):
    PLAN["ordinary_user"]()
    job = job.absolute()
    require(job.resolve(strict=True) == job and not job.stat().st_mode & 0o022, "工作包目录不安全")
    meta = record(job / JOB, digest)
    stage = meta["recipe"]["stage"]
    identity, sources = recipe(stage)
    require(meta["format"] == "wsl-agent-mkosi-job-v1" and meta["recipe"] == identity, "工作包配方不匹配")
    actual = files(job)
    check_layout(actual, stage, sources)
    require(actual == meta["files"] and actual["mkosi.conf"] == identity["config"] and
            actual["finalize.chroot"] == identity["sources"]["lib/mkosi-finalize.chroot"] and
            actual["payload/phase"] == sha((identity["phase"] + "\n").encode()), "工作包内容变化")
    for name in sources:
        require(actual[build_path(name)] == identity["sources"][name], "投递源码不符")
    if stage == "baseline":
        inputs = runpy.run_path(str(ROOT / "lib/native_inputs.py"))
        require(actual["base.tar.gz"] == inputs["BASE_SHA256"] and meta["baseline_sha256"] is None
                and meta["baseline_result"] is None and meta["bundle_sha256"] is None, "基线来源不符")
        for src, dest in deb_names().items():
            require(actual["payload/inputs/" + dest] == identity["cache"][src], "锁定软件包不符")
    else:
        check_baseline_record(meta["baseline_result"], meta["baseline_sha256"])
        require(actual["base.tar.gz"] == meta["baseline_result"]["archive_sha256"], "Core 所用基线归档不符")
        bundles = runpy.run_path(str(ROOT / "lib/native_inputs.py"))["bundles"]()
        require(meta["bundle_sha256"].keys() == bundles.keys() and "payload/inputs/system" not in actual,
                "恢复输入不符")
        for digest in meta["bundle_sha256"].values():
            pin(digest)
    return stage


def accept(job, job_sha, archive, archive_sha, runtime_sha, output):
    stage = check(job, job_sha)
    meta = result(stage, job_sha, archive_sha, runtime_sha)
    with new_output(output) as (_, dest):
        target = dest / f"{stage}.tar.gz"
        copy_archive(archive.absolute(), target)
        verify_archive(stage, target, archive_sha)
        (dest / RESULT).write_bytes(PLAN["encode"](meta))
        return PLAN["digest"](meta)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--distro", choices=(DISTRO, "ubuntu-24.04"), default=DISTRO)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("baseline", "core", "check", "accept"):
        sub = actions.add_parser(action, allow_abbrev=False)
        if action != "check":
            sub.add_argument("--output", type=Path, required=True)
        if action == "core":
            sub.add_argument("--baseline", type=Path, required=True)
            sub.add_argument("--bundle-source", type=Path, required=True, help="独立取得且已签核的两份 bundle 所在目录")
            for key in ("baseline", "zinit", "p10k"):
                sub.add_argument(f"--{key}-sha256", required=True)
        if action in ("check", "accept"):
            sub.add_argument("--job", type=Path, required=True)
            sub.add_argument("--job-sha256", required=True)
        if action == "accept":
            sub.add_argument("--archive", type=Path, required=True)
            sub.add_argument("--archive-sha256", required=True)
            sub.add_argument("--runtime-sha256", required=True)
    args = parser.parse_args(argv)
    require(args.distro == DISTRO, "Ubuntu 仅限 KVM 临时试构建，不接受正式工作包或结果")
    PLAN["ordinary_user"]()
    if args.action == "check":
        print("已核对工作包：", check(args.job, args.job_sha256))
    elif args.action == "accept":
        print("候选清单 SHA-256：", accept(args.job, args.job_sha256, args.archive, args.archive_sha256,
                                       args.runtime_sha256, args.output))
    else:
        kwargs = {}
        if args.action == "core":
            PLAN["source_hashes"](BACKEND + APP + PLAN["CORE"])
            commits = runpy.run_path(str(ROOT / "lib/app_inputs.py"))["app"].COMMITS
            pins = {f"apps/{commits[key]}.bundle": pin(getattr(args, key + "_sha256")) for key in ("zinit", "p10k")}
            kwargs = dict(baseline=args.baseline, baseline_sha=args.baseline_sha256, pins=pins,
                          bundle_source=args.bundle_source)
        print("工作包 SHA-256（未构建）：", prepare(args.action, args.output, **kwargs))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError, EOFError, subprocess.SubprocessError) as exc:
        sys.exit(f"mkosi 离线工程拒绝：{exc}")
