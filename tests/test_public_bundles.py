"""合成 Git 对象；用本地写对象替代唯一允许联网的 fetch。"""

import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("public_bundles", ROOT / "lib/public_bundles.py")
B = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(B)
URL = next(iter(B.SOURCES.values()))


def oid(kind, data):
    return hashlib.sha1(f"{kind} {len(data)}\0".encode() + data).digest()


def entry(kind, data, prefix=b""):
    size = len(data)
    header = bytearray([kind << 4 | (size & 15)])
    size >>= 4
    while size:
        header[-1] |= 128
        header.append(size & 127)
        size >>= 7
    return bytes(header) + prefix + zlib.compress(data)


TREE = (b"100644 a\0" + oid("blob", b"abc") + b"100644 b\0" + oid("blob", b"abcd"))
COMMIT = (b"tree " + oid("tree", TREE).hex().encode() + b"\nauthor A <a@example.org> 1234567890 +0000\n"
          b"committer A <a@example.org> 1234567890 +0000\n\nfixture\n")
PIN = oid("commit", COMMIT).hex()
BASE = entry(3, b"abc")
DISTANCE = bytes([len(BASE)])
DELTA = entry(6, b"\3\4\x90\3\1d", DISTANCE)
ITEMS = [BASE, DELTA, entry(2, TREE), entry(1, COMMIT)]


def bundle(items=ITEMS, count=None, tail=b"", version=2):
    header = f"# v2 git bundle\n{PIN} refs/heads/image-pin\n\n".encode()
    count = len(items) if count is None else count
    pack = b"PACK" + version.to_bytes(4, "big") + count.to_bytes(4, "big") + b"".join(items) + tail
    return header + pack + hashlib.sha1(pack).digest()


class PublicBundles(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(B.SOURCES, {PIN: URL}))

    def scratch(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        return tempfile.TemporaryDirectory(dir=tmp, prefix="public-bundles.")

    def test_memory_only(self):
        with patch("subprocess.Popen", side_effect=AssertionError), patch("builtins.open", side_effect=AssertionError), \
                patch("os.open", side_effect=AssertionError), patch("socket.socket", side_effect=AssertionError):
            B.verify(bundle(), PIN)
            B.verify(bundle([BASE, entry(3, b"abcd"), *ITEMS[2:]]), PIN)

    def test_header_and_pack(self):
        data = bundle()
        for bad in (data.replace(b"image-pin", b"other"), data.replace(b"v2", b"v3"),
                    data.replace(b"\n\n", b"\n" + PIN.encode() + b" refs/heads/extra\n\n"),
                    data.replace(b"bundle\n", b"bundle\n-" + PIN.encode() + b" needed\n"),
                    data[:-1], data[:-1] + bytes([data[-1] ^ 1]), bundle(version=3),
                    bundle(count=3), bundle(count=5), bundle(tail=b"x"), bundle([b"\x31not-zlib"]),
                    bundle([b"\x32" + zlib.compress(b"abc")])):
            with self.assertRaises(ValueError):
                B.verify(bad, PIN)
        commit = next(iter(B.SOURCES))
        with self.assertRaises(ValueError):
            B.verify(data.replace(PIN.encode(), commit.encode()), commit)

    def test_closure_and_delta(self):
        for items in (ITEMS[:-1], ITEMS[:2] + ITEMS[3:], ITEMS[:1] + ITEMS[2:],
                      ITEMS + [BASE], ITEMS + [entry(3, b"extra")],
                      [BASE, entry(6, b"\3\4\x90\4", DISTANCE), *ITEMS[2:]],
                      [BASE, entry(6, b"\3\4\4abcd", b"\1"), *ITEMS[2:]],
                      [BASE, entry(6, b"\3\4\4abce", DISTANCE), *ITEMS[2:]]):
            with self.assertRaises(ValueError):
                B.verify(bundle(items), PIN)

    def test_fetch_offline(self):
        git = B.GIT["_git"]
        calls = []

        def offline(repo, *args):
            calls.append(args[0])
            if args[0] != "fetch":
                return git(repo, *args)
            self.assertEqual(args[-2:], (URL, f"{PIN}:{B.PIN}"))
            for kind, data in (("blob", b"abc"), ("blob", b"abcd"), ("tree", TREE), ("commit", COMMIT)):
                git(repo, "hash-object", "-w", "-t", kind, "--stdin", data=data)
            return git(repo, "update-ref", B.PIN, PIN)

        with self.scratch() as tmp, patch.dict(B.GIT, _git=offline):
            B.verify(B.fetch(URL, PIN, Path(tmp)), PIN)
        self.assertIn("fsck", calls)
        self.assertIn("bundle", calls)

    def test_isolation_and_redaction(self):
        with self.scratch() as tmp, \
                patch.dict(os.environ, HTTPS_PROXY="secret", NETRC="secret", GIT_ASKPASS="secret"), \
                patch("subprocess.Popen", side_effect=OSError("secret")) as popen:
            work = Path(tmp)
            for url, commit in ((URL + "/other", PIN), (URL, "0" * 40), (URL, list(B.SOURCES)[1])):
                with self.assertRaises(ValueError):
                    B.fetch(url, commit, work)
            self.assertFalse(any(work.iterdir()))
            popen.assert_not_called()
            with self.assertRaisesRegex(ValueError, "^Git bundle 获取失败$"):
                B.fetch(URL, PIN, work)
            self.assertNotIn("secret", repr(popen.call_args))
            self.assertEqual(popen.call_args.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")
            with self.assertRaises(OSError):
                B.GIT["_git"](work / "source.git", "fetch", URL, PIN)
            cmd = popen.call_args.args[0]
            env = popen.call_args.kwargs["env"]
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"], "https")
            self.assertEqual(env["HOME"], tmp)
            self.assertEqual(env["GIT_CONFIG_GLOBAL"], "/dev/null")
            self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertIn("http.followRedirects=false", cmd)
            self.assertIn("credential.helper=", cmd)
            self.assertNotIn("secret", repr(popen.call_args))
