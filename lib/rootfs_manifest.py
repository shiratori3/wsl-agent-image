"""只读导出和比较 RootFS 成员；不比较 tar 顺序、时间戳或 gzip 封装。"""

import argparse
import gzip
import hashlib
import json
from pathlib import PurePosixPath
import re
import sys
import tarfile
import zlib


ZINIT = "home/agent/.local/share/zinit/"
INDEXES = {ZINIT + repo + "/.git/index" for repo in ("zinit.git", "plugins/romkatv---powerlevel10k")}
CHUNK = 1024 * 1024
TYPES = {tarfile.REGTYPE: "file", tarfile.AREGTYPE: "file", tarfile.DIRTYPE: "dir",
         tarfile.SYMTYPE: "symlink", tarfile.LNKTYPE: "hardlink", tarfile.FIFOTYPE: "fifo",
         tarfile.CHRTYPE: "char", tarfile.BLKTYPE: "block"}


def canonical(name):
    path = PurePosixPath(name)
    if not name or "\0" in name or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"非法归档路径：{name!r}")
    return str(path)


def index_digest(data):
    # 仅接受带 SHA-1 校验的 Git v2；验证后只在内存副本中清零
    # ctime、mtime、设备号和 inode，保留模式、属主、大小、对象、标志、路径及扩展。
    body = bytearray(data[:-20])
    if len(body) < 12 or body[:8] != b"DIRC\0\0\0\2" or hashlib.sha1(body).digest() != data[-20:]:
        raise ValueError("Git 索引版本或校验和不符")
    pos = 12
    for _ in range(int.from_bytes(body[8:12], "big")):
        flags = int.from_bytes(body[pos + 60:pos + 62], "big")
        end = body.find(0, pos + 62)
        next_pos = pos + (end - pos + 8) // 8 * 8
        if (end <= pos + 62 or flags & 0x4000 or flags & 0xfff != min(end - pos - 62, 0xfff)
                or next_pos > len(body) or any(body[end:next_pos])):
            raise ValueError("Git v2 索引条目损坏")
        body[pos:pos + 24] = bytes(24)
        pos = next_pos
    return hashlib.sha256(body).hexdigest()


class StrictHeader(tarfile.TarInfo):
    @classmethod
    def fromtarfile(cls, archive):
        # tarfile 默认可把中途损坏的头当作归档结束，导致最后一个空文件漏报。
        try:
            return super().fromtarfile(archive)
        except tarfile.InvalidHeaderError as exc:
            raise tarfile.ReadError("tar 成员头损坏") from exc


def export(path):
    entries = {}
    with gzip.open(path, "rb") as src, tarfile.open(
            fileobj=src, mode="r|", bufsize=CHUNK, tarinfo=StrictHeader) as archive:
        for item in archive:
            archive.members.clear()  # 兼容尚无 stream=True 的 Python 3.11、3.12。
            name = canonical(item.name)
            kind = TYPES.get(item.type)
            if name in entries or (name == "." and kind != "dir"):
                raise ValueError(f"重复路径或无效根目录：{name!r}")
            if not kind or item.size < 0 or (kind != "file" and item.size):
                raise ValueError(f"不支持的类型或大小：{name!r}")
            entry = dict(type=kind, size=item.size, mode=item.mode, uid=item.uid, gid=item.gid)
            if kind == "file":
                with archive.extractfile(item) as stream:
                    if name in INDEXES:
                        if item.size > 16 * CHUNK:
                            raise ValueError(f"Git 索引过大：{name!r}")
                        entry["git_v2_sha256"] = index_digest(stream.read())
                    else:
                        entry["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
            elif kind in ("hardlink", "symlink"):
                entry["target"] = canonical(item.linkname) if kind == "hardlink" else item.linkname
            elif kind in ("char", "block"):
                entry.update(major=item.devmajor, minor=item.devminor)
            entries[name] = entry
        # 读完 gzip 校验尾部，拒绝结束块之后拼接的其他归档。
        if not entries or archive.fileobj.read(512) != bytes(512):
            raise ValueError("空归档或缺少 tar 结束块")
        while chunk := archive.fileobj.read(CHUNK):
            if len(chunk) % 512 or chunk.strip(b"\0"):
                raise ValueError("tar 尾部异常")
    return entries


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"清单键重复：{key!r}")
        result[key] = value
    return result


def load(path):
    with open(path, encoding="utf-8") as src:
        entries = json.load(src, object_pairs_hook=unique)
    if not isinstance(entries, dict) or not entries:
        raise ValueError(f"无效清单：{path}")
    for name, entry in entries.items():
        kind = entry.get("type") if isinstance(entry, dict) else None
        fields = {"size", "mode", "uid", "gid"}
        if kind in ("char", "block"):
            fields.update(("major", "minor"))
        if (canonical(name) != name or kind not in TYPES.values() or (name == "." and kind != "dir")
                or any(type(entry.get(k)) is not int for k in fields)
                or entry["size"] < 0 or (kind != "file" and entry["size"])):
            raise ValueError(f"无效成员：{name!r}")
        fields.add("type")
        if kind == "file":
            key = "git_v2_sha256" if name in INDEXES else "sha256"
            fields.add(key)
            if not isinstance(entry.get(key), str) or not re.fullmatch("[0-9a-f]{64}", entry[key]):
                raise ValueError(f"无效摘要：{name!r}")
        elif kind in ("hardlink", "symlink"):
            fields.add("target")
            if not isinstance(entry.get("target"), str):
                raise ValueError(f"无效链接：{name!r}")
        if fields != entry.keys():
            raise ValueError(f"无效字段：{name!r}")
    return entries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    export_cmd = commands.add_parser("export", help="将规范成员清单输出到标准输出")
    export_cmd.add_argument("archive", help="待检查的 RootFS 归档路径")
    compare = commands.add_parser("compare", help="比较两份清单，列出前 20 处差异并报告总数")
    compare.add_argument("local", help="本机导出的 JSON 清单路径")
    compare.add_argument("colab", help="另一环境导出的 JSON 清单路径")
    args = parser.parse_args()
    if hasattr(args, "archive"):
        json.dump(export(args.archive), sys.stdout, sort_keys=True, separators=(",", ":"))
        print()
        return 0
    local, colab = load(args.local), load(args.colab)
    count = 0
    for name in sorted(local.keys() | colab.keys()):
        if local.get(name) != colab.get(name):
            count += 1
            if count <= 20:
                print(f"{name!r}: LOCAL={local.get(name)!r} COLAB={colab.get(name)!r}")
    print(f"FAIL: {count} 处差异" if count else f"PASS: {len(local)} 个成员")
    return int(bool(count))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error) as exc:
        sys.exit(f"错误：{exc}")
