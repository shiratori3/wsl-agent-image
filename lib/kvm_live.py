"""仅供受保护的临时 Runner：基线或双客体试构建，绝不登记为可复用种子。"""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile


LIB = Path(__file__).resolve().parent
PILOT = runpy.run_path(str(LIB / "mkosi_pilot.py"))
BUILD = PILOT["BUILD"]
INPUTS = runpy.run_path(str(LIB / "native_inputs.py"))
MATERIALS = runpy.run_path(str(LIB / "kvm_materials.py"))
KERNEL = "6.12.117+deb13-amd64"
SIZE = PILOT["RETURN_SIZE"]
CORE_MEDIA = 2 << 30
BOOT = ("kernel", "initrd", "live.iso")
DEBIAN, NOBLE = BUILD["DISTRO"], BUILD["NOBLE"]


def require(ok):
    if not ok:
        raise ValueError


def file_sha(path):
    return BUILD["file_sha"](path)


def locked_inputs(cache, fetch):
    inventory = INPUTS["inventory"]("baseline")
    base = INPUTS["BASE"]
    spec = runpy.run_path(str(LIB / "targets.py"))["target"]("debian-13")
    urls = {base: spec["base_url"] + base, "system/docker.asc": "https://download.docker.com/linux/debian/gpg"}
    for line in (LIB / "system.lock").read_text().splitlines():
        _, _, _, _, digest, url = line.split()
        if digest != "-":
            urls["system/" + digest + ".deb"] = url
    # 锁内 124 件 deb，另有 WSL 原件和 Docker APT 公钥。
    require(urls.keys() == inventory.keys() and len(urls) == 126)
    (cache / "system").mkdir(mode=0o700)

    def obtain(name):
        dest = cache / name
        fetch(urls[name], dest, 256 << 20)
        require(file_sha(dest) == inventory[name])
        return dest.stat().st_size

    with ThreadPoolExecutor(max_workers=4) as pool:
        size = sum(pool.map(obtain, urls))
    require(size <= BUILD["PLAN"]["MAX_BYTES"])
    print(f"KVM_LIVE inputs={len(urls)} bytes={size}", flush=True)


def boot_files(work, iso):
    # 从验签的只读 ISO 只取两段固定路径的字节，不挂载、不采用链接或包内路径写文件。
    for item, name in (("vmlinuz", "kernel"), ("initrd.img", "initrd")):
        path = work / name
        with path.open("xb") as dest:
            subprocess.run(("/usr/bin/7z", "x", "-tIso", "-so", iso, f"live/{item}-{KERNEL}"),
                           env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, cwd=work,
                           stdin=subprocess.DEVNULL, stdout=dest, stderr=subprocess.DEVNULL,
                           check=True, timeout=90)
        require(1 << 20 < path.stat().st_size < 512 << 20)
        path.chmod(0o444)
    iso.rename(work / "live.iso")
    (work / "live.iso").chmod(0o444)


def media(work, fetch, job_sha, distro):
    require(distro in (DEBIAN, NOBLE))
    materials = work / "materials"
    materials.mkdir(mode=0o700)
    developer = work / "developer"
    developer.mkdir(mode=0o700)
    MATERIALS["verify_tag"](developer, fetch)
    iso, orig = MATERIALS["prepare"](materials, fetch)
    print("KVM_LIVE verify=runtime_tree", flush=True)
    tree = work / "tree"
    tree.mkdir(mode=0o700)
    PILOT["runtime_files"](orig, tree / "tools")
    print("KVM_LIVE verify=kernel", flush=True)
    boot_files(work, iso)
    print("KVM_LIVE verify=inputs", flush=True)
    # 私有缓存随本轮临时目录销毁，不复用开发机或历史候选。
    cache = work / "cache"
    cache.mkdir(mode=0o700)
    job = tree / "job"
    if distro == NOBLE:
        runpy.run_path(str(LIB / "kvm_noble.py"))["locked_inputs"](cache, fetch)
        # prepare_noble 已从封印快照生成工作包并完整回读；摘要仍由独立输入给定。
        require(BUILD["prepare_noble"](job, cache) == job_sha)
        seal_media(work, CORE_MEDIA)
    else:
        locked_inputs(cache, fetch)
        plan = BUILD["PLAN"]
        previous = plan["CACHE"]
        try:
            plan["CACHE"] = cache
            require(BUILD["prepare"]("baseline", job) == job_sha and BUILD["check"](job, job_sha) == "baseline")
        finally:
            plan["CACHE"] = previous
        seal_media(work, PILOT["MEDIA_SIZE"])
    print(f"KVM_LIVE job_sha256={job_sha} mkosi_tree={PILOT['RUNTIME_TREE']}", flush=True)


def seal_media(work, size):
    tree = work / "tree"
    shutil.copyfile(LIB / "kvm-live-guest.sh", tree / "guest.sh")
    (tree / "guest.sh").chmod(0o755)
    PILOT["media"](tree, work / "input.raw", size=size)
    (work / "input.raw").chmod(0o444)
    subprocess.run(("/usr/sbin/e2fsck", "-fn", work / "input.raw"), env={"PATH": "/usr/sbin:/usr/bin"},
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=90, check=True)


def audit_location(exc):
    # 只回传仓库内固定校验器的行号及排除规则序号。严禁转发异常文本、归档路径或成员内容。
    modules = {LIB / "mkosi_build.py": "build", LIB / "baseline.py": "base",
               LIB.parent / "image.py": "image", LIB / "base_audit.py": "packages",
               LIB / "kvm_noble_audit.py": "noble"}
    location = "other_0"
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        code = frame.f_code
        name = modules.get(Path(code.co_filename))
        if name and code.co_name not in ("check", "require"):
            location = f"{name}_{tb.tb_lineno}"
            if name == "image" and code.co_name == "verify_image":
                rules = frame.f_globals["EXCLUDES"]
                pattern = frame.f_locals.get("pattern")
                if pattern in rules and exc.args == (f"归档包含未清理的 {pattern} 内容",):
                    location += f"_rule{rules.index(pattern)}"
                elif exc.args == ("缺少镜像必要配置",):
                    configs = sorted(frame.f_locals["configs"])
                    missing = [i for i, key in enumerate(configs) if key not in frame.f_locals["texts"]]
                    if missing:
                        location += f"_missing{missing[0]}"
        tb = tb.tb_next
    return location


def audit(work, size, digest, stage="baseline", distro=DEBIAN):
    require(stage in ("baseline", "core") and distro in (DEBIAN, NOBLE))
    BUILD["pin"](digest)
    require(0 < size < SIZE)
    raw = work / "return.raw"
    require(BUILD["ordinary"](raw).st_size == SIZE)
    archive = work / "candidate.tar.gz"
    with raw.open("rb") as src, archive.open("xb") as dest:
        while size:
            data = src.read(min(1 << 20, size))
            require(data)
            dest.write(data)
            size -= len(data)
        PILOT["zero_tail"](src)
    archive.chmod(0o400)
    require(file_sha(archive) == digest)
    # 资源上限只作用于只读审计子进程，绝不能传给下一台 12 GiB 客体。
    print(f"KVM_LIVE audit={stage}", flush=True)
    with tempfile.TemporaryFile(dir=work) as report:
        rc = subprocess.run(("/usr/bin/prlimit", "--as=3221225472", "--cpu=240", "--core=0", "--fsize=512", "--",
                             "/usr/bin/python3", "-IBS", LIB / "kvm_live.py", "--audit", distro, stage, digest),
                            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}, cwd=work,
                            stdin=subprocess.DEVNULL, stdout=report, stderr=subprocess.DEVNULL,
                            timeout=300).returncode
        report.seek(0)
        location = report.read(128)
    if rc and re.fullmatch(rb"(?:build|base|image|packages|noble|other)_[0-9]{1,5}(?:_(?:missing|rule)[0-9]{1,3})?\n", location):
        print("KVM_LIVE rejected=" + location.decode().strip(), flush=True)
    print(f"KVM_LIVE audit_rc={rc} stage={stage}", flush=True)
    require(rc == 0 and not location and file_sha(archive) == digest)
    print(f"KVM_LIVE archive=verified approved=0 publish=0 stage={stage}", flush=True)
    return archive


def capacity(work):
    require(os.geteuid() != 0 and shutil.disk_usage(work).free >= 14 << 30 and len(os.sched_getaffinity(0)) >= 4)
    mem = next(line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
    require(int(mem.split()[1]) >= 13 << 20)
    rom = work / "tools/usr/share/seabios/vgabios-stdvga.bin"
    require(rom.resolve(strict=True).is_relative_to(work / "tools") and rom.is_file())


def run_vm(work, source, launch, stage, distro):
    require(stage in ("baseline", "core") and distro in (DEBIAN, NOBLE))
    capacity(work)
    immutable = (*BOOT, "input.raw")
    hashes = {name: file_sha(work / name) for name in immutable}
    require(hashes["live.iso"] == MATERIALS["ISO_SHA256"])
    print(f"KVM_LIVE stage={stage} iso={hashes['live.iso']} input={hashes['input.raw']}", flush=True)
    with (work / "return.raw").open("x+b") as output:
        os.fchmod(output.fileno(), 0o600)
        output.truncate(SIZE)
        work.chmod(0o711)
        try:
            status, code = launch(source, qemu_dir=work, output=output, stage=stage)
        finally:
            work.chmod(0o700)
    print(f"KVM_LIVE runner_rc={code} {status}", flush=True)
    require(hashes == {name: file_sha(work / name) for name in immutable})
    print("KVM_LIVE readonly=verified", flush=True)
    require(code == 0 and re.fullmatch(rf"KVM_LIVE OK {stage} [1-9][0-9]{{0,9}} [0-9a-f]{{64}}", status))
    print(f"KVM_LIVE qemu_rc=0 kvm=enabled shutdown=guest-shutdown stage={stage}", flush=True)
    _, _, _, size, digest = status.split()
    archive = audit(work, int(size), digest, stage, distro)
    return archive, digest


def core_sources(work, fetch, expected):
    git = runpy.run_path(str(LIB / "kvm_git.py"))
    core = runpy.run_path(str(LIB / "kvm_core.py"))
    scratch, bundles, cache = (work / name for name in ("git", "bundles", "core-cache"))
    scratch.mkdir(mode=0o700)
    cache.mkdir(mode=0o700)
    print("KVM_CORE verify=git", flush=True)
    pins = git["prepare"](scratch, fetch, bundles, expected)
    for role, spec in git["AUDIT"]["UPSTREAM"].items():
        name = spec["commit"] + ".bundle"
        require(file_sha(bundles / name) == pins["apps/" + name] == expected[role])
        print(f"KVM_CORE git={role} signed=1 complete=1 sha256={expected[role]}", flush=True)
    print("KVM_CORE verify=inputs", flush=True)
    core["locked_inputs"](cache, fetch)
    print(f"KVM_CORE inputs={core['CORE_INPUT_COUNT']} verified=1", flush=True)
    # 仅供 B 的 Live 环境运行测试，绝不加入工作包或 Core 归档。
    runpy.run_path(str(LIB / "kvm_browser.py"))["prepare"](work / "browser", fetch)
    print("KVM_CORE test_wheels=4 verified=1", flush=True)
    return cache, bundles, pins


def verify_base_disk(work, digest):
    # 回读的是宿主刚创建的只读输入盘，不解析客体的可写盘，也不挂载文件系统。
    with tempfile.TemporaryFile(dir=work) as copy:
        subprocess.run(("/usr/bin/prlimit", f"--fsize={SIZE}", "--core=0", "--",
                        "/usr/sbin/debugfs", "-R", "cat /job/base.tar.gz", work / "input.raw"),
                       cwd=work, env={"PATH": "/usr/sbin:/usr/bin", "LC_ALL": "C"},
                       stdin=subprocess.DEVNULL, stdout=copy, stderr=subprocess.DEVNULL, timeout=120, check=True)
        copy.seek(0)
        require(hashlib.file_digest(copy, "sha256").hexdigest() == digest)


def handoff(work, archive, digest, sources, distro):
    require(archive == work / "candidate.tar.gz" and file_sha(archive) == digest)
    # 不复用客体可写盘、进程、工作树或内存。仅复制已核验的启动文件和 A 的归档原字节。
    b = work / "second"
    b.mkdir(mode=0o700)
    for name in BOOT:
        shutil.copy(work / name, b / name)
        require(file_sha(b / name) == file_sha(work / name))
    shutil.copytree(work / "tools", b / "tools", symlinks=True)
    tree = b / "tree"
    tree.mkdir(mode=0o700)
    shutil.copytree(work / "tree/tools", tree / "tools")
    (work / "browser").rename(tree / "browser")
    core = runpy.run_path(str(LIB / "kvm_core.py"))
    print("KVM_CORE prepare=restore", flush=True)
    job = tree / "job"
    # 仅在单线程制备期间丢弃下游打包工具的非协议输出，包括继承的 Git 诊断。
    with os.fdopen(os.dup(1), "wb") as out, os.fdopen(os.dup(2), "wb") as err, open(os.devnull, "wb") as null:
        try:
            os.dup2(null.fileno(), 1)
            os.dup2(null.fileno(), 2)
            job_sha = core["prepare"](job, archive, digest, *sources, distro=distro)
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            finally:
                os.dup2(out.fileno(), 1)
                os.dup2(err.fileno(), 2)
    require(file_sha(job / "base.tar.gz") == digest == file_sha(archive))
    print("KVM_CORE verify=media", flush=True)
    seal_media(b, CORE_MEDIA)
    verify_base_disk(b, digest)
    print(f"KVM_CORE base_sha256={digest} trial_job_sha256={job_sha} approved=0 publish=0", flush=True)
    return b


def baseline(work, fetch, source, launch, job_sha, expected=None, *, distro=DEBIAN):
    BUILD["pin"](job_sha)
    require(distro == DEBIAN or (distro == NOBLE and expected is not None))
    print(f"KVM_LIVE distro={distro} approved=0 publish=0", flush=True)
    capacity(work)
    sources = core_sources(work, fetch, expected) if expected is not None else None
    media(work, fetch, job_sha, distro)
    archive, digest = run_vm(work, source, launch, "baseline", distro)
    if sources is not None:
        b = handoff(work, archive, digest, sources, distro)
        run_vm(b, source, launch, "core", distro)
        require(file_sha(archive) == digest)
        print("KVM_CORE lightpanda_version=1.0.11 guest_smoke=ok archive_hashes=3 chromium=absent", flush=True)
        print("KVM_CORE loopback=only playwright=1.61.0 connect_over_cdp=ok dom=ok js=ok cdp_runtime=ok", flush=True)
        print("KVM_CORE handoff=verified approved=0 publish=0", flush=True)
    return 0


if __name__ == "__main__":
    require(os.geteuid() != 0 and len(sys.argv) == 5 and sys.argv[1] == "--audit"
            and sys.argv[2] in (DEBIAN, NOBLE) and sys.argv[3] in ("baseline", "core"))
    try:
        BUILD["verify_archive"](sys.argv[3], Path.cwd() / "candidate.tar.gz", BUILD["pin"](sys.argv[4]), sys.argv[2])
    except Exception as exc:
        print(audit_location(exc), flush=True)
        sys.exit(1)
