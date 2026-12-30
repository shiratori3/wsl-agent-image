"""按系统审核映射准备 Debian 源包；默认不联网，不解包、不执行源码。"""

import argparse
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import re
import runpy
import tempfile
import urllib.request


LIB = Path(__file__).resolve().parent
AUDIT = LIB.parent / "docs/maintainers/audit"
MAP = AUDIT / "debian-core-sources.json"
LIMIT = 8 << 20


def encode(data):
    return (json.dumps(data, sort_keys=True, indent=2) + "\n").encode()


def mapping():
    audit = runpy.run_path(str(LIB / "audit_debian_core_system.py"))
    return audit["source_map"]((AUDIT / "debian-core-system.json").read_bytes())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("快照请求重定向")


def request(url):
    return urllib.request.build_opener(NoRedirect).open(url, timeout=90)


def snapshot(row):
    with request(row["api"]) as stream:
        data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("快照响应过大")
    result = json.loads(data)
    if (result["package"], result["version"]) != (row["source"], row["version"]):
        raise ValueError("快照源包身份不符")
    files = {}
    for item in result["result"]:
        key = item["hash"]
        if not re.fullmatch("[0-9a-f]{40}", key) or key in files:
            raise ValueError("快照标识异常")
        # 同一内容可能在多个源包、多个归档区以不同文件名出现。
        files[key] = {(entry["name"], entry["size"]) for entry in result["fileinfo"][key]}
    return files


def dsc_files(data, row):
    """只解析控制字段，不把明文签名外壳当作签名验证。"""
    text = data.decode().replace("\r\n", "\n")
    if text.startswith("-----BEGIN PGP SIGNED MESSAGE-----\n"):
        text, sep, signature = text.split("\n\n", 1)[1].partition("\n-----BEGIN PGP SIGNATURE-----\n")
        if not sep or not signature.rstrip().endswith("-----END PGP SIGNATURE-----"):
            raise ValueError("不完整的签名外壳")
    fields = {}
    key = None
    for line in text.rstrip("\n").split("\n"):
        if key and line.startswith((" ", "\t")):
            fields[key].append(line.strip())
            continue
        key, sep, value = line.partition(":")
        key = key.lower()
        if not sep or not re.fullmatch("[a-z0-9-]+", key) or key in fields:
            raise ValueError("异常或重复的 .dsc 字段")
        fields[key] = [value.strip()] if value.strip() else []
    if fields["source"] != [row["source"]] or fields["version"] != [row["version"]]:
        raise ValueError(".dsc 源包身份不符")
    entries = {}
    for field in ("files", "checksums-sha256"):
        items = {}
        for line in fields[field]:
            digest, size, name = line.split()
            if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_~-]*", name)
                    or name.endswith(".dsc") or name == "receipt.json" or name in items
                    or not re.fullmatch("[1-9][0-9]*", size)
                    or not re.fullmatch("[0-9a-f]{32}" if field == "files" else "[0-9a-f]{64}", digest)):
                raise ValueError(f".dsc 文件记录异常：{name}")
            items[name] = (int(size), digest)
        entries[field] = items
    strong = entries["checksums-sha256"]
    if not strong or {k: v[0] for k, v in strong.items()} != {k: v[0] for k, v in entries["files"].items()}:
        raise ValueError(".dsc 强摘要覆盖不全")
    return strong


def independent(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
        raise ValueError(f"不是独立文件：{path}")


def collect(directory, row, online):
    files = snapshot(row) if online else None
    receipt = {}

    def read(name, size=None, digest=None):
        path = directory / name
        limit = LIMIT if size is None else size
        sha1 = hashlib.sha1(usedforsecurity=False)
        sha256 = hashlib.sha256()
        total = 0
        if online:
            matches = [k for k, aliases in files.items()
                       if any(n == name and (size is None or s == size) for n, s in aliases)]
            if len(matches) != 1:
                raise ValueError(f"没有唯一快照文件：{name}")
            stream = request("https://snapshot.debian.org/file/" + matches[0])
        else:
            independent(path)
            stream = path.open("rb")
        with stream, (path.open("xb") if online else nullcontext()) as target:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                total += len(chunk)
                if total > limit:
                    raise ValueError(f"文件过大：{name}")
                sha1.update(chunk)
                sha256.update(chunk)
                if online:
                    target.write(chunk)
        key = sha1.hexdigest()
        if online and (key != matches[0] or (name, total) not in files[key]):
            raise ValueError(f"快照标识或大小不符：{name}")
        if size is not None and (total != size or sha256.hexdigest() != digest):
            raise ValueError(f"源码大小或 SHA-256 不符：{name}")
        receipt[name] = dict(bytes=total, sha256=sha256.hexdigest(), snapshot_id=key)

    dsc = f'{row["source"]}_{row["version"].split(":")[-1]}.dsc'
    read(dsc)
    for name, (size, digest) in dsc_files((directory / dsc).read_bytes(), row).items():
        read(name, size, digest)
    # 同一快照对象可同时满足多个文件名；逐个核验后再比较对象集合。
    if online and set(files) != {entry["snapshot_id"] for entry in receipt.values()}:
        raise ValueError("快照包含 .dsc 未引用的文件")
    record = encode(dict(api=row["api"], files=receipt))
    path = directory / "receipt.json"
    if online:
        with path.open("xb") as stream:
            stream.write(record)
    else:
        independent(path)
        if path.stat().st_size != len(record) or path.read_bytes() != record:
            raise ValueError(f"源码回执不符：{directory}")
        if {p.name for p in directory.iterdir()} != set(receipt) | {path.name}:
            raise ValueError(f"源码目录有额外文件：{directory}")
    return hashlib.sha256(record).hexdigest()


def inventory(root, plan, fetch=False):
    root = root.absolute()
    if root.resolve() != root:
        raise ValueError("源码目录不能经链接或 .. 访问")
    if fetch:
        root.mkdir(exist_ok=True)
    records = {}
    for row in plan["debian"]:
        name = row["source"] + "_" + row["version"]
        directory = root / name
        if directory.is_symlink():
            raise ValueError(f"拒绝链接：{directory}")
        if fetch and not directory.exists():
            with tempfile.TemporaryDirectory(dir=root) as tmp:
                records[name] = collect(Path(tmp), row, True)
                Path(tmp).rename(directory)
        else:
            records[name] = collect(directory, row, False)
    if {p.name for p in root.iterdir()} != set(records):
        raise ValueError("源码目录含未映射的条目")
    return encode(dict(map_sha256=hashlib.sha256(encode(plan)).hexdigest(), receipts=records))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(required=True, dest="command")
    commands.add_parser("map")
    for mode in ("fetch", "verify"):
        child = commands.add_parser(mode)
        child.add_argument("directory", type=Path)
        if mode == "verify":
            child.add_argument("--sha256", required=True, help="已固定的总清单摘要")
    args = cli.parse_args()
    plan = mapping()
    if args.command == "map":
        result = encode(plan)
    else:
        if MAP.read_bytes() != encode(plan):
            raise ValueError("源码映射已变化，请先复核")
        result = inventory(args.directory, plan, args.command == "fetch")
        if args.command == "verify" and hashlib.sha256(result).hexdigest() != args.sha256:
            raise ValueError("总清单与固定摘要不符")
    print(result.decode(), end="")


if __name__ == "__main__":
    main()
