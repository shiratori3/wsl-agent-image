"""公开瘦种子单层契约。维护者在可信源码中登记，不从仓库服务或试构建推断。"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import signal


LIB = Path(__file__).resolve().parent
OCI = runpy.run_path(str(LIB / "seed_oci.py"))
BUILD = runpy.run_path(str(LIB / "mkosi_build.py"))
WIRE = runpy.run_path(str(LIB / "public_seed_registry.py"))
PLAN = BUILD["PLAN"]
DISTRO = "debian-13"
PACKAGE = "shiratori3/wsl-agent-image-core-public"
SOURCE = "shiratori3/wsl-agent-image"
PROJECTION = runpy.run_path(str(LIB / "public_projection.py"))
NAME = PROJECTION["NAME"]
TYPE = "application/vnd.wsl-agent.public-seed.v2"

# 单人维护者复算正式结果、投影配方、分发材料及发布回读后登记。
# 外部摘要只选择已登记记录；不能通过参数、环境变量或从待下载清单自行批准。
APPROVED_RELEASES = ()


def manifest(revision, result, size, seed_sha256):
    """用可信记录重建唯一允许的清单，绝不采用远端的路径、角色或 URL。"""
    if type(size) is not int or not 0 < size <= OCI["LIMITS"][2]:
        raise ValueError("公开 Core 大小异常")
    if not isinstance(result, dict):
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
    if result != formal or formal["distro"] != DISTRO or seed_sha256 == formal["archive_sha256"]:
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
            "io.wsl-agent.projection": PROJECTION["recipe"](backend),
            "io.wsl-agent.result": PLAN["digest"](formal),
            "org.opencontainers.image.revision": OCI["require_hash"](revision, 40),
        },
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")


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
    OCI["require_hash"](record["review_sha256"])
    raw = manifest(record["revision"], record["result"], record["size"], record["seed_sha256"])
    if OCI["sha"](raw) != OCI["require_digest"](record["digest"]):
        raise ValueError("签核记录与单层清单摘要不符")
    return record, raw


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
        PROJECTION["verify"](core, seed_sha)
    return seed_sha
