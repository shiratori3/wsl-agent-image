"""只读核对 Debian Core 的系统输入，不安装软件、不执行包内程序。"""

from collections import Counter, defaultdict
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import runpy
import subprocess
import tarfile
from urllib.parse import quote


LIB = Path(__file__).resolve().parent
ROOT = LIB.parent
NATIVE = runpy.run_path(str(LIB / "native_inputs.py"))
TARGET = runpy.run_path(str(LIB / "targets.py"))["target"]("debian-13")
DOC = "/usr/share/doc/"
COMMON = "/usr/share/common-licenses/"
NOTICE = re.compile(r"(?:copyright|notice[s]?|licen[cs]e[s]?|copying)(?:[._-].*)?", re.I)
BUILT_FIELDS = ("Built-Using", "Static-Built-Using", "X-Cargo-Built-Using")
SOURCE_NAME = r"[a-z0-9][a-z0-9+.-]+"
SOURCE_VERSION = r"(?:[0-9]+:)?[0-9][a-zA-Z0-9.+~-]*"


@contextmanager
def verified(path, digest, url):
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"输入不是独立文件：{path.name}")
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        snapshot = url.startswith("https://snapshot.debian.org/file/")
        if snapshot:
            file_id = hashlib.sha1(usedforsecurity=False)
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
            if snapshot:
                file_id.update(chunk)
        if sha.hexdigest() != digest or (snapshot and file_id.hexdigest() != url.split("/")[-1]):
            raise ValueError(f"输入摘要或快照标识不符：{path.name}")
        stream.seek(0)
        yield stream


def scan(stream, metadata=None, docker=None):
    """仅保存目标成员摘要和链接；不让 tarfile 代为跟随链接。"""
    fields = None
    files = {}
    with tarfile.open(fileobj=stream, mode="r|*") as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError(f"归档路径异常：{name}")
            if item.isdir():
                continue
            path = "/" + str(name)
            if path == metadata:
                if fields is not None or not item.isfile() or not 0 < item.size <= 16 << 20:
                    raise ValueError(f"元数据异常：{path}")
                fields = archive.extractfile(item).read().decode()
                continue
            if not (path.startswith(COMMON) or NOTICE.fullmatch(name.name)
                    or (docker and path.startswith(f"{DOC}{docker}/README"))
                    or (item.issym() and str(name.parent) == DOC.strip("/"))):
                continue
            if path in files:
                raise ValueError(f"重复成员：{path}")
            if item.issym() or item.islnk():
                files[path] = {"symlink" if item.issym() else "hardlink": item.linkname}
            elif item.isfile() and item.size:
                content = archive.extractfile(item)
                files[path] = {"sha256": hashlib.file_digest(content, "sha256").hexdigest(),
                               "bytes": item.size}
            else:
                files[path] = {"unusable": True}
    if metadata and fields is None:
        raise ValueError(f"缺少元数据：{metadata}")
    return fields, files


def deb(stream, part, docker=None):
    stream.seek(0)
    with subprocess.Popen(["/usr/bin/dpkg-deb", f"--{part}-tarfile", "-"],
                          stdin=stream, stdout=subprocess.PIPE, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}) as proc:
        result = scan(proc.stdout, "/control" if part == "ctrl" else None, docker)
        # tar 结束标记之后仍可能有填充；读完再检查解压进程退出状态。
        while proc.stdout.read(65536):
            pass
        if proc.wait():
            raise ValueError(f"deb {part} 解包失败")
    return result


def records(text):
    result = {}
    for stanza in text.strip().split("\n\n"):
        fields = {}
        key = None
        for line in stanza.split("\n"):
            if line.startswith((" ", "\t")):
                if key is None:
                    raise ValueError("控制字段缺少首行")
                if key in BUILT_FIELDS or key == "Source":
                    fields[key] += " " + line.strip()
                continue
            key, value = line.split(":", 1)
            if key.lower().endswith("built-using") and key not in BUILT_FIELDS:
                raise ValueError(f"未识别的内含源码字段：{key}")
            if key in fields:
                raise ValueError(f"重复字段：{key}")
            fields[key] = value.strip()
        name = fields["Package"]
        if name in result:
            raise ValueError(f"重复包：{name}")
        result[name] = fields
    return result


def built_sources(fields):
    """按明确的源包名和精确版本计数，不把静态材料当作另装的二进制包。"""
    if not isinstance(fields, dict) or fields.keys() - set(BUILT_FIELDS):
        raise ValueError("内含源码字段不符")
    for field, value in fields.items():
        seen = set()
        for item in value.split(","):
            match = re.fullmatch(rf"({SOURCE_NAME})\s+\(=\s*({SOURCE_VERSION})\)", item.strip())
            if not match or match.groups() in seen:
                raise ValueError(f"{field} 需要不重复的精确源包版本")
            seen.add(match.groups())
            yield match.groups(), field


def identify(fields, name, version, arch, inherited):
    if ((fields["Package"], fields["Version"], fields["Architecture"]) != (name, version, arch)
            or (inherited and fields["Status"] != "install ok installed")):
        raise ValueError(f"包身份或安装状态不符：{name}")
    match = re.fullmatch(r"([\w+.-]+)(?: \(([^() ]+)\))?", fields.get("Source", name))
    if not match:
        raise ValueError(f"异常 Source：{name}")
    result = dict(source=match[1], source_version=match[2] or version,
                  source_basis="explicit" if match[2] else "name" if "Source" in fields else "binary")
    built = {key: fields[key] for key in BUILT_FIELDS if key in fields}
    if built:
        # 审核记录保留折行合并后的原值，生成映射时再解析一次。
        list(built_sources(built))
        result["built_using"] = built
    return result


def resolve(path, files):
    """在输入索引内解析文档目录或文件链接，不访问宿主目标。"""
    links = []
    while True:
        parent = posixpath.dirname(path)
        key = parent if parent in files else path
        entry = files.get(key, {})
        if "sha256" in entry and key == path:
            return dict(path=path, **entry, **({"links": links} if links else {}))
        if not ("symlink" in entry or "hardlink" in entry):
            return dict(missing=path, links=links)
        if any(link["path"] == key for link in links):
            raise ValueError(f"循环链接：{key}")
        links.append(dict(path=key, **entry))
        target = entry.get("symlink", "/" + entry.get("hardlink", "").lstrip("/"))
        path = posixpath.normpath(posixpath.join(posixpath.dirname(key), target) + path[len(key):])


def audit():
    with verified(LIB / "system.lock", NATIVE["SYSTEM_SHA256"], "") as stream:
        lock = stream.read()
    NATIVE["_debs"](lock)
    rows = [line.split() for line in lock.decode("ascii").splitlines()]
    cache = ROOT / TARGET["cache"] / "system"
    key_url = "https://download.docker.com/linux/debian/gpg"
    with verified(cache / "docker.asc", TARGET["docker_key"], key_url):
        pass
    base = NATIVE["BASE"]
    url = TARGET["base_url"] + base
    with verified(ROOT / ".tmp/debian13-agent-base" / base, NATIVE["BASE_SHA256"], url) as stream:
        status, original = scan(stream, "/var/lib/dpkg/status")
    installed = records(status)
    inherited = {row[0] for row in rows if row[4] == "-"}
    # 不以基础归档中的旧文档为后来替换的包补证。
    files = {path: dict(entry, via="wsl") for path, entry in original.items()
             if path.startswith(COMMON) or (path.startswith(DOC)
                                            and path[len(DOC):].split("/")[0] in inherited)}
    packages = []
    for number, (name, version, arch, mark, digest, url) in enumerate(rows, 1):
        row = dict(line=number, package=name, version=version, arch=arch, mark=mark)
        if digest == "-":
            row.update(origin="wsl")
            fields = installed[name]
        else:
            row.update(origin="docker" if name in NATIVE["DOCKER"] else "snapshot",
                       url=url, sha256=digest)
            with verified(cache / (digest + ".deb"), digest, url) as stream:
                control, _ = deb(stream, "ctrl")
                (fields,) = records(control).values()
                _, entries = deb(stream, "fsys", name if row["origin"] == "docker" else None)
            for path, entry in entries.items():
                if path in files:
                    raise ValueError(f"文档归属冲突：{path}")
                files[path] = dict(entry, via=name)
        row.update(identify(fields, name, version, arch, digest == "-"))
        packages.append(row)
    used = set()
    for row in packages:
        evidence = resolve(DOC + row["package"] + "/copyright", files)
        row["copyright"] = evidence
        used.update(item["path"] for item in evidence.get("links", []))
        if "path" in evidence:
            used.add(evidence["path"])
    common = {path: resolve(path, files) for path in sorted(files) if path.startswith(COMMON)}
    extra = {path: resolve(path, files) for path in sorted(files.keys() - used - common.keys())}
    counts = Counter(row["origin"] for row in packages)
    counts.update("missing" if "missing" in row["copyright"] else
                  "linked" if "links" in row["copyright"] else "direct" for row in packages)
    return dict(scope="debian-13-core-system-inputs", review="not_approved",
                corresponding_source="not_verified", lock_sha256=NATIVE["SYSTEM_SHA256"],
                wsl=dict(url=TARGET["base_url"] + base, sha256=NATIVE["BASE_SHA256"],
                         status_records=len(installed), non_inherited=sorted(installed.keys() - inherited)),
                docker_key=dict(url=key_url, sha256=TARGET["docker_key"]),
                counts=dict(counts), common_licenses=common, other_candidates=extra, packages=packages)


def render(report):
    # 每个包一行，便于对照系统锁和逐包审阅差异。
    packages = report["packages"]
    header = json.dumps({k: v for k, v in report.items() if k != "packages"}, indent=2)
    body = ",\n    ".join(map(json.dumps, packages))
    return header.removesuffix("\n}") + ',\n  "packages": [\n    ' + body + "\n  ]\n}"


def source_map(data):
    """把可信审核记录重新绑定到当前锁；无需为生成映射而下载源包。"""
    NATIVE["_baseline"]()
    report = json.loads(data)
    if (report["lock_sha256"] != NATIVE["SYSTEM_SHA256"]
            or report["wsl"]["sha256"] != NATIVE["BASE_SHA256"]):
        raise ValueError("系统审核与基线不符")
    groups = defaultdict(list)
    references = defaultdict(lambda: defaultdict(list))
    docker = []
    lines = (LIB / "system.lock").read_text().splitlines()
    for i, (line, row) in enumerate(zip(lines, report["packages"], strict=True), 1):
        name = row["package"]
        origin = "docker" if name in NATIVE["DOCKER"] else "wsl" if line.endswith(" - -") else "snapshot"
        if (row["line"] != i or row["origin"] != origin or line.split() != [
                name, row["version"], row["arch"], row["mark"], row.get("sha256", "-"), row.get("url", "-")]):
            raise ValueError(f"系统审核第 {i} 行不符")
        if origin == "docker":
            docker.append(dict(package=name, version=row["version"], line=i, sha256=row["sha256"]))
            continue
        source, version = row["source"], row["source_version"]
        if not re.fullmatch(SOURCE_NAME, source) or not re.fullmatch(SOURCE_VERSION, version):
            raise ValueError(f"源包身份异常：{name}")
        groups[source, version].append(name)
        for pair, field in built_sources(row.get("built_using", {})):
            references[pair][field].append(name)
    debian = []
    for s, v in sorted(groups.keys() | references.keys()):
        entry = dict(source=s, version=v, binaries=groups.get((s, v), []),
                     api=f"https://snapshot.debian.org/mr/package/{quote(s)}/{quote(v)}/srcfiles?fileinfo=1")
        if (s, v) in references:
            entry["referenced_by"] = dict(references[s, v])
        debian.append(entry)
    return dict(lock_sha256=report["lock_sha256"], audit_sha256=hashlib.sha256(data).hexdigest(),
                docker_separate=docker, debian=debian)


if __name__ == "__main__":
    print(render(audit()))
