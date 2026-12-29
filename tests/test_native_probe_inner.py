"""只在内存替身中检查探针，不创建真实系统适配器，不调用任何特权入口。"""

import errno
import importlib.util
import io
from pathlib import Path
import stat
import struct
import unittest
from unittest.mock import MagicMock, Mock, patch


SOURCE = Path(__file__).resolve().parents[1] / "lib/native_probe_inner.py"
SPEC = importlib.util.spec_from_file_location("native_probe_inner", SOURCE)
INNER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(INNER)
ROOT = "10 1 8:1 / / rw - ext4 /dev/fake rw"
PROC = "12 10 0:7 / /proc rw,nosuid,nodev,noexec - proc proc rw"
TMP = "11 10 0:9 / /tmp rw,nosuid,nodev,noexec - tmpfs tmpfs rw,size=4096k"
ORDER = ["/tmp", "proc", "run", "dev", "dev/pts", "dev/shm", "media"]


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
        return self.flags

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

    def rejected(self, fake, expected):
        self.assertEqual(INNER.main(fake, fake.write), expected)
        self.assertEqual(fake.writes, [])
        self.assertEqual(fake.detached, [m[1] for m in reversed(fake.attached)])
        if expected <= 42:
            self.assertFalse(fake.attached)
        if expected <= 43:
            self.assertNotIn("mkdir proc", fake.events)

    def test_preconditions(self):
        for key, value in (("NSpid", "2 1"), ("NoNewPrivs", "0"), ("CapInh", "1"), ("CapAmb", "1"),
                           ("CapEff", "00200000"), ("CapPrm", "08200001"), ("CapBnd", "ffffffff")):
            fake = Fake()
            fake.status[key] = value
            self.rejected(fake, 40)
        for flags in (0, 1, 9):
            fake = Fake()
            fake.flags = flags
            self.rejected(fake, 41)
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

    def test_network_and_readonly(self):
        INNER.socket.if_nameindex.return_value = [(1, "lo")]
        INNER.fcntl.ioctl.return_value = struct.pack("16sH22x", b"lo", 8)
        routes = {"/proc/self/net/route": "Iface Destination\n",
                  "/proc/self/net/ipv6_route": "0 0 0 0 0 0 0 0 00200200 lo\n"}
        INNER.open.side_effect = lambda name, **kw: io.StringIO(routes[name])
        self.assertEqual(INNER.Linux.network(None), 8)
        for path in routes:
            with patch.dict(routes, {path: routes[path] + "0 0 0 0 0 0 0 0 00000001 lo\n"}), self.assertRaises(ValueError):
                INNER.Linux.network(None)
        INNER.socket.if_nameindex.return_value.append((2, "eth0"))
        with self.assertRaises(ValueError):
            INNER.Linux.network(None)
        INNER.os.ST_RDONLY, INNER.os.ST_NOSUID, INNER.os.ST_NODEV, INNER.os.ST_NOEXEC = 1, 2, 4, 8
        INNER.os.statvfs.return_value.f_flag = 15
        INNER.open.side_effect = [OSError(errno.EROFS, ""), io.BytesIO()]
        INNER.Linux.readonly(None)
        for result in (OSError(errno.EACCES, ""), io.BytesIO()):
            INNER.open.side_effect = [result]
            with self.assertRaises(ValueError):
                INNER.Linux.readonly(None)
