"""两产品共用的公开 v2 签核契约；不加载构建配方或传输客户端。"""

import hashlib
import json
from pathlib import Path
import runpy


LIB = Path(__file__).resolve().parent
# v2 投影要求两产品携带同一组上游原文。这里只对比契约，实际文件由归档验收。
NOTICES = {f"usr/share/doc/{package}/{name}": digest
           for package, (_, _, files) in runpy.run_path(str(LIB / "docker_notices.py"))["PINS"].items()
           for name, digest in files.items()}


def review(path, record, oci):
    if path is None:
        raise ValueError("未登记对应的公开审核文件")
    oci["check_file"](path, 256 * 1024)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != oci["require_hash"](record["review_sha256"]):
        raise ValueError("公开审核文件摘要不符")
    doc = json.loads(data)
    # 固定编码拒绝重复键；类型不同的值（如 true 与 1）不能互换。
    expected = {k: v for k, v in record.items() if k != "review_sha256"}
    if (not isinstance(doc, dict) or (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode() != data
            or json.dumps(doc.get("record"), sort_keys=True) != json.dumps(expected, sort_keys=True)
            or doc.get("docker_notices_sha256") != NOTICES):
        raise ValueError("公开审核文件与签核记录或许可清单不一致")
    return doc


def verify_manifest(raw, record, doc, oci):
    readback = dict(manifest_bytes=len(raw), canonical_match=True, empty_config="sha256:" + oci["sha"](b"{}"),
                    seed_size_and_sha256_match=True, projection_verified=True)
    if json.dumps(doc.get("anonymous_readback"), sort_keys=True) != json.dumps(readback, sort_keys=True):
        raise ValueError("公开审核回读与单层清单不符")
    if oci["sha"](raw) != oci["require_digest"](record["digest"]):
        raise ValueError("签核记录与单层清单摘要不符")
    return record, raw
