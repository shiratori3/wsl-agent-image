"""Ubuntu 24.04 公开种子的独立单层契约；本阶段只做离线核验。"""

import gzip
import json
import os
from pathlib import Path
import runpy


LIB = Path(__file__).resolve().parent
OCI = runpy.run_path(str(LIB / "seed_oci.py"))
RELEASE = runpy.run_path(str(LIB / "public_release.py"))
PLAN = runpy.run_path(str(LIB / "native_plan.py"))
PROJECTION = runpy.run_path(str(LIB / "noble_public_projection.py"))
DISTRO = "ubuntu-24.04"
SLUG = "ubuntu2404-agent"
NAME = "ubuntu2404-public-seed.tar.gz"
SOURCE = "shiratori3/wsl-agent-image"
PACKAGE = "shiratori3/wsl-agent-image-ubuntu2404-core-public"
PULL_SCOPE = f"repository:{PACKAGE}:pull"
PUSH_SCOPE = f"repository:{PACKAGE}:pull,push"
TYPE = "application/vnd.wsl-agent.public-seed.v2"
APPROVED_RELEASES = ()
REVIEWS = {}


def manifest(revision, result, size, seed_sha256):
    """从本地 Docker 配方复算身份；不接受其他产品、后端或原始 Core。"""
    if (not isinstance(result, dict) or PROJECTION["NAME"] != NAME
            or result != PROJECTION["docker_result"](OCI["require_hash"](result.get("archive_sha256")))
            or result.get("backend") != "docker-locked"):
        raise ValueError("只接受匹配本地配方的 Ubuntu Docker Core 投影")
    return _encode_manifest(revision, result, size, seed_sha256, PROJECTION["recipe"](result["backend"]))


def _encode_manifest(revision, result, size, seed_sha256, projection):
    if type(size) is not int or not 0 < size <= OCI["LIMITS"][2]:
        raise ValueError("Ubuntu 公开种子大小异常")
    if (not isinstance(result, dict) or set(result) != {
            "format", "backend", "stage", "distro", "recipe", "archive_sha256", "system_lock_sha256"}
            or result["distro"] != DISTRO or result["backend"] != "docker-locked" or result["stage"] != "core"
            or result["format"] != "wsl-agent-docker-core-v1" or result["archive_sha256"] == seed_sha256):
        raise ValueError("只接受 Ubuntu Docker Core 投影")
    for key in ("recipe", "archive_sha256", "system_lock_sha256"):
        OCI["require_hash"](result[key])
    doc = {
        "schemaVersion": 2, "mediaType": OCI["MANIFEST"], "artifactType": TYPE,
        "config": OCI["descriptor"]("application/vnd.oci.empty.v1+json", OCI["sha"](b"{}"), 2),
        "layers": [OCI["descriptor"](TYPE + ".tar+gzip", seed_sha256, size, NAME)],
        "annotations": {
            "io.wsl-agent.source": SOURCE, "io.wsl-agent.package": PACKAGE,
            "io.wsl-agent.target": DISTRO + "/amd64/public-seed", "io.wsl-agent.slug": SLUG,
            "io.wsl-agent.backend": result["backend"], "io.wsl-agent.recipe": result["recipe"],
            "io.wsl-agent.projection": OCI["require_hash"](projection),
            "io.wsl-agent.result": PLAN["digest"](result),
            "org.opencontainers.image.revision": OCI["require_hash"](revision, 40),
        },
    }
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode("ascii")


def approved(release_sha):
    OCI["require_hash"](release_sha)
    matches = [r for r in APPROVED_RELEASES if PLAN["digest"](r) == release_sha]
    if len(matches) != 1:
        raise ValueError("未登记唯一的 Ubuntu 公开签核记录")
    record = matches[0]
    if (set(record) != {"format", "source", "package", "revision", "result", "size", "digest",
                        "seed_sha256", "review_sha256"}
            or record["format"] != "wsl-agent-public-seed-release-v2"
            or record["source"] != SOURCE or record["package"] != PACKAGE):
        raise ValueError("Ubuntu 公开签核记录身份不符")
    review = RELEASE["review"](REVIEWS.get(release_sha), record, OCI)
    raw = _encode_manifest(record["revision"], record["result"], record["size"], record["seed_sha256"],
                           review.get("projection_sha256"))
    return RELEASE["verify_manifest"](raw, record, review, OCI)


def fetch(release_sha, out):
    approved(release_sha)
    # 即使后续加入登记，也须单独审核并开放 Ubuntu 匿名传输。
    raise ValueError("尚未开放 Ubuntu 公开种子下载")


def dry_run(args):
    """只给出上传计划。没有凭据回调、注册表客户端或写入远端的路径。"""
    PLAN["ordinary_user"]()
    if (not args.dry_run or args.token_stdin or args.distro != DISTRO or args.seed.name != NAME
            or args.result is not None or args.result_sha256 is not None
            or type(args.chunk_mib) is not int or args.chunk_mib not in range(1, 5)
            or not 1 <= args.timeout <= 600 or not 0 <= args.retries <= 10):
        raise ValueError("Ubuntu 只支持锁定 Docker Core 的离线核验")
    result = PROJECTION["docker_result"](OCI["require_hash"](args.core_sha256))
    OCI["require_hash"](args.seed_sha256)
    OCI["require_hash"](args.revision, 40)
    tmp = LIB.parent / ".tmp"
    tmp.mkdir(mode=0o700, exist_ok=True)
    with PLAN["directory"](tmp), OCI["BACKEND"]["workspace"](tmp) as work:
        seed = work / NAME
        OCI["BACKEND"]["snapshot"](args.seed, args.seed_sha256, seed, local_public=True)
        seed.chmod(0o600)
        tree = runpy.run_path(str(LIB / "archive_tree.py"))
        with gzip.open(seed, "rb") as source, open(os.devnull, "wb") as discard:
            tree["_copy_seed"](source, discard, set())
        PROJECTION["verify"](seed, args.seed_sha256)
        size = seed.stat().st_size
        digest = "sha256:" + OCI["sha"](manifest(args.revision, result, size, args.seed_sha256))
        print(f"目标=ghcr.io/{PACKAGE} 拉取范围={PULL_SCOPE} 发布范围={PUSH_SCOPE} "
              f"分块={args.chunk_mib} MiB 唯一层=sha256:{args.seed_sha256} 字节={size} 预期清单={digest}")
        print("仅静态核验，未读取令牌、未联网、未上传。")
        return digest
