"""只使用合成归档，不解包或启动发行版。"""

import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
TMP = PROJECT / ".tmp"
inspect_base = runpy.run_path(str(PROJECT / "lib/base_audit.py"))["inspect_base"]
DEBIAN = "usr/share/keyrings/debian-archive-keyring.gpg"
UBUNTU = "usr/share/keyrings/ubuntu-archive-keyring.gpg"
STATUS = "var/lib/dpkg/status"
RELEASE = "usr/lib/os-release"


def package(name):
    return f"Package: {name}\nStatus: install ok installed\nArchitecture: amd64\n\n".encode()


class BaseAuditTests(unittest.TestCase):
    def setUp(self):
        TMP.mkdir(exist_ok=True)
        workspace = tempfile.TemporaryDirectory(prefix="base-audit.", dir=TMP)
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / "base.wsl"
        self.files = {
            RELEASE: b'ID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie\n',
            "etc/os-release": "../usr/lib/os-release",
            "etc/passwd": b"root:x:0:0:root:/root:/bin/bash\n",
            "etc/group": b"root:x:0:\n",
            STATUS: package("dpkg"),
            DEBIAN: b"keyring",
        }

    def archive(self, extra=(), mode="w"):
        with tarfile.open(self.path, mode) as archive:
            for name, value in [*self.files.items(), *extra]:
                info = tarfile.TarInfo(name)
                if isinstance(value, str):
                    info.type = tarfile.SYMTYPE
                    info.linkname = value
                    archive.addfile(info)
                else:
                    info.size = len(value)
                    archive.addfile(info, io.BytesIO(value))
        return hashlib.sha256(self.path.read_bytes()).hexdigest()

    def test_debian(self):
        self.files[DEBIAN] = "debian-archive-keyring.pgp"
        self.files[DEBIAN[:-3] + "pgp"] = b"keyring"
        result = inspect_base(self.path, self.archive().upper(), "debian-13")
        self.assertIn("trixie amd64", result)
        self.files[STATUS] += package("chromium") + package("chromium-sandbox")
        with self.assertRaisesRegex(ValueError, "已移除"):
            inspect_base(self.path, self.archive(), "debian-13")

    def test_ubuntu_gzip_snap(self):
        self.files[UBUNTU] = self.files.pop(DEBIAN)
        self.files[RELEASE] = self.files["etc/os-release"] = (
            b'ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n')
        result = inspect_base(self.path, self.archive(mode="w:gz"), "ubuntu-24.04")
        self.assertIn("noble amd64", result)
        self.files[STATUS] += package("chromium-browser") + package("snapd")
        with self.assertRaisesRegex(ValueError, "已移除"):
            inspect_base(self.path, self.archive(mode="w:gz"), "ubuntu-24.04")

    def test_digest_and_format(self):
        digest = self.archive()
        with self.path.open("ab") as out:
            out.write(b"x" * 20000)
        for wrong in (digest, "bad"):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                inspect_base(self.path, wrong, "debian-13")
        with self.assertRaises(ValueError):
            inspect_base(self.path, digest, "unknown")
        self.path.write_bytes(b"\x1f\x8b")
        with self.assertRaises(ValueError):
            inspect_base(self.path, hashlib.sha256(self.path.read_bytes()).hexdigest(), "debian-13")

    def test_invalid_metadata(self):
        for name, value in [
            (RELEASE, self.files[RELEASE].replace(b"trixie", b"bookworm")),
            ("etc/os-release", b"ID=debian\n"),
            ("etc/os-release", "../tmp/os-release"),
            (STATUS, package("dpkg").replace(b"amd64", b"arm64")),
            (STATUS, package("dpkg").replace(b"installed", b"unpacked")),
            (STATUS, package("other") + b"Description: fake\n Package: dpkg\n"),
            (DEBIAN, b""),
            (DEBIAN, "debian-archive-keyring.pgp"),
            ("etc/passwd", b"ubuntu:x:1001:1001::/:/bin/sh\n"),
            ("etc/passwd", b"agent:x:10:10::/:/bin/sh\n"),
            ("etc/passwd", b"other:x:01000:5::/:/bin/sh\n"),
            ("etc/passwd", b"other:x:5:1000::/:/bin/sh\n"),
            ("etc/group", b"other:x:1000:\n"),
            ("etc/group", b"agent:x:77:\n"),
        ]:
            with self.subTest(name=name, value=value):
                old = self.files[name]
                self.files[name] = value
                with self.assertRaises(ValueError):
                    inspect_base(self.path, self.archive(), "debian-13")
                self.files[name] = old

    def test_ambiguous_paths_and_markers(self):
        for name, value in [
            ("./" + STATUS, package("dpkg")),
            ("etc", "old-etc"),
            ("usr/share/keyrings", "/keys"),
            ("etc/debian13-agent-image", b""),
            ("etc/ubuntu2404-agent-image", b"marker"),
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                inspect_base(self.path, self.archive([(name, value)]), "debian-13")

    def test_wrong_keyring(self):
        self.files[UBUNTU] = self.files.pop(DEBIAN)
        with self.assertRaisesRegex(ValueError, DEBIAN):
            inspect_base(self.path, self.archive(), "debian-13")
