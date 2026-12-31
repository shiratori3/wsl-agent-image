#!/usr/bin/env python3
"""按 Debian 13 档位补齐公开原件，或只读检查已有缓存；不构建运行层。"""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "lib"
INPUTS = runpy.run_path(str(LIB / "public_inputs.py"))
GIT = runpy.run_path(str(LIB / "public_bundles.py"))
CACHE = runpy.run_path(str(LIB / "public_cache.py"))
Cache = CACHE["Cache"]


class InvalidInput(Exception):
    """仅报告本地清单中的名称，不转发网络或子进程异常。"""


def missing(cache, files, check_only):
    pending = []
    for name, (_, digest) in files.items():
        try:
            present = cache.check(name, digest)
        except Exception:
            raise InvalidInput(f"缓存校验失败：{name}") from None
        if not present:
            if check_only:
                raise InvalidInput(f"缓存缺失：{name}")
            pending.append(name)
    return pending


def download(cache, files, name):
    try:
        cache.fetch(name, *files[name])
    except CACHE["DownloadError"] as exc:
        raise InvalidInput(f"下载或校验失败：{name} {exc}") from None
    except Exception:
        raise InvalidInput(f"下载或校验失败：{name}") from None


def fetch_npm(cache, files, names):
    # 不预先排队整个依赖树；任一失败后不再派发，等待在途下载自行收尾。
    if not names:
        return
    remaining = iter(names)
    with ThreadPoolExecutor(max_workers=4) as pool:
        active = set()
        while True:
            while len(active) < 4 and (name := next(remaining, None)) is not None:
                active.add(pool.submit(download, cache, files, name))
            if not active:
                return
            done, active = wait(active, return_when=FIRST_COMPLETED)
            for task in done:
                task.result()


def check_skills(cache, files, work):
    # 裁剪器仅接触重新核验的私有快照，不将派生包混入原件缓存。
    snapshots = work / "skills"
    snapshots.mkdir(mode=0o700)
    for name, (_, digest) in files.items():
        if name.startswith("skills/"):
            (work / name).write_bytes(cache.read(name, digest, 64 << 20))
    subprocess.run([sys.executable, "-IBS", str(ROOT / "prepare_skills.py"), str(work),
                    "--offline", "--cache", str(snapshots)], check=True, cwd=work, timeout=300,
                   env=dict(PATH="/usr/bin:/bin", HOME=str(work), TMPDIR=str(work), LANG="C.UTF-8"),
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if {p.name for p in (work / "magpie-skills").iterdir()} != {n + ".tar.gz" for n in INPUTS["SKILLS"]}:
        raise InvalidInput("离线裁剪技能集合不符")


def check_layout(cache):
    # 兼容已有 Debian 构建缓存和本工具的部分下载，不接管其他用途的目录。
    names = cache.entries()
    allowed = {"apps", "components", "skills", "system", INPUTS["NATIVE"]["BASE"]}
    if names - allowed or any(part.startswith("ubuntu2404-agent-reproduce")
                              or part.endswith(("-reproduce-windows", "-reproduce-root-windows"))
                              for part in cache.path.parts):
        raise InvalidInput("请选择空目录或独立的 Debian 13 应用缓存")


def verify_bundle(cache, name, commit):
    try:
        GIT["verify"](cache.read(name, None, 128 << 20), commit)
    except Exception:
        raise InvalidInput(f"Git 缓存缺失或无效：{name}") from None


def prefetch(profile, path, check_only):
    if os.getuid() == 0 or os.getuid() != os.geteuid() or os.getgid() == 0 or os.getgid() != os.getegid():
        raise InvalidInput("须使用普通 Linux 账号")
    files = INPUTS["inventory"](profile)
    bundles = INPUTS["bundles"]()
    npm = {}
    with Cache(path, check_only) as cache:
        check_layout(cache)
        pending = missing(cache, files, check_only)
        absent = []
        for name, (_, commit) in bundles.items():
            try:
                present = cache.check(name, None)
            except Exception:
                raise InvalidInput(f"Git 缓存缺失或无效：{name}") from None
            if present or check_only:
                verify_bundle(cache, name, commit)
            else:
                absent.append(name)

        if profile == "full":
            # 第三份 npm 锁来自上游快照，仅为解析锁而先补这一件。
            better = INPUTS["BETTER_PATH"]
            if better in pending:
                download(cache, files, better)
                pending.remove(better)
            npm = INPUTS["npm_inventory"](cache.read(better, files[better][1], 64 << 20))
            npm_pending = missing(cache, npm, check_only)

        if not check_only:
            for name in pending:
                download(cache, files, name)
            for name in absent:
                url, commit = bundles[name]
                with cache.workspace() as tmp:
                    data = GIT["fetch"](url, commit, tmp)
                    try:
                        cache.store(name, data, None)
                    except FileExistsError:
                        # 同一提交可有不同的打包结果，仍按固定提交和对象闭包复核。
                        verify_bundle(cache, name, commit)
            if profile == "full":
                with cache.workspace() as tmp:
                    check_skills(cache, files, tmp)
                fetch_npm(cache, npm, npm_pending)
    print(f"OK 档位={profile} 模式={'只读' if check_only else '预取'} 普通原件={len(files)} "
          f"Git={len(bundles)} npm={len(npm)} 技能裁剪={len(INPUTS['SKILLS']) if profile == 'full' and not check_only else 0}")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数错误，请使用 --help 查看用法。\n")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", required=True, choices=("core", "agent", "full"),
                        help="目标档位；仅 full 需要技能快照和 npm 原件")
    parser.add_argument("--cache", type=Path, required=True, help="预先创建的本人私有缓存目录")
    parser.add_argument("--check-only", action="store_true", help="只读检查全部所需原件，不联网、不写盘")
    args = parser.parse_args()
    if not (sys.flags.isolated and sys.flags.dont_write_bytecode and sys.flags.no_site
            and sys.version_info >= (3, 11)):
        raise InvalidInput("请使用 Python 3.11+ 的 python3 -IBS 调用")
    os.umask(0o077)
    # 让 Git 的进程组回收和私有暂存清理在终止时也能执行。
    def terminate(signum, frame):
        signal.signal(signum, signal.SIG_IGN)
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        prefetch(args.profile, args.cache.absolute(), args.check_only)
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    try:
        main()
    except InvalidInput as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt):
        sys.exit("公开原件预取或检查失败，请核对缓存目录、权限、锁与来源。")
