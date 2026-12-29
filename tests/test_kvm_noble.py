"""离线合成 Noble 选材、取证及签名绑定测试，不访问实际缓存。"""

import gzip
import hashlib
import io
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
K = runpy.run_path(str(ROOT / "lib/kvm_noble.py"))
GLOBALS = K["verify"].__globals__


class NobleTests(unittest.TestCase):
    def work(self):
        root = ROOT / ".tmp"
        root.mkdir(exist_ok=True)
        temp = tempfile.TemporaryDirectory(prefix="test-kvm-noble-", dir=root)
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_inventory(self):
        inputs = K["inventory"]()
        self.assertEqual(len(inputs), 218)
        self.assertEqual(inputs[K["BASE"]], K["TARGETS"]["NOBLE_SHA256"])
        self.assertEqual(inputs["system/docker.asc"], K["SPEC"]["docker_key"])
        for tool in K["TOOLS"]["LOCK"].values():
            self.assertEqual(inputs["tools/" + tool.filename], tool.archive_sha)
        self.assertEqual({path: digest for path, digest in inputs.items() if path.endswith(".deb")},
                         {f"system/{digest}.deb": digest for *_, digest, url in K["_rows"]() if digest != "-"})

    def wsl(self, *types):
        payload = io.BytesIO()
        with tarfile.open(fileobj=payload, mode="w:gz") as archive:
            for i, kind in enumerate(types):
                member = tarfile.TarInfo(("./" if i else "") + K["KEYRING"])
                member.type = kind
                member.size = 4 if member.isfile() else 0
                archive.addfile(member, io.BytesIO(b"ring"))
        return payload.getvalue()

    def test_unique_pinned_ring(self):
        path = self.work() / K["BASE"]
        path.write_bytes(self.wsl(tarfile.REGTYPE))
        with self.assertRaises(ValueError):
            K["_archive_ring"](path)
        with patch.dict(GLOBALS, ARCHIVE_SHA=hashlib.sha256(b"ring").hexdigest()):
            for types in ((), (tarfile.REGTYPE,) * 2, (tarfile.SYMTYPE,), (tarfile.LNKTYPE,)):
                path.write_bytes(self.wsl(*types))
                with self.assertRaises(ValueError):
                    K["_archive_ring"](path)

    def test_fetch_scope(self):
        cache = self.work()
        sources = K["_sources"]()
        data = b"header\n\nZ3Bn\n=crc\nfooter\n"
        digest = hashlib.sha256(data).hexdigest()
        wsl = self.wsl(tarfile.REGTYPE)
        urls = {}

        def fetch(url, dest, limit):
            self.assertTrue(url.startswith("https://"))
            with dest.open("xb") as stream:
                stream.write(wsl if dest.name == K["BASE"] else data)
            if dest.is_relative_to(cache):
                urls[dest.relative_to(cache).as_posix()] = url, limit

        verify = Mock()
        synthetic = {name: (digest, url) for name, (_, url) in sources.items()}
        indexes = [(site, suite, digest, docker, names) for site, suite, _, docker, names in K["_indexes"]()]
        with patch.dict(GLOBALS, _sources=lambda: synthetic, verify=verify, _indexes=lambda: indexes,
                        SUMS=dict.fromkeys(K["SUMS"], digest), ARCHIVE_SHA=hashlib.sha256(b"ring").hexdigest(),
                        DOCKER_SHA=hashlib.sha256(b"gpg").hexdigest()):
            cache.chmod(0o755)
            with self.assertRaises(ValueError):
                K["locked_inputs"](cache, fetch)
            self.assertFalse(urls)
            cache.chmod(0o700)
            with patch.dict(GLOBALS, _archive_ring=Mock(side_effect=AssertionError)):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    K["locked_inputs"](self.work(), fetch)
            synthetic[K["BASE"]] = hashlib.sha256(wsl).hexdigest(), sources[K["BASE"]][1]
            K["locked_inputs"](cache, fetch)
            verify.assert_not_called()
            with self.assertRaises(ValueError):
                K["locked_inputs"](cache, fetch)
        self.assertEqual((cache / "metadata/docker.gpg").read_bytes(), b"gpg")
        self.assertEqual((cache / "metadata/archive.gpg").read_bytes(), b"ring")
        self.assertEqual(len(urls), 218 + 2 + 4 + 7)
        self.assertGreaterEqual(urls[K["BASE"]][1], 388975696)
        for path, (_, url) in sources.items():
            self.assertEqual(urls[path][0], url)
        self.assertIn(("https://download.docker.com/linux/ubuntu/dists/noble/InRelease", 2 << 20),
                      urls.values())

    def test_signer(self):
        primary, subkey = K["DOCKER"], K["DOCKER_SUBKEY"]
        status = f"[GNUPG:] VALIDSIG {subkey} date 1 0 4 0 1 10 01 {primary}\n".encode()
        result = subprocess.CompletedProcess([], 0, b"signed\n", status)
        with patch.object(subprocess, "run", return_value=result):
            self.assertEqual(K["_signed"]("ring", primary, "release"), ["signed"])
            for bad in (b"", status * 2, status.replace(subkey.encode(), primary.encode()),
                        status.replace(primary.encode(), subkey.encode()), status.replace(b" 10 ", b" 2 "),
                        status + b"[GNUPG:] REVKEYSIG revoked\n"):
                result.stderr = bad
                with self.assertRaises(ValueError):
                    K["_signed"]("ring", primary, "release")

    def test_rolling_docker_requires_signed_exact_package(self):
        meta = self.work()
        (meta / "lists").mkdir()
        site = K["NOBLE"]["DOCKER"]
        name = "stable/binary-amd64/Packages.gz"
        spec = site, "noble", "old-pin", True, [name]
        release = K["_index_path"](meta, site, "noble", "InRelease")
        release.write_bytes(b"new-release")
        index = K["_index_path"](meta, site, "noble", name)
        digest = "a" * 64
        row = ["docker-ce", "1", "amd64", "manual", digest, f"https://{site}/pool/test.deb"]
        payload = gzip.compress(("Package: docker-ce\nArchitecture: amd64\nVersion: 1\n"
                                 f"Filename: pool/test.deb\nSHA256: {digest}\n").encode())
        index.write_bytes(payload)
        lines = ["Origin: Docker", "Suite: noble", "SHA256:",
                 f" {hashlib.sha256(payload).hexdigest()} {len(payload)} {name}"]
        signed = Mock(return_value=lines)
        with patch.dict(GLOBALS, _indexes=lambda: [spec], _signed=signed):
            check = K["_packages"]
            check(meta, "archive", "docker", [row])
            signed.assert_called_once_with("docker", K["DOCKER"], release)
            for field in (0, 1, 2, 4, 5):
                wrong = row.copy()
                wrong[field] += "x"
                with self.assertRaisesRegex(ValueError, "未覆盖"):
                    check(meta, "archive", "docker", [wrong])
            for i, bad in ((0, "Origin: Ubuntu"), (1, "Suite: jammy"), (2, "SHA512:"), (3, lines[3] + "x")):
                signed.return_value = lines[:i] + [bad] + lines[i + 1:]
                with self.assertRaises(ValueError):
                    check(meta, "archive", "docker", [row])
            signed.return_value = lines
            index.write_bytes(payload + b"\0")
            with self.assertRaises(ValueError):
                check(meta, "archive", "docker", [row])

    def test_detached_sum_binding(self):
        cache = self.work()
        meta = cache / "metadata"
        meta.mkdir()
        for name in ("archive.gpg", "docker.gpg", "SHA256SUMS.gpg"):
            (meta / name).write_bytes(b"test")
        digest = hashlib.sha256(b"test").hexdigest()
        signed = Mock()
        sums = meta / "SHA256SUMS"
        line = f"{K['TARGETS']['NOBLE_SHA256']} *{K['BASE']}\n"
        pins = {"SHA256SUMS.gpg": digest}
        with patch.dict(GLOBALS, ARCHIVE_SHA=digest, DOCKER_SHA=digest, _signed=signed, SUMS=pins):
            sums.write_text(line)
            pins["SHA256SUMS"] = digest
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                K["verify"](cache)
            signed.assert_not_called()
            for wrong in (line + line, line.replace("*", " "), "f" * 64 + line[64:]):
                sums.write_text(wrong)
                pins["SHA256SUMS"] = hashlib.sha256(sums.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    K["verify"](cache)
                signed.assert_called_with(meta / "archive.gpg", K["CD"], meta / "SHA256SUMS.gpg", sums)
