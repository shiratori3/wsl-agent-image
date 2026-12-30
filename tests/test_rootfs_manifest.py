import gzip
import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "lib/rootfs_manifest.py"
ZINIT = "home/agent/.local/share/zinit/"
INDEXES = [ZINIT + repo + "/.git/index" for repo in ("zinit.git", "plugins/romkatv---powerlevel10k")]


def index(stat=1, mode=0o100644, oid=b"a", path=b"x", extension=b"v"):
    entry = struct.pack(">10I20sH", *([stat] * 6), mode, 1000, 1000, 9, oid * 20, len(path)) + path
    body = b"DIRC" + struct.pack(">II", 2, 1) + entry + bytes(8 - len(entry) % 8)
    body += b"TEST\0\0\0\1" + extension
    return body + hashlib.sha1(body).digest()


class ManifestTests(unittest.TestCase):
    def setUp(self):
        (ROOT / ".tmp").mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="manifest-", dir=ROOT / ".tmp")))
        self.archive = self.work / "rootfs.tar.gz"

    def cli(self, *args, ok=True):
        result = subprocess.run([sys.executable, "-IB", TOOL, *args], capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr or result.stdout)
        return result.stdout

    def export(self, rows, ok=True):
        with tarfile.open(self.archive, "w:gz") as tar:
            for name, content in rows:
                item = tarfile.TarInfo(name)
                item.mode, item.uid, item.gid = 0o751, 1000, 44
                if isinstance(content, bytes):
                    item.size = len(content)
                    tar.addfile(item, io.BytesIO(content))
                else:
                    item.type, item.linkname = content
                    tar.addfile(item)
        return self.cli("export", self.archive, ok=ok)

    def test_export_compare(self):
        rows = [("./", (tarfile.DIRTYPE, "")), ("./dir//f", b"abc"),
                ("s", (tarfile.SYMTYPE, "../dir/f")), ("h", (tarfile.LNKTYPE, "./dir/f"))]
        a, b = self.work / "local.json", self.work / "colab.json"
        a.write_text(self.export(rows))
        b.write_text(self.export(reversed(rows)))
        self.assertIn("PASS", self.cli("compare", a, b))
        data = json.loads(a.read_text())
        self.assertEqual(data["dir/f"], dict(type="file", mode=0o751, uid=1000, gid=44, size=3,
                                             sha256=hashlib.sha256(b"abc").hexdigest()))
        self.assertEqual(data["h"]["target"], "dir/f")
        self.assertEqual(data["s"]["target"], "../dir/f")
        for key, value in dict(mode=0o750, uid=1, gid=2, size=4, sha256="0" * 64).items():
            changed = dict(data["dir/f"], **{key: value})
            b.write_text(json.dumps({**data, "dir/f": changed}))
            self.assertIn("dir/f", self.cli("compare", a, b, ok=False))
        b.write_text(self.export(rows[:-1]))
        self.assertIn("'h'", self.cli("compare", a, b, ok=False))
        self.assertIn("'h'", self.cli("compare", b, a, ok=False))
        for row in (("s", (tarfile.SYMTYPE, "../dir/g")), ("s", b"not a link")):
            b.write_text(self.export([*rows[:2], row, rows[-1]]))
            self.assertIn("'s'", self.cli("compare", a, b, ok=False))
        b.write_text(self.export([rows[0], ("dir/f", b"xyz"), *rows[2:]]))
        self.assertIn("dir/f", self.cli("compare", a, b, ok=False))
        b.write_text('{"a":{}, "a":{}}')
        self.cli("compare", b, b, ok=False)

    def test_invalid_archive(self):
        for name in ("./a", "/a", "dir/../a"):
            self.export([("a", b""), (name, b"")], ok=False)
        self.export([("a", b"abc")])
        self.archive.write_bytes(self.archive.read_bytes()[:-4])
        self.cli("export", self.archive, ok=False)
        self.export([("a", b""), ("b", b"")])
        raw = bytearray(gzip.decompress(self.archive.read_bytes()))
        raw[512] ^= 1
        self.archive.write_bytes(gzip.compress(raw))
        self.cli("export", self.archive, ok=False)

    def test_only_known_indexes_ignore_stat(self):
        def manifest(**kwargs):
            return json.loads(self.export([(name, index(**kwargs)) for name in [*INDEXES, "other/.git/index"]]))

        base, fresh = manifest(), manifest(stat=2)
        self.assertNotEqual(base["other/.git/index"], fresh["other/.git/index"])
        for name in INDEXES:
            self.assertEqual(base[name], fresh[name])
        for change in (dict(mode=0o100755), dict(oid=b"b"), dict(path=b"y"), dict(extension=b"w")):
            changed = manifest(**change)
            for name in INDEXES:
                self.assertNotEqual(base[name], changed[name])
        self.export([(INDEXES[0], index()[:-20] + bytes(20))], ok=False)
