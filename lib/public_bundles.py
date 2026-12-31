"""公开输入只接受两个固定提交的单引用、自包含 v2 bundle。"""

import hashlib
import os
from pathlib import Path
import runpy
import zlib


GIT = runpy.run_path(str(Path(__file__).with_name("kvm_git.py")))
AUDIT = GIT["AUDIT"]
SOURCES = {item["commit"]: f"https://github.com/{item['repo']}.git"
           for item in AUDIT["UPSTREAM"].values()}
PIN = AUDIT["REF"]
MAX_OBJECT = 16 << 20


def _require(ok):
    if not ok:
        raise ValueError("Git bundle 校验失败")


def _inflate(pack, pos, size):
    stream = zlib.decompressobj()
    result = bytearray()
    while not stream.eof:
        chunk = pack[pos:pos + 65536]
        _require(chunk)
        result.extend(stream.decompress(chunk, size + 1 - len(result)))
        _require(len(result) <= size)
        pos += len(chunk) - len(stream.unused_data)
    _require(len(result) == size)
    return result, pos


def _delta(base, instructions, limit):
    pos = 0

    def length():
        nonlocal pos
        value = 0
        for shift in range(0, 28, 7):
            byte = instructions[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError

    _require(length() == len(base))
    size = length()
    _require(size <= limit)
    result = bytearray()
    while pos < len(instructions):
        op = instructions[pos]
        pos += 1
        if op & 128:
            # 低四位选择偏移字节，接着三位选择复制长度字节，均为小端。
            fields = 0
            for bit in range(7):
                if op & (1 << bit):
                    fields |= instructions[pos] << (8 * bit)
                    pos += 1
            start, count = fields & 0xffffffff, fields >> 32 or 65536
            _require(start + count <= len(base))
            result.extend(base[start:start + count])
        else:
            _require(op and pos + op <= len(instructions))
            result.extend(instructions[pos:pos + op])
            pos += op
        _require(len(result) <= size)
    _require(len(result) == size)
    return result


def _links(kind, data):
    if kind == 1:
        _require(len(data) <= 1 << 20)
        headers = data.partition(b"\n\n")[0].splitlines()
        _require(headers[0].startswith(b"tree "))
        yield bytes.fromhex(headers[0][5:].decode("ascii")), 2
        for line in headers[1:]:
            if line.startswith(b"parent "):
                yield bytes.fromhex(line[7:].decode("ascii")), 1
    elif kind == 2:
        pos = 0
        while pos < len(data):
            space = data.index(b" ", pos)
            mode = data[pos:space]
            end = data.index(0, space + 1) + 1
            _require(end + 20 <= len(data))
            if mode != b"160000":  # 子模块提交不属于当前仓库的闭包。
                yield bytes(data[end:end + 20]), 2 if mode == b"40000" else 3
            pos = end + 20


def _objects(pack, count):
    # 只支持本项目 Git 默认生成的 OFS_DELTA。先索引，再沿基对象深度优先展开，
    # 不常驻整份解压历史，也不解析外部基对象或依赖本机 Git 对象库。
    children = {None: []}
    pos = 12
    budget = 256 << 20
    for _ in range(count):
        offset = pos
        byte = pack[pos]
        pos += 1
        kind, size, shift = (byte >> 4) & 7, byte & 15, 4
        while byte & 128:
            _require(shift < 25)
            byte = pack[pos]
            pos += 1
            size |= (byte & 127) << shift
            shift += 7
        base = None
        if kind == 6:
            byte = pack[pos]
            pos += 1
            distance = byte & 127
            while byte & 128:
                _require(distance < offset)
                byte = pack[pos]
                pos += 1
                distance = ((distance + 1) << 7) | (byte & 127)
            base = offset - distance
            _require(base in children)
        else:
            _require(kind in (1, 2, 3))
        budget -= size
        _require(size <= MAX_OBJECT and budget >= 0)
        children[base].append((offset, kind, pos, size))
        children[offset] = []
        pos = _inflate(pack, pos, size)[1]
    _require(pos == len(pack))

    graph = {}
    remaining = 1 << 30
    links_left = 250000

    def visit(parent, parent_kind, base, depth, memory):
        nonlocal remaining, links_left
        for offset, kind, start, size in children[parent]:
            _require(depth <= 64)
            data, _ = _inflate(pack, start, size)
            if kind == 6:
                kind = parent_kind
                data = _delta(base, data, min(MAX_OBJECT, remaining, memory))
            remaining -= len(data)
            _require(remaining >= 0 and len(data) <= memory)
            name = ("", "commit", "tree", "blob")[kind]
            digest = hashlib.sha1(f"{name} {len(data)}\0".encode())
            digest.update(data)
            oid = digest.digest()
            _require(oid not in graph)
            links = []
            for link in _links(kind, data):
                links_left -= 1
                _require(links_left >= 0)
                links.append(link)
            graph[oid] = (kind, links)
            visit(offset, kind, data, depth + 1, memory - len(data))

    visit(None, None, None, 0, 192 << 20)
    return graph


def verify(data: bytes, commit: str):
    """纯内存核对 PACK 和固定提交可达闭包；不替代取材阶段的 Git 严格 fsck。"""
    try:
        _require(type(data) is bytes and len(data) <= AUDIT["LIMIT"] and commit in SOURCES)
        header = f"# v2 git bundle\n{commit} {PIN}\n\n".encode()
        _require(data.startswith(header + b"PACK\0\0\0\2"))
        pack = memoryview(data)[len(header):-20]
        count = int.from_bytes(pack[8:12], "big")
        _require(0 < count <= 250000 and hashlib.sha1(pack).digest() == data[-20:])
        graph = _objects(pack, count)
        pending = [(bytes.fromhex(commit), 1)]
        seen = set()
        while pending:
            oid, kind = pending.pop()
            _require(oid in graph and graph[oid][0] == kind)
            if oid not in seen:
                seen.add(oid)
                pending.extend(graph[oid][1])
        _require(len(seen) == count)
    except (IndexError, TypeError, ValueError, zlib.error):
        raise ValueError("Git bundle 校验失败") from None


def fetch(url: str, commit: str, work: Path) -> bytes:
    """调用方提供并回收私有空目录；隔离 Git 只在 fetch 阶段开放 HTTPS。"""
    try:
        _require(commit in SOURCES and url == SOURCES[commit])
        work = work.absolute()
        _require(not work.is_symlink() and work.stat().st_uid == os.geteuid()
                 and not work.stat().st_mode & 0o077 and not any(work.iterdir()))
        repo = work / "source.git"
        repo.mkdir(mode=0o700)
        git = GIT["_git"]
        git(repo, "init", "--quiet", "--bare", "--template=")
        git(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
            "--no-auto-maintenance", "--no-write-commit-graph", url, f"{commit}:{PIN}")
        _require(git(repo, "rev-parse", "--is-shallow-repository") == b"false\n")
        _require(git(repo, "rev-parse", "--verify", PIN + "^{commit}") == (commit + "\n").encode())
        git(repo, "fsck", "--full", "--strict", "--no-reflogs", commit)
        target = work / "result.bundle"
        git(repo, "bundle", "create", "--version=2", str(target), PIN)
        _require(target.stat().st_size <= AUDIT["LIMIT"])
        data = target.read_bytes()
        verify(data, commit)
        return data
    except Exception:
        raise ValueError("Git bundle 获取失败") from None
