"""仅用合成签名状态、元数据及字节验证 KVM 选材，不调用网络或真实验签程序。"""

import hashlib
import importlib.util
import io
import json
import lzma
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("kvm_materials", ROOT / "lib/kvm_materials.py")
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def valid(signer):
    return f"[GNUPG:] VALIDSIG {signer} 2026-01-01 1 0 4 0 1 8 00 {signer}\n".encode()


class MaterialsTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / ".tmp")))
        self.log = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.run = self.enterContext(patch("subprocess.run", side_effect=self.command))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.orig, self.iso = b"fixture source", b"fixture iso"
        self.data = {"cd.asc": b"key", "SHA256SUMS.sign": b"signature", "InRelease": b"unverified",
                     M.ORIG: self.orig, M.ISO: self.iso, "SHA256SUMS": f"{sha(self.iso)}  {M.ISO}\n".encode()}
        self.enterContext(patch.multiple(M, ORIG_SIZE=len(self.orig), ORIG_SHA256=sha(self.orig),
                                         ISO_SHA256=sha(self.iso)))
        self.record = (f"Package: mkosi\nVersion: 26-3\nDirectory: {M.POOL}\nChecksums-Sha256:\n"
                       f" {M.ORIG_SHA256} {M.ORIG_SIZE} {M.ORIG}\n")
        self.index(self.record)
        self.signatures = {M.ARCHIVE_KEYRING: valid(M.ARCHIVE_SIGNER), self.work / "cd.gpg": valid(M.CD_SIGNER)}
        self.requests = []

    def index(self, record):
        data = lzma.compress(b"Package: other\n\n" + record.encode())
        self.data["Sources.xz"] = data
        self.enterContext(patch.multiple(M, INDEX_SIZE=len(data), INDEX_SHA256=sha(data)))
        self.release = ("Origin: Ubuntu\nSuite: resolute\nCodename: resolute\nVersion: 26.04\n"
                        f"SHA256:\n {M.INDEX_SHA256}    {M.INDEX_SIZE} {M.INDEX}\n").encode()

    def command(self, args, **kwargs):
        self.assertEqual(kwargs["cwd"], self.work)
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertTrue(kwargs["check"])
        self.assertEqual(kwargs["timeout"], 30)
        self.assertEqual(set(kwargs["env"]), {"HOME", "GNUPGHOME", "PATH", "LC_ALL"})
        self.assertEqual(kwargs["env"]["GNUPGHOME"], str(self.work))
        if args[0] == "/usr/bin/gpg":
            self.assertIn("--no-options", args)
            self.assertIn("--dearmor", args)
            (self.work / "cd.gpg").write_bytes(b"dearmored")
            return subprocess.CompletedProcess(args, 0, b"")
        self.assertEqual(args[0], "/usr/bin/gpgv")
        key = args[args.index("--keyring") + 1]
        if key == M.ARCHIVE_KEYRING:
            self.assertEqual(args[-1], self.work / "InRelease")
            args[args.index("--output") + 1].write_bytes(self.release)
        else:
            self.assertEqual(args[-2:], (self.work / "SHA256SUMS.sign", self.work / "SHA256SUMS"))
        return subprocess.CompletedProcess(args, 0, self.signatures[key])

    def fetch(self, url, path, limit):
        self.requests.append(url)
        self.assertEqual(path.parent, self.work)
        self.assertFalse(path.exists())
        self.assertGreater(limit, 0)
        path.write_bytes(self.data[path.name])

    def reject(self):
        with self.assertRaisesRegex(ValueError, "^KVM material verification failed$"):
            M.prepare(self.work, self.fetch)
        self.assertNotIn("secret", self.log.getvalue())

    def test_offline_chain(self):
        with patch.dict(os.environ, HTTPS_PROXY="secret", GITHUB_TOKEN="secret"):
            paths = M.prepare(self.work, self.fetch)
        self.assertEqual(paths, (self.work / M.ISO, self.work / M.ORIG))
        self.assertEqual(self.requests, [M.CD_KEY, M.CD + "SHA256SUMS", M.CD + "SHA256SUMS.sign",
                                         M.RESOLUTE + "InRelease", M.RESOLUTE + M.INDEX,
                                         M.UBUNTU + M.POOL + "/" + M.ORIG, M.CD + M.ISO])
        self.assertEqual(self.run.call_count, 3)
        self.assertTrue(all(line.startswith("KVM_MATERIAL ") and line.isascii()
                            for line in self.log.getvalue().splitlines()))

    def test_gpg_failure(self):
        self.run.side_effect = subprocess.TimeoutExpired("secret", 30)
        self.reject()
        self.assertEqual(self.requests, [M.CD_KEY])

    def test_fingerprint_or_extra_signature(self):
        for report in (b"", valid("A" * 40), valid(M.CD_SIGNER) * 2,
                       valid(M.CD_SIGNER).replace(M.CD_SIGNER.encode(), b"A" * 40, 1),
                       valid(M.CD_SIGNER).replace(b" 8 ", b" 2 ")):
            with patch.object(M, "_run", return_value=report), self.assertRaises(ValueError):
                M._signature(self.work, "ring", M.CD_SIGNER, "sig", "data")

    def test_ubuntu_signer(self):
        self.signatures[M.ARCHIVE_KEYRING] = valid(M.CD_SIGNER)
        self.reject()
        self.assertNotIn(M.RESOLUTE + M.INDEX, self.requests)

    def test_signed_content_only(self):
        self.data["InRelease"] = self.release
        self.release = self.release.replace(b"SHA256:", b"SHA512:")
        self.reject()
        self.assertNotIn(M.RESOLUTE + M.INDEX, self.requests)

    def test_duplicate_iso(self):
        self.data["SHA256SUMS"] *= 2
        self.reject()
        self.assertNotIn(M.CD + M.ISO, self.requests)

    def test_index_hash(self):
        self.data["Sources.xz"] = b"not xz"
        with patch.object(lzma, "open", side_effect=AssertionError) as decompress:
            self.reject()
            decompress.assert_not_called()

    def test_binding(self):
        for text in (self.record + "\n" + self.record, self.record.replace("26-3", "26-4"),
                     self.record.replace(M.POOL, "pool/other"), self.record.replace("Checksums-Sha256", "Other"),
                     self.record.replace(M.ORIG_SHA256, "1" * 64), self.record.replace(M.ORIG, "other.tar.gz")):
            self.index(text)
            path = self.work / "Sources.xz"
            path.write_bytes(self.data["Sources.xz"])
            with self.assertRaises(ValueError):
                M._source_index(path)

    def test_corrupt_source(self):
        self.data[M.ORIG] = b"x" * M.ORIG_SIZE
        self.reject()
        self.assertNotIn(M.CD + M.ISO, self.requests)

    def test_corrupt_iso(self):
        self.data[M.ISO] = b"bad"
        self.reject()

    def test_identity(self):
        with patch("os.geteuid", return_value=0):
            self.reject()
        self.work.chmod(0o755)
        self.reject()
        self.work.chmod(0o700)
        (self.work / "preexisting").touch()
        self.reject()
        self.assertFalse(self.requests)

    def test_download_error(self):
        def fail(*args):
            raise RuntimeError("secret")
        with self.assertRaisesRegex(ValueError, "^KVM material verification failed$"):
            M.prepare(self.work, fail)
        self.assertNotIn("secret", self.log.getvalue())


class PinTests(unittest.TestCase):
    def test_pilot(self):
        pilot = runpy.run_path(str(ROOT / "lib/mkosi_pilot.py"))
        self.assertEqual((M.ORIG, M.ORIG_SHA256), (pilot["SOURCE"], pilot["SOURCE_SHA256"]))
        self.assertEqual(M.COMMIT, pilot["COMMIT"])


class TagTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / ".tmp")))
        self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.enterContext(patch("subprocess.Popen", side_effect=AssertionError))
        self.run = self.enterContext(patch.object(M, "_run", side_effect=self.command))
        self.deb = b"synthetic keyring deb"
        self.index = lzma.compress((f"Package: debian-keyring\nArchitecture: all\nVersion: 2026.03.25\n"
                                    f"Filename: {M.KEYRING_DEB}\nSize: {len(self.deb)}\n"
                                    f"SHA256: {sha(self.deb)}\n\n").encode())
        self.release = ("Origin: Ubuntu\nSuite: resolute\nCodename: resolute\nVersion: 26.04\n"
                        f"SHA256:\n {sha(self.index)} {len(self.index)} {M.PACKAGES}\n")
        self.dsc = ("Source: mkosi\nVersion: 26-1\nChecksums-Sha256:\n"
                    f" {M.ORIG_SHA256} {M.ORIG_SIZE} {M.ORIG}\n")
        self.payload = f"object {M.COMMIT}\ntype commit\ntag v26\ntagger Test <a@example.invalid> 1 +0000\n\nv26\n"
        self.sig = "-----BEGIN PGP SIGNATURE-----\n\nfixture\n-----END PGP SIGNATURE-----"
        body = (self.payload + self.sig + "\n").encode()
        tag = hashlib.sha1(f"tag {len(body)}\0".encode() + body).hexdigest()
        self.enterContext(patch.multiple(M, PACKAGES_SIZE=len(self.index), PACKAGES_SHA256=sha(self.index),
                                         KEYRING_SIZE=len(self.deb), KEYRING_SHA256=sha(self.deb), TAG=tag))
        self.tag = {"sha": tag, "tag": "v26", "object": {"type": "commit", "sha": M.COMMIT},
                    "verification": {"verified": False, "payload": self.payload, "signature": self.sig}}
        self.status = valid(M.DEVELOPER).replace(M.DEVELOPER.encode(), M.SIGNING_KEY.encode(), 1)
        self.urls = []
        self.ring_name = "./usr/share/keyrings/debian-keyring.pgp"

    def fetch(self, url, path, limit):
        self.urls.append(url)
        data = {M.RESOLUTE + "InRelease": b"fixture", M.RESOLUTE + M.PACKAGES: self.index,
                M.UBUNTU + M.KEYRING_DEB: self.deb, M.TAG_URL: json.dumps(self.tag).encode(),
                M.DSC_URL: b"signed fixture"}[url]
        path.write_bytes(data)

    def command(self, work, program, *args):
        if program == "/usr/bin/dpkg-deb":
            self.assertEqual(args, ("--fsys-tarfile", work / "debian-keyring.deb"))
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w:") as archive:
                entry = tarfile.TarInfo(self.ring_name)
                entry.size = 4
                archive.addfile(entry, io.BytesIO(b"keys"))
                archive.addfile(tarfile.TarInfo("../../ignored"))
            return stream.getvalue()
        self.assertEqual(program, "/usr/bin/gpgv")
        if args[1] == M.ARCHIVE_KEYRING:
            (work / "Release").write_text(self.release)
            return valid(M.ARCHIVE_SIGNER)
        self.assertEqual(args[1].read_bytes(), b"keys")
        if "--output" in args:
            (work / "mkosi.dsc.txt").write_text(self.dsc)
        else:
            self.assertEqual(args[-1].read_bytes(), self.payload.encode())
            self.assertEqual(args[-2].read_bytes(), (self.sig + "\n").encode())
        return self.status

    def reject(self):
        with self.assertRaisesRegex(ValueError, "^KVM tag verification failed$"):
            M.verify_tag(self.work, self.fetch)

    def test_signed_chain(self):
        M.verify_tag(self.work, self.fetch)
        self.assertEqual(self.urls, [M.RESOLUTE + "InRelease", M.RESOLUTE + M.PACKAGES,
                                     M.UBUNTU + M.KEYRING_DEB, M.TAG_URL, M.DSC_URL])
        self.assertEqual(self.run.call_count, 4)

    def test_deb_changed(self):
        self.deb = b"x" * len(self.deb)
        self.reject()
        self.assertEqual(self.run.call_count, 1)

    def test_wrong_keyring(self):
        self.ring_name = "./usr/share/keyrings/debian-role-keys.gpg"
        self.reject()
        self.assertNotIn(M.TAG_URL, self.urls)

    def test_signing_subkey_required(self):
        self.status = valid(M.DEVELOPER)
        self.reject()
        self.assertNotIn(M.DSC_URL, self.urls)

    def test_wrong_primary(self):
        self.status = valid(M.SIGNING_KEY)
        self.reject()
        self.assertNotIn(M.DSC_URL, self.urls)

    def test_edited_payload(self):
        self.tag["verification"].update(verified=True, payload=self.payload + "changed\n")
        self.reject()
        self.assertEqual(self.run.call_count, 2)

    def test_edited_signature(self):
        self.tag["verification"]["signature"] = self.sig.replace("fixture", "other")
        self.reject()
        self.assertEqual(self.run.call_count, 2)

    def test_wrong_commit(self):
        self.tag["object"]["sha"] = "0" * 40
        self.reject()
        self.assertEqual(self.run.call_count, 2)

    def test_dsc_binding(self):
        self.dsc = self.dsc.replace(M.ORIG_SHA256, "0" * 64)
        self.reject()
        self.assertEqual(self.run.call_count, 4)
