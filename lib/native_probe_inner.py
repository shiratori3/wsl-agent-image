"""仅供外层在新命名空间中从标准输入执行。无参数、无宿主文件写入，仅成功时握手。"""

import ctypes
import errno
import fcntl
import os
import socket
import stat
import struct
import sys


CAPS = (1 << 21) | (1 << 27)  # SYS_ADMIN、MKNOD
RDONLY, NOSUID, NODEV, NOEXEC, REMOUNT, BIND = 1, 2, 4, 8, 32, 4096
SAFE = NOSUID | NODEV | NOEXEC
NODES = (("null", 1, 3), ("zero", 1, 5), ("full", 1, 7), ("random", 1, 8),
         ("urandom", 1, 9), ("tty", 5, 0))


def check(ok):
    if not ok:
        raise ValueError


class Linux:
    """所有系统交互集中在此，测试只传入替身。"""

    def __init__(self):
        self.libc = ctypes.CDLL(None, use_errno=True)
        self.libc.mount.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p,
                                    ctypes.c_ulong, ctypes.c_char_p)
        self.libc.umount.argtypes = (ctypes.c_char_p,)

    def mount(self, source, target, kind, flags, options):
        check(self.libc.mount(source.encode(), target.encode(), kind.encode(), flags, options.encode()) == 0)

    def umount(self, target):
        check(self.libc.umount(target.encode()) == 0)

    def identity(self):
        check(sys.argv == ["-"] and os.getcwd() == "/" and os.getresuid() == (0, 0, 0))
        check(os.getresgid() == (0, 0, 0) and not os.getgroups())
        check(os.getpid() == 1 and os.readlink("/proc/self") == "1")
        check(os.readlink("/proc/1/ns/pid") == os.readlink("/proc/self/ns/pid"))
        with open("/proc/self/status", encoding="ascii") as stream:
            return dict(line.rstrip().split(":", 1) for line in stream)

    def network(self):
        # 不依赖继承的 sysfs 视图；只在本地未连接套接字上查询当前网络空间的接口标志。
        names = [name for _, name in socket.if_nameindex()]
        check(names == ["lo"])
        with open("/proc/self/net/route", encoding="ascii") as stream:
            check(next(stream).startswith("Iface") and not stream.read().strip())
        try:
            with open("/proc/self/net/ipv6_route", encoding="ascii") as stream:
                for line in stream:
                    fields = line.split()
                    # 空网络空间仍可能列出内核的 IPv6 拒绝路由（RTF_REJECT）。
                    check(len(fields) == 10 and fields[9] == "lo" and int(fields[8], 16) & 0x200)
        except FileNotFoundError:
            pass  # 内核未启用 IPv6；其他读取失败不放行。
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            flags = fcntl.ioctl(sock, 0x8913, struct.pack("16s24x", b"lo"))  # SIOCGIFFLAGS
        return struct.unpack_from("H", flags, 16)[0]

    def mounts(self):
        with open("/proc/self/mountinfo", encoding="ascii", errors="surrogateescape") as stream:
            return stream.read().splitlines()

    def tmp_device(self):
        entry = os.lstat("/tmp")
        check(stat.S_ISDIR(entry.st_mode))
        return f"{os.major(entry.st_dev)}:{os.minor(entry.st_dev)}"

    def enter(self, device):
        os.chdir("/tmp")
        check(self.tmp_device() == device and os.path.samefile(".", "/tmp"))

    def leave(self):
        os.chdir("/")

    def mkdir(self, path):
        os.mkdir(path, 0o700)

    def device(self, name, major, minor):
        path = "dev/" + name
        number = os.makedev(major, minor)
        os.mknod(path, stat.S_IFCHR | 0o600, number)
        entry = os.lstat(path)
        check(stat.S_ISCHR(entry.st_mode) and entry.st_rdev == number)

    def create(self):
        with open("source/sample", "xb") as stream:
            stream.write(b"probe")

    def verify(self):
        check(os.path.samefile("source/sample", "media/sample"))
        with open("media/sample", "rb") as stream:
            check(stream.read() == b"probe")

    def readonly(self):
        required = os.ST_RDONLY | os.ST_NOSUID | os.ST_NODEV | os.ST_NOEXEC
        check(os.statvfs("media").f_flag & required == required)
        try:
            with open("media/sample", "r+b"):
                raise ValueError
        except OSError as exc:
            check(exc.errno == errno.EROFS)
        with open("source/sample", "r+b") as stream:
            stream.write(b"probe")


def private_mounts(lines):
    roots = 0
    proc = False
    for line in lines:
        fields = line.split()
        end = fields.index("-")
        check(end >= 6 and len(fields) >= end + 4)
        check(not any(item.startswith(("shared:", "master:", "propagate_from:", "unbindable")) for item in fields[6:end]))
        if fields[4] == "/":
            roots += 1
        if fields[4] == "/proc":
            check(fields[end + 1] == "proc")
            proc = True
    check(roots == 1 and proc)


def probe(system):
    mounted = []

    def mount(source, target, kind, flags, options=""):
        system.mount(source, target, kind, flags, options)
        mounted.append(target)

    result = 40
    try:
        status = system.identity()
        check(status["NSpid"].split() == ["1"] and status["NoNewPrivs"].strip() == "1")
        for key in ("CapEff", "CapPrm", "CapBnd", "CapInh", "CapAmb"):
            check(int(status[key], 16) == (0 if key in ("CapInh", "CapAmb") else CAPS))
        result = 41
        flags = system.network()
        check(flags & 0x8 and not flags & 0x1)  # IFF_LOOPBACK 且未设置 IFF_UP
        result = 42
        initial = system.mounts()
        private_mounts(initial)
        result = 43
        previous = system.tmp_device()
        mount("tmpfs", "/tmp", "tmpfs", SAFE, "size=4m,nr_inodes=128,mode=0700")
        current = system.mounts()
        private_mounts(current)
        added, = (line for line in current if line not in initial)
        fields = added.split()
        check(fields[2] != previous and fields[3:5] == ["/", "/tmp"] and fields[fields.index("-") + 1] == "tmpfs")
        check({"nosuid", "nodev", "noexec"} <= set(fields[5].split(",")))
        # 此后所有创建操作相对于已核验的 tmpfs，不通过宿主目录解析。
        system.enter(fields[2])
        result = 44
        system.mkdir("proc")
        mount("proc", "proc", "proc", SAFE)
        result = 45
        for path in ("run", "dev"):
            system.mkdir(path)
            mount("tmpfs", path, "tmpfs", SAFE, "size=1m,nr_inodes=64,mode=0755")
        result = 46
        system.mkdir("dev/pts")
        mount("devpts", "dev/pts", "devpts", NOSUID | NOEXEC, "newinstance,ptmxmode=0666,mode=0620,gid=5")
        result = 45
        system.mkdir("dev/shm")
        mount("tmpfs", "dev/shm", "tmpfs", SAFE, "size=1m,nr_inodes=64,mode=1777")
        result = 47
        for node in NODES:
            system.device(*node)
        result = 48
        system.mkdir("source")
        system.mkdir("media")
        system.create()
        mount("source", "media", "", BIND)
        system.verify()
        result = 49
        system.mount("", "media", "", REMOUNT | BIND | RDONLY | SAFE, "")
        system.readonly()
        system.verify()
        result = 0
    except BaseException:
        pass
    finally:
        for target in reversed(mounted):
            if target == "/tmp":
                try:
                    system.leave()
                except BaseException:
                    result = 50
            try:
                system.umount(target)
            except BaseException:
                result = 50
        if mounted:
            try:
                check(system.mounts() == initial)
            except BaseException:
                result = 50
    return result


def main(system, write):
    result = probe(system)
    if result == 0:
        message = b"NATIVE_PROBE_OK\n"
        check(write(1, message) == len(message))
    return result


if __name__ == "__main__":
    try:
        code = main(Linux(), os.write)
    except BaseException:
        code = 51
    os._exit(code)
