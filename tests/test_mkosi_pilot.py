"""使用合成客体字节和工具树，不启动虚拟机或执行客体程序。"""

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("mkosi_pilot", ROOT / "lib/mkosi_pilot.py")
P = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(P)
SHA = P.BUILD["sha"]


def fixture(name="bin/mkosi", mode=0o755, kind=tarfile.REGTYPE):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as t:
        item = tarfile.TarInfo("mkosi-26/" + name)
        item.type = kind
        item.mode = mode
        item.size = 4 if item.isfile() else 0
        t.addfile(item, io.BytesIO(b"test"))
    return data.getvalue()


class ToolTests(unittest.TestCase):
    def test_source_checks(self):
        self.assertEqual(P.BUILD["UPSTREAM"], P.COMMIT)
        self.assertEqual(len(bytes.fromhex(P.GUEST_SHA512)), 64)
        self.assertEqual(P.pin(P.SOURCE_SHA256), P.SOURCE_SHA256)
        self.assertNotIn("latest", P.GUEST)
        # Git 对象是内容 test 对应的固定 blob，保留 Git 可执行位。
        blob = hashlib.sha1(b"blob 4\0test").hexdigest()
        with tempfile.TemporaryDirectory() as work, patch.object(
                P, "RUNTIME_TREE", SHA(f"100755 {blob} bin/mkosi\n".encode())):
            for i, raw in enumerate((fixture(), fixture(mode=0o644), fixture("mkosi/../outside"),
                                     fixture(kind=tarfile.SYMTYPE), fixture("mkosi/sub.py"))):
                dest = Path(work) / str(i)
                with tarfile.open(fileobj=io.BytesIO(raw), mode="r|gz") as tar:
                    if i == 0:
                        P.extract_runtime(tar, dest)
                        self.assertEqual((dest / "bin/mkosi").read_bytes(), b"test")
                    else:
                        with self.assertRaises(ValueError):
                            P.extract_runtime(tar, dest)
                self.assertFalse((dest / "outside").exists())

    def test_reject_unreviewed_source_before_tar(self):
        with tempfile.TemporaryDirectory() as work, patch.object(tarfile, "open", side_effect=AssertionError):
            file = Path(work) / P.SOURCE
            file.write_bytes(bytes(433914))
            file.chmod(0o600)
            with self.assertRaisesRegex(ValueError, "源码摘要"):
                P.runtime_files(file, Path(work) / "tree")

    def test_guest_contract(self):
        script = P.GUEST_SCRIPT.read_text()
        for marker in ("systemd-detect-virt --vm", "== kvm", "/sys/class/net/*", "virtio-pilot-input",
                       "virtio-pilot-return", "blockdev --getro", "env -i", "summary-ok", "conv=notrunc,fsync"):
            self.assertIn(marker, script)
        self.assertNotRegex(script, r"sudo|apt-get|curl |wget |ssh |mkfs|/dev/vd[a-z]")


@unittest.skipUnless(os.getuid() and os.getgid(), "需要普通用户")
class PilotTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.job, self.pilot, self.result = (self.root / p for p in ("job", "pilot", "result"))
        self.job.mkdir()
        (self.job / "mkosi.conf").write_bytes(b"offline")
        self.guest = self.root / P.GUEST
        self.guest.write_bytes(b"guest")
        self.guest.chmod(0o600)
        self.enterContext(patch.object(P, "GUEST_SHA512", hashlib.sha512(b"guest").hexdigest()))
        self.enterContext(patch.object(P, "RETURN_SIZE", 512))
        self.enterContext(patch.object(P, "MEDIA_SIZE", 4096))
        self.media = self.enterContext(patch("subprocess.run"))
        self.tools = self.enterContext(patch.object(P, "runtime_files"))
        self.enterContext(patch.dict(P.BUILD, check=lambda job, digest: "baseline",
                                     verify_archive=self.verify_archive))

    def verify_archive(self, stage, path, digest):
        self.assertEqual(stage, "baseline")
        self.assertEqual(path.read_bytes(), b"archive")
        self.assertEqual(digest, SHA(b"archive"))

    def prepare(self):
        return P.prepare(self.job, "1" * 64, self.root, SHA(b"guest"), self.pilot)

    def test_private_media_and_receipt(self):
        digest = self.prepare()
        self.assertEqual(P.verify(self.pilot, digest)["job_sha256"], "1" * 64)
        (command,), options = self.media.call_args
        self.assertEqual(command[0], "/usr/sbin/mke2fs")
        self.assertIn("-d", command)
        self.assertEqual(command[command.index("-E") + 1], "no_copy_xattrs")
        self.assertEqual(set(options["env"]), {"HOME", "LC_ALL", "PATH"})
        self.assertEqual(options["stdin"], subprocess.DEVNULL)
        self.assertTrue(options["check"])
        self.assertEqual(self.media.call_count, 1)
        self.assertFalse((self.pilot / "guest.raw").stat().st_mode & 0o222)
        with (self.pilot / "return.raw").open("r+b") as out:
            out.write(b"archive")
        with self.assertRaises(ValueError):
            P.verify(self.pilot, digest)
        result = P.receive(self.pilot, digest, self.job, 7, SHA(b"archive"), self.result)
        record = P.BUILD["record"](self.result / P.BUILD["RESULT"], result)
        self.assertEqual(record["runtime_sha256"], SHA(b"guest"))
        self.assertEqual(record["pilot_sha256"], digest)
        self.assertEqual(record["format"], "wsl-agent-mkosi-kvm-result-v1")
        P.BUILD["check_baseline_record"](record, result)
        with self.assertRaises(ValueError):
            P.BUILD["check_baseline_record"](record | {"pilot_sha256": "0" * 64}, result)
        del record["pilot_sha256"]
        with self.assertRaises(ValueError):
            P.BUILD["check_baseline_record"](record, P.BUILD["PLAN"]["digest"](record))
        self.assertEqual((self.result / "baseline.tar.gz").read_bytes(), b"archive")
        self.assertEqual(self.media.call_count, 1)

    def test_guest_digest_and_failure_cleanup(self):
        for attr, value in (("GUEST_SHA512", "0" * 128), ("COMMIT", "0" * 40)):
            with patch.object(P, attr, value), self.assertRaises(ValueError):
                self.prepare()
        with self.assertRaises(ValueError):
            P.prepare(self.job, "1" * 64, self.root, "0" * 64, self.pilot)
        self.media.assert_not_called()
        self.media.side_effect = subprocess.TimeoutExpired("mke2fs", 180)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.prepare()
        self.assertEqual(set(self.root.iterdir()), {self.guest, self.job})

    def test_reject_receipt(self):
        digest = self.prepare()
        target = self.pilot / "return.raw"
        with target.open("r+b") as out:
            out.write(b"archive")
        for size, sha in ((0, SHA(b"")), (512, "0" * 64), (7, "1" * 64), (6, SHA(b"archiv"))):
            with self.subTest(size=size), self.assertRaises(ValueError):
                P.receive(self.pilot, digest, self.job, size, sha, self.result)
            self.assertFalse(self.result.exists())
        with patch.dict(P.BUILD, verify_archive=lambda *a: P.require(False, "不合格")), self.assertRaises(ValueError):
            P.receive(self.pilot, digest, self.job, 7, SHA(b"archive"), self.result)
        self.assertFalse(self.result.exists())
        with target.open("r+b") as out:
            out.seek(511)
            out.write(b"x")
        with self.assertRaisesRegex(ValueError, "多余数据"):
            P.receive(self.pilot, digest, self.job, 7, SHA(b"archive"), self.result)
        self.assertFalse(self.result.exists())

    def test_drift(self):
        digest = self.prepare()
        with self.assertRaises(ValueError):
            self.prepare()
        with self.assertRaises(ValueError):
            P.verify(self.pilot, "0" * 64)
        extra = self.pilot / "secret"
        extra.touch()
        with self.assertRaises(ValueError):
            P.verify(self.pilot, digest)
        extra.unlink()
        item = self.pilot / "input.raw"
        item.chmod(0o600)
        with self.assertRaises(ValueError):
            P.verify(self.pilot, digest)
        item.write_bytes(b"other")
        item.chmod(0o400)
        with self.assertRaises(ValueError):
            P.verify(self.pilot, digest)
        item.unlink()
        item.symlink_to(self.guest)
        with self.assertRaises(ValueError):
            P.verify(self.pilot, digest)
