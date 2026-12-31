"""离线复核 Ubuntu Core 的直接源码和 Built-Using 附件，不下载或执行制品。"""

from hashlib import sha256
import json
from pathlib import Path
import re
import runpy


LIB = Path(__file__).resolve().parent
TARGETS = runpy.run_path(str(LIB / "targets.py"))
MANIFEST = LIB.parent / "docs/maintainers/audit/ubuntu2404-core-sources.json"
MANIFEST_SHA256 = "fa1d3189e945795bb7b68c0e8c3802e7551a2d62d2d130f2da610f36887e5b09"
SNAPSHOT = "20261224T000000Z"
BASE = "https://snapshot.ubuntu.com/ubuntu/"
HISTORICAL = {
    ("unicode-cldr-core", "41-0.1"): "20231101T000000Z/dists/noble/universe/source/Sources.xz",
    ("rustc", "1.73.0+dfsg0ubuntu1-0ubuntu1"): "20240101T000000Z/dists/noble/main/source/Sources.xz",
}
# 包括已在直接源码中出现的三组，不能仅按附件目录推断引用关系。
BUILT_USING = {
    ("unicode-cldr-core", "41-0.1"): ["python-babel-localedata", "python3-babel"],
    ("rustc", "1.73.0+dfsg0ubuntu1-0ubuntu1"): ["ripgrep"],
    ("unicode-data", "15.1.0-1"): ["libslang2"],
    ("apparmor", "4.0.1really4.0.1-0ubuntu0.24.04.9"): ["snapd"],
    ("libcap2", "1:2.66-5ubuntu2.4"): ["snapd"],
    ("libseccomp", "2.5.5-1ubuntu3.1"): ["snapd"],
}


def _binaries(data):
    if (data["distro"] != "ubuntu-24.04" or data["codename"] != "noble" or data["architecture"] != "amd64"
            or data["lock_sha256"] != TARGETS["NOBLE_LOCK_SHA256"]
            or data["wsl"] != dict(name=TARGETS["NOBLE_BASE"], sha256=TARGETS["NOBLE_SHA256"])):
        raise ValueError("Ubuntu 源码清单与系统基线不符")
    packages, docker = [], []
    for line, row in enumerate(TARGETS["system_lock"]("ubuntu-24.04"), 1):
        name, version, _, _, digest, url = row.split()
        if url.startswith("https://download.docker.com/linux/ubuntu/"):
            docker.append(dict(line=line, package=name, version=version, sha256=digest))
        else:
            packages.append(name)
    if len(docker) != 5 or docker != data["docker_separate"] or len(set(packages)) != 549:
        raise ValueError("Docker 独立归属或 Ubuntu 包数不符")
    return sorted(packages)


def _files(group, current):
    source, version = group["source"], group["version"]
    if (not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", source)
            or not re.fullmatch(r"(?:[0-9]+:)?[0-9][a-zA-Z0-9.+~-]*", version)):
        raise ValueError("源包身份异常")
    index = group["index"]
    historical = HISTORICAL.get((source, version))
    if index not in ({historical} if historical else current):
        raise ValueError(f"非预期的源码索引：{source}")
    date, _, _, component, _, _ = index.split("/")
    bucket = source[:4] if source.startswith("lib") else source[0]
    pool = f"{BASE}{date}/pool/{component}/{bucket}/{source}/"
    kind = "direct" if group["binaries"] else "built-using"
    # 附件目录保留并编码 epoch，官方文件名不含 epoch。
    stem = source + "_" + version.replace(":", "%3A")
    descriptor = source + "_" + version.split(":")[-1] + ".dsc"
    descriptors = []
    for item in group["files"]:
        name = item["path"].split("/")[-1]
        if (item.keys() != {"path", "url", "size", "sha256"}
                or not name.startswith(source + "_") or not re.fullmatch(r"[a-zA-Z0-9.+_~-]+", name)
                or item["path"] != f"{kind}/{stem}/{name}" or item["url"] != pool + name
                or type(item["size"]) is not int or item["size"] <= 0
                or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
            raise ValueError(f"源码文件路径、来源或摘要异常：{source}")
        if name.endswith(".dsc"):
            descriptors.append(name)
        yield dict(item, source=source, version=version)
    if descriptors != [descriptor] or len(group["files"]) < 2:
        raise ValueError(f"源包描述或配套文件缺失：{source}")


def _records(data):
    expected = _binaries(data)
    current = {f"{SNAPSHOT}/dists/{suite}/{component}/source/Sources.xz"
               for suite in ("noble", "noble-updates", "noble-security") for component in ("main", "universe")}
    if (data["signer"] != "F6ECB3762474EDA9D21B7022871920D1991BC93C"
            or sorted(row["path"] for row in data["indexes"]) != sorted(current | set(HISTORICAL.values()))):
        raise ValueError("Ubuntu 签名或索引范围不符")
    groups, binaries, references, records = set(), [], {}, []
    direct = 0
    for group in data["ubuntu"]:
        pair = group["source"], group["version"]
        if pair in groups or not (group["binaries"] or group["referenced_by"]):
            raise ValueError(f"重复或孤立的源包：{pair}")
        groups.add(pair)
        if group["binaries"]:
            direct += 1
            binaries.extend(group["binaries"])
        if group["referenced_by"]:
            references[pair] = group["referenced_by"]
        records.extend(_files(group, current))
    if (direct != 350 or len(groups) != 353 or sorted(binaries) != expected
            or references != {pair: {"Built-Using": names} for pair, names in BUILT_USING.items()}):
        raise ValueError("Ubuntu 二进制包或 Built-Using 映射不全")
    if (len(records) != 1096 or sum(row["size"] for row in records) != 1258930467
            or len({row["path"] for row in records}) != len(records)
            or len({row["url"] for row in records}) != len(records)):
        raise ValueError("Ubuntu 源码文件重复或总量不符")
    return sorted(records, key=lambda row: row["path"])


def load():
    """以仓库审核摘要绑定原始清单，返回原始字节与按路径排序的附件记录。"""
    if MANIFEST.resolve() != MANIFEST or not MANIFEST.is_file() or MANIFEST.stat().st_size > 2 << 20:
        raise ValueError("Ubuntu 源码清单路径或大小异常")
    metadata = MANIFEST.read_bytes()
    if sha256(metadata).hexdigest() != MANIFEST_SHA256:
        raise ValueError("Ubuntu 源码清单摘要不符")
    return metadata, _records(json.loads(metadata))
