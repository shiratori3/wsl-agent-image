"""公开瘦种子单层契约。维护者在可信源码中登记，不从仓库服务或试构建推断。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import signal


LIB = Path(__file__).resolve().parent
OCI = runpy.run_path(str(LIB / "seed_oci.py"))
RELEASE = runpy.run_path(str(LIB / "public_release.py"))
BUILD = runpy.run_path(str(LIB / "mkosi_build.py"))
WIRE = runpy.run_path(str(LIB / "public_seed_registry.py"))
PLAN = BUILD["PLAN"]
DISTRO = "debian-13"
PACKAGE = "shiratori3/wsl-agent-image-core-public"
SOURCE = "shiratori3/wsl-agent-image"
PROJECTION = runpy.run_path(str(LIB / "public_projection.py"))
NAME = "debian13-public-seed.tar.gz"
TYPE = "application/vnd.wsl-agent.public-seed.v2"
HISTORICAL_RELEASE = "8a0934719b9bd641923fa6e2d3c7db2dd52cfc0eb07109d3d3bd8edf9a154fbf"
REVIEWS = {HISTORICAL_RELEASE: LIB.parent / "docs/maintainers/audit/debian-core-b86471a.json"}

# 单人维护者复算正式结果、投影配方、分发材料及发布回读后登记。
# 外部摘要只选择已登记记录；不能通过参数、环境变量或从待下载清单自行批准。
APPROVED_RELEASES = ({
    "format": "wsl-agent-public-seed-release-v2",
    "source": "shiratori3/wsl-agent-image",
    "package": "shiratori3/wsl-agent-image-core-public",
    "revision": "b86471acf4c56ba95e8667a50e2bef62ded7a99b",
    "result": {
        "format": "wsl-agent-docker-core-v1",
        "backend": "docker-locked",
        "stage": "core",
        "distro": "debian-13",
        "recipe": "da1c92067ce95be5791f333fe585ba4ecec5fe7bb57da54f73753d5dae523ecc",
        "system_lock_sha256": "4ec0643d64320495966476bf0d92d09d1f20fe18fceb76eda5004753f742c3c0",
        "archive_sha256": "babcf477ba13417219d0a55a02eaee0728ef809c9f88ae53f486fb1ebd0580af",
    },
    "size": 337164131,
    "digest": "sha256:005cba278ba387197d4b4bed42e9dde673685327628334547273d6ed495e6563",
    "seed_sha256": "2f3ab01d33de5aa26c35b30d81b269b089a3a41dc89bae85409d4cf7130deab8",
    "review_sha256": "6127dd6306c396868827a6b4de57b36b3adddf2b37c60d1d097cac6e0a8c2c57",
},)


def manifest(revision, result, size, seed_sha256):
    """生成时必须按当前源码复算正式结果和投影配方。"""
    if not isinstance(result, dict) or PROJECTION["NAME"] != NAME:
        raise ValueError("无效的 Core 结果")
    if result.get("format") == "wsl-agent-mkosi-result-v1":
        backend = "mkosi-v26"
        formal = BUILD["result"]("core", result.get("job_sha256"), result.get("archive_sha256"),
                                 result.get("runtime_sha256"))
    elif result.get("format") == "wsl-agent-docker-core-v1":
        backend = "docker-locked"
        formal = PROJECTION["docker_result"](result.get("archive_sha256"))
    else:
        raise ValueError("未知的 Core 结果格式")
    if result != formal:
        raise ValueError("只接受匹配本地配方的正式 Debian Core 结果")
    return _encode_manifest(revision, formal, size, seed_sha256, backend, PROJECTION["recipe"](backend))


def _encode_manifest(revision, formal, size, seed_sha256, backend, projection):
    if type(size) is not int or not 0 < size <= OCI["LIMITS"][2]:
        raise ValueError("公开 Core 大小异常")
    if formal["distro"] != DISTRO or seed_sha256 == formal["archive_sha256"]:
        raise ValueError("只接受匹配本地配方的正式 Debian Core 结果")
    doc = {
        "schemaVersion": 2, "mediaType": OCI["MANIFEST"], "artifactType": TYPE,
        "config": OCI["descriptor"]("application/vnd.oci.empty.v1+json", OCI["sha"](b"{}"), 2),
        "layers": [OCI["descriptor"](TYPE + ".tar+gzip", seed_sha256, size, NAME)],
        "annotations": {
            "io.wsl-agent.source": SOURCE, "io.wsl-agent.package": PACKAGE,
            "io.wsl-agent.target": DISTRO + "/amd64/public-seed",
            "io.wsl-agent.backend": backend,
            "io.wsl-agent.recipe": formal["recipe"],
            "io.wsl-agent.projection": projection,
            "io.wsl-agent.result": PLAN["digest"](formal),
            "org.opencontainers.image.revision": OCI["require_hash"](revision, 40),
        },
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")


def _backend(result):
    """消费时只核对签核结果的结构，不把当前检出当作当年的构建输入。"""
    if not isinstance(result, dict) or result.get("stage") != "core" or result.get("distro") != DISTRO:
        raise ValueError("签核结果不是 Debian Core")
    fields = {"format", "stage", "distro", "recipe", "archive_sha256"}
    if result.get("format") == "wsl-agent-docker-core-v1" and result.get("backend") == "docker-locked":
        backend = "docker-locked"
        fields.update(("backend", "system_lock_sha256"))
    elif result.get("format") == "wsl-agent-mkosi-result-v1":
        backend = "mkosi-v26"
        fields.update(("job_sha256", "runtime_sha256"))
    else:
        raise ValueError("签核结果后端不符")
    if set(result) != fields:
        raise ValueError("签核结果字段不符")
    for key in fields - {"format", "stage", "distro", "backend"}:
        OCI["require_hash"](result[key])
    return backend


def approved(release_sha):
    OCI["require_hash"](release_sha)
    matches = [r for r in APPROVED_RELEASES if PLAN["digest"](r) == release_sha]
    if len(matches) != 1:
        raise ValueError("未登记唯一的公开签核记录")
    record = matches[0]
    if (set(record) != {"format", "source", "package", "revision", "result", "size", "digest",
                        "seed_sha256", "review_sha256"}
            or record["format"] != "wsl-agent-public-seed-release-v2"
            or record["source"] != SOURCE or record["package"] != PACKAGE or WIRE["PACKAGE"] != PACKAGE):
        raise ValueError("公开签核记录身份不符")
    backend = _backend(record["result"])
    review = RELEASE["review"](REVIEWS.get(release_sha), record, OCI)
    raw = _encode_manifest(record["revision"], record["result"], record["size"],
                           record["seed_sha256"], backend, OCI["require_hash"](review.get("projection_sha256")))
    return RELEASE["verify_manifest"](raw, record, review, OCI)


@contextmanager
def _termination_guard():
    def terminate(signum, frame):
        # 首次终止让暂存上下文清理，后续同类信号不再打断清理。
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise InterruptedError("公开 Core 拉取已中止")

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def fetch(release_sha, out):
    record, expected = approved(release_sha)
    digest, size = record["digest"], record["size"]
    seed_sha = record["seed_sha256"]
    if not out.is_absolute() or ".." in out.parts or OCI["private_parent"](out).stat().st_mode & 0o7777 != 0o700:
        raise ValueError("需要绝对路径和 0700 私有父目录")
    # 复用按目录句柄锚定的暂存与不覆盖发布，不复用私有包的认证或三层解析。
    with _termination_guard(), OCI["staging"](out) as directory:
        client = WIRE["PublicRegistry"]()
        if client.manifest(digest) != expected:
            raise ValueError("不是已核准的规范单层清单")
        path = directory / NAME
        client.download("sha256:" + seed_sha, size, path)
        if os.listdir(directory) != [NAME]:
            raise ValueError("暂存目录含额外文件")
        core = directory.resolve(strict=True) / NAME
        if (OCI["check_file"](core, OCI["LIMITS"][2]) != size
                or core.stat().st_uid != os.getuid() or core.stat().st_mode & 0o7777 != 0o600):
            raise ValueError("Core 暂存文件异常")
        PROJECTION["verify"](core, seed_sha, seed_input=True)
    return seed_sha
