"""合成归档验证 Ubuntu 工具锁和离线安装边界，无需联网或 root。"""

import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
TOOLS = runpy.run_path(str(PROJECT / "lib/noble_tools.py"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


class NobleTools(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="noble-tools-test.")))
        self.spec = TOOLS["LOCK"]["just"]
        self.path = self.root / self.spec.filename

    def fixture(self, members):
        with tarfile.open(self.path, "w:gz") as archive:
            for name, data in members:
                item = tarfile.TarInfo(name)
                if data is None:
                    item.type = tarfile.SYMTYPE
                    item.linkname = "LICENSE"
                else:
                    item.size = len(data)
                archive.addfile(item, io.BytesIO(data or b""))
        spec = self.spec._replace(archive_sha=digest(self.path.read_bytes()), binary_sha=digest(b"ok"),
                                  license_sha=digest(b"notice"))
        return patch.dict(TOOLS["LOCK"], {"just": spec}, clear=True)

    def test_origins_and_destinations(self):
        self.assertEqual(TOOLS["LOCK"]["just"].url,
                         "https://github.com/casey/just/releases/download/1.60.0/just-1.60.0-x86_64-unknown-linux-musl.tar.gz")
        self.assertEqual(TOOLS["LOCK"]["dust"].url,
                         "https://github.com/bootandy/dust/releases/download/v1.2.8/dust-v1.2.8-x86_64-unknown-linux-musl.tar.gz")
        self.assertEqual(set(TOOLS["files"]()), {"usr/bin/just", "usr/bin/dust",
                                                "usr/share/doc/just/LICENSE", "usr/share/doc/dust/LICENSE"})
        with self.assertRaisesRegex(ValueError, "staging"):
            TOOLS["install"](self.root)

    def test_only_copy_verified_program_and_license(self):
        with self.fixture([("just", b"ok"), ("LICENSE", b"notice"), ("../other", b"ignored")]):
            self.assertEqual(TOOLS["verified"](self.root),
                             {"usr/bin/just": b"ok", "usr/share/doc/just/LICENSE": b"notice"})
            self.path.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                TOOLS["verified"](self.root)

    def test_reject_partial_duplicate_link_and_modified_member(self):
        for members in [[("just", b"ok")], [("just", None), ("LICENSE", b"notice")],
                        [("just", b"ok"), ("just", b"ok"), ("LICENSE", b"notice")],
                        [("just", b"changed"), ("LICENSE", b"notice")],
                        [("just", b"ok"), ("LICENSE", b"changed")]]:
            with self.subTest(members=members), self.fixture(members), self.assertRaises(ValueError):
                TOOLS["verified"](self.root)
