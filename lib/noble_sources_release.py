"""按 Noble 审计清单取得并复核源码附件；不解包、不执行原件。

仅支持可信、自有且无并发写入的私有工作目录；调用方须保证上级路径也不会被替换。
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
import ctypes
import hashlib
from http.client import HTTPException, HTTPSConnection
import io
import os
from pathlib import Path
import re
import runpy
import stat
import tarfile
import tempfile
import time


ARCHIVE = "ubuntu-24.04-sources.tar"
INVENTORY = "inventory.json"
HOST = "snapshot.ubuntu.com"
EXCEPTIONS = {
    ("unicode-cldr-core", "41-0.1"): ("20231101T000000Z", ("universe",)),
    ("rustc", "1.73.0+dfsg0ubuntu1-0ubuntu1"): ("20240101T000000Z", ("main",)),
}


def load():
    return runpy.run_path(str(Path(__file__).with_name("noble_sources.py")))["load"]()


def target(record):
    source, version = record["source"], record["version"]
    scope, folder, name = record["path"].split("/")
    if (scope not in ("direct", "built-using")
            or not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", source)
            or not re.fullmatch(r"(?:[0-9]+:)?[0-9][a-zA-Z0-9.+~-]*", version)
            or folder != source + "_" + version.replace(":", "%3A")
            or not re.fullmatch(re.escape(source) + r"_[a-zA-Z0-9.+_~-]+", name)
            or type(record["size"]) is not int or record["size"] <= 0
            or not re.fullmatch("[0-9a-f]{64}", record["sha256"])):
        raise ValueError("源码原件路径、大小或摘要异常")
    stamp, components = EXCEPTIONS.get((source, version), ("20261224T000000Z", ("main", "universe")))
    prefix = source[:4] if source.startswith("lib") else source[0]
    for component in components:
        path = f"/ubuntu/{stamp}/pool/{component}/{prefix}/{source}/{name}"
        if record["url"] == f"https://{HOST}{path}":
            return path
    raise ValueError("拒绝非指定 Ubuntu 快照地址")


def validate(records):
    previous = ""
    for record in records:
        target(record)
        if record["path"] <= previous:
            raise ValueError("原件路径重复或乱序")
        previous = record["path"]
    if not previous:
        raise ValueError("原件清单为空")


def download(record, dest):
    path = target(record)
    size = record["size"]
    for attempt in range(4):
        created = False
        conn = HTTPSConnection(HOST, timeout=90)
        try:
            # 不经代理、netrc 或重定向，不转发任何凭据。
            conn.request("GET", path, headers={"User-Agent": "wsl-agent-image/noble-sources"})
            with conn.getresponse() as response:
                if response.status in (408, 429, 500, 502, 503, 504):
                    raise ConnectionError(f"HTTP {response.status}")
                if response.status != 200:
                    raise ValueError(f"拒绝 HTTP {response.status}")
                if response.getheader("Content-Length") not in (None, str(size)):
                    raise ValueError("快照响应长度异常")
                with dest.open("xb") as stream:
                    created = True
                    digest = hashlib.sha256()
                    remaining = size
                    while chunk := response.read(min(1 << 20, remaining + 1)):
                        remaining -= len(chunk)
                        if remaining < 0:
                            raise ValueError("快照原件过长")
                        digest.update(chunk)
                        stream.write(chunk)
                    if remaining:
                        raise ConnectionError("快照响应提前结束")
                    if digest.hexdigest() != record["sha256"]:
                        raise ValueError("快照原件摘要不符")
                return
        except (ConnectionError, TimeoutError, HTTPException) as exc:
            if attempt == 3:
                raise ValueError(f"{record['path']}：下载失败") from exc
            if created:
                dest.unlink()
            time.sleep(2 ** attempt)
        finally:
            conn.close()


@contextmanager
def directory(path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts:
            if part == path.anchor:
                continue
            try:
                child = os.open(part, flags, dir_fd=fd)
            except NotADirectoryError as exc:
                raise ValueError(f"需要无符号链接的目录：{path}") from exc
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def regular(path, size=None, *, parent=None):
    with (directory(path.parent) if parent is None else nullcontext(parent)) as fd:
        try:
            source = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except OSError as exc:
            raise ValueError(f"不能安全打开原件：{path}") from exc
        try:
            info = os.fstat(source)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or size is not None and info.st_size != size):
                raise ValueError(f"需要大小相符的独立普通文件：{path}")
            with os.fdopen(source, "rb", closefd=False) as stream:
                yield stream
        finally:
            os.close(source)


def embedded(metadata, records):
    sums = "".join(f"{r['sha256']}  {r['path']}\n" for r in records).encode()
    return {INVENTORY: metadata, "SHA256SUMS": sums}


def member(name, size):
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode = 0o644
    return info


def pack(path, paths, metadata, records):
    with tarfile.open(path, "x", format=tarfile.PAX_FORMAT) as archive:
        for source, record in zip(paths, records, strict=True):
            with regular(source, record["size"]) as stream:
                archive.addfile(member(record["path"], record["size"]), stream)
        for name, data in embedded(metadata, records).items():
            archive.addfile(member(name, len(data)), io.BytesIO(data))


def verify_members(path, metadata, records, *, parent=None):
    expected = [(r["path"], r["size"], r["sha256"]) for r in records]
    expected.extend((name, len(data), hashlib.sha256(data).hexdigest())
                    for name, data in embedded(metadata, records).items())
    digest = hashlib.sha256()
    with regular(path, parent=parent) as stream:
        def exact(data):
            if stream.read(len(data)) != data:
                raise ValueError("归档头、顺序或填充不符")
            digest.update(data)

        # 逐字节比对规范头，包含长路径的 PAX 扩展；不信任归档自报的长度或名称。
        for name, size, sha in expected:
            exact(member(name, size).tobuf(format=tarfile.PAX_FORMAT))
            remaining = size
            actual = hashlib.sha256()
            while remaining:
                chunk = stream.read(min(1 << 20, remaining))
                if not chunk:
                    raise ValueError(f"归档截断：{name}")
                digest.update(chunk)
                actual.update(chunk)
                remaining -= len(chunk)
            if actual.hexdigest() != sha:
                raise ValueError(f"归档成员摘要不符：{name}")
            exact(bytes(-size % tarfile.BLOCKSIZE))
        end = 2 * tarfile.BLOCKSIZE
        exact(bytes(end + (-(stream.tell() + end) % tarfile.RECORDSIZE)))
        if stream.read(1):
            raise ValueError("归档存在多余尾部")
    return digest.hexdigest()


def checksums(metadata, digest):
    return f"{digest}  {ARCHIVE}\n{hashlib.sha256(metadata).hexdigest()}  {INVENTORY}\n".encode()


def verify_local(path, metadata, records):
    validate(records)
    with directory(path) as fd:
        if set(os.listdir(fd)) != {ARCHIVE, INVENTORY, "SHA256SUMS"}:
            raise ValueError("必须恰有归档、原件清单和校验表")
        digest = verify_members(path / ARCHIVE, metadata, records, parent=fd)
        for name, data in ((INVENTORY, metadata), ("SHA256SUMS", checksums(metadata, digest))):
            with regular(path / name, len(data), parent=fd) as stream:
                if stream.read() != data:
                    raise ValueError(f"外部附件不符：{name}")
    return digest


def publish(stage, output):
    # Linux renameat2 的 RENAME_NOREPLACE 同时防止覆盖并发创建的空目录。
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(stage), -100, os.fsencode(output), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), output)


def fetch_and_pack(output, cache, metadata, records):
    validate(records)
    with directory(output.parent) as fd:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("输出父目录必须为当前用户自有的私有目录（0700）")
    if output.exists() or output.is_symlink() or output.name == "..":
        raise ValueError("输出目录必须尚不存在")
    if cache is not None:
        with directory(cache):
            if output.resolve().is_relative_to(cache.resolve()):
                raise ValueError("输出不得写入只读库存")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".noble-sources-") as work:
        stage = Path(work) / "release"
        stage.mkdir(mode=0o700)
        if cache is not None:
            paths = [cache / r["path"] for r in records]
        else:
            paths = [Path(work) / str(i) for i in range(len(records))]
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(download, records, paths))
        pack(stage / ARCHIVE, paths, metadata, records)
        (stage / INVENTORY).write_bytes(metadata)
        with regular(stage / ARCHIVE) as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        (stage / "SHA256SUMS").write_bytes(checksums(metadata, digest))
        verify_local(stage, metadata, records)
        publish(stage, output)
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="仅离线复核审计清单")
    build = commands.add_parser("fetch-and-pack", help="取得原件并生成本地源码附件")
    build.add_argument("--output", required=True, type=Path, help="自有私有父目录（0700）下尚不存在的输出目录")
    build.add_argument("--cache", type=Path, help="按清单路径存放的只读库存；省略则联网")
    verify = commands.add_parser("verify-local", help="离线逐件回读源码附件")
    verify.add_argument("--directory", required=True, type=Path)
    args = parser.parse_args()
    try:
        metadata, records = load()
        if args.command == "audit":
            # 试运行也要确认所有路径均可由实际下载器接受。
            validate(records)
            print(f"{INVENTORY} SHA-256 {hashlib.sha256(metadata).hexdigest()}；"
                  f"{len(records)} 件，{sum(r['size'] for r in records)} B")
            return
        if args.command == "fetch-and-pack":
            digest = fetch_and_pack(args.output, args.cache, metadata, records)
        else:
            digest = verify_local(args.directory, metadata, records)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(f"已核验：{len(records)} 件；{ARCHIVE} SHA-256 {digest}")


if __name__ == "__main__":
    main()
