"""仅由受保护的 KVM 预检在临时 Runner 上调用。只验收并销毁基线，不登记为可复用种子。"""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import resource
import runpy
import shutil
import subprocess


LIB = Path(__file__).resolve().parent
PILOT = runpy.run_path(str(LIB / "mkosi_pilot.py"))
BUILD = PILOT["BUILD"]
INPUTS = runpy.run_path(str(LIB / "native_inputs.py"))
MATERIALS = runpy.run_path(str(LIB / "kvm_materials.py"))
KERNEL = "6.12.117+deb13-amd64"
SIZE = PILOT["RETURN_SIZE"]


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
    require(urls.keys() == inventory.keys() and len(urls) == 264)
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


def media(work, fetch, job_sha):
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
    locked_inputs(cache, fetch)
    job = tree / "job"
    plan = BUILD["PLAN"]
    previous = plan["CACHE"]
    try:
        plan["CACHE"] = cache
        require(BUILD["prepare"]("baseline", job) == job_sha and BUILD["check"](job, job_sha) == "baseline")
    finally:
        plan["CACHE"] = previous
    shutil.copyfile(LIB / "kvm-live-guest.sh", tree / "guest.sh")
    (tree / "guest.sh").chmod(0o755)
    PILOT["media"](tree, work / "input.raw")
    (work / "input.raw").chmod(0o444)
    subprocess.run(("/usr/sbin/e2fsck", "-fn", work / "input.raw"), env={"PATH": "/usr/sbin:/usr/bin"},
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=90, check=True)
    print(f"KVM_LIVE job_sha256={job_sha} mkosi_tree={PILOT['RUNTIME_TREE']}", flush=True)


def audit(work, size, digest):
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
    # 仅作非特权只读检验。归档不解包、不执行；客体的自报摘要不作为下一阶段的批准。
    resource.setrlimit(resource.RLIMIT_AS, (3 << 30, 3 << 30))
    BUILD["verify_archive"]("baseline", archive, digest)
    print("KVM_LIVE archive=verified approved=0 publish=0", flush=True)


def baseline(work, fetch, source, launch, job_sha):
    BUILD["pin"](job_sha)
    require(os.geteuid() != 0 and shutil.disk_usage(work).free >= 14 << 30 and len(os.sched_getaffinity(0)) >= 4)
    mem = next(line for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith("MemAvailable:"))
    require(int(mem.split()[1]) >= 13 << 20)
    rom = work / "tools/usr/share/seabios/vgabios-stdvga.bin"
    require(rom.resolve(strict=True).is_relative_to(work / "tools") and rom.is_file())
    media(work, fetch, job_sha)
    immutable = ("kernel", "initrd", "live.iso", "input.raw")
    hashes = {name: file_sha(work / name) for name in immutable}
    require(hashes["live.iso"] == MATERIALS["ISO_SHA256"])
    print(f"KVM_LIVE iso={hashes['live.iso']} input={hashes['input.raw']}", flush=True)
    with (work / "return.raw").open("x+b") as output:
        os.fchmod(output.fileno(), 0o600)
        output.truncate(SIZE)
        work.chmod(0o711)
        try:
            status, code = launch(source, qemu_dir=work, output=output)
        finally:
            work.chmod(0o700)
    print(f"KVM_LIVE runner_rc={code} {status}", flush=True)
    require(hashes == {name: file_sha(work / name) for name in immutable})
    print("KVM_LIVE readonly=verified", flush=True)
    if code:
        return 1
    print("KVM_LIVE qemu_rc=0 kvm=enabled shutdown=guest-shutdown", flush=True)
    _, _, _, size, digest = status.split()
    audit(work, int(size), digest)
    return 0
