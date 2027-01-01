"""仅给锁定的 Node 工具和已审插件构建配方使用的单进程树隔离。"""

import ctypes as c
import errno
import hashlib
import os
from pathlib import Path
import platform
import subprocess
import sys


def _check(value):
    if value < 0:
        code = c.get_errno()
        raise OSError(code, os.strerror(code))
    return value


def _checked_esbuild(scope):
    for path in scope.rglob("node_modules/@esbuild/linux-x64/bin/esbuild"):
        if path.resolve(strict=True) == path and path.is_file():
            if hashlib.sha256(path.read_bytes()).hexdigest() not in (
                    "bab29b2ca7a9e89b67cf720b77b2d743f9f31f5cf0d5bd74ee8c8de30ced7014",
                    "e1698a3d5c6c0798fee4fd3b5cc816651f460c63d390a7a26ea4beb0b1884100"):
                raise ValueError("esbuild 与已审 Linux x64 产物不符")
            yield path


def _landlock(libc, scope, executable, esbuild):
    if _check(libc.syscall(444, 0, 0, 1)) < 6:
        raise ValueError("需要 Landlock ABI 6 及以上")
    # 处理 ABI 5 的全部文件系统权限、TCP 绑定/连接及 ABI 6 的两个作用域。
    rules = (c.c_uint64 * 3)(0xffff, 3, 3)
    fd = _check(libc.syscall(444, c.byref(rules), c.sizeof(rules), 0))
    execute, write, read, listing = 1, 2, 4, 8

    def allow(path, mask):
        item = os.open(path, os.O_PATH | os.O_CLOEXEC)
        try:
            rule = (c.c_uint64 * 2)(mask, item)
            _check(libc.syscall(445, fd, 1, c.byref(rule), 0))
        finally:
            os.close(item)

    try:
        allow("/usr/lib/x86_64-linux-gnu", read | listing)
        allow("/lib64/ld-linux-x86-64.so.2", execute | read)
        allow("/etc/ld.so.cache", read)
        allow("/dev/null", read | write)
        allow("/dev/urandom", read)
        # 只允许目录、普通文件及链接，不允许创建 socket、设备或 FIFO。
        allow(scope, read | listing | write | sum(1 << bit for bit in (4, 5, 7, 8, 12, 13, 14)))
        allow(executable, execute)
        for path in esbuild:
            allow(path, execute)
        _check(libc.syscall(446, fd, 0))
    finally:
        os.close(fd)


def restrict(scope, executable, *, allow_no_landlock=False):
    if sys.platform != "linux" or platform.machine() != "x86_64" or os.geteuid() == 0:
        raise ValueError("运行层生成仅支持普通账号 Linux x86-64")
    libc = c.CDLL(None, use_errno=True)
    sc = c.CDLL("libseccomp.so.2", use_errno=True)
    _check(libc.prctl(38, 1, 0, 0, 0))
    # 即使显式跳过 Landlock，也必须在执行前核验所有 esbuild。
    esbuild = list(_checked_esbuild(scope))
    if not allow_no_landlock:
        _landlock(libc, scope, executable, esbuild)
    sc.seccomp_init.restype = c.c_void_p
    ctx = c.c_void_p(sc.seccomp_init(0x7fff0000))
    if not ctx.value:
        raise ValueError("无法创建 seccomp 过滤器")
    denied = """
        socket connect bind listen accept accept4 mount umount2 unshare setns chroot pivot_root
        mknod mknodat ptrace process_vm_readv process_vm_writev pidfd_getfd pidfd_send_signal
        bpf perf_event_open keyctl add_key request_key io_uring_setup open_by_handle_at
        setsid setpgid chown fchown lchown fchownat setxattr lsetxattr fsetxattr
        removexattr lremovexattr fremovexattr setxattrat removexattrat
        chmod fchmodat fchmodat2 utime utimes futimesat utimensat
    """
    for name in denied.split():
        number = sc.seccomp_syscall_resolve_name(name.encode())
        # 较老版本的 libseccomp 未收录新版 x86-64 系统调用；仍按原生 ABI 拒绝。
        if number < 0:
            number = {"fchmodat2": 452, "setxattrat": 463, "removexattrat": 466}.get(name, -1)
        if number < 0 or sc.seccomp_rule_add(ctx, 0x50000 | errno.EPERM, number, 0) != 0:
            raise ValueError(f"无法限制系统调用：{name}")
    if sc.seccomp_load(ctx) != 0:
        raise ValueError("无法加载 seccomp 过滤器")


def runner(work, *, allow_no_landlock=False):
    flags = ["--allow-no-landlock"] if allow_no_landlock else []

    def run(cwd, env, *command, scope=work):
        scope, cwd = Path(scope), Path(cwd)
        node = Path(command[0])
        if (not scope.is_relative_to(work) or not cwd.is_relative_to(scope)
                or not node.is_relative_to(scope) or node.name != "node"
                or any(path.resolve(strict=True) != path for path in (node, cwd, scope))):
            raise ValueError("运行层命令越出私有工作目录或经过链接")
        child = dict(env, TMPDIR=str(scope), LANG="C.UTF-8", NODE_OPTIONS="", OPENSSL_CONF="/dev/null",
                     GIT_CONFIG_NOSYSTEM="1", npm_config_offline="true", npm_config_ignore_scripts="true")
        subprocess.run([sys.executable, "-IB", __file__, *flags, scope, *command], env=child, cwd=cwd,
                       check=True, stdin=subprocess.DEVNULL, close_fds=True, timeout=600)
    return run


if __name__ == "__main__":
    skip = sys.argv[1] == "--allow-no-landlock"
    scope, *command = sys.argv[2:] if skip else sys.argv[1:]
    restrict(Path(scope), Path(command[0]), allow_no_landlock=skip)
    os.execv(command[0], command)
