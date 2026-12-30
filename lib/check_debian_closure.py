"""离线验证 Debian 系统锁。使用宿主 /usr/bin/python3 和 python3-apt，不打开 APT 缓存。

核对当前锁：/usr/bin/python3 lib/check_debian_closure.py
复核裁减（需要旧版全量缓存）：
git show 995adb6bb33dd2c9221826bddb8b5f0389314222:lib/system.lock |
    /usr/bin/python3 lib/check_debian_closure.py --previous-stdin
"""

import argparse
from collections import defaultdict
import hashlib
from pathlib import Path
import runpy
import sys

import apt_pkg


LIB = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(LIB / "audit_debian_core_system.py"))
NATIVE = AUDIT["NATIVE"]
PREVIOUS = "09052345523ac564bd09feacbd9bd352dc8b48de8de745aa90b71d48bf188b63"
BROWSER = {"chromium", "chromium-common", "chromium-sandbox"}
# 独立版 pnpm 的动态链接依赖不在任何应用 deb 中。
RUNTIME = {"libatomic1"}
apt_pkg.init_system()


def load(data, cache):
    NATIVE["_debs"](data)
    with AUDIT["verified"](cache / NATIVE["BASE"], NATIVE["BASE_SHA256"], "") as stream:
        text, _ = AUDIT["scan"](stream, "/var/lib/dpkg/status")
    installed = {}
    for paragraph in text.strip().split("\n\n"):
        section = apt_pkg.TagSection(paragraph + "\n\n")
        if section["Status"] == "install ok installed":
            if section["Package"] in installed:
                raise ValueError("WSL 重复安装记录")
            installed[section["Package"]] = section
    packages, roots = {}, set(installed) | RUNTIME
    for line in data.decode("ascii").splitlines():
        name, version, arch, mark, digest, url = line.split()
        if digest == "-":
            fields = installed[name]
        else:
            with AUDIT["verified"](cache / "system" / (digest + ".deb"), digest, url) as stream:
                control, _ = AUDIT["deb"](stream, "ctrl")
                fields = apt_pkg.TagSection(control + "\n\n")
        AUDIT["identify"](fields, name, version, arch, digest == "-")
        packages[name] = fields
        if mark == "manual" or fields.get("Essential") == "yes" or fields.get("Protected") == "yes":
            roots.add(name)
    return packages, roots, set(installed)


def relations(fields, key):
    return apt_pkg.parse_depends(fields.get(key, ""), False, "amd64")


def graph(packages):
    providers = defaultdict(list)
    for name, fields in packages.items():
        providers[name].append((name, fields["Version"]))
        for group in relations(fields, "Provides"):
            if len(group) != 1 or group[0][2] not in ("", "=") or ":" in group[0][0]:
                raise ValueError(f"不支持的 Provides：{name} {group}")
            virtual, version, _ = group[0]
            providers[virtual].append((name, version))

    def matches(group):
        for dependency, version, op in group:
            base, _, qualifier = dependency.partition(":")
            if qualifier not in ("", "any", "native", "amd64"):
                raise ValueError(f"不支持的架构：{dependency}")
            for name, actual in providers[base]:
                if qualifier == "any" and packages[name].get("Multi-Arch") != "allowed":
                    continue
                if not op or (actual and apt_pkg.check_dep(actual, op, version)):
                    yield name

    edges = defaultdict(set)
    for name, fields in packages.items():
        for key in ("Depends", "Pre-Depends"):
            for group in relations(fields, key):
                found = set(matches(group))
                if not found:
                    raise ValueError(f"{name} 缺少 {key}：{group}")
                # 保守保留已安装且满足约束的全部候选，不自行重选提供者。
                edges[name].update(found)
        for key in ("Breaks", "Conflicts"):
            for group in relations(fields, key):
                conflicts = set(matches(group)) - {name}
                if conflicts:
                    raise ValueError(f"{name} {key}：{sorted(conflicts)}")
    return edges


def reachable(edges, roots):
    seen, todo = set(), list(roots)
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(edges.get(name, ()))
    return seen


def removal(packages, roots, installed, previous):
    if not roots <= packages.keys() or installed & BROWSER:
        raise ValueError(f"WSL 或运行时根包不符：{sorted(roots - packages.keys())}")
    if packages.keys() & BROWSER != (BROWSER if previous else set()):
        raise ValueError("浏览器包集合不符")
    edges = graph(packages)
    keep = reachable(edges, roots - BROWSER)
    if keep & BROWSER:
        raise ValueError("保留包仍依赖浏览器")
    removed = packages.keys() - keep
    unrelated = removed - reachable(edges, BROWSER)
    if unrelated:
        raise ValueError(f"存在与浏览器无关的孤立包：{sorted(unrelated)}")
    if removed:
        graph({name: packages[name] for name in keep})
    return removed


def prune(data, cache, previous):
    expected = PREVIOUS if previous else NATIVE["SYSTEM_SHA256"]
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("系统锁摘要不符")
    packages, roots, installed = load(data, cache)
    removed = removal(packages, roots, installed, previous)
    # 原自动依赖改为显式运行时根，避免 apt autoremove 破坏 pnpm。
    result = b"".join(line.replace(b" amd64 auto ", b" amd64 manual ", 1)
                      if line.split()[0].decode() in RUNTIME else line
                      for line in data.splitlines(keepends=True) if line.split()[0].decode() not in removed)
    return result, removed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous-stdin", action="store_true")
    args = parser.parse_args()
    current = (LIB / "system.lock").read_bytes()
    source = sys.stdin.buffer.read() if args.previous_stdin else current
    result, removed = prune(source, LIB.parent / ".tmp/debian13-agent-reproduce", args.previous_stdin)
    print(f"保留 {len(result.splitlines())} 包，SHA-256 {hashlib.sha256(result).hexdigest()}")
    print(f"移除 {len(removed)} 包：{' '.join(sorted(removed))}")
    if current != result:
        raise SystemExit("裁减结果与当前系统锁不同")
