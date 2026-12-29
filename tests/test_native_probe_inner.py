"""只在内存替身中检查探针，不创建真实系统适配器，不调用任何特权入口。"""

from contextlib import redirect_stderr, redirect_stdout
import errno
import importlib.util
import io
from pathlib import Path
import stat
import struct
import unittest
from unittest.mock import MagicMock, Mock, call, patch


SOURCE = Path(__file__).resolve().parents[1] / "lib/native_probe_inner.py"
SPEC = importlib.util.spec_from_file_location("native_probe_inner", SOURCE)
INNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INNER)
ROOT = "10 1 8:1 / / rw - ext4 /dev/fake rw"
PROC = "12 10 0:7 / /proc rw,nosuid,nodev,noexec - proc proc rw"
TMP = "11 10 0:9 / /tmp rw,nosuid,nodev,noexec - tmpfs tmpfs rw,size=4096k"
ORDER = ["/tmp", "proc", "run", "dev", "dev/pts", "dev/shm", "media"]
V4 = "/proc/self/net/route"
V6 = "/proc/self/net/ipv6_route"
HEADER = b"Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT     \n"
REJECT = b"0" * 32 + b" 00 " + b"0" * 32 + b" 00 " + b"0" * 32 + b" ffffffff 00000001 00000000 00200200       lo\n"
DONE = struct.pack("=IHHIIi", 20, 3, 2, 1, 1234, 0)
PRIVATE = [
    "20 10 0:21 / / ro,nosuid,nodev,noexec - tmpfs tmpfs rw",
    "21 20 0:22 / /input ro,nosuid,nodev,noexec - tmpfs tmpfs rw",
    "22 20 0:23 / /work rw,nosuid,nodev,noexec - tmpfs tmpfs rw",
    "23 20 0:24 / /proc ro,nosuid,nodev,noexec - proc proc ro",
]


class ChildExit(BaseException):
    """替代终止进程的系统调用。"""


class Fake:
    def __init__(self):
        self.status = dict(NSpid="1", NoNewPrivs="1", CapInh="0", CapAmb="0",
                           CapEff="08200000", CapPrm="08200000", CapBnd="08200000")
        self.flags = 8
        self.initial = [ROOT, PROC]
        self.tmp = TMP
        self.fail = set()
        self.events = []
        self.attached = []
        self.detached = []
        self.active = []
        self.writes = []

    def event(self, name):
        self.events.append(name)
        if name in self.fail:
            raise OSError("不可公开的错误")

    def identity(self):
        self.event("identity")
        return self.status

    def network(self):
        self.event("network")
        return self.flags, False

    def mounts(self):
        if self.active:
            return self.initial + [self.tmp]
        if self.attached and "residual" in self.fail:
            return self.initial + [TMP]
        return self.initial

    def tmp_device(self):
        self.event("lstat")
        return "8:1"

    def mount(self, source, target, kind, flags, options):
        if flags & INNER.REMOUNT:
            self.event("remount")
            self.remount = (source, target, kind, flags, options)
            return
        self.event("mount " + target)
        self.attached.append((source, target, kind, flags, options))
        self.active.append(target)

    def enter(self, device):
        self.event("enter " + device)

    def leave(self):
        self.event("leave")

    def mkdir(self, path):
        self.event("mkdir " + path)

    def device(self, name, major, minor):
        self.event((name, major, minor))

    def create(self):
        self.event("create")

    def verify(self):
        self.event("verify")

    def readonly(self):
        self.event("readonly")

    def isolate(self):
        self.event("isolate")
        return 0

    def umount(self, target):
        self.detached.append(target)
        self.event("umount " + target)
        self.active.remove(target)

    def write(self, fd, data):
        self.writes.append((fd, data, self.active.copy()))
        return len(data)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        # 即使测试代码以后误用了系统适配器，也没有加载 libc 或调用真实 OS 的途径。
        for name in ("ctypes", "os", "fcntl", "socket", "sys"):
            self.enterContext(patch.object(INNER, name, MagicMock()))
        INNER.ctypes.CDLL.side_effect = AssertionError
        INNER.os.fork.side_effect = AssertionError
        INNER.os.waitpid.side_effect = AssertionError
        INNER.os._exit.side_effect = ChildExit
        self.enterContext(patch.object(INNER, "open", Mock(side_effect=AssertionError), create=True))

    def test_success(self):
        fake = Fake()
        self.assertEqual(INNER.main(fake, fake.write), 0)
        self.assertEqual(fake.writes, [(1, b"NATIVE_PROBE_OK\n", [])])
        self.assertEqual([m[1] for m in fake.attached], ORDER)
        self.assertEqual(fake.detached, ORDER[::-1])
        self.assertLess(fake.events.index("enter 0:9"), fake.events.index("mkdir proc"))
        self.assertEqual(fake.attached[0], ("tmpfs", "/tmp", "tmpfs", 14, "size=4m,nr_inodes=128,mode=0700"))
        self.assertEqual(fake.attached[1], ("proc", "proc", "proc", 14, ""))
        self.assertEqual(fake.attached[4], ("devpts", "dev/pts", "devpts", 10, "newinstance,ptmxmode=0666,mode=0620,gid=5"))
        self.assertEqual(fake.attached[-1], ("source", "media", "", 4096, ""))
        self.assertEqual(fake.remount, ("", "media", "", 4096 | 32 | 15, ""))
        self.assertEqual([e for e in fake.events if isinstance(e, tuple)], list(INNER.NODES))
        self.assertEqual(fake.events.count("verify"), 2)
        self.assertEqual(fake.events[fake.events.index("isolate") - 2:fake.events.index("isolate") + 2],
                         ["readonly", "verify", "isolate", "umount media"])

    def test_child_failure_and_reaping(self):
        os = INNER.os
        os.fork.side_effect = None
        os.fork.return_value = 0
        for task, expected in ((Mock(side_effect=BaseException("secret")), 52), (Mock(return_value=57), 57),
                               (Mock(return_value=True), 52), (Mock(return_value=0), 0)):
            with self.assertRaises(ChildExit):
                INNER.child(task)
            os._exit.assert_called_with(expected)
        os.waitpid.assert_not_called()
        os.fork.return_value = 10
        task = Mock(side_effect=AssertionError)
        end = ChildProcessError(errno.ECHILD, "secret")
        for first, exited, code, expected in (((10, 0), True, 0, 0), ((10, 0), True, 58, 58),
                                               ((20, 0), True, 0, 52), ((10, 9), False, 0, 52),
                                               ((10, 0), True, 44, 52), (OSError(), True, 0, 52)):
            os.waitpid.side_effect = [first, end]
            os.WIFEXITED.return_value = exited
            os.WEXITSTATUS.return_value = code
            self.assertEqual(INNER.child(task), expected)
            self.assertEqual(os.waitpid.call_args_list[-2:], [call(10, 0), call(-1, 0)])
        os.waitpid.side_effect = [(10, 0), (20, 0), end]
        self.assertEqual(INNER.child(task), 52)
        os.waitpid.side_effect = [(10, 0), OSError()]
        with self.assertRaises(ChildExit):
            INNER.child(task)
        os._exit.assert_called_with(52)
        task.assert_not_called()

    def test_parent_sentinel_and_supervisor(self):
        system = Mock()
        system.mounts.return_value = [ROOT, PROC]
        os = INNER.os
        os.lstat.return_value.st_mode = stat.S_IFSOCK
        os.path.samestat.return_value = True
        with patch.object(INNER, "child", return_value=57) as child:
            self.assertEqual(INNER.Linux.isolate(system), 57)
            child.assert_called_once()
            INNER.socket.socket.assert_called_once_with(INNER.socket.AF_UNIX, INNER.socket.SOCK_DGRAM)
            local = INNER.socket.socket.return_value.__enter__.return_value
            self.assertEqual(local.method_calls, [call.bind("parent.sock")])
            os.unlink.assert_called_once_with("parent.sock")
            system.mounts.side_effect = [[ROOT, PROC], [ROOT, PROC, TMP]]
            with self.assertRaises(ValueError):
                INNER.Linux.isolate(system)
            system.mounts.side_effect = None
            os.path.samestat.return_value = False
            with self.assertRaises(ValueError):
                INNER.Linux.isolate(system)
        with patch.object(INNER, "child", return_value=0) as child:
            outer = ("mnt", "uts", "pid")
            system.libc.unshare.return_value = -1
            self.assertEqual(INNER.Linux.supervise(system, outer, None), 53)
            child.assert_not_called()
            system.libc.unshare.return_value = 0
            os.readlink.side_effect = [*outer, "new-mnt", "new-uts", "pid"]
            self.assertEqual(INNER.Linux.supervise(system, outer, None), 53)
            child.assert_not_called()
            self.assertEqual(INNER.Linux.supervise(system, outer, None), 0)
            system.libc.unshare.assert_called_with(0x24020000)
            child.assert_called_once()

    def test_mount_allowlist(self):
        INNER.isolated_mounts(PRIVATE)
        for lines in (PRIVATE[1:], PRIVATE + [TMP], PRIVATE + [PRIVATE[1]],
                      [PRIVATE[0].replace(" ro,", " rw,"), *PRIVATE[1:]],
                      [PRIVATE[0].replace("0:21", "0:22"), *PRIVATE[1:]],
                      [PRIVATE[0].replace(" - ", " master:1 - "), *PRIVATE[1:]],
                      [PRIVATE[0].replace("tmpfs", "ext4"), *PRIVATE[1:]],
                      [PRIVATE[0].replace("nodev", "dev"), *PRIVATE[1:]]):
            with self.assertRaises((KeyError, ValueError)):
                INNER.isolated_mounts(lines)

    def test_isolation_failure_no_handshake(self):
        for code in (*range(52, 60), True, None, 1):
            fake = Fake()
            fake.isolate = Mock(return_value=code)
            self.rejected(fake, code if type(code) is int and code >= 52 else 59)
        fake = Fake()
        fake.fail.update(("isolate", "umount proc"))
        self.rejected(fake, 50)

    def test_inner(self):
        system = Mock()
        system.mounts.return_value = PRIVATE
        for name in ("syscall", "umount2", "close_range", "clearenv", "capset"):
            getattr(system.libc, name).return_value = 0
        system.identity.return_value = dict(NSpid="1", NoNewPrivs="1", CapEff="0", CapPrm="0", CapInh="0", CapAmb="0")
        os = INNER.os
        os.getpid.return_value = 1
        os.uname.return_value.machine = "x86_64"
        INNER.ctypes.sizeof.return_value = 8
        os.environ = {"TEMP": "secret"}
        os.readlink.side_effect = lambda path: "new:" + path
        os.listdir.side_effect = lambda path: {"/proc/self/fd": ["0"], "/proc": ["1", "self"], "/tmp": []}[path]
        os.path.samestat.return_value = False
        os.path.samefile.return_value = True
        os.lstat.side_effect = FileNotFoundError(errno.ENOENT, "secret")
        os.statvfs.return_value = Mock(f_blocks=256, f_frsize=4096, f_files=32)
        INNER.fcntl.fcntl.side_effect = OSError(errno.EBADF, "secret")

        def run(reason=errno.EROFS):
            INNER.open.side_effect = [io.BytesIO(), io.BytesIO(b"probe"), OSError(reason, "secret"), io.BytesIO()]
            return INNER.Linux.inner(system, ("mnt", "uts", "pid"), None)

        self.assertEqual(run(), 0)
        self.assertEqual(os.environ, {})
        self.assertEqual([c[0] for c in system.libc.method_calls], ["syscall", "umount2", "close_range", "clearenv", "capset"])
        system.libc.syscall.assert_called_once_with(155, b".", b"old")
        system.libc.umount2.assert_called_once_with(b"/old", 2)
        system.libc.close_range.assert_called_once_with(0, INNER.ctypes.c_uint.return_value, 0)
        INNER.ctypes.c_uint.assert_called_once_with(-1)
        self.assertEqual(system.mount.call_args_list[-2:], [call("proc", "proc", "proc", 15, ""),
                                                             call("", "/", "", 32 | 4096 | 15, "")])
        self.assertEqual(INNER.fcntl.fcntl.call_count, 2)
        for method, code in (("syscall", 55), ("umount2", 55), ("close_range", 56), ("capset", 56)):
            with patch.object(system.libc, method, return_value=-1):
                self.assertEqual(run(), code)
        with patch.object(system, "mount", side_effect=OSError()):
            self.assertEqual(run(), 54)
        with patch.object(os, "listdir", return_value=["0", "1"]):
            self.assertEqual(run(), 56)
        with patch.object(INNER.fcntl, "fcntl", return_value=0):
            self.assertEqual(run(), 56)
        for key, value in (("CapEff", "1"), ("CapPrm", "1"), ("CapInh", "1"), ("NoNewPrivs", "0")):
            with patch.dict(system.identity.return_value, {key: value}):
                self.assertEqual(run(), 56)
        with patch.object(os, "lstat", return_value=Mock()):
            self.assertEqual(run(), 57)
        with patch.object(os.path, "samefile", return_value=False):
            self.assertEqual(run(), 57)
        with patch.object(os, "readlink", side_effect=["mnt", "uts", "pid"]):
            self.assertEqual(run(), 57)
        with patch.object(system, "mounts", return_value=PRIVATE + [TMP]):
            self.assertEqual(run(), 57)
        with patch.object(os, "statvfs", return_value=Mock(f_blocks=257, f_frsize=4096, f_files=32)):
            self.assertEqual(run(), 58)
        self.assertEqual(run(errno.EACCES), 58)

    def rejected(self, fake, expected):
        logs = io.StringIO()
        with redirect_stdout(logs), redirect_stderr(logs):
            result = INNER.main(fake, fake.write)
        self.assertEqual(logs.getvalue(), "")
        self.assertEqual(result, expected)
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.detached, [m[1] for m in reversed(fake.attached)])
        if expected <= 42 or expected >= 60:
            self.assertFalse(fake.attached)
        if expected <= 43:
            self.assertNotIn("mkdir proc", fake.events)

    def test_preconditions(self):
        for key, value in (("NSpid", "2 1"), ("NoNewPrivs", "0"), ("CapInh", "1"), ("CapAmb", "1"),
                           ("CapEff", "00200000"), ("CapPrm", "08200001"), ("CapBnd", "ffffffff")):
            fake = Fake()
            fake.status[key] = value
            self.rejected(fake, 40)
        for flags, code in ((0, 73), (1, 73), (9, 74), (-1, 72), (None, 72), (0x10008, 72)):
            fake = Fake()
            fake.flags = flags
            self.rejected(fake, code)
        for lines in ([], ["broken"], [ROOT], [ROOT, PROC.replace("- proc", "- tmpfs")],
                      [ROOT, ROOT, PROC], [ROOT.replace(" - ", " unbindable - "), PROC],
                      *([ROOT, PROC, TMP.replace(" - ", f" {kind}:2 - ")] for kind in ("shared", "master", "propagate_from"))):
            fake = Fake()
            fake.initial = lines
            self.rejected(fake, 42)
        for entry in (ROOT, TMP.replace("0:9", "8:1"), TMP.replace("tmpfs", "ext4"),
                      TMP.replace("noexec", "exec"), TMP.replace(" - ", " shared:3 - ")):
            fake = Fake()
            fake.tmp = entry
            self.rejected(fake, 43)

    def test_failure_cleanup(self):
        for point, code in (("identity", 40), ("network", 41), ("lstat", 43), ("mount /tmp", 43),
                            ("enter 0:9", 43), ("mount proc", 44), ("mount dev", 45), ("mount dev/pts", 46),
                            ("mount dev/shm", 45), (("null", 1, 3), 47), ("mount media", 48), ("verify", 48),
                            ("remount", 49), ("readonly", 49), ("leave", 50), ("residual", 50)):
            with self.subTest(point=point):
                fake = Fake()
                fake.fail.add(point)
                self.rejected(fake, code)
        for target in ORDER:
            fake = Fake()
            fake.fail.update(("readonly", "umount " + target))
            self.rejected(fake, 50)

    def test_identity_and_tmp_link(self):
        INNER.sys.argv = ["-"]
        os = INNER.os
        os.getcwd.return_value = "/"
        os.getresuid.return_value = os.getresgid.return_value = (0, 0, 0)
        os.getgroups.return_value = []
        os.getpid.return_value = 1
        os.readlink.side_effect = lambda name: "1" if name == "/proc/self" else "pid:[42]"
        INNER.open.side_effect = lambda *a, **kw: io.StringIO("NSpid:\t1\n")
        self.assertEqual(INNER.Linux.identity(None)["NSpid"], "\t1")
        for method, bad in (("getpid", 2), ("getresuid", (0, 0, 1)), ("getresgid", (0, 1, 0)), ("getgroups", [0])):
            with patch.object(os, method, return_value=bad), self.assertRaises(ValueError):
                INNER.Linux.identity(None)
        os.readlink.side_effect = ["1", "pid:[1]", "pid:[2]"]
        with self.assertRaises(ValueError):
            INNER.Linux.identity(None)
        os.lstat.return_value.st_mode = stat.S_IFLNK
        with self.assertRaises(ValueError):
            INNER.Linux.tmp_device(None)

    def setup_network(self):
        INNER.socket.if_nameindex.return_value = [(1, "lo")]
        INNER.fcntl.ioctl.return_value = struct.pack("16sH22x", b"lo", 8)
        self.routes = {V4: HEADER, V6: REJECT}

        def read(name, mode):
            self.assertEqual(mode, "rb")
            item = self.routes[name]
            if isinstance(item, Exception):
                raise item
            return io.BytesIO(item) if isinstance(item, bytes) else item

        INNER.open.side_effect = read

    def network_failure(self, code):
        fake = Fake()
        fake.network = lambda: INNER.Linux.network(None)
        fake.mounts = Mock(side_effect=AssertionError)
        self.rejected(fake, code)
        fake.mounts.assert_not_called()
        self.assertEqual(fake.events, ["identity"])

    def test_interface_enumeration(self):
        self.setup_network()
        for entries in ([], [(2, "private")], [(1, "lo"), (2, "lo")], [(1, "lo"), (1, "extra")],
                        [(0, "lo")], [(True, "lo")], [(1, "lo", "extra")], [None], None):
            INNER.socket.if_nameindex.return_value = entries
            self.network_failure(61)
        INNER.socket.if_nameindex.return_value = [(1, "lo"), (2, "private::warning::")]
        self.network_failure(62)
        INNER.open.assert_not_called()
        INNER.socket.socket.assert_not_called()

    def test_routes(self):
        self.setup_network()
        for bad, code in ((b"Iface_GARBAGE\n", 64), (HEADER.rstrip(), 64), (b"\n", 64),
                          (HEADER.replace(b"Mask", b"secret"), 78), (b"Iface\n", 78), (HEADER + b"\n", 65)):
            self.routes[V4] = bad
            self.network_failure(code)
        stream = MagicMock()
        stream.__enter__.return_value = stream
        stream.readline.return_value = b""
        self.routes[V4] = stream
        for remaining, code in ((b"private\n", 79), (None, 63), (bytearray(), 63)):
            stream.read.return_value = remaining
            self.network_failure(code)
        stream.read.side_effect = OSError(errno.EIO, "secret")
        self.network_failure(63)
        self.routes[V4] = HEADER + b"private\n"
        self.network_failure(65)
        self.assertTrue(all(call.args[0] == V4 for call in INNER.open.call_args_list))
        self.routes[V4] = HEADER
        for bad in (b"\n", REJECT[:-1], REJECT[1:], REJECT.replace(b" 00 ", b" 81 "),
                    REJECT.replace(b"00200200", b"00_00200"), REJECT.replace(b"00200200", b"-1"),
                    REJECT.replace(b"lo", b"\xff"), REJECT.replace(b"lo", b"lo extra")):
            self.routes[V6] = bad
            self.network_failure(67)
        self.routes[V6] = REJECT.replace(b"lo", b"private")
        self.network_failure(68)
        self.routes[V6] = REJECT + REJECT.replace(b"00200200", b"00000001")
        self.network_failure(69)
        INNER.socket.socket.assert_not_called()

    def setup_dump(self):
        self.setup_network()
        self.routes[V4] = b""
        INNER.socket.AF_INET = 2
        netlink, local = MagicMock(), MagicMock()
        INNER.socket.socket.side_effect = lambda family, *args: (
            netlink if family is INNER.socket.AF_NETLINK else local)
        sock = netlink.__enter__.return_value
        sock.getsockname.return_value = (1234, 0)
        sock.sendto.return_value = 28
        sock.recvmsg.return_value = (DONE, [], 0, (0, 0))
        return sock

    def test_empty_dump_handshake(self):
        sock = self.setup_dump()
        fake = Fake()
        fake.network = lambda: INNER.Linux.network(None)
        self.assertEqual(INNER.main(fake, fake.write), 0)
        self.assertEqual(fake.writes, [(1, b"NATIVE_PROBE_OK_IPV4_EMPTY_DUMP\n", [])])
        self.assertEqual(fake.detached, ORDER[::-1])
        self.assertEqual(INNER.socket.socket.call_args_list, [
            call(INNER.socket.AF_NETLINK, INNER.socket.SOCK_DGRAM, INNER.socket.NETLINK_ROUTE),
            call(INNER.socket.AF_UNIX, INNER.socket.SOCK_DGRAM)])
        request = struct.pack("=IHHII", 28, 26, 0x301, 1, 0) + b"\x02" + bytes(11)
        self.assertEqual(sock.method_calls, [call.settimeout(1.0), call.bind((0, 0)), call.getsockname(),
                                             call.sendto(request, (0, 0)), call.recvmsg(20)])
        self.assertEqual(INNER.open.call_args_list, [call(V4, "rb"), call(V6, "rb")])
        INNER.fcntl.ioctl.assert_called_once()
        self.routes[V6] = FileNotFoundError(errno.ENOENT, "secret")
        self.assertEqual(INNER.Linux.network(None), (8, True))
        self.routes[V4] = HEADER
        regular = Fake()
        regular.network = fake.network
        self.assertEqual(INNER.main(regular, regular.write), 0)
        self.assertEqual(regular.writes, [(1, b"NATIVE_PROBE_OK\n", [])])
        self.assertEqual(sock.recvmsg.call_count, 2)

    def test_dump_cannot_bypass_remaining_checks(self):
        self.setup_dump()
        for route, code in ((REJECT.replace(b"lo", b"private"), 68), (REJECT.replace(b"00200200", b"00000001"), 69),
                            (OSError(errno.EIO, "secret"), 66)):
            with patch.dict(self.routes, {V6: route}):
                self.network_failure(code)
        with patch.object(INNER.fcntl, "ioctl", return_value=struct.pack("16sH22x", b"lo", 9)):
            self.network_failure(74)
        for point, code in (("mount proc", 44), ("readonly", 49), ("umount media", 50), ("residual", 50)):
            fake = Fake()
            fake.network = lambda: INNER.Linux.network(None)
            fake.fail.add(point)
            self.rejected(fake, code)

    def test_dump_invalid_reply(self):
        sock = self.setup_dump()
        for port, groups in ((0, 0), (-1, 0), (True, 0), (2**32, 0), (1234, 1)):
            sock.getsockname.return_value = port, groups
            self.network_failure(76)
        sock.sendto.assert_not_called()
        sock.getsockname.return_value = 1234, 0
        for metadata in (([], 0, (1, 0)), ([], 0, (0, 1)), ([], 0, None), ([], 0, (False, 0)), ([], False, (0, 0)),
                         ([(1, 2, b"secret")], 0, (0, 0)), ([], 32, (0, 0)), ([], 8, (0, 0))):
            sock.recvmsg.return_value = (DONE, *metadata)
            self.network_failure(76)
        for malformed in (None, (DONE,), (DONE, [], 0, (0, 0), None)):
            sock.recvmsg.return_value = malformed
            self.network_failure(76)
        for index, value in ((0, 16), (0, 24), (1, 2), (1, 24), (2, 0), (2, 0x12), (2, 0x22),
                             (3, 2), (4, 0), (4, 1235), (5, -1), (5, 1)):
            fields = list(struct.unpack("=IHHIIi", DONE))
            fields[index] = value
            sock.recvmsg.return_value = (struct.pack("=IHHIIi", *fields), [], 0, (0, 0))
            self.network_failure(76)
        for data in (b"", DONE[:-1], DONE + b"\0", DONE * 2, bytearray(DONE),
                     struct.pack("=IHHIIi", 20, 2, 0, 1, 1234, 0),
                     struct.pack("=IHHII", 28, 24, 2, 1, 1234) + bytes(12) + DONE):
            sock.recvmsg.return_value = (data, [], 0, (0, 0))
            self.network_failure(76)
        INNER.fcntl.ioctl.assert_not_called()
        self.assertTrue(all(c.args[0] == V4 for c in INNER.open.call_args_list))

    def test_dump_io_errors(self):
        sock = self.setup_dump()
        for owner, method in ((INNER.socket, "socket"), (sock, "settimeout"), (sock, "bind"),
                              (sock, "getsockname"), (sock, "sendto"), (sock, "recvmsg")):
            for fault, code in ((TimeoutError("secret"), 75), (OSError(errno.EACCES, "secret"), 95),
                                (OSError(errno.EPERM, "secret"), 95), (RuntimeError("secret"), 75)):
                with patch.object(owner, method, side_effect=fault):
                    self.network_failure(code)
        with patch.object(sock, "sendto", return_value=27):
            self.network_failure(75)
        INNER.fcntl.ioctl.assert_not_called()

    def test_read_errors(self):
        self.setup_network()
        for reason, offset in ((errno.EIO, 0), (errno.EPERM, 20), (errno.EACCES, 20)):
            error = OSError(reason, "secret::error::")
            for obj, method, code in ((INNER.socket, "if_nameindex", 60), (INNER.socket, "socket", 70),
                                      (INNER.fcntl, "ioctl", 71)):
                with patch.object(obj, method, side_effect=error):
                    self.network_failure(code + offset)
            for name, code in ((V4, 63), (V6, 66)):
                with patch.dict(self.routes, {name: error}):
                    self.network_failure(code + offset)
        for path in (V4, V6):
            stream = MagicMock()
            stream.__enter__.return_value = stream
            stream.readline.return_value = HEADER
            stream.read.side_effect = stream.__iter__.side_effect = FileNotFoundError(errno.ENOENT, "secret")
            with patch.dict(self.routes, {path: stream}):
                self.network_failure(63 if path == V4 else 66)
        self.routes[V6] = FileNotFoundError()
        self.network_failure(66)
        with patch.object(INNER.socket, "if_nameindex", side_effect=RuntimeError("secret")):
            self.network_failure(60)

    def test_flags_and_network_success(self):
        self.setup_network()
        for bad in (b"", b"lo", b"lo" + bytes(39), struct.pack("16sH22x", b"not-lo", 8), None):
            with patch.object(INNER.fcntl, "ioctl", return_value=bad):
                self.network_failure(72)
        for flags, code in ((0, 73), (9, 74)):
            with patch.object(INNER.fcntl, "ioctl", return_value=struct.pack("16sH22x", b"lo", flags)):
                self.network_failure(code)
        for routes in (b"", REJECT * 3, FileNotFoundError(errno.ENOENT, "secret")):
            self.routes[V6] = routes
            self.assertEqual(INNER.Linux.network(None), (8, False))
        INNER.socket.socket.assert_called_with(INNER.socket.AF_UNIX, INNER.socket.SOCK_DGRAM)
        local = INNER.socket.socket.return_value.__enter__.return_value
        INNER.fcntl.ioctl.assert_called_with(local, 0x8913, struct.pack("16s24x", b"lo"))
        self.assertEqual(local.method_calls, [])

    def test_readonly(self):
        INNER.os.ST_RDONLY, INNER.os.ST_NOSUID, INNER.os.ST_NODEV, INNER.os.ST_NOEXEC = 1, 2, 4, 8
        INNER.os.statvfs.return_value.f_flag = 15
        INNER.open.side_effect = [OSError(errno.EROFS, ""), io.BytesIO()]
        INNER.Linux.readonly(None)
        for result in (OSError(errno.EACCES, ""), io.BytesIO()):
            INNER.open.side_effect = [result]
            with self.assertRaises(ValueError):
                INNER.Linux.readonly(None)
