"""无特权归档覆盖：合成流、GNU 二进制扩展属性和失败原子性。"""

import gzip
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
rewrite = runpy.run_path(str(ROOT / "lib/archive_tree.py"))["rewrite"]


def member(name, kind=b"0", target="", data=b"", pax=None):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    info.mode, info.uid, info.gid, info.mtime = 0o751, 82, 90, 123456
    info.size = len(data)
    info.pax_headers = pax or {}
    return info.tobuf(tarfile.PAX_FORMAT) + data + bytes(-len(data) % 512)


class ArchiveTreeTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="archive-tree.", dir=tmp)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.seed = self.base / "seed.tar.gz"
        self.output = self.base / "out.tar.gz"
        self.make(member("./", b"5"))

    def make(self, *items, trailer=bytes(1024)):
        self.seed.write_bytes(gzip.compress(b"".join(items) + trailer))

    def rejected(self, entries=None, remove=None):
        with self.assertRaises((ValueError, OSError, EOFError, tarfile.TarError)):
            rewrite(self.seed, self.output, entries or {}, remove or set())
        self.assertFalse(os.path.lexists(self.output))

    def test_overlay_and_exact_boundary(self):
        first = member("./", b"5") + member("./usr/bin/tool", data=b"kept", pax={
            "mtime": "123456.123456789", "SCHILY.acl.access": "user::rwx,group::r-x,other::---",
            "TEST.vendor": "custom"})
        last = (member("app-old", data=b"not app") + member("bin", b"2", "usr/bin")
                + member("absolute", b"2", "/usr/bin/tool") + member("hard", b"1", "./usr/bin/tool"))
        self.make(first, member("app", b"5"), member("app/file", data=b"removed"), member("gone"), last)
        payload = self.base / "source"
        payload.write_bytes(b"abcd" * 300000)
        long_name = "home/agent/.local/" + "长名字" * 45
        entries = {"app": (None, 0o700, 0, None), "app/new": (b"new", 0o640, 0, None),
                   long_name: (payload, 0o751, 1000, None),
                   "home/agent/cmd": (None, 0o777, 1000, "../../usr/bin/tool")}
        result = rewrite(self.seed, self.output, entries, {"app", "gone", long_name, "home/agent/cmd"})
        self.assertEqual((result["kept"], result["removed"], result["written"]), (6, 3, 7))
        self.assertRegex(result["sha256"], r"^[a-f0-9]{64}$")
        self.assertTrue(gzip.decompress(self.output.read_bytes()).startswith(first + last))
        with tarfile.open(self.output) as tree:
            self.assertEqual(tree.extractfile("./app/new").read(), b"new")
            self.assertEqual(tree.extractfile("./" + long_name).read(), payload.read_bytes())
            for path, owner in (("./home", 0), ("./home/agent", 1000), ("./home/agent/.local", 1000)):
                d = tree.getmember(path)
                self.assertEqual((d.type, d.mode, d.uid, d.gid), (b"5", 0o755, owner, owner))
            self.assertEqual(tree.getmember("./home/agent/cmd").linkname, "../../usr/bin/tool")
            self.assertNotIn("gone", tree.getnames())
            self.assertNotIn("app/file", tree.getnames())

    def test_gnu_xattrs_raw_roundtrip(self):
        file = self.base / "file"
        file.write_bytes(b"data")
        value = b"\x00\xff\xfe\n\x81=42\x00"
        os.setxattr(file, "user.binary", value)
        subprocess.run(["tar", "--numeric-owner", "--xattrs", "-czf", self.seed, "-C", self.base, "file"],
                       env={"PATH": "/usr/bin:/bin"}, check=True)
        raw = gzip.decompress(self.seed.read_bytes())
        self.assertIn(b"SCHILY.xattr.user.binary=" + value, raw)
        self.rejected({"file": (b"replace", 0o644, 0, None)}, {"file"})
        rewrite(self.seed, self.output, {"other": (b"x", 0o644, 0, None)}, {"other"})
        with tarfile.open(self.seed) as tree:
            info = tree.next()
            end = info.offset_data + 512
            # Python 重新编码此 PAX 头会改变原始记录；原始块透传不能改变任何一个字节。
            self.assertNotEqual(info.tobuf(tarfile.PAX_FORMAT), raw[:info.offset_data])
        self.assertEqual(gzip.decompress(self.output.read_bytes())[:end], raw[:end])
        subprocess.run(["tar", "--xattrs", "-tzf", self.output], env={"PATH": "/usr/bin:/bin"},
                       stdout=subprocess.PIPE, check=True)

    def test_bad_members(self):
        for body in (member("/absolute"), member("../escape"), member("a/../b"), member("a//b"),
                     member("./d") + member("d"), member("d/child") + member("d", b"2", "/etc"),
                     member("a/b") + member("a"), member("a", b"2", "../escape"),
                     member("a", b"2", "/") + member("b", b"2", "a/../escape"),
                     member("a", b"2", "b") + member("b", b"2", "a"),
                     member("a", b"1", "missing"), member("fifo", b"6"), member("device", b"3"),
                     member("unknown", b"Z"), member("pax", pax={"path": "../escape"}),
                     member("pax", pax={"size": "512"}), member("pax", pax={"GNU.sparse.name": "bad"}),
                     member("pax", b"x", data=b"0 path=x\n") + member("x"),
                     member("pax", b"x", data=b"9 path=a\n9 path=b\n") + member("x"),
                     member("global", b"g", data=b"9 path=a\n") + member("a")):
            with self.subTest(header=body[:30]):
                self.make(body)
                self.rejected()

    def test_no_truncated_or_hidden_tail(self):
        corrupt = bytearray(member("bad"))
        corrupt[0] ^= 1
        for trailer in (b"", bytes(512), bytes(1024) + b"x", bytes(1024) + member("hidden"),
                        corrupt + bytes(1024), member("truncated", data=b"data")[:513]):
            with self.subTest(length=len(trailer)):
                self.make(member("good"), trailer=trailer)
                self.rejected()
        self.make(member("good"))
        self.seed.write_bytes(self.seed.read_bytes()[:-1])
        self.rejected()

    def test_replacement_boundaries(self):
        self.make(member("a"), member("b", b"1", "./a"))
        for name in ("a", "b"):
            self.rejected(remove={name})
        self.make(member("a", b"2", "/usr"))
        self.rejected({"a/b": (b"new", 0o644, 0, None)}, {"a/b"})
        self.rejected(remove={"a/b"})
        self.make(member("dir", b"5"), member("dir/file", pax={"SCHILY.acl.access": "user::rwx"}))
        self.rejected(remove={"dir"})
        self.make(member("dir", b"5"))
        for name in ("", ".", "./file", "foo/./bar", "foo/", "/file", "foo/../file", "nul\0x", "foo\\..\\x"):
            with self.subTest(name=name):
                self.rejected(remove={name})
                self.rejected({name: (b"x", 0o644, 0, None)}, {"foo"})
        self.rejected({"app2/bin": (b"x", 0o755, 0, None)}, {"app"})
        self.rejected({"a": (None, 0o777, 0, "dir"), "a/b": (b"x", 0o644, 0, None)}, {"a"})
        for invalid in ((None, 0o777, 0, "../../x"), (b"x", 0o644, 0, "file"), (b"x", 0o4755, 0, None),
                        (b"x", 0o644, -1, None), (None, 0o777, 0, "/../../x")):
            self.rejected({"new": invalid}, {"new"})

    def test_exclusive_output_and_source(self):
        link = self.base / "link"
        link.symlink_to(self.seed)
        self.rejected({"new": (link, 0o644, 0, None)}, {"new"})
        self.output.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            rewrite(self.seed, self.output, {}, set())
        self.assertEqual(self.output.read_bytes(), b"existing")

    def test_new_hardlinks_are_local_and_identical(self):
        self.make(member("system", data=b"kept"))
        record = (b"tool", 0o755, 1000, None)
        items = {"app/a": record, "app/z": record, "app/x": (b"tool", 0o644, 1000, None)}
        for links in ({"app/a": "system"}, {"app/a": "app/x"}, {"app/a": "app/a"},
                      {"app/a": "app/z", "app/z": "app/a"}, {"system": "app/z"}):
            with self.assertRaises(ValueError):
                rewrite(self.seed, self.output, items, {"app"}, hardlinks=links)
            self.assertFalse(self.output.exists())
        rewrite(self.seed, self.output, items, {"app"}, hardlinks={"app/a": "app/z"})
        with tarfile.open(self.output) as archive:
            alias = archive.getmember("./app/a")
            self.assertTrue(alias.islnk())
            self.assertEqual(alias.linkname, "./app/z")
            self.assertEqual(archive.extractfile(alias).read(), b"tool")

    def test_reread_detects_damage(self):
        audit = rewrite.__globals__["_audit"]
        for old, new in ((b"keep", b"evil"), (b"new!", b"fake")):
            self.make(member("file", data=b"keep"))

            def tamper(output, *args):
                raw = gzip.decompress(output.read_bytes())
                output.write_bytes(gzip.compress(raw.replace(old, new)))
                audit(output, *args)

            with patch.dict(rewrite.__globals__, _audit=tamper):
                self.rejected({"add": (b"new!", 0o644, 0, None)}, {"add"})
