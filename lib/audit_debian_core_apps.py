"""只读核对 Debian Core 普通原件；Git 仅引用独立实验记录，不读取 bundle。"""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import stat
import tarfile
import zipfile


LIB = Path(__file__).resolve().parent
CORE = runpy.run_path(str(LIB / "mkosi_core.py"))
INPUTS = CORE["BUILDER"]
APP = INPUTS["app"]
GIT = runpy.run_path(str(LIB / "mkosi_git.py"))["UPSTREAM"]
CHEZ = json.loads((LIB.parent / "components.lock.json").read_bytes())["packages"]["chezmoi"]
DOC = APP.HOME / ".local/share/doc/debian13-agent-apps"
BIN = APP.HOME / ".local/bin"
P10K = APP.ZINIT / "plugins" / APP.P10K
TARGETS = {
    "node": APP.MISE / "installs/node" / APP.NODE,
    "pnpm": APP.MISE / "installs/pnpm" / APP.PNPM,
    "mise": BIN / "mise", "bun": BIN / "bun", "uv": BIN / "uv",
    "lightpanda": BIN / "lightpanda",
    "gitstatusd": P10K / "gitstatus/usrbin/gitstatusd",
    "zinit": APP.ZINIT / "zinit.git", "p10k": P10K,
    "chezmoi": Path("/usr/local/bin/chezmoi"),
}
# 仅转录 reproduction.log 的独立输出，非缓存校验值、签核或构建输入。
EXPERIMENT = {
    "8682ebe560c5c88c0f30e266fc4a6770b06bba77": "abeb87406baab781c2d654da3cfbd40d384c3d15c783cdfab6748d0d82544a77",
    "35833ea15f14b71dbcebc7e54c104d8d56ca5268": "5c03b9bcd213890b3dbb82bfffe99ef720cb6ec9ad1d9aa99ae5d0c7ce0ec561",
}


def read_locked(path, digest):
    if path.name.endswith(".bundle"):
        raise ValueError("不读取 Git bundle")
    with CORE["ARCHIVE"]["_directory"](path.parent) as fd:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path.name, flags, dir_fd=fd), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"需要独立普通文件：{path}")
            data = stream.read(128 * 1024 * 1024 + 1)
    if len(data) > 128 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"超限或摘要不符：{path}")
    return data


def selection():
    rows = {}
    for role in sorted(TARGETS.keys() - GIT.keys() - {"chezmoi"}):
        rows["apps/" + INPUTS["NAMES"][role]] = (role, "payload", INPUTS["URLS"][role], TARGETS[role])
    for role in TARGETS.keys() - {"node", "chezmoi"} | {"uv-apache"}:
        path, digest = INPUTS["NOTICES"][role]
        name = role.removesuffix("-apache")
        rows[f"apps/license-{role}-{digest}.txt"] = (
            name, "notice", "https://raw.githubusercontent.com/" + path, DOC / (name + ".txt"))
    for name, (url, _) in INPUTS["SOURCES"].items():
        role = "lightpanda" if name == APP.LIGHTPANDA_SOURCE else "gitstatusd"
        rows["apps/" + name] = (role, "source", url, DOC / name)
    rows["components/" + Path(CHEZ["url"]).name] = ("chezmoi", "payload", CHEZ["url"], TARGETS["chezmoi"])
    rows["components/chezmoi.LICENSE"] = (
        "chezmoi", "notice", CHEZ["licenses"]["chezmoi.LICENSE"]["url"], "/usr/local/share/doc/chezmoi/LICENSE")
    locks = CORE["NATIVE"]["inventory"]("core")
    if rows.keys() != locks.keys() or len(rows) != 21:
        raise ValueError("Core 选材变化，需复审")
    return {key: dict(role=role, kind=kind, url=url, installed=str(target), sha256=locks[key])
            for key, (role, kind, url, target) in sorted(rows.items())}


def inspect_tar(data, role):
    files, notices, packages, evidence = set(), set(), {}, {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|*") as archive:
        for entry in archive:
            if not entry.isfile():
                continue
            path = Path(entry.name)
            if path in files or path.is_absolute() or ".." in path.parts:
                raise ValueError(f"异常成员：{path}")
            files.add(path)
            if re.match(r"^(licen[cs]e|notice|copying)([.-]|$)", path.name, re.I):
                notices.add(path.parent)
            if role in ("node", "pnpm") and path.name == "package.json" and "node_modules" in path.parts:
                package = json.loads(archive.extractfile(entry).read())
                if "name" in package and "version" in package:
                    packages[path.parent] = f"{package['name']}@{package['version']}"
            elif path == Path(f"node-v{APP.NODE}-linux-x64/LICENSE"):
                text = archive.extractfile(entry).read()
                evidence.update(license_sha256=hashlib.sha256(text).hexdigest(),
                                sections=re.findall(r"^- ([^,\n]+), located at", text.decode(), re.M),
                                copied_to=str(DOC / "node.txt"))
            elif path.name == "build.info" and role == "gitstatusd":
                text = archive.extractfile(entry).read().decode()
                evidence["build_info"] = dict(re.findall(r'^(libgit2_\w+)="([^"]+)"', text, re.M))
            elif path == Path("pnpm"):
                binary = archive.extractfile(entry).read()
                evidence["sea_fuse"] = bool(re.search(rb"NODE_SEA_FUSE_[a-f0-9]+:1", binary))
                evidence["version_strings"] = sorted(set(
                    s.decode() for s in re.findall(rb"\x00(v2\d\.\d+\.\d+)\x00", binary)))
            elif path == Path("chezmoi"):
                binary = archive.extractfile(entry).read()
                if hashlib.sha256(binary).hexdigest() != CHEZ["sha256"]:
                    raise ValueError("chezmoi 成员摘要不符")
                deps = set(re.findall(rb"\ndep\t([^\t\n]+)\t([^\t\n]+)", binary))
                evidence.update(binary_sha256=CHEZ["sha256"], distinct_go_dep_pairs=len(deps))
            elif path == Path("LICENSE") or (role == "gitstatusd" and len(path.parts) == 2
                                              and path.name in ("COPYING", "LICENSE")):
                evidence[path.name] = hashlib.sha256(archive.extractfile(entry).read()).hexdigest()
    evidence.update(regular_files=len(files), notice_dirs=len(notices))
    if role in ("node", "pnpm"):
        evidence.update(package_manifests=len(packages),
                        no_adjacent_notice=sorted(packages[key] for key in packages.keys() - notices),
                        executables=sorted(str(p) for p in files if p.suffix in (".exe", ".node", ".wasm")))
    if role == "node":
        root = Path(f"node-v{APP.NODE}-linux-x64/lib/node_modules")
        evidence["bundled"] = [packages[root / name] for name in ("npm", "corepack")]
        if not evidence.get("sections"):
            raise ValueError("Node 许可分节缺失")
    if len(files) <= 8:
        evidence["members"] = sorted(map(str, files))
    return evidence


def audit(cache):
    rows = selection()
    git = {}
    for key, record in rows.items():
        role = record["role"]
        data = read_locked(cache / key, record["sha256"])
        if record["kind"] == "notice" and role in GIT:
            spec = GIT[role]
            blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            if (blob != spec["entries"]["LICENSE"] or APP.COMMITS[role] != spec["commit"]
                    or INPUTS["REPOS"][role] != spec["repo"]):
                raise ValueError(f"Git 许可对象或来源变化：{role}")
            git[role] = dict(spec, installed=str(TARGETS[role]), experiment_sha256=EXPERIMENT[spec["commit"]])
        elif key.endswith((".tar.gz", ".tar.xz")):
            record["archive"] = inspect_tar(data, role)
        elif key.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                record["members"] = archive.namelist()
        del data
    return dict(scope="debian-13-amd64-core", status="review-required", ordinary=rows, git_evidence_only=git,
                public_seed_roles=[], assembly_only=sorted(TARGETS),
                additional_installs={"uv": [str(BIN / "uvx")], "bun": [str(BIN / "bunx")],
                                     "mise": [str(APP.MISE / "shims" / name)
                                              for name in ("node", "npm", "npx", "pnpm")]},
                review_topics={"lightpanda": "AGPL-3.0-and-build-dependencies",
                               "bun": "LGPL-relink-and-notices", "gitstatusd": "libgit2-source-mismatch",
                               "pnpm": "embedded-runtime-and-vendor", "node": "bundled-notices",
                               "mise": "rust-dependencies", "uv": "rust-dependencies",
                               "chezmoi": "go-dependencies", "zinit": "git-history", "p10k": "git-history"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    print(json.dumps(audit(parser.parse_args().cache), indent=2, sort_keys=True, ensure_ascii=False))
