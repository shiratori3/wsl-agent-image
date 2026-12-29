"""离线核对独立取得的 Core bundle，仅输出待签核证据，不批准来源或写入缓存。"""

import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PLAN = runpy.run_path(str(ROOT / "lib/native_plan.py"))
LIMIT = PLAN["BUNDLE_LIMIT"]
REF = "refs/heads/image-pin"
# 复核来源：https://api.github.com/repos/{repo}/git/commits/{commit}
# 及同仓库 git/trees/{tree}；签名状态只是上游 API 观察值，不是本机验签。
UPSTREAM = {
    "zinit": {
        "repo": "zdharma-continuum/zinit",
        "commit": "8682ebe560c5c88c0f30e266fc4a6770b06bba77",
        "tree": "b5921c4ac46d478c72b4a44865896d0b1b855ac4",
        "entries": {"LICENSE": "19139238f9a3ce7b8241db13f454cc92455a06d6",
                    "zinit.zsh": "13118d1bb8277a3c64db89f0802e2fc7fa817a3c"},
    },
    "p10k": {
        "repo": "romkatv/powerlevel10k",
        "commit": "35833ea15f14b71dbcebc7e54c104d8d56ca5268",
        "tree": "4da9abfb263670c24dc63e6b9de0dbdf7dc95c9a",
        "entries": {"LICENSE": "7986ede9cf989f5ccd2c0afc85a0b1688e33727c",
                    "powerlevel10k.zsh-theme": "92079d40875e26bc3046cb5a5799e1d246b9f277"},
    },
}


def _git(repo, *args):
    env = dict(PATH="/usr/bin:/bin", HOME=str(repo), LANG="C", GIT_ALLOW_PROTOCOL="",
               GIT_TERMINAL_PROMPT="0", GIT_ATTR_NOSYSTEM="1", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CEILING_DIRECTORIES=str(repo.parent))
    command = ["/usr/bin/prlimit", "--as=1073741824", "--fsize=268435456", "--cpu=60", "--core=0",
               "--", "/usr/bin/git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null",
               "-c", "pack.threads=1", "-c", "core.bigFileThreshold=16m", *args]
    # fsck 可能列出大量不可达对象，不把不受信文本存入内存或输出到终端。
    with tempfile.TemporaryFile(dir=repo.parent) as output:
        subprocess.run(command, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=output,
                       stderr=subprocess.DEVNULL, check=True, timeout=90)
        output.seek(0)
        return output.read(1024)


def _inspect(repo, bundle, spec):
    commit = spec["commit"]
    # 只接受本项目单引用、无前置历史的 v2 格式；直接把剩余完整包交给 index-pack。
    header = f"# v2 git bundle\n{commit} {REF}\n\n".encode()
    if bundle.read(len(header)) != header:
        raise ValueError("bundle 头、提交或引用不符")
    prefix = bundle.read(12)
    if (len(prefix) != 12 or prefix[:8] != b"PACK\0\0\0\2"
            or not 0 < int.from_bytes(prefix[8:], "big") <= 250000):
        raise ValueError("不支持的 Git 包格式或对象数")
    bundle.seek(-20, os.SEEK_END)
    trailer = bundle.read().hex()
    bundle.seek(len(header))
    repo.mkdir()
    _git(repo, "init", "--quiet", "--bare", "--template=")
    # 文件模式拒绝包尾多余字节；不用允许后接协议数据的 --stdin。
    pack = repo / "objects/pack" / f"pack-{trailer}.pack"
    with pack.open("xb") as out:
        shutil.copyfileobj(bundle, out)
    if _git(repo, "index-pack", "--strict", str(pack)) != (trailer + "\n").encode():
        raise ValueError("Git 包摘要不符")
    if _git(repo, "cat-file", "-t", commit) != b"commit\n":
        raise ValueError("目标不是提交")
    if _git(repo, "fsck", "--full", "--strict", "--no-reflogs", "--unreachable", commit):
        raise ValueError("bundle 含无关对象")
    if _git(repo, "rev-parse", "--verify", commit + "^{tree}") != (spec["tree"] + "\n").encode():
        raise ValueError("上游根树不符")
    for path, blob in spec["entries"].items():
        if _git(repo, "ls-tree", "-z", commit, "--", path) != f"100644 blob {blob}\t{path}\0".encode():
            raise ValueError(f"上游入口或许可不符：{path}")


def _check_sources():
    PLAN["ordinary_user"]()
    builder = runpy.run_path(str(ROOT / "lib/app_inputs.py"))
    if (builder["REPOS"] != {key: item["repo"] for key, item in UPSTREAM.items()}
            or builder["app"].COMMITS != {key: item["commit"] for key, item in UPSTREAM.items()}):
        raise ValueError("仓库来源或版本已变化，需要重新复核")


def inspect_private(raw: Path, pins: dict[str, str]):
    """只检查工作包制备器从封印中写出的私有副本，不回读外部路径。"""
    _check_sources()
    for spec in UPSTREAM.values():
        name = f"apps/{spec['commit']}.bundle"
        with (raw / name).open("rb") as bundle:
            if (not 0 < os.fstat(bundle.fileno()).st_size <= LIMIT
                    or hashlib.file_digest(bundle, "sha256").hexdigest() != pins[name]):
                raise ValueError("私有 bundle 与独立摘要不符")
            bundle.seek(0)
            with tempfile.TemporaryDirectory(dir=raw.parent) as temp:
                _inspect(Path(temp) / "repo", bundle, spec)


def audit(source: Path) -> dict:
    """独立目录直接放两份 <commit>.bundle；独立取得的事实仍须人工审查。"""
    _check_sources()
    expected = {spec["commit"] + ".bundle" for spec in UPSTREAM.values()}
    evidence = {}
    with PLAN["bundle_directory"](source, expected, PLAN["CACHE"]) as fd:
        for role, spec in UPSTREAM.items():
            name = spec["commit"] + ".bundle"
            with tempfile.TemporaryDirectory(dir=ROOT / ".tmp") as temp:
                with tempfile.TemporaryFile(dir=temp, buffering=0) as bundle:
                    size = PLAN["copy_one"](fd, name, bundle, LIMIT, external_bundle=True)
                    bundle.seek(0)
                    digest = hashlib.file_digest(bundle, "sha256").hexdigest()
                    bundle.seek(0)
                    _inspect(Path(temp) / "repo", bundle, spec)
            evidence[role] = {**spec, "ref": REF, "bytes": size, "candidate_sha256": digest}
    return {"format": "mkosi-core-git-evidence-v1", "approved": False, "bundles": evidence}


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("用法：python3 -IB lib/mkosi_git.py 独立来源目录")
    try:
        print(json.dumps(audit(Path(sys.argv[1])), sort_keys=True))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(f"Core Git 离线审计失败：{exc}")
