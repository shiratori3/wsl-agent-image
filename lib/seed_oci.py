"""私有种子 OCI 契约：只搬运原始文件，不解释镜像层或展开 RootFS。"""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import subprocess
import tempfile


LIB = Path(__file__).resolve().parent
BASE = runpy.run_path(str(LIB / "baseline.py"))
BACKEND = runpy.run_path(str(LIB / "archive_backend.py"))
SOURCE = "shiratori3/wsl-agent-image"
PACKAGE = SOURCE + "-seeds"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
PREFIX = "application/vnd.wsl-agent."
EMPTY = b"{}"
LIMITS = (65536, 2 << 30, 2 << 30)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require_hash(value, length=64):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{%d}" % length, value):
        raise ValueError("需要独立可信的小写十六进制摘要或提交号")
    return value


def require_digest(value):
    if not isinstance(value, str) or not re.fullmatch("sha256:[0-9a-f]{64}", value):
        raise ValueError("只接受固定的 OCI sha256 摘要，不接受标签")
    return value[7:]


def core_name(distro):
    return Path(BASE["TARGETS"]["target"](distro)["archive"]).name


@dataclass(frozen=True)
class CoreReceipt:
    """从独立签核记录输入；工作流六字段回执没有单列系统归档摘要。"""

    publisher: str
    recipe: str
    core_sha: str
    system_sha: str | None = None

    def __post_init__(self):
        require_hash(self.recipe)
        require_hash(self.core_sha)
        if self.publisher == "local":
            require_hash(self.system_sha)
        elif self.publisher != "workflow" or self.system_sha is not None:
            raise ValueError("私有 Core 来源或回执字段不符")


def recipe(distro):
    # 与现有基线核验共用唯一的配方定义。只抹去每次生成才知道的归档摘要。
    return sha(BASE["manifest"](distro, "0" * 64))


def descriptor(kind, digest, size, name=None):
    item = {"mediaType": kind, "digest": "sha256:" + require_hash(digest), "size": size}
    if name is not None:
        item["annotations"] = {"org.opencontainers.image.title": name}
    return item


def encode(distro, revision, hashes, sizes, *, local=False):
    _, system_sha, _ = hashes
    expected = BASE["manifest"](distro, require_hash(system_sha))
    if sha(expected) != hashes[0] or len(expected) != sizes[0]:
        raise ValueError("基线清单与锁、配方或系统归档摘要不匹配")
    return _canonical(distro, revision, hashes, sizes, local, recipe(distro))


def _canonical(distro, revision, hashes, sizes, local, recipe_sha):
    names = ("baseline.json", "system.tar.gz", core_name(distro))
    kinds = ("baseline.v1+json", "system.v1.tar+gzip", "core.v1.tar+gzip")
    layers = []
    for name, kind, digest, size, limit in zip(names, kinds, hashes, sizes, LIMITS, strict=True):
        if type(size) is not int or not 0 < size <= limit:
            raise ValueError("种子文件大小异常")
        layers.append(descriptor(PREFIX + kind, digest, size, name))
    doc = {
        "schemaVersion": 2, "mediaType": MANIFEST, "artifactType": PREFIX + "seed.v1",
        "config": descriptor("application/vnd.oci.empty.v1+json", sha(EMPTY), len(EMPTY)),
        "layers": layers,
        # 不用 GHCR 的自动关联标签；包访问控制独立配置，不继承公开仓库权限。
        "annotations": {
            "io.wsl-agent.source": SOURCE, "io.wsl-agent.package": PACKAGE,
            "io.wsl-agent.target": distro + "/amd64/core", "io.wsl-agent.recipe": recipe_sha,
            "org.opencontainers.image.revision": require_hash(revision, 40),
        },
    }
    if local:
        doc["annotations"]["io.wsl-agent.publisher"] = "local"
    else:
        doc["annotations"]["io.wsl-agent.workflow"] = ".github/workflows/seed.yml@refs/heads/main"
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def decode(raw, distro, revision, digest, baseline_sha, *, receipt=None):
    if len(raw) > 65536 or sha(raw) != require_digest(digest):
        raise ValueError("OCI 清单过大或摘要不符")
    try:
        doc = json.loads(raw)
        layers = doc["layers"]
        if not isinstance(layers, list) or len(layers) != 3:
            raise ValueError("只接受三件套种子")
        hashes = [require_digest(item["digest"]) for item in layers]
        sizes = [item["size"] for item in layers]
        if receipt is None:
            # CI 复用基线仍须来自指定工作流且匹配当前配方。
            canonical = encode(distro, revision, hashes, sizes)
        else:
            # 独立清单摘要已绑定各层长度与摘要，不用当前源码重建旧基线。
            if hashes[2] != receipt.core_sha or (receipt.system_sha and hashes[1] != receipt.system_sha):
                raise ValueError("Core 或系统归档独立摘要不符")
            canonical = _canonical(distro, revision, hashes, sizes, receipt.publisher == "local", receipt.recipe)
    except (TypeError, KeyError, RecursionError) as exc:
        raise ValueError("无效的 OCI 种子结构") from exc
    # 字节级比对同时拒绝重复键、路径/角色替换、外置 URL、未知字段和跨来源重放。
    if raw != canonical or hashes[0] != require_hash(baseline_sha):
        raise ValueError("OCI 来源、目标、配方或基线摘要不符")
    return layers


def check_file(path, limit):
    info = path.lstat()
    if (path.absolute() != path.resolve(strict=True) or not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1 or not 0 < info.st_size <= limit):
        raise ValueError("种子必须是大小受限、路径无链接的独立普通文件")
    return info.st_size


def verify_core(distro, core_file, core_sha, *, seed_input=False):
    if core_file.name != core_name(distro):
        raise ValueError("Core 原名与目标不符")
    check_file(core_file, LIMITS[2])
    with core_file.open("rb") as stream:
        if BASE["file_sha"](stream) != require_hash(core_sha):
            raise ValueError("Core 文件摘要不符")
    image = runpy.run_path(str(LIB.parent / "image.py"), init_globals={"DISTRO": distro, "PROFILE": "core"})
    image["verify_image"](core_file, locked=True, seed_input=seed_input)


def private_parent(out):
    parent = BACKEND["directory"](out.parent)
    info = parent.stat()
    if (info.st_uid != os.getuid() or info.st_mode & 0o077 or out.name in ("", ".", "..")
            or os.path.lexists(out)):
        raise ValueError("输出须不存在，父目录须本人所有且仅本人可访问")
    return parent


@contextmanager
def staging(out):
    parent = private_parent(out)
    fd = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        # 整个下载、发布和异常清理期间锚定同一个目录，即使上级被改名也不追随替换路径。
        anchor = Path(f"/proc/self/fd/{fd}")
        if not private_parent(out).samefile(anchor):
            raise ValueError("输出父目录发生变化")
        with tempfile.TemporaryDirectory(prefix=".seed-", dir=anchor) as tmp:
            directory = Path(tmp) / "verified"
            directory.mkdir(mode=0o700)
            yield directory
            if not private_parent(out).samefile(anchor):
                raise ValueError("输出父目录发生变化")
            subprocess.run(["/usr/bin/mv", "-nT", "--", str(directory), str(anchor / out.name)], check=True,
                           pass_fds=(fd,), env={"PATH": "/usr/bin:/bin"})
            if directory.exists():
                raise ValueError("输出目录已被占用")
    finally:
        os.close(fd)


def fetch(registry, distro, revision, digest, baseline_sha, out, *, receipt=None):
    require_digest(digest)
    require_hash(revision, 40)
    require_hash(baseline_sha)
    core = core_name(distro)
    with staging(out) as directory:
        registry.private()
        layers = decode(registry.manifest(digest), distro, revision, digest, baseline_sha, receipt=receipt)
        if receipt is None:
            for layer, name in zip(layers[:2], ("baseline.json", "system.tar.gz"), strict=True):
                registry.download(layer["digest"], layer["size"], directory / name)
            BASE["verify"](distro, directory.resolve(strict=True), baseline_sha)
        else:
            registry.download(layers[2]["digest"], layers[2]["size"], directory / core)
            path = directory.resolve(strict=True) / core
            if path.lstat().st_size != layers[2]["size"]:
                raise ValueError("Core 文件大小与清单不符")
            verify_core(distro, path, receipt.core_sha, seed_input=True)
        for path in directory.iterdir():
            path.chmod(0o600)


def fetch_baseline(registry, distro, revision, digest, baseline_sha, out):
    fetch(registry, distro, revision, digest, baseline_sha, out)


def publish(registry, distro, revision, baseline_dir, baseline_sha, core_file, core_sha, *, local_package_id=None):
    """默认沿用 CI 门禁和回执；本机上传必须额外绑定独立核准的包 ID。"""
    local = local_package_id is not None

    def check_package():
        private = registry.private()
        if local and (private is not True or type(registry.package_id) is not int
                      or registry.package_id != local_package_id):
            raise ValueError("私有包身份与核准记录不符")

    if local and (type(local_package_id) is not int or local_package_id <= 0):
        raise ValueError("需要有效的私有包 ID")
    require_hash(revision, 40)
    require_hash(baseline_sha)
    require_hash(core_sha)
    if core_file.name != core_name(distro):
        raise ValueError("不是目标 Core 归档")
    inputs = (baseline_dir / "baseline.json", baseline_dir / "system.tar.gz", core_file)
    sizes = [check_file(path, limit) for path, limit in zip(inputs, LIMITS, strict=True)]
    with tempfile.TemporaryDirectory(dir=baseline_dir.parent, prefix=".upload-") as tmp:
        work = Path(tmp)
        system = work / "system.tar.gz"
        BASE["verify"](distro, baseline_dir, baseline_sha, snapshot=system)
        meta = work / "baseline.json"
        BACKEND["snapshot"](inputs[0], baseline_sha, meta)
        seed = work / core_file.name
        BACKEND["snapshot"](core_file, core_sha, seed)
        verify_core(distro, seed, core_sha)
        hashes = (baseline_sha, json.loads(meta.read_bytes())["archive_sha256"], core_sha)
        raw = encode(distro, revision, hashes, sizes, local=local)
        config = work / "config"
        config.write_bytes(EMPTY)
        check_package()
        for path, item in zip((config, meta, system, seed), (sha(EMPTY), *hashes), strict=True):
            registry.upload("sha256:" + item, path.stat().st_size, path)
        digest = registry.publish(f"{distro}-{revision}-{sha(raw)[:16]}", raw)
        if require_digest(digest) != sha(raw) or registry.manifest(digest) != raw:
            raise ValueError("按摘要回读的 OCI 清单不匹配，禁止采信")
        check_package()
        record = dict(distro=distro, recipe=recipe(distro), revision=revision, digest=digest,
                      baseline_sha=baseline_sha, core_sha=core_sha)
        if local:
            record.update(publisher="local", package="ghcr.io/" + PACKAGE, package_id=local_package_id,
                          system_sha=hashes[1])
        return record
