"""复算 Debian 源码附件；只读取原件，不解包、不执行其中的代码。"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.client import HTTPSConnection, HTTPException
import io
import json
from pathlib import Path
import re
import tarfile
import tempfile
import time
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
AUDIT = ROOT / "docs/maintainers/audit"
MANIFEST = AUDIT / "debian-core-source-files.json"
LOCK = "4ec0643d64320495966476bf0d92d09d1f20fe18fceb76eda5004753f742c3c0"
ARCHIVE = "debian13-sources-4ec0643d6432.tar"
SIZE = 621578240
DIGEST = "e3eccf229735510abb2db6c0393d4e4c34ae190e34c5a62a86960370871c7c3b"
INVENTORY = "6104873621f0fcacb4b9f2fcbae970950c60a288133a47eafd27aa442f11e967"
SNAPSHOT_KEYS = "982330908b2e644b12b1f5bc2671ddea2afb992bf62bb7620bee82ca671931bf"
RELEASE = "/shiratori3/wsl-agent-image/releases/download/debian13-sources-4ec0643d6432/"
SCOPES = {"direct": "cache", "built-using": "built-using"}


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 字段重复")
    return obj


def groups(audit):
    result = {}
    for row in audit["debian"]:
        if row["binaries"]:
            scope = "direct"
        elif "Built-Using" in row.get("referenced_by", {}):
            scope = "built-using"
        else:
            continue
        key = row["source"] + "_" + row["version"]
        if key in result or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+_(?:[0-9]+:)?[0-9][a-zA-Z0-9.+~-]*", key):
            raise ValueError(f"源包标识异常或重复：{key}")
        result[key] = scope
    if len(result) != 171 or list(result.values()).count("direct") != 162:
        raise ValueError("源包范围不是 162 + 9 组")
    return result


def validate(plan, expected):
    records = []
    paths = set()
    descriptors = set()
    for item in plan["files"]:
        if set(item) != {"path", "size", "sha256", "snapshot_sha1"}:
            raise ValueError("原件清单字段异常")
        path, size, digest = item["path"], item["size"], item["sha256"]
        scope, folder, name = path.split("/")
        key = folder.replace("%3A", ":")
        if (expected.get(key) != scope or ":" in folder or path in paths
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_~-]*", name)
                or not name.startswith(key.split("_")[0] + "_")
                or type(size) is not int or size <= 0
                or not re.fullmatch("[0-9a-f]{64}", digest)
                or not re.fullmatch("[0-9a-f]{40}", item["snapshot_sha1"])):
            raise ValueError(f"原件路径、大小或摘要异常：{path}")
        if name.endswith(".dsc"):
            if name != re.sub(r"_[0-9]+:", "_", key) + ".dsc":
                raise ValueError(f"源包描述文件名不符：{name}")
            descriptors.add(key)
        paths.add(path)
        records.append(dict(path=path, size=size, sha256=digest))
    if descriptors != expected.keys() or len(records) != 559 or sum(r["size"] for r in records) != 620975504:
        raise ValueError("原件组、文件数或总大小不符")
    obj = dict(revision=plan["revision"], system_lock_sha256=LOCK, files=records)
    inventory = (json.dumps(obj, indent=2) + "\n").encode()
    if hashlib.sha256(inventory).hexdigest() != INVENTORY:
        raise ValueError("原始 inventory.json 摘要不符")
    # 原始 inventory 不包含 Snapshot 寻址键，按相同顺序单独绑定。
    keys = "".join(item["snapshot_sha1"] for item in plan["files"])
    if hashlib.sha256(keys.encode()).hexdigest() != SNAPSHOT_KEYS:
        raise ValueError("Snapshot 寻址键不符")
    return inventory


def load():
    plan = json.loads(MANIFEST.read_bytes(), object_pairs_hook=unique)
    audit = json.loads((AUDIT / "debian-core-sources.json").read_bytes(), object_pairs_hook=unique)
    lock = ROOT / "lib/system.lock"
    if (set(plan) != {"system_lock_sha256", "archive", "inventory_sha256", "revision", "files"}
            or lock.is_symlink() or hashlib.sha256(lock.read_bytes()).hexdigest() != LOCK
            or audit["lock_sha256"] != LOCK or plan["system_lock_sha256"] != LOCK
            or plan["archive"] != dict(name=ARCHIVE, size=SIZE, sha256=DIGEST)
            or plan["inventory_sha256"] != INVENTORY):
        raise ValueError("系统锁、审计映射或附件绑定不符")
    inventory = validate(plan, groups(audit))
    sums = f"{DIGEST}  {ARCHIVE}\n{INVENTORY}  inventory.json\n".encode()
    return plan["files"], {"inventory.json": inventory, "SHA256SUMS": sums}


def attachments(metadata):
    return {**{k: (len(v), hashlib.sha256(v).hexdigest()) for k, v in metadata.items()},
            ARCHIVE: (SIZE, DIGEST)}


class ShortRead(ValueError):
    """响应提前结束；只有网络下载允许重试。"""


def check(stream, size, digest, output=None, snapshot=None):
    sha = hashlib.sha256()
    # SHA-1 只是 Snapshot 寻址键，不能代替可信清单中的 SHA-256。
    key = hashlib.sha1(usedforsecurity=False) if snapshot else None
    remaining = size
    while chunk := stream.read(min(1 << 20, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise ValueError("超过指定大小")
        sha.update(chunk)
        if key:
            key.update(chunk)
        if output:
            output.write(chunk)
    if remaining:
        raise ShortRead("未达到指定大小")
    if sha.hexdigest() != digest or (key and key.hexdigest() != snapshot):
        raise ValueError("大小或摘要不符")


def directory(path):
    if not path.is_dir() or any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError(f"需要无符号链接的目录：{path}")


def local(path, size, digest, snapshot=None):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"需要独立原件：{path}")
    with path.open("rb") as stream:
        try:
            check(stream, size, digest, snapshot=snapshot)
        except ValueError as exc:
            raise ValueError(f"{path}：{exc}") from exc


def embedded(records, metadata):
    sums = "".join(f"{r['sha256']}  {r['path']}\n" for r in records).encode()
    return (("inventory.json", metadata["inventory.json"]), ("SHA256SUMS", sums))


def verify_members(path, records, metadata):
    expected = [(r["path"], r["size"], r["sha256"]) for r in records]
    expected.extend((name, len(data), hashlib.sha256(data).hexdigest())
                    for name, data in embedded(records, metadata))
    # 顺序读取，不按名称查找，避免同名成员被最后一项遮蔽。
    with tarfile.open(path, "r|") as archive:
        for name, size, digest in expected:
            member = archive.next()
            if (member is None or member.name != name or member.type != tarfile.REGTYPE
                    or member.size != size or member.issparse()):
                raise ValueError(f"归档成员缺失、顺序或属性不符：{name}")
            with archive.extractfile(member) as stream:
                try:
                    check(stream, size, digest)
                except ValueError as exc:
                    raise ValueError(f"归档成员内容不符：{name}") from exc
        if archive.next() is not None:
            raise ValueError("归档有额外成员")


def verify_local(path, metadata, records):
    directory(path)
    expected = attachments(metadata)
    if {p.name for p in path.iterdir()} != expected.keys():
        raise ValueError("必须恰有三个指定附件")
    for name, spec in expected.items():
        local(path / name, *spec)
    verify_members(path / ARCHIVE, records, metadata)


def asset(location):
    if not location or not re.fullmatch(r"[!-~]+", location) or "\\" in location or "#" in location:
        raise ValueError("附件重定向异常")
    url = urlsplit(location)
    if (url.scheme != "https" or url.netloc != "release-assets.githubusercontent.com"
            or not re.fullmatch(r"/github-production-release-asset/[0-9]+/[a-zA-Z0-9-]+", url.path)):
        raise ValueError("附件重定向目标不在许可范围")
    return url.netloc, url.path + ("?" + url.query if url.query else "")


def transfer(host, target, size, digest, output, snapshot):
    # 直连，不从代理环境、netrc 或上次响应继承认证信息和 Cookie。
    for hop in range(2):
        conn = HTTPSConnection(host, timeout=90)
        try:
            conn.request("GET", target, headers={"User-Agent": "wsl-agent-image/debian-sources"})
            with conn.getresponse() as response:
                if response.status == 302 and not hop and host == "github.com":
                    host, target = asset(response.getheader("Location"))
                    continue
                # 刚发布的附件可能尚未可见；固定 Snapshot 原件缺失则直接失败。
                if response.status in (408, 429, 500, 502, 503, 504) or (
                        response.status == 404 and snapshot is None):
                    raise ConnectionError(f"HTTP {response.status}")
                if response.status != 200:
                    raise ValueError(f"拒绝 HTTP {response.status}")
                check(response, size, digest, output, snapshot)
                return
        finally:
            conn.close()


def download(name, size, digest, dest=None, snapshot=None):
    host, target = (("snapshot.debian.org", "/file/" + snapshot) if snapshot
                    else ("github.com", RELEASE + name))
    for attempt in range(4):
        try:
            if dest is None:
                transfer(host, target, size, digest, None, snapshot)
            else:
                with dest.open("wb") as output:
                    transfer(host, target, size, digest, output, snapshot)
            return
        except (OSError, HTTPException, ShortRead) as exc:
            if attempt == 3:
                raise ValueError(f"{name}：下载失败（{type(exc).__name__}）") from None
            time.sleep(2 ** attempt)


def cached(cache, records):
    folders = {}
    paths = []
    for r in records:
        scope, key, name = r["path"].split("/")
        folder = cache / SCOPES[scope] / key.replace("%3A", ":")
        folders.setdefault(folder, set()).add(name)
        paths.append(folder / name)
    for parent in {p.parent for p in folders}:
        directory(parent)
        if set(parent.iterdir()) != {p for p in folders if p.parent == parent}:
            raise ValueError(f"缓存组不符：{parent}")
    for folder, names in folders.items():
        directory(folder)
        if {p.name for p in folder.iterdir()} != names:
            raise ValueError(f"原件集合不符：{folder}")
    for p, r in zip(paths, records):
        local(p, r["size"], r["sha256"], r["snapshot_sha1"])
    return paths


def pack(path, paths, records, metadata):
    def add(name, size, stream):
        info = tarfile.TarInfo(name)
        info.size = size
        info.mode = 0o644
        archive.addfile(info, stream)

    with tarfile.open(path, "x", format=tarfile.PAX_FORMAT) as archive:
        for p, r in zip(paths, records, strict=True):
            with p.open("rb") as stream:
                add(r["path"], r["size"], stream)
        for name, data in embedded(records, metadata):
            add(name, len(data), io.BytesIO(data))


def fetch_and_pack(output, cache, records, metadata):
    directory(output.parent)
    if output.exists() or output.is_symlink():
        raise ValueError("输出目录必须尚不存在")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".sources-") as work:
        stage = Path(work) / "release"
        stage.mkdir()
        if cache is not None:
            paths = cached(cache, records)
        else:
            def fetch(r):
                path = Path(work) / r["sha256"]
                download(r["path"], r["size"], r["sha256"], path, r["snapshot_sha1"])
                return path

            with ThreadPoolExecutor(max_workers=4) as pool:
                paths = list(pool.map(fetch, records))
        pack(stage / ARCHIVE, paths, records, metadata)
        for name, data in metadata.items():
            (stage / name).write_bytes(data)
        verify_local(stage, metadata, records)
        stage.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("fetch-and-pack", help="按锁取得原件并生成源码附件，不发布")
    build.add_argument("--output", required=True, type=Path, help="尚不存在的输出目录")
    build.add_argument("--cache", type=Path, help="含 cache 和 built-using 的只读库存根目录；省略则联网下载")
    verify = commands.add_parser("verify-local", help="离线核验本地源码附件")
    verify.add_argument("--directory", required=True, type=Path, help="包含归档、清单和校验表的目录")
    commands.add_parser("verify-release", help="联网匿名回读并核验已发布的源码附件")
    args = parser.parse_args()
    try:
        records, metadata = load()
        if args.command == "fetch-and-pack":
            fetch_and_pack(args.output, args.cache, records, metadata)
        elif args.command == "verify-local":
            verify_local(args.directory, metadata, records)
        else:
            for name, spec in attachments(metadata).items():
                download(name, *spec)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(f"已核验：162 + 9 组，559 件；{ARCHIVE} {SIZE} B SHA-256 {DIGEST}")


if __name__ == "__main__":
    main()
