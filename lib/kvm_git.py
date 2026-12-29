"""普通用户从两个固定原仓生成 Core bundle；验签、对象审计和外部字节摘要缺一不可。"""

import hashlib
import os
from pathlib import Path
import re
import runpy
import signal
import subprocess
import tempfile


LIB = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(LIB / "mkosi_git.py"))
MATERIALS = runpy.run_path(str(LIB / "kvm_materials.py"))
SIGNERS = {
    "zinit": ("web-flow", "968479A1AFF927E37D1A566BB5690EEEBB952194"),
    "p10k": ("romkatv", "8B060F8B9EB395614A669F2A90ACE942EB90C3DD"),
}
# 独立核对的单钥二进制原件；账号公钥集合可能增删，不作为验签密钥环。
KEY_PINS = {
    "web-flow": (1150, "878730e9ece9143bb14d634d55aa56f0570876b00aa28cc310090fe7262f1122"),
    "romkatv": (2267, "3e006c7a085977a1dc16d16827a1af0f40ac807c68ab63720b36eaf726ce0d57"),
}
TAG = "ff0311157d6b24fea21aa70699783f362b0f554f"
# 避免 pack-objects 优先编排本地 refs/tags/* 指向的对象，远端仍只取已审标签。
TAG_REF = "refs/probe/target"
PACK = ("pack-objects", "--stdout", "--no-reuse-object", "--no-reuse-delta", "--threads=1",
        "--compression=6", "--window=10", "--depth=50")


def _require(ok):
    if not ok:
        raise ValueError("Core Git rejected")


def _git(repo, *args, data=b"", out=None):
    # 只有固定 fetch 可使用 HTTPS；不继承代理、凭据、模板、配置或工作树定位变量。
    env = dict(PATH="/usr/bin:/bin", HOME=str(repo.parent), LC_ALL="C", GIT_CONFIG_GLOBAL="/dev/null",
               GIT_CONFIG_NOSYSTEM="1", GIT_ATTR_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               GIT_CEILING_DIRECTORIES=str(repo.parent), GIT_NO_LAZY_FETCH="1",
               GIT_ALLOW_PROTOCOL="https" if args[0] == "fetch" else "")
    cmd = ["/usr/bin/prlimit", "--as=1073741824", "--cpu=90", "--core=0", "--fsize=268435456", "--",
           "/usr/bin/git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null",
           "-c", "credential.helper=", "-c", "credential.interactive=false", "-c", "http.followRedirects=false",
           "-c", "fetch.fsckObjects=true", "-c", "pack.threads=1", "-c", "core.bigFileThreshold=16m", *args]
    with tempfile.TemporaryFile(dir=repo.parent) as capture:
        with subprocess.Popen(cmd, cwd=repo, env=env, stdin=subprocess.PIPE, stdout=out or capture,
                              stderr=subprocess.DEVNULL, start_new_session=True) as child:
            try:
                child.communicate(data, timeout=120)
            except BaseException:
                # 同时停止本次 Git 启动的 HTTPS 助手和索引子进程。
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
                raise
            _require(child.returncode == 0)
        _require(capture.tell() <= 16 << 20)
        capture.seek(0)
        return capture.read()


def _key(work, fetch, account, fingerprint):
    get = MATERIALS["_getter"](work, fetch)
    size, digest = KEY_PINS[account]
    asc = get(f"https://github.com/{account}.gpg", "all.asc", 2 << 20)
    keys, ring = work / "all.gpg", work / "signer.gpg"
    gpg = ("/usr/bin/gpg", "--no-options", "--batch", "--no-autostart", "--no-auto-key-retrieve", "--no-tty")
    MATERIALS["_run"](work, *gpg, "--output", keys, "--dearmor", asc)
    MATERIALS["_file"](keys, 2 << 20)
    MATERIALS["_run"](work, *gpg, "--no-default-keyring", "--keyring", keys,
                      "--output", ring, "--export", fingerprint)
    MATERIALS["_check"](MATERIALS["_file"](ring, size), digest, size)
    rows = MATERIALS["_run"](work, *gpg, "--with-colons", "--show-keys", ring).splitlines()
    primary, = [i for i, row in enumerate(rows) if row.startswith(b"pub:")]
    fields = rows[primary].split(b":")
    # 小写 s 表示主钥本身能签名；只有子钥能签名时的大写 S 不够。
    _require(fields[1] not in (b"i", b"r", b"e", b"d") and b"s" in fields[11] and b"D" not in fields[11])
    fpr = rows[primary + 1].split(b":")
    _require(fpr[0] == b"fpr" and fpr[9] == fingerprint.encode())
    return ring


def _object(repo, kind, oid):
    obj = _git(repo, "cat-file", kind, oid)
    _require(hashlib.sha1(f"{kind} {len(obj)}\0".encode() + obj).hexdigest() == oid)
    return obj


def _signed(repo, role, spec):
    commit = spec["commit"]
    obj = _object(repo, "commit", commit)
    _require(obj.startswith(f"tree {spec['tree']}\n".encode()))
    begin = b"-----BEGIN PGP SIGNATURE-----"
    end = b"-----END PGP SIGNATURE-----"
    if role == "zinit":
        # 固定提交的 gpgsig 是最后一个头字段。只去掉这一字段及续行的一个前导空格。
        headers, blank, message = obj.partition(b"\n\n")
        _require(blank and headers.count(b"\ngpgsig ") == 1)
        unsigned, block = headers.split(b"\ngpgsig ")
        lines = block.split(b"\n")
        _require(all(line.startswith(b" ") for line in lines[1:]))
        signature = b"\n".join([lines[0], *(line[1:] for line in lines[1:])])
        payload = unsigned + blank + message
    else:
        _require(_git(repo, "rev-parse", "--verify", TAG_REF) == (TAG + "\n").encode())
        tag = _object(repo, "tag", TAG)
        _require(tag.startswith(f"object {commit}\ntype commit\ntag v1.20.0\ntagger ".encode()))
        payload, marker, tail = tag.partition(begin)
        _require(marker and payload.endswith(b"\n"))
        signature = marker + tail
    _require(signature.startswith(begin + b"\n") and signature.rstrip(b"\n").endswith(end)
             and signature.count(begin) == signature.count(end) == 1)
    return payload, signature


def _oids(repo, commit, *, tag=False):
    rows = _git(repo, "cat-file", "--batch-all-objects", "--batch-check=%(objectname)").splitlines()
    reachable = _git(repo, "rev-list", "--objects", "--no-object-names", commit).splitlines()
    ids = set(reachable)
    # 原仓 p10k 多一个已验签标签对象；投递的单引用包只含目标提交的完整可达闭包。
    _require(0 < len(ids) <= 250000 and len(rows) == len(set(rows))
             and set(rows) == ids | ({TAG.encode()} if tag else set())
             and TAG.encode() not in ids and commit.encode() in ids
             and all(re.fullmatch(b"[0-9a-f]{40}", oid) for oid in ids))
    return b"".join(oid + b"\n" for oid in sorted(ids))


def _one(work, fetch, role, spec, target, expected):
    account, fingerprint = SIGNERS[role]
    print("KVM_GIT", role, "key", flush=True)
    ring = _key(work, fetch, account, fingerprint)
    print("KVM_GIT", role, "fetch", flush=True)
    repo = work / "upstream.git"
    repo.mkdir()
    _git(repo, "init", "--bare", "--quiet", "--template=")
    commit = spec["commit"]
    ref = f"refs/tags/v1.20.0:{TAG_REF}" if role == "p10k" else commit
    _git(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
         "--no-auto-maintenance", "--no-write-commit-graph", f"https://github.com/{spec['repo']}.git", ref)
    _require(_git(repo, "rev-parse", "--is-shallow-repository") == b"false\n")
    print("KVM_GIT", role, "signature", flush=True)
    payload, signature = _signed(repo, role, spec)
    message, sig = work / "payload", work / "signature"
    with message.open("xb") as out:
        out.write(payload)
    with sig.open("xb") as out:
        out.write(signature)
    MATERIALS["_signature"](work, ring, fingerprint, sig, message)
    print("KVM_GIT", role, "objects", flush=True)
    items = _oids(repo, commit, tag=role == "p10k")
    print("KVM_GIT", role, "pack", flush=True)
    header = f"# v2 git bundle\n{commit} {AUDIT['REF']}\n\n".encode()
    with target.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        out.write(header)
        out.flush()
        _git(repo, *PACK, data=items, out=out)
    print("KVM_GIT", role, "digest", flush=True)
    with target.open("rb") as bundle:
        _require(len(header) < os.fstat(bundle.fileno()).st_size <= AUDIT["LIMIT"])
        digest = hashlib.file_digest(bundle, "sha256").hexdigest()
        _require(digest == expected)
        print("KVM_GIT", role, "strict", flush=True)
        bundle.seek(len(header) + 8)
        _require(int.from_bytes(bundle.read(4), "big") == items.count(b"\n"))
        bundle.seek(0)
        checked = work / "checked.git"
        AUDIT["_inspect"](checked, bundle, spec)
        _require(_oids(checked, commit) == items)
    return digest


def prepare(work: Path, fetch, dest: Path, expected: dict[str, str]) -> dict[str, str]:
    """独立摘要按 zinit、p10k 提供。两项均通过后才移入临时私有目录；返回缓存相对路径到摘要的映射。"""
    try:
        AUDIT["_check_sources"]()
        _require(isinstance(expected, dict) and expected.keys() == SIGNERS.keys()
                 and all(re.fullmatch("[0-9a-f]{64}", value) for value in expected.values()))
        pins = expected.copy()
        plan = AUDIT["PLAN"]
        dest = dest.absolute()
        _require(work.anchor == dest.anchor == "/" and not work.is_relative_to(plan["CACHE"])
                 and not dest.is_relative_to(plan["CACHE"]) and not os.path.lexists(dest))
        with plan["directory"](work) as fd, plan["directory"](dest.parent):
            _require(not os.fstat(fd).st_mode & 0o077 and not os.listdir(fd))
            with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
                stage = Path(temp) / "bundles"
                stage.mkdir(mode=0o700)
                results = {}
                for role, spec in AUDIT["UPSTREAM"].items():
                    name = spec["commit"] + ".bundle"
                    with tempfile.TemporaryDirectory(dir=work) as scratch:
                        results["apps/" + name] = _one(Path(scratch), fetch, role, spec, stage / name, pins[role])
                _require(not os.path.lexists(dest))
                stage.rename(dest)
                return results
    except Exception:
        raise ValueError("Core Git verification failed") from None
