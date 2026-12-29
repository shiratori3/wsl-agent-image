"""仅供外层在新命名空间中从标准输入执行。无参数、无宿主文件写入，仅成功时握手。"""

from contextlib import contextmanager
import ctypes
import errno
import fcntl
import os
import re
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


class NetworkError(Exception):
    """仅携带固定的断网检查失败码。"""


@contextmanager
def network_operation(code):
    try:
        yield
    except NetworkError:
        raise
    except OSError as exc:
        denied = exc.errno in (errno.EACCES, errno.EPERM)
        raise NetworkError(code + 20 if denied else code) from None
    except Exception:
        raise NetworkError(code) from None


def network_check(ok, code):
    if not ok:
        raise NetworkError(code)


def confirm_empty_ipv4():
    # 仅在 procfs 空读时向本地内核请求无筛选的 IPv4 全表，不订阅、不使用 IP 套接字。
    with network_operation(75):
        with socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, socket.NETLINK_ROUTE) as sock:
            sock.settimeout(1.0)
            sock.bind((0, 0))
            address = sock.getsockname()
            network_check(type(address) is tuple and len(address) == 2 and all(type(n) is int for n in address), 76)
            port, groups = address
            network_check(0 < port <= 0xffffffff and groups == 0, 76)
            # nlmsghdr + rtmsg：RTM_GETROUTE，NLM_F_REQUEST | NLM_F_DUMP，独立套接字只发一次。
            request = struct.pack("=IHHIIB11x", 28, 26, 0x301, 1, 0, socket.AF_INET)
            network_check(sock.sendto(request, (0, 0)) == len(request), 75)
            # 只接受唯一完整的 NLMSG_DONE | NLM_F_MULTI 和零状态。任何路由、ACK、截断均拒绝。
            done = struct.pack("=IHHIIi", 20, 3, 2, 1, port, 0)
            reply = sock.recvmsg(len(done))
            network_check(type(reply) is tuple and len(reply) == 4, 76)
            data, ancillary, flags, sender = reply
            network_check(type(sender) is tuple and sender == (0, 0) and all(type(n) is int for n in sender)
                          and type(ancillary) is list and not ancillary and type(flags) is int and flags == 0
                          and type(data) is bytes and data == done, 76)


def check_routes():
    with network_operation(63):
        with open("/proc/self/net/route", "rb") as stream:
            header = stream.readline()
            expected = b"Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT"
            network_check(type(header) is bytes, 64)
            if header:
                network_check(re.fullmatch(rb"[A-Za-z \t]+\n", header), 64)
                network_check(header.split() == expected.split(), 78)
            remaining = stream.read()
            network_check(type(remaining) is bytes, 63)
            network_check(remaining == b"", 65 if header else 79)
    empty = header == b""
    if empty:
        confirm_empty_ipv4()
    with network_operation(66):
        try:
            stream = open("/proc/self/net/ipv6_route", "rb")
        except FileNotFoundError as exc:
            if exc.errno == errno.ENOENT:
                return empty  # 只允许打开时内核未提供 IPv6 表，不能忽略后续读取失败。
            raise
        with stream:
            for line in stream:
                fields = line.split()
                widths = (32, 2, 32, 2, 32, 8, 8, 8, 8)
                network_check(re.fullmatch(rb"[!-~ \t]+\n", line) and len(fields) == 10 and
                              all(len(value) == width and re.fullmatch(rb"[0-9a-fA-F]+", value)
                                  for value, width in zip(fields[:9], widths, strict=True)) and
                              int(fields[1], 16) <= 128 and int(fields[3], 16) <= 128, 67)
                network_check(fields[9] == b"lo", 68)
                network_check(int(fields[8], 16) & 0x200, 69)  # 仅允许 RTF_REJECT。
    return empty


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
        with network_operation(60):
            interfaces = socket.if_nameindex()
        network_check(type(interfaces) is list and all(
            type(item) is tuple and len(item) == 2 and type(item[0]) is int and item[0] > 0
            and type(item[1]) is str and item[1] for item in interfaces), 61)
        names = {name for _, name in interfaces}
        network_check("lo" in names and len(names) == len(interfaces) == len({i for i, _ in interfaces}), 61)
        network_check(names == {"lo"}, 62)
        empty = check_routes()
        with network_operation(70):
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                with network_operation(71):
                    reply = fcntl.ioctl(sock, 0x8913, struct.pack("16s24x", b"lo"))  # SIOCGIFFLAGS
        network_check(type(reply) is bytes and len(reply) == 40 and reply[:16] == struct.pack("16s", b"lo"), 72)
        return struct.unpack_from("H", reply, 16)[0], empty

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
    empty = False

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
        try:
            flags, empty = system.network()
            check(type(empty) is bool)
            network_check(type(flags) is int and 0 <= flags <= 0xffff, 72)
            network_check(flags & 0x8, 73)  # IFF_LOOPBACK
            network_check(not flags & 0x1, 74)  # 禁止 IFF_UP
        except NetworkError as exc:
            code, = exc.args
            check(type(code) is int and (60 <= code <= 76 or code in (78, 79, 80, 83, 86, 90, 91, 95)))
            return code, False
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
    return result, empty


def main(system, write):
    result, empty = probe(system)
    if result == 0:
        message = b"NATIVE_PROBE_OK_IPV4_EMPTY_DUMP\n" if empty else b"NATIVE_PROBE_OK\n"
        check(write(1, message) == len(message))
    return result


if __name__ == "__main__":
    try:
        code = main(Linux(), os.write)
    except BaseException:
        code = 51
    os._exit(code)
