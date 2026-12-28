"""只从官方模板生成独立的 Git 历史；校验时不解析外部 PACK，也不调用 Git。"""

import hashlib
import re
import struct
import zlib


_UBUNTU_HISTORY = globals().get("DISTRO", "debian-13") == "ubuntu-24.04"
_OFFICIAL_FIRST = frozenset({
    "dot_config/just/justfile",
    "dot_config/systemd/user/paseo.service",
    "dot_config/systemd/user/magpie-windows-web.service",
})
_OFFICIAL_FULL = _OFFICIAL_FIRST | {
    "dot_config/systemd/user/agentapps.slice",
    "dot_config/systemd/user/" + ("ubuntu2404-agent" if _UBUNTU_HISTORY else "debian13-agent") + "-opencode.service",
}
_LEGACY_ZSH = frozenset({
    "dot_zshenv", "dot_zshrc",
    *(f"dot_config/zsh/{name}" for name in (
        "00.helper.sh", "10.path.sh", "11.proxy-wsl.sh", "20.mise.sh",
        "40.mise-pnpm.sh", "90.theme.zshrc")),
})
_OFFICIAL_ZSH = _LEGACY_ZSH | {
    "dot_config/zsh/01.core.sh", "dot_config/zsh/12.proxy-mihomo.sh",
    "dot_config/zsh/50.aliases.sh", "dot_config/zsh/80.completion.sh",
    "dot_config/zsh/85.login.sh",
}


def _official_validate(versions):
    if not isinstance(versions, tuple) or not versions:
        raise ValueError("官方历史不能为空")
    seen = set()
    modular = False
    for index, item in enumerate(versions):
        if not isinstance(item, tuple) or len(item) != 2:
            raise ValueError("官方历史条目无效")
        version, tree = item
        if (not isinstance(version, str) or not re.fullmatch("[0-9a-f]{40}", version)
                or version == "0" * 40 or version in seen):
            raise ValueError("源码版本无效或重复")
        seen.add(version)
        if not isinstance(tree, dict):
            raise ValueError("官方模板不是路径清单")
        if _UBUNTU_HISTORY or (index and "dot_zshrc" in tree):
            modular = True
        expected = _OFFICIAL_FULL if index or _UBUNTU_HISTORY else _OFFICIAL_FIRST
        if modular:
            expected = expected | _OFFICIAL_ZSH
        if (tree.keys() != expected
                or not all(isinstance(data, bytes) for data in tree.values())):
            raise ValueError("官方模板清单或内容无效")


def _official_pack_entry(kind, data):
    # PACK v2 首字节只有低四位存长度，后续每字节再存七位。
    size = len(data)
    byte = (kind << 4) | (size & 15)
    size >>= 4
    entry = bytearray()
    while size:
        entry.append(byte | 128)
        byte, size = size & 127, size >> 7
    entry.append(byte)
    # 固定 zlib 无压缩流的分块，避免不同压缩器版本改变交付摘要。
    entry.extend(b"\x78\x01")
    for start in range(0, max(1, len(data)), 65535):
        block = data[start:start + 65535]
        length = len(block)
        entry.extend(struct.pack("<BHH", start + length == len(data), length, length ^ 65535))
        entry.extend(block)
    entry.extend(struct.pack(">I", zlib.adler32(data)))
    return entry


def _official_snapshots(versions):
    objects = {}
    commits = {}

    def store(kind, data):
        name = (b"", b"commit", b"tree", b"blob")[kind]
        oid = hashlib.sha1(name + b" %d\0" % len(data) + data).digest()
        if oid not in objects:
            objects[oid] = _official_pack_entry(kind, data)
        return oid

    def write_tree(directory):
        entries = bytearray()
        # 白名单内同级文件与目录没有前缀冲突，按路径分量排序即 Git 树序。
        for name, value in sorted(directory.items()):
            if isinstance(value, dict):
                mode, oid = b"40000", write_tree(value)
            else:
                mode, oid = b"100644", store(3, value)
            entries.extend(mode + b" " + name.encode("ascii") + b"\0" + oid)
        return store(2, bytes(entries))

    parent = b""
    author = b"Ubuntu 24.04 Agent" if _UBUNTU_HISTORY else b"Debian 13 Agent"
    identity = author + b" <agent@example.invalid> 1700000000 +0000\n"
    for version, files in versions:
        root = {}
        for path, data in files.items():
            *parts, leaf = path.split("/")
            directory = root
            for part in parts:
                directory = directory.setdefault(part, {})
            directory[leaf] = data
        commit = (b"tree " + write_tree(root).hex().encode() + b"\n" + parent
                  + b"author " + identity + b"committer " + identity
                  + b"\n" + version.encode() + b"\n")
        commits[version] = store(1, commit).hex().encode()
        parent = b"parent " + commits[version] + b"\n"
        # 仅供同步消费，下一轮在原字典上追加对象和引用。
        yield version, commits, objects


def _official_pack_bytes(objects):
    pack = b"PACK" + struct.pack(">II", 2, len(objects)) + b"".join(objects.values())
    return pack + hashlib.sha1(pack).digest()


def _official_latest(versions):
    _official_validate(versions)
    for snapshot in _official_snapshots(versions):
        if snapshot[0] == versions[-1][0]:
            return snapshot


def official_pack(versions):
    """返回最新合成提交、文件名前缀及配套的 PACK 和索引，不操作仓库。"""
    current, commits, objects = _official_latest(versions)
    pack = _official_pack_bytes(objects)
    checksum = pack[-20:]
    offsets = {}
    offset = 12
    fanout = [0] * 256
    for oid, entry in objects.items():
        offsets[oid] = offset
        offset += len(entry)
        fanout[oid[0]] += 1
    for i in range(1, 256):
        fanout[i] += fanout[i - 1]

    # 索引各表按对象号排序；偏移量的最高位标记独立的 64 位偏移表。
    ordered = sorted(objects)
    index = bytearray(b"\xfftOc" + struct.pack(">257I", 2, *fanout))
    index.extend(b"".join(ordered))
    for oid in ordered:
        index.extend(struct.pack(">I", zlib.crc32(objects[oid])))
    large = []
    for oid in ordered:
        offset = offsets[oid]
        if offset >= 1 << 31:
            large.append(offset)
            offset = (1 << 31) | (len(large) - 1)
        index.extend(struct.pack(">I", offset))
    for offset in large:
        index.extend(struct.pack(">Q", offset))
    index.extend(checksum)
    index.extend(hashlib.sha1(index).digest())
    return commits[current].decode("ascii"), "pack-" + checksum.hex(), pack, bytes(index)


def _official_header(oid):
    return b"# v2 git bundle\n" + oid + b" refs/heads/latest\n"


def _official_bundle(current, commits, objects, previous):
    header = _official_header(commits[current])
    if previous is not None:
        if not isinstance(previous, str) or previous not in commits or previous == current:
            raise ValueError("previous 必须是更早的官方版本")
        header += commits[previous] + b" refs/heads/previous\n"
    tags = b"".join(oid + b" refs/tags/" + version.encode() + b"\n"
                    for version, oid in commits.items())
    return header + tags + b"\n" + _official_pack_bytes(objects)


def official_build(versions, previous=None):
    return _official_bundle(*_official_latest(versions), previous)


def official_verify(data, versions):
    _official_validate(versions)
    if not isinstance(data, bytes):
        raise ValueError("官方历史必须为字节串")
    for current, commits, objects in _official_snapshots(versions):
        prefix = _official_header(commits[current])
        if data.startswith(prefix):
            previous = next((version for version, oid in commits.items()
                             if data.startswith(oid + b" refs/heads/previous\n", len(prefix))), None)
            if data == _official_bundle(current, commits, objects, previous):
                return current, previous
            break
    raise ValueError("官方历史与已知版本不匹配")
