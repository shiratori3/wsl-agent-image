"""合成 Noble 元数据：不展开文件、不设置能力、不执行镜像内程序。"""

import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
M = runpy.run_path(str(ROOT / "lib/kvm_noble_audit.py"))
ROWS = runpy.run_path(str(ROOT / "lib/targets.py"))["system_lock"]("ubuntu-24.04")
AUTO = {row.split()[0] for row in ROWS if row.split()[3] == "auto"}
MANUAL = {row.split()[0] for row in ROWS if row.split()[3] == "manual"}


def states(names):
    return "".join(f"Package: {name}\nArchitecture: amd64\nAuto-Installed: 1\n\n" for name in names).encode()


class NobleAuditTests(unittest.TestCase):
    def test_tree_rejects_capability_alias(self):
        root = Path("/fixture")
        info = Mock(st_mode=0o100755, st_uid=0, st_gid=0, st_nlink=2)
        with patch.object(Path, "lstat", return_value=info), \
                patch.object(Path, "resolve", return_value=root / "usr/bin/ping"), \
                patch.object(Path, "open", side_effect=AssertionError), self.assertRaises(ValueError):
            M["check_tree"](root, "baseline")

    def test_complete_marks(self):
        self.assertEqual((len(ROWS), len(AUTO), len(MANUAL)), (554, 498, 56))
        data = states(AUTO)
        M["check_marks"](data, ROWS)
        for raw in (states(sorted(AUTO)[1:]), states(AUTO | {min(MANUAL)}), data + states([min(AUTO)]),
                    data.replace(b"amd64", b"arm64", 1), data.replace(b": 1", b": 0", 1), data + b"unknown\n"):
            with self.assertRaises(ValueError):
                M["check_marks"](raw, ROWS)

    def test_locked_dpkg(self):
        check = runpy.run_path(str(ROOT / "lib/baseline.py"))["check_packages"]
        data = b"".join(f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\nStatus: install ok installed\n\n"
                        .encode() for name, version, arch, *_ in (row.split() for row in ROWS))
        check(data, "ubuntu-24.04")
        for raw in (data.split(b"\n\n", 1)[1], data.replace(b"Version: ", b"Version: 99", 1),
                    data.replace(b"Architecture: amd64", b"Architecture: all", 1),
                    data + b"Package: chromium-browser\nVersion: 1\nArchitecture: amd64\nStatus: install ok installed\n"):
            with self.assertRaises(ValueError):
                check(raw, "ubuntu-24.04")

    def test_archive(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.tar.gz"
        before, after = b"old", b"new"
        sha = lambda data: hashlib.sha256(data).hexdigest()
        key = "usr/bin/ping"
        caps = {key: ("0100000200200000000000000000000000000000", sha(before), sha(after))}
        self.enterContext(patch.dict(M["check_metadata"].__globals__, CAPS=caps, RING_SHA=sha(b"key")))

        def inspect(stage, fault=""):
            with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
                def add(name, content, mode=0o644, owner=0, pax=None):
                    item = tarfile.TarInfo("./" + name)
                    item.mode, item.size = mode, len(content)
                    item.uid = item.gid = owner
                    item.pax_headers = pax or {}
                    archive.addfile(item, io.BytesIO(content))

                add("other", b"x", owner=0 if fault == "flat" else 1)
                add(M["KEYRING"], b"wrong" if fault == "key" else b"key")
                attrs = {M["CAP"]: bytes.fromhex(caps[key][0]).decode()}
                if fault == "unknown":
                    attrs["SCHILY.xattr.user.extra"] = "x"
                if fault == "extra":
                    add("extra", b"unexpected", pax=attrs)
                add(key, before if stage == "wsl" or fault == "old" else after,
                    0o4755 if fault == "setuid" else 0o755, pax={} if fault == "lost" else attrs)
                if fault == "alias":
                    alias = tarfile.TarInfo("./another-name")
                    alias.type, alias.linkname = tarfile.LNKTYPE, "./usr//bin/./ping"
                    archive.addfile(alias)
                if fault != "marks":
                    add(M["STATES"], states(AUTO))
                if fault == "browser":
                    add("snap/bin/chromium", b"snap")
            M["check_metadata"](path, stage)

        inspect("wsl")
        for stage in ("baseline", "core"):
            inspect(stage)
            for fault in ("flat", "setuid", "lost", "old", "key", "unknown", "extra", "alias", "marks", "browser"):
                with self.subTest(stage=stage, fault=fault), self.assertRaises(ValueError):
                    inspect(stage, fault)
