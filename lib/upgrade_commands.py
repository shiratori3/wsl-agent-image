"""封包时在本文件末尾追加固定清单和入口；只依赖目标系统的 Python 标准库。"""

import ctypes
import fcntl
import hashlib
import json
import os
import pwd
import re
import secrets
import stat
import subprocess
import sys
from collections import namedtuple
from contextlib import ExitStack


ROOT = "/"
HOME = "home/agent"
SOURCE = HOME + "/.local/share/chezmoi"
# 独立导入事务模块时沿用原目标；交付附件在程序开头写死目标，不读取环境选项。
OS_ID, OS_VERSION, PROJECT_SLUG = globals().get("_UPGRADE_TARGET", ("debian", "13", "debian13-agent"))
RECIPE = f"/usr/local/share/{PROJECT_SLUG}/instance.just"
OFFICIAL_BUNDLE = f"usr/local/share/{PROJECT_SLUG}/official.bundle"
# 保留已有 Debian 副本的事务恢复路径。
STAGE_PREFIX = "." + PROJECT_SLUG.removesuffix("-agent") + "-upgrade-"
PENDING = STAGE_PREFIX + "pending.json"
GIT_DIR = SOURCE + "/.git/"
GIT_LOCKS = tuple(GIT_DIR + name + ".lock" for name in (
    "index", "HEAD", "packed-refs", "refs/heads/main", "refs/heads/stable", "refs/heads/latest"))
INIT_LOCKS = GIT_LOCKS + (GIT_DIR + "refs/heads/master.lock",)
IMAGE = f"etc/{PROJECT_SLUG}-image"
READY = f"etc/{PROJECT_SLUG}-initialized"
CONFIGURED = HOME + f"/.local/state/{PROJECT_SLUG}/configured"
GENERATORS = "etc/systemd/user-generators"
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
RENAME_NOREPLACE = 1
RENAME_EXCHANGE = 2


class Refused(Exception):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def owner(path):
    return 1000 if path == HOME or path.startswith(HOME + "/") else 0


def trusted(info, uid):
    return (info.st_uid == info.st_gid == uid and not info.st_mode & 0o022
            and not info.st_mode & 0o6000)


def identity(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid


def directory(stack, path, *, agent=True):
    fd = os.open(ROOT, DIRECTORY)
    stack.callback(os.close, fd)
    root = os.fstat(fd)
    if not trusted(root, 0) or agent and not root.st_mode & 0o001:
        raise Refused("UNSUPPORTED")
    prefix = ""
    for part in path.split("/"):
        if part in ("", ".", ".."):
            raise Refused("CONFLICT")
        prefix = os.path.join(prefix, part)
        fd = os.open(part, DIRECTORY, dir_fd=fd)
        stack.callback(os.close, fd)
        info = os.fstat(fd)
        uid = owner(prefix)
        if (not trusted(info, uid) or info.st_mode & 0o500 != 0o500
                or agent and uid == 0 and not info.st_mode & 0o001):
            raise Refused("CONFLICT")
    return fd


def read_at(parent, leaf, uid, mode=None, limit=4 << 20):
    # 先只定位 inode，不打开设备、管道或链接；再从已固定的描述符读取。
    try:
        fd = os.open(leaf, os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not trusted(info, uid)
                or not info.st_mode & 0o400
                or mode is not None and stat.S_IMODE(info.st_mode) != mode):
            raise Refused("CONFLICT")
        if limit is None:
            if not info.st_size:
                raise Refused("CONFLICT")
            return identity(info), info.st_size, info.st_ctime_ns
        if info.st_size > limit:
            raise Refused("CONFLICT")
        with open(f"/proc/self/fd/{fd}", "rb") as stream:
            data = stream.read(limit + 1)
        if len(data) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
            raise Refused("CHANGED")
        return identity(info), data, info.st_ctime_ns
    finally:
        os.close(fd)


def snapshot(path, mode=None, limit=4 << 20):
    with ExitStack() as stack:
        parent, leaf = os.path.split(path)
        try:
            fd = directory(stack, parent, agent=path not in (IMAGE, READY, "etc/machine-id"))
        except FileNotFoundError:
            if parent != GENERATORS:
                raise
            directory(stack, "etc/systemd")
            return None, None
        return identity(os.fstat(fd)), read_at(fd, leaf, owner(path), mode, limit)


def just(*args):
    return subprocess.run(
        ["/usr/bin/just", *args], user=1000, group=1000, extra_groups=(),
        cwd="/", env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C.UTF-8"},
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        check=True, timeout=10,
    ).stdout


def release_matches(data, key, expected):
    values = re.findall(rb"^" + key + rb"=(.*)$", data, re.M)
    return len(values) == 1 and values[0] in (expected.encode(), f'"{expected}"'.encode())


def instance():
    try:
        distro = os.environ["WSL_DISTRO_NAME"]
        agent = pwd.getpwnam("agent")
        if (not distro or os.geteuid() != 0 or os.getuid() != 0
                or (agent.pw_uid, agent.pw_gid, agent.pw_dir) != (1000, 1000, "/" + HOME)
                or pwd.getpwuid(1000).pw_name != "agent" or pwd.getpwuid(0).pw_name != "root"):
            raise Refused("UNSUPPORTED")
        markers = []
        # 只绑定来源目录，不依赖用户是否保留了首次创建的 Git 仓库。
        with ExitStack() as stack:
            source = identity(os.fstat(directory(stack, SOURCE)))
        for path, mode, value in ((IMAGE, 0o644, f"{PROJECT_SLUG}-v1\n".encode()), (READY, None, b""),
                                  (CONFIGURED, 0o600, b"")):
            parent, item = snapshot(path, mode, len(value))
            if item is None or item[1] != value:
                raise Refused("UNSUPPORTED")
            markers.append((parent, item))
        release = snapshot("usr/lib/os-release")[1]
        machine = snapshot("etc/machine-id", limit=64)[1]
        binary = snapshot("usr/bin/just", 0o755, 32 << 20)[1]
        if (not release or not machine or not binary
                or not release_matches(release[1], b"ID", OS_ID)
                or not release_matches(release[1], b"VERSION_ID", OS_VERSION)
                or not re.fullmatch(rb"[0-9a-f]{32}\n?", machine[1])):
            raise Refused("UNSUPPORTED")
        version = re.fullmatch(rb"just 1\.(\d+)\.\d+\n?", just("--version"))
        if not version or int(version[1]) < 40:
            raise Refused("UNSUPPORTED")
        root = identity(os.stat(ROOT))
        # 跨重启恢复不依赖内核分配的设备号；当次确认令牌仍绑定完整现场。
        persistent = digest(repr((distro, machine[1], root[1:], source[1:],
                                  [item[0][1:] for _, item in markers])).encode())
        return (persistent, source, root, markers, release, machine, binary[0], digest(binary[1]))
    except (KeyError, OSError, Refused, subprocess.SubprocessError):
        raise Refused("UNSUPPORTED") from None


def navigation():
    # 不在校验后重新查找 agent 可替换的全局配方，只执行系统持有的固定副本。
    for args, expected in ((("--list",), b"passwd"), ((), b"just -g list"),
                           (("passwd", "magpie"), b"just -g passwd magpie show"),
                           (("memory",), b"just -g memory status")):
        if expected not in just("--no-dotenv", "--justfile", RECIPE, *args):
            raise RuntimeError


def publication_order(path):
    # 顺序也是回滚的逆序。先装叶子依赖，最后切换实际由 just -g 读取的入口。
    leaf = os.path.basename(path)
    if path == OFFICIAL_BUNDLE:
        phase = 16
    elif path.startswith(GIT_DIR):
        phase = {".pack": 11, ".idx": 12, "index": 13, "stable": 13, "HEAD": 14, "latest": 15}[
            os.path.splitext(leaf)[1] or leaf]
    elif path in (SOURCE + "/dot_zshrc", HOME + "/.zshrc"):
        # 先装完片段再切换来源和实际入口；回滚时先撤回入口。
        phase = 9 if path.startswith(SOURCE + "/") else 10
    elif leaf == "justfile":
        phase = 10 if path == HOME + "/.config/just/justfile" else 9
    elif path.startswith(GENERATORS + "/") or leaf.endswith(".service"):
        phase = 8
    elif leaf.endswith(".slice"):
        phase = 7
    elif leaf == "instance.just":
        phase = 6
    elif leaf == PROJECT_SLUG + "-terminal":
        phase = 5
    elif leaf in (PROJECT_SLUG + "-help", PROJECT_SLUG + "-setup"):
        phase = 4
    elif "/bin/" in path:
        phase = 3
    elif leaf == "clash_runtime.py":
        phase = 2
    elif leaf in ("memory_policy.py", "proxy.py"):
        phase = 1
    else:
        phase = 0
    return phase, path


def audit(files, checks, host=None, exact=False):
    state = hashlib.sha256(repr(host or instance()).encode())
    unchanged = state.copy()
    changes = {}
    for path in sorted(files.keys() | checks.keys(), key=publication_order):
        try:
            if path in files:
                old, data, mode, uid = files[path]
                if uid != owner(path) or not mode & (0o400 if uid else 0o004):
                    raise Refused("CONFLICT")
                parent, item = snapshot(path, mode)
                if exact and (digest(item[1]) if item else None) != old:
                    raise Refused("CHANGED")
                if item is None or item[1] != data:
                    if (digest(item[1]) if item else None) != old:
                        raise Refused("CONFLICT")
                    changes[path] = parent, item
                spec = old, digest(data), mode, uid
            else:
                spec = checks[path]
                parent, item = snapshot(path) if spec else snapshot(path, limit=None)
                executable = (not spec or "/bin/" in path or "/sbin/" in path or path.endswith("/bridge.py"))
                access = 0o5 if executable and not path.endswith(".js") else 0o4
                if owner(path):
                    access <<= 6
                if (not item or spec and digest(item[1]) not in spec
                        or item[0][2] & access != access):
                    raise Refused("CONFLICT")
            record = repr((path, spec, parent, item)).encode()
            state.update(record)
            if path in checks:
                unchanged.update(record)
        except (OSError, Refused) as error:
            if isinstance(error, Refused) and str(error) == "CHANGED":
                raise
            raise Refused("CONFLICT:" + path) from None
    return state.hexdigest(), changes, unchanged.digest()


UpgradePlan = namedtuple("UpgradePlan", "token changes unchanged files checks notes record pending release guard init")


def read_pending(etc):
    try:
        return read_at(etc, PENDING, 0, 0o600, 1 << 20)
    except (Refused, OSError):
        raise Refused("PENDING") from None


def resume_files(pending, targets):
    """只接受原清单中的路径。每个目标必须仍处于已知的交换前或交换后状态。"""
    entries = pending["files"]
    if entries.keys() != targets.keys():
        raise Refused("CHANGED")
    finished = {}
    waiting = False
    for path in sorted(targets, key=publication_order):
        _, _, mode, uid = targets[path]
        entry = entries[path]
        if ((entry["mode"], entry["uid"]) != (mode, uid)
                or not re.fullmatch("[0-9a-f]{64}", entry["after"])
                or entry["before"] is not None and not re.fullmatch("[0-9a-f]{64}", entry["before"])):
            raise Refused("CHANGED")
        _, item = snapshot(path, mode)
        current = digest(item[1]) if item else None
        if item and current == entry["after"]:
            # 正向发布和逆向回滚都只会留下已完成的连续前缀。后面的引用
            # 已更新而前面的内容又变回旧值，不能视作可自动恢复的中断现场。
            if waiting and current != entry["before"]:
                raise Refused("PENDING")
            finished[path] = current, item[1], mode, uid
        elif current != entry["before"]:
            raise Refused("CONFLICT:" + path)
        else:
            waiting = True
    if len(finished) == len(entries):
        return finished
    return None


def resolve_plan(files, checks, release, host, previous, guard, init):
    targets = {**files, **(init.targets if init else upgrade_targets(files, release))}
    binding = {"version": 2, "release": digest(repr((release, files, checks)).encode()), "instance": host[0],
               "guard": digest(guard.encode())}
    if init:
        binding["init"] = init.binding
    pending = finished = None
    if previous:
        pending = json.loads(previous[1])
        if (any(pending[key] != value for key, value in binding.items())
                or not pending["notes"].endswith(":0")
                or pending["checks"].keys() != checks.keys()
                or any(not isinstance(values, list) or any(not re.fullmatch("[0-9a-f]{64}", v)
                                                           for v in values)
                       for values in pending["checks"].values())):
            raise Refused("PENDING")
        finished = resume_files(pending, targets)
    if finished:
        # 元数据也已提交。直接复验最终快照，不再将本地结果交给合并器。
        resolved, dependencies, notes = finished, pending["checks"], pending["notes"]
    elif init:
        resolved, dependencies, notes = resolve_upgrade(files, checks, release, pending, init)
    else:
        resolved, dependencies, notes = resolve_upgrade(files, checks, release, pending)
    notes = notes or ""
    if (resolved.keys() != targets.keys() or dependencies.keys() != checks.keys()
            or not re.fullmatch(r"(?::[A-Za-z0-9_-]+)*:0", notes)):
        raise Refused("CHANGED")
    entries = {}
    for path, (old, data, mode, uid) in resolved.items():
        if (mode, uid) != targets[path][2:]:
            raise Refused("CHANGED")
        entries[path] = {"before": pending["files"][path]["before"] if pending else old,
                         "after": digest(data), "mode": mode, "uid": uid}
    dependencies = {path: tuple(values) for path, values in dependencies.items()}
    # 记录仅含白名单、摘要和权限；不向日志复制用户配置或合并前后的明文。
    record = json.dumps({**binding, "files": entries, "checks": dependencies, "notes": notes},
                        sort_keys=True, separators=(",", ":")).encode()
    if previous and previous[1] != record:
        raise Refused("CHANGED")
    return resolved, dependencies, notes, record


def plan(files, checks, release=None):
    host = instance()
    with ExitStack() as stack:
        previous = read_pending(directory(stack, "etc", agent=False))
    record, notes, guard, init = None, "", None, None
    if release is not None:
        try:
            guard = upgrade_guard(release, previous)
            if not isinstance(guard, str):
                init = guard
                guard = init.guard
                if init.source != host[1]:
                    raise Refused("CHANGED")
            if not init or init.published:
                check_git_locks(previous, init=init)
            elif previous:
                with ExitStack() as stack:
                    private = init.private(stack, directory(stack, "etc", agent=False))
                    if init.inspect(private) != init.fingerprint:
                        raise Refused("PENDING")
            files, checks, notes, record = resolve_plan(files, checks, release, host, previous, guard, init)
            if init:
                init.verify()
            elif upgrade_guard(release, previous) != guard:
                raise Refused("CHANGED")
            if not init or init.published:
                check_git_locks(previous, init=init)
        except (ValueError, TypeError, AttributeError, KeyError, OSError, Refused, RecursionError):
            if previous:
                raise Refused("PENDING") from None
            raise
    elif previous:
        raise Refused("PENDING")
    token, changes, unchanged = audit(files, checks, host, exact=release is not None)
    if init and init.new and previous:
        if init.published and changes.keys() - {OFFICIAL_BUNDLE}:
            raise Refused("PENDING")
        entry = json.loads(previous[1])["files"][OFFICIAL_BUNDLE]
        if not init.published and OFFICIAL_BUNDLE not in changes and entry["before"] != entry["after"]:
            raise Refused("PENDING")
    token = digest(repr((token, record, previous, init and init.published)).encode())
    return UpgradePlan(token, changes, unchanged, files, checks, notes, record, previous, release, guard, init)


def rename(src, name, dst, target, flags):
    # 目标系统的 glibc 提供 renameat2；不用先判断再覆盖的非原子降级路径。
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(src, os.fsencode(name), dst, os.fsencode(target), flags):
        raise OSError(ctypes.get_errno(), "renameat2")


def stage(etc, name, spec):
    _, data, mode, uid = spec
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=etc)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchown(fd, uid, uid)
            os.fchmod(fd, mode)
            os.fsync(fd)
            return identity(os.fstat(fd)), data
    except BaseException:
        os.unlink(name, dir_fd=etc)
        raise


def matches(fd, name, uid, expected):
    # rename 会改变 ctime；交换后仍必须核对 inode、内容及权限。
    item = read_at(fd, name, uid)
    return item is not None and item[:2] == expected[:2]


def lock_bytes(pending):
    return f"{PROJECT_SLUG}-upgrade-v1:{digest(pending[1])}\n".encode()


def git_lock(fd, leaf, pending):
    item = read_at(fd, leaf, 0, 0o600, 128)
    if item and (not pending or item[1] != lock_bytes(pending)):
        raise Refused("BRANCH")
    return item


def check_git_locks(pending, held=None, init=None):
    # 探测不创建锁。恢复时只接受与 root 私有待决记录精确对应的锁。
    try:
        for path in (INIT_LOCKS if init else GIT_LOCKS):
            with ExitStack() as stack:
                folder, leaf = os.path.split(path)
                fd = directory(stack, folder)
                item = git_lock(fd, leaf, pending)
                if held is not None:
                    parent, expected, _ = held[path]
                    if (identity(os.fstat(parent)) != identity(os.fstat(fd))
                            or not item or item[:2] != expected):
                        raise Refused("CHANGED")
    except (Refused, OSError):
        raise Refused("CHANGED" if held is not None else "BRANCH") from None


def acquire_git_locks(stack, etc, held, pending, previous, init=None):
    for path in (INIT_LOCKS if init else GIT_LOCKS):
        folder, leaf = os.path.split(path)
        fd = directory(stack, folder)
        try:
            item = git_lock(fd, leaf, previous)
        except (OSError, Refused):
            raise Refused("BRANCH") from None
        name = secrets.token_hex(16)
        if item:
            held[path] = fd, item[:2], name
        else:
            # 在私有目录完整落盘后才发布，避免进程被杀时留下无从辨认的空锁。
            expected = stage(etc, name, (None, lock_bytes(pending), 0o600, 0))
            held[path] = fd, expected, name
            try:
                rename(etc, name, fd, leaf, RENAME_NOREPLACE)
            except FileExistsError:
                raise Refused("BRANCH") from None
            os.fsync(fd)
    check_git_locks(pending, held, init)


def release_git_locks(etc, held):
    ok = True
    for path, (fd, expected, name) in reversed(held.items()):
        leaf = os.path.basename(path)
        try:
            if not matches(etc, name, 0, expected):
                if not matches(fd, leaf, 0, expected):
                    raise Refused("CHANGED")
                rename(fd, leaf, etc, name, RENAME_NOREPLACE)
                try:
                    if not matches(etc, name, 0, expected):
                        raise Refused("CHANGED")
                except BaseException:
                    rename(etc, name, fd, leaf, RENAME_NOREPLACE)
                    raise
                os.fsync(fd)
            os.unlink(name, dir_fd=etc)
        except BaseException:
            ok = False
    return ok


def rollback(etc, journal):
    ok = True
    for path, fd, name, before, after in reversed(journal):
        uid = owner(path)
        leaf = os.path.basename(path)
        try:
            # 日志先于系统调用登记；异常可能落在交换的任何一侧。
            # 只删除能证明是本轮新件的暂存文件，不能把交换得到的旧件当成垃圾。
            if matches(fd, leaf, uid, after):
                flags = RENAME_EXCHANGE if before else RENAME_NOREPLACE
                rename(fd, leaf, etc, name, flags)
                try:
                    if not matches(etc, name, uid, after):
                        raise RuntimeError
                except BaseException:
                    rename(etc, name, fd, leaf, flags)
                    raise
            elif not matches(etc, name, uid, after):
                ok = False
                continue
            parent, restored = snapshot(path)
            if (parent != identity(os.fstat(fd))
                    or (restored and restored[:2]) != (before and before[:2])):
                ok = False
                continue
            os.unlink(name, dir_fd=etc)
            os.fsync(fd)
        except BaseException:
            ok = False
    return ok


def check_pending(etc, expected):
    actual = read_pending(etc)
    if (actual and actual[:2]) != (expected and expected[:2]):
        raise Refused("PENDING")


def remove_pending(etc, expected):
    check_pending(etc, expected)
    os.unlink(PENDING, dir_fd=etc)
    os.fsync(etc)


def verify_guard(plan):
    if plan.init:
        plan.init.verify()
    elif plan.release is not None and upgrade_guard(plan.release, plan.pending) != plan.guard:
        raise Refused("CHANGED")


def verify_files(plan, journal, before_bundle=False):
    verify_guard(plan)
    token, remaining, observed = audit(plan.files, plan.checks)
    expected = {OFFICIAL_BUNDLE: plan.changes[OFFICIAL_BUNDLE]} if before_bundle else {}
    if remaining != expected or observed != plan.unchanged:
        raise Refused("CHANGED")
    for path, fd, _, _, after in journal:
        parent, item = snapshot(path)
        if parent != identity(os.fstat(fd)) or not item or item[:2] != after:
            raise Refused("CHANGED")
    if before_bundle or OFFICIAL_BUNDLE not in plan.changes:
        navigation()
        if audit(plan.files, plan.checks)[0] != token:
            raise Refused("CHANGED")
    verify_guard(plan)


def apply(plan):
    # 暂存名只在 root 可控的目录内。逐文件原子交换，强制中断后新旧混合态
    # 仍能按清单继续；不得把用户目录里的同名临时文件当作可信备份。
    with ExitStack() as stack:
        root_etc = directory(stack, "etc", agent=False)
        staging = STAGE_PREFIX + secrets.token_hex(16)
        os.mkdir(staging, 0o700, dir_fd=root_etc)
        etc = os.open(staging, DIRECTORY, dir_fd=root_etc)
        stack.callback(os.close, etc)
        journal = []
        held = {}
        created = None
        pending = plan.pending
        init = plan.init

        def publish_repository():
            if init and not init.published:
                check_pending(root_etc, pending)
                init.publish(stack, root_etc, etc, pending)
                acquire_git_locks(stack, etc, held, pending, pending, init)
                verify_guard(plan)

        try:
            check_pending(root_etc, pending)
            if plan.record and not pending:
                record = init.prepare(etc, staging, plan.record) if init and init.new else plan.record
                pending = stage(etc, PENDING, (None, record, 0o600, 0))
                rename(etc, PENDING, root_etc, PENDING, RENAME_NOREPLACE)
                os.fsync(root_etc)
                check_pending(root_etc, pending)
            if pending:
                if not init or init.published:
                    acquire_git_locks(stack, etc, held, pending, plan.pending, init)
                verify_guard(plan)
            for path, (parent, before) in plan.changes.items():
                if path == OFFICIAL_BUNDLE:
                    publish_repository()
                    verify_files(plan, journal, before_bundle=True)
                    check_pending(root_etc, pending)
                if held and (path.startswith(GIT_DIR) or path == OFFICIAL_BUNDLE):
                    check_git_locks(pending, held, init)
                    verify_guard(plan)
                folder, leaf = os.path.split(path)
                if parent is None and created is None:
                    systemd = directory(stack, "etc/systemd")
                    os.mkdir("user-generators", 0o755, dir_fd=systemd)
                    created = identity(os.stat("user-generators", dir_fd=systemd, follow_symlinks=False))
                    if stat.S_IMODE(created[2]) != 0o755:
                        os.chmod("user-generators", 0o755, dir_fd=systemd)
                        created = identity(os.stat("user-generators", dir_fd=systemd, follow_symlinks=False))
                    os.fsync(systemd)
                fd = directory(stack, folder)
                uid = owner(path)
                if identity(os.fstat(fd)) != (parent or created) or read_at(fd, leaf, uid) != before:
                    raise Refused("CHANGED")
                name = STAGE_PREFIX + secrets.token_hex(16)
                after = stage(etc, name, plan.files[path])
                journal.append((path, fd, name, before, after))
                rename(etc, name, fd, leaf, RENAME_EXCHANGE if before else RENAME_NOREPLACE)
                if before and not matches(etc, name, uid, before):
                    raise Refused("CHANGED")
                os.fsync(fd)
                os.fsync(etc)
            publish_repository()
            verify_files(plan, journal)
            check_pending(root_etc, pending)
            if held:
                check_git_locks(pending, held, init)
            for path, _, name, before, _ in journal:
                if before and not matches(etc, name, owner(path), before):
                    raise Refused("CHANGED")
        except BaseException:
            # 整仓在业务文件之后、系统 Bundle 之前发布，撤回时也保持可识别的连续前缀。
            ok = True
            if init and init.new and journal and journal[-1][0] == OFFICIAL_BUNDLE:
                ok = rollback(etc, [journal.pop()])
            if not (init and init.new) and not rollback(etc, journal):
                ok = False
            if not release_git_locks(etc, held):
                ok = False
            if init and init.new:
                if not init.withdraw(pending):
                    ok = False
                if not rollback(etc, journal):
                    ok = False
            try:
                if created:
                    if identity(os.stat("user-generators", dir_fd=systemd, follow_symlinks=False)) != created:
                        raise Refused("CHANGED")
                    os.rmdir("user-generators", dir_fd=systemd)
                # 待决记录本身也可能在原子发布前被打断。只撤销仍留在私有目录的本轮副本。
                if pending and not plan.pending and matches(etc, PENDING, 0, pending):
                    os.unlink(PENDING, dir_fd=etc)
                    pending = None
                private_repo = init and init.new and not plan.pending and init.prepared is not None
                if not private_repo:
                    os.rmdir(staging, dir_fd=root_etc)
                if ok and pending and not plan.pending:
                    remove_pending(root_etc, pending)
                if ok and private_repo:
                    init.discard(pending)
                    os.rmdir(staging, dir_fd=root_etc)
            except BaseException:
                ok = False
            if not ok:
                return "ROLLBACK_FAILED"
            raise
        try:
            if not release_git_locks(etc, held):
                return "CLEANUP_FAILED"
            for path, _, name, before, _ in journal:
                if before:
                    if not matches(etc, name, owner(path), before):
                        return "CLEANUP_FAILED"
                    os.unlink(name, dir_fd=etc)
            os.rmdir(staging, dir_fd=root_etc)
            if pending:
                remove_pending(root_etc, pending)
        except BaseException:
            return "CLEANUP_FAILED"
        return "UPDATED"


def run(files, checks, args, release=None):
    probe = args == ["probe"]
    if not probe and (len(args) != 2 or args[0] != "apply" or not re.fullmatch("[0-9a-f]{64}", args[1])):
        return "CHANGED"
    with ExitStack() as stack:
        try:
            etc = directory(stack, "etc", agent=False)
            marker_path = os.open(os.path.basename(IMAGE), os.O_NOFOLLOW | os.O_PATH, dir_fd=etc)
            stack.callback(os.close, marker_path)
            if not stat.S_ISREG(os.fstat(marker_path).st_mode):
                return "UNSUPPORTED"
            marker = os.open(f"/proc/self/fd/{marker_path}", os.O_RDONLY)
            stack.callback(os.close, marker)
        except (OSError, Refused):
            return "UNSUPPORTED"
        try:
            source = directory(stack, SOURCE)
        except (OSError, Refused):
            return "SOURCE" if release is not None else "UNSUPPORTED"
        for fd in (marker, source):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        prepared = plan(files, checks, release)
        if prepared.init and identity(os.fstat(source)) != prepared.init.source:
            return "CHANGED"
        if not probe and args[1] != prepared.token:
            return "CHANGED"
        count = len(prepared.changes)
        if prepared.init and not prepared.init.published:
            count += len(prepared.init.entries)
        if not count and not prepared.pending:
            verify_files(prepared, [])
            check_pending(etc, None)
            if release is not None:
                check_git_locks(None)
            return "CURRENT" + prepared.notes
        if probe:
            notes = prepared.notes[:-1] + "1" if prepared.pending else prepared.notes
            return f"PLAN:{prepared.token}:{count}{notes}" + (":INIT" if prepared.init else "")
        return apply(prepared)


def main(files, checks, release=None):
    try:
        status = run(files, checks, sys.argv[1:], release)
    except Refused as exc:
        status = str(exc)
    except BaseException:
        status = "FAILED"
    print("UPGRADE:" + status)
    if status in ("FAILED", "ROLLBACK_FAILED", "CLEANUP_FAILED"):
        raise SystemExit(1)
    if status.split(":")[0] not in ("PLAN", "CURRENT", "UPDATED"):
        raise SystemExit(2)
