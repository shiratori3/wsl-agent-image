"""在已校验的私有母版快照上流式覆盖授权路径；不解包、不解析宿主上的归档链接。"""

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import tarfile


Entry = tuple[Path | bytes | None, int, int, str | None]
BLOCK = tarfile.BLOCKSIZE
ZERO = bytes(BLOCK)
CHUNK = 1024 * 1024
STANDARD = {"path", "linkpath", "mtime", "ctime", "atime", "size", "uid", "gid", "uname", "gname"}
PAX_LENGTH = re.compile(rb"([1-9][0-9]{0,7}) ")


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _path(name):
    # systemd 单元名中可包含字面的 \x2d 等转义，不是路径分隔符。
    _check(isinstance(name, str) and 0 < len(name.encode("utf-8")) < 4096
           and "\0" not in name and not re.search(r"\\(?!x[0-9a-fA-F]{2})", name)
           and all(part not in ("", ".", "..") for part in name.split("/")),
           f"非规范归档路径：{name!r}")
    return name


def _parents(name):
    while "/" in name:
        name = name.rpartition("/")[0]
        yield name


def _selected(name, roots):
    return name in roots or any(parent in roots for parent in _parents(name))


def _validate_tree(kinds, links, roots):
    for name in (*kinds, *roots):
        for parent in _parents(name):
            _check(kinds.get(parent, b"5") == b"5", f"归档父路径不是目录：{parent}")
    # 绝对目标以实例根为起点。不能只折叠字面上的 ..，还要考虑途经的其他软链。
    for name, target in links.items():
        _check(0 < len(target.encode("utf-8")) < 4096 and "\0" not in target
               and not re.search(r"\\(?!x[0-9a-fA-F]{2})", target),
               f"无效软链接：{name}")
        parts = name.split("/")[:-1]
        todo = list(reversed(target.split("/")))
        if target.startswith("/"):
            parts.clear()
        hops = 0
        while todo:
            part = todo.pop()
            if part in ("", "."):
                continue
            if part == "..":
                _check(parts, f"软链接越出实例根：{name}")
                parts.pop()
                continue
            nested = links.get("/".join((*parts, part)))
            if nested is None:
                parts.append(part)
            else:
                hops += 1
                _check(hops < 40, f"循环或过深的软链接：{name}")
                if nested.startswith("/"):
                    parts.clear()
                todo.extend(reversed(nested.split("/")))


def _read(stream, size):
    data = stream.read(size)
    _check(len(data) == size, "归档或源文件被截断")
    return data


def _header(block):
    # TarFile.next() 可能将中途的坏头当作 EOF。逐块检查校验和、边界和支持的子集。
    _check(block[257:265] in (tarfile.POSIX_MAGIC, tarfile.GNU_MAGIC), "不支持的 tar 头")
    try:
        info = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
    except tarfile.HeaderError as exc:
        raise ValueError(f"损坏的 tar 头：{exc}") from exc
    for field in (block[:100], block[157:257], block[345:500]):
        _check(not field.partition(b"\0")[2].strip(b"\0"), "tar 名称字段含隐藏数据")
    for field in (block[100:108], block[108:116], block[116:124], block[124:136],
                  block[136:148], block[148:156]):
        _check(re.fullmatch(rb" *[0-7]+[ \0]*", field), "tar 数值字段无效")
    _check(block[156:157] in (b"0", b"1", b"2", b"5", b"x"), f"不支持的归档成员类型：{info.type!r}")
    return info


def _pax(payload):
    # 严格按字节长度切分，扩展属性值可含换行、NUL 和非 UTF-8 字节。
    fields = {}
    offset = 0
    while offset < len(payload):
        match = PAX_LENGTH.match(payload, offset)
        _check(match, "无效的 PAX 长度")
        end = offset + int(match[1])
        _check(match.end() < end <= len(payload) and payload[end - 1] == 10, "PAX 记录越界")
        key, sep, value = payload[match.end():end - 1].partition(b"=")
        key = key.decode("utf-8")
        _check(key and sep and "\0" not in key and key not in fields, f"无效或重复的 PAX 字段：{key}")
        _check(key in STANDARD or key == "hdrcharset" and value == b"BINARY"
               or key.startswith(("SCHILY.xattr.", "SCHILY.acl.", "LIBARCHIVE.xattr."))
               or re.fullmatch(r"[A-Z][A-Z0-9_]*\..+", key) and not key.startswith(("GNU.", "SCHILY.", "LIBARCHIVE.")),
               f"不支持的 PAX 字段：{key}")
        if key in ("uid", "gid"):
            _check(re.fullmatch(rb"[0-9]{1,10}", value), f"PAX {key} 无效")
        if key in ("atime", "ctime", "mtime"):
            _check(re.fullmatch(rb"-?[0-9]{1,20}(?:\.[0-9]+)?", value), f"PAX {key} 无效")
        fields[key] = value
        offset = end
    return fields


def _member(src, block):
    info = _header(block)
    fields = {}
    raw = block
    if info.type == b"x":
        _check(0 < info.size <= CHUNK, "PAX 头长度不符")
        data = _read(src, info.size)
        padding = _read(src, -info.size % BLOCK)
        _check(not any(padding), "PAX 填充区非空")
        fields = _pax(data)
        block = _read(src, BLOCK)
        raw += data + padding + block
        info = _header(block)
        _check(info.type != b"x", "拒绝叠加的 PAX 头")
        if "size" in fields:
            _check(fields["size"] == str(info.size).encode(), "PAX 大小与基础头不一致")
        if "path" in fields:
            _check(not info.name.startswith("/") and ".." not in info.name.split("/"), "PAX 基础路径不安全")
            info.name = fields["path"].decode("utf-8")
        if "linkpath" in fields:
            info.linkname = fields["linkpath"].decode("utf-8")
    _check(info.isfile() or info.size == 0, "非普通文件带有数据")
    _check(bool(info.linkname) == (info.issym() or info.islnk()), "归档链接字段不一致")
    name = info.name.removesuffix("/") if info.isdir() else info.name
    if not (info.isdir() and name == "."):
        name = _path(name.removeprefix("./"))
    return name, info, raw, fields.keys() - STANDARD


def _copy_seed(src, dest, roots):
    kinds, links = {}, {}
    removed = 0
    while (block := _read(src, BLOCK)) != ZERO:
        name, info, raw, extra = _member(src, block)
        _check(name not in kinds, f"归档成员重复：{name}")
        drop = _selected(name, roots)
        if info.islnk():
            target = _path(info.linkname.removeprefix("./"))
            _check(kinds.get(target) == b"0" and drop == _selected(target, roots),
                   f"硬链接目标无效或跨替换边界：{name}")
        if info.issym():
            links[name] = info.linkname
        kinds[name] = info.type
        if drop:
            _check(not extra, f"不能移除或替换带扩展属性的成员：{name}")
            removed += 1
        else:
            # 原始头连同 PAX 原样透传，避免 TarInfo.tobuf() 重编码二进制属性。
            dest.write(raw)
        left = info.size
        while left:
            chunk = _read(src, min(left, CHUNK))
            if not drop:
                dest.write(chunk)
            left -= len(chunk)
        padding = _read(src, -info.size % BLOCK)
        _check(not any(padding), "归档成员填充区非空")
        if not drop:
            dest.write(padding)
    _check(kinds and _read(src, BLOCK) == ZERO, "缺少 tar 结束块或空母版")
    while chunk := src.read(CHUNK):
        _check(len(chunk) % BLOCK == 0 and not chunk.strip(b"\0"), "tar 结束块之后包含数据")
    _validate_tree(kinds, links, roots)
    kept = {name: kind for name, kind in kinds.items() if not _selected(name, roots)}
    return kept, {name: target for name, target in links.items() if name in kept}, removed


def _plan(entries, roots, kinds, links):
    additions = dict(entries)
    for name, (source, mode, uid, link) in entries.items():
        _check(_selected(_path(name), roots), f"写入超出授权范围：{name}")
        _check(type(mode) is int and 0 <= mode <= 0o777 and type(uid) is int and uid in (0, 1000),
               f"新增成员权限或属主不符：{name}")
        _check(source is None or isinstance(source, (bytes, Path)), f"无效文件来源：{name}")
        if link is not None:
            _check(isinstance(link, str) and source is None, f"无效软链接来源：{name}")
            links[name] = link
            kinds[name] = b"2"
        else:
            kinds[name] = b"5" if source is None else b"0"
        for parent in _parents(name):
            if parent not in kinds and parent not in entries:
                owner = 1000 if parent == "home/agent" or parent.startswith("home/agent/") else 0
                additions[parent] = (None, 0o755, owner, None)
                kinds[parent] = b"5"
    _validate_tree(kinds, links, roots)
    return additions


def _record(manifest, name, mode, uid, link, size, digest):
    record = [name, mode, uid, link, size, digest]
    manifest.update((json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode())


def _write(dest, name, entry, manifest, hardlink=None):
    source, mode, uid, link = entry
    info = tarfile.TarInfo("./" + name)
    info.mode = mode
    info.uid = info.gid = uid
    digest = None
    if hardlink is not None:
        link = "./" + hardlink
        info.type, info.linkname = tarfile.LNKTYPE, link
        dest.write(info.tobuf(tarfile.PAX_FORMAT))
    elif source is None:
        info.type = tarfile.SYMTYPE if link is not None else tarfile.DIRTYPE
        info.linkname = link or ""
        dest.write(info.tobuf(tarfile.PAX_FORMAT))
    else:
        if isinstance(source, bytes):
            stream = io.BytesIO(source)
            info.size = len(source)
        else:
            _check(source.resolve(strict=True) == source.absolute(), f"来源路径经过链接：{source}")
            stream = os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
        with stream:
            if isinstance(source, Path):
                meta = os.fstat(stream.fileno())
                _check(stat.S_ISREG(meta.st_mode), f"来源不是普通文件：{source}")
                info.size = meta.st_size
            dest.write(info.tobuf(tarfile.PAX_FORMAT))
            digest = hashlib.sha256()
            left = info.size
            while left:
                chunk = _read(stream, min(left, CHUNK))
                digest.update(chunk)
                dest.write(chunk)
                left -= len(chunk)
            _check(not stream.read(1), f"写入期间来源长度改变：{name}")
            dest.write(bytes(-info.size % BLOCK))
    _record(manifest, name, mode, uid, link, info.size, digest.hexdigest() if digest else None)


class _DigestStream:
    """按解压后的原始字节核对保留成员，覆盖顺序、数据、填充和所有扩展头。"""

    def __init__(self, stream):
        self.stream = stream
        self.hash = hashlib.sha256()

    def read(self, size):
        data = self.stream.read(size)
        self.hash.update(data)
        return data

    def write(self, data):
        self.hash.update(data)
        self.stream.write(data)


def _audit(output, kept, additions, manifest, raw_digest, hardlinks):
    # 另用标准库按有效成员解读新增项，不能只核对压缩流是否写完整。
    actual = hashlib.sha256()
    names = iter(sorted(additions.keys() - hardlinks.keys()) + sorted(hardlinks))
    count = 0
    with gzip.open(output, "rb") as compressed:
        src = _DigestStream(compressed)
        with tarfile.open(fileobj=src, mode="r|", bufsize=CHUNK) as archive:
            for item in archive:
                count += 1
                if count <= kept:
                    continue
                name = next(names, None)
                _check(name and item.name == "./" + name, f"回读新增成员顺序或路径不符：{item.name}")
                source, mode, uid, link = additions[name]
                kind = b"0" if source is not None else b"2" if link is not None else b"5"
                if name in hardlinks:
                    kind, link = b"1", "./" + hardlinks[name]
                _check((item.type, item.uid, item.gid, item.mode, item.linkname) ==
                       (kind, uid, uid, mode, link or ""), f"回读类型、属主、权限或链接不符：{name}")
                digest = None
                if item.isfile():
                    with archive.extractfile(item) as data:
                        digest = hashlib.file_digest(data, "sha256").hexdigest()
                _record(actual, name, item.mode, item.uid, item.linkname or None, item.size, digest)
        while src.read(CHUNK):
            pass
        _check(count == kept + len(additions) and actual.digest() == manifest, "回读新增成员数量或内容不符")
        _check(src.hash.digest() == raw_digest, "回读 tar 原始内容或元数据不符")


def rewrite(seed: Path, output: Path, entries: dict[str, Entry], remove: set[str], *, hardlinks=None):
    """按路径排序，硬链接最后写入；只能指向同批同源且元数据相同的新增普通文件。"""
    roots = {_path(name) for name in remove}
    hardlinks = dict(hardlinks or {})
    for alias, target in hardlinks.items():
        _check(alias in entries and target in entries and target not in hardlinks
               and entries[alias] == entries[target] and entries[target][0] is not None
               and entries[target][3] is None, f"硬链接不能跨界、成链或改变内容及属性：{alias}")
    manifest = hashlib.sha256()
    out = output.open("xb")
    try:
        with out, gzip.open(seed, "rb") as src, gzip.GzipFile(
                filename="", fileobj=out, mode="wb", compresslevel=1, mtime=0) as compressed:
            dest = _DigestStream(compressed)
            kinds, links, removed = _copy_seed(src, dest, roots)
            kept = len(kinds)
            additions = _plan(entries, roots, kinds, links)
            for name in sorted(additions.keys() - hardlinks.keys()) + sorted(hardlinks):
                _write(dest, name, additions[name], manifest, hardlinks.get(name))
            dest.write(ZERO * 2)
        _audit(output, kept, additions, manifest.digest(), dest.hash.digest(), hardlinks)
        return {"kept": kept, "removed": removed, "written": len(additions), "sha256": manifest.hexdigest()}
    except BaseException:
        output.unlink(missing_ok=True)
        raise
