import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
M = runpy.run_path(str(ROOT / "lib/noble_sources_release.py"))["main"].__globals__


class Response(io.BytesIO):
    def __init__(self, data, status=200, length=None):
        super().__init__(data)
        self.status = status
        self.length = length

    def getheader(self, name):
        return self.length if name == "Content-Length" else None


def record(source, version, stamp, scope="direct"):
    name = f"{source}_{version.split(':')[-1]}.dsc"
    prefix = source[:4] if source.startswith("lib") else source[0]
    component = "universe" if source == "unicode-cldr-core" else "main"
    folder = source + "_" + version.replace(":", "%3A")
    return dict(source=source, version=version, path=f"{scope}/{folder}/{name}",
                url=f"https://snapshot.ubuntu.com/ubuntu/{stamp}/pool/{component}/{prefix}/{source}/{name}",
                size=3, sha256=hashlib.sha256(b"abc").hexdigest())


class NobleReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="noble-release.")))
        self.cache = self.root / "cache"
        self.out = self.root / "out"
        self.records = [
            record("rustc", "1.73.0+dfsg0ubuntu1-0ubuntu1", "20240101T000000Z", "built-using"),
            record("unicode-cldr-core", "41-0.1", "20231101T000000Z", "built-using"),
            record("libdemo++" + "a" * 50, "1:2.3+dfsg~1", "20261224T000000Z"),
        ]
        self.metadata = (json.dumps(self.records, indent=2) + "\n").encode()
        for item in self.records:
            path = self.cache / item["path"]
            path.parent.mkdir(parents=True)
            path.write_bytes(b"abc")
        self.conn = Mock(side_effect=AssertionError("禁止真实联网"))
        self.enterContext(patch.dict(M, HTTPSConnection=self.conn,
                                     load=lambda: (self.metadata, self.records)))

    def cli(self, *args):
        with patch.object(sys, "argv", ["release", *map(str, args)]), patch("sys.stdout", io.StringIO()) as out:
            M["main"]()
            return out.getvalue()

    def pack(self):
        return M["fetch_and_pack"](self.out, self.cache, self.metadata, self.records)

    def verify(self):
        return M["verify_local"](self.out, self.metadata, self.records)

    def test_actual_inventory_matches_download_policy(self):
        metadata, records = runpy.run_path(str(ROOT / "lib/noble_sources.py"))["load"]()
        with patch.dict(M, load=lambda: (metadata, records)):
            self.assertIn("1096 件，1258930467 B", self.cli("audit"))
            self.assertEqual(len({M["target"](row) for row in records}), 1096)
        self.conn.assert_not_called()

    def test_cli_reproducible_long_names(self):
        report = self.cli("audit")
        self.assertIn(hashlib.sha256(self.metadata).hexdigest(), report)
        self.assertIn("3 件，9 B", report)
        self.assertEqual(list(self.root.iterdir()), [self.cache])
        result = self.cli("fetch-and-pack", "--output", self.out, "--cache", self.cache)
        self.assertEqual(result, self.cli("verify-local", "--directory", self.out))
        other = self.root / "other"
        for item in self.records:
            os.utime(self.cache / item["path"], (1234, 1234))
        self.assertEqual(result, self.cli("fetch-and-pack", "--output", other, "--cache", self.cache))
        for path in self.out.iterdir():
            self.assertEqual(path.read_bytes(), (other / path.name).read_bytes())
        with tarfile.open(self.out / M["ARCHIVE"]) as archive:
            self.assertEqual(archive.getnames(), [r["path"] for r in self.records] +
                             ["inventory.json", "SHA256SUMS"])
            self.assertEqual(archive.extractfile("inventory.json").read(), self.metadata)
            self.assertEqual(archive.extractfile("SHA256SUMS").read(), "".join(
                f"{r['sha256']}  {r['path']}\n" for r in self.records).encode())
            self.assertTrue(all((m.mode, m.uid, m.gid, m.mtime) == (0o644, 0, 0, 0)
                                for m in archive.getmembers()))
        self.conn.assert_not_called()

    def test_reject_unapproved_targets_before_network(self):
        item = self.records[0]
        url = item["url"]
        for bad in (url + "?", url + "#", url + "\n", url.replace("https:", "http:"),
                    url.replace("//", "//user:pwd@"), url.replace(".com", ".com.evil"),
                    url.replace(".com", ".com:443"), url.replace("/pool/", "/pool/../pool/"),
                    url.replace("main/", "main%2F"), url.replace("/r/", "/x/"), url.replace("main", "universe"),
                    url.replace("20240101", "20261224"), url.replace("rustc_", "other_")):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                M["download"]({**item, "url": bad}, self.out)
        for change in (dict(path="../a/b"), dict(path=item["path"].replace("rustc_", "../")),
                       dict(size=True), dict(size=-1), dict(sha256="z" * 64),
                       dict(version="1.0"), dict(source="..")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                M["validate"]([{**item, **change}])
        for rows in ([], [item, item], self.records[::-1]):
            with self.assertRaises(ValueError):
                M["validate"](rows)
        self.conn.assert_not_called()

    def test_epoch_only_in_archive_folder(self):
        item = self.records[-1]
        self.assertIn("_1%3A2.3+dfsg~1/", item["path"])
        for replacement in (":", "%3a", "%253A"):
            with self.assertRaises(ValueError):
                M["target"]({**item, "path": item["path"].replace("%3A", replacement)})
        with self.assertRaises(ValueError):
            M["target"]({**item, "path": item["path"].replace("1%3A", "")})
        conn = Mock()
        conn.return_value.getresponse.return_value = Response(b"abc")
        with patch.dict(M, HTTPSConnection=conn):
            M["download"](item, self.out)
        source = item["source"]
        self.assertEqual(conn.return_value.request.call_args.args, (
            "GET", f"/ubuntu/20261224T000000Z/pool/main/libd/{source}/{source}_2.3+dfsg~1.dsc"))

    def test_http(self):
        conn = Mock()
        item = self.records[0]
        with patch.dict(M, HTTPSConnection=conn, time=Mock()):
            for response in (Response(b"abc", 302), Response(b"abc", 206),
                             Response(b"abc", length="4"), Response(b"abcd"), Response(b"xyz")):
                conn.return_value.getresponse.return_value = response
                with self.assertRaises(ValueError):
                    M["fetch_and_pack"](self.out, None, self.metadata, [item])
                self.assertEqual(list(self.root.iterdir()), [self.cache])
            conn.return_value.getresponse.side_effect = [Response(b"a"), Response(b"abc", length="3")]
            M["download"](item, self.out)
            self.assertEqual(self.out.read_bytes(), b"abc")
            conn.assert_called_with("snapshot.ubuntu.com", timeout=90)
            conn.return_value.request.assert_called_with(
                "GET", item["url"].split(".com")[1], headers={"User-Agent": "wsl-agent-image/noble-sources"})

    def test_cache_and_output_safety(self):
        path = self.cache / self.records[0]["path"]
        for data in (b"ab", b"abcd", b"xyz"):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                self.pack()
            self.assertEqual(path.read_bytes(), data)
            self.assertFalse(self.out.exists())
        path.write_bytes(b"abc")
        link = self.root / "other"
        link.hardlink_to(path)
        with self.assertRaises(ValueError):
            self.pack()
        path.unlink()
        path.symlink_to(link)
        with self.assertRaises(ValueError):
            self.pack()
        path.unlink()
        link.rename(path)
        real = path.parent.rename(self.root / "real")
        path.parent.symlink_to(real)
        with self.assertRaises(ValueError):
            self.pack()
        path.parent.unlink()
        real.rename(path.parent)
        self.out.symlink_to(self.root / "missing")
        with self.assertRaises(ValueError):
            self.pack()
        self.out.unlink()
        self.out.mkdir()
        with self.assertRaises(ValueError):
            self.pack()
        with self.assertRaises(FileExistsError):
            M["publish"](self.cache, self.out)
        self.out = self.cache / "out"
        self.cache.chmod(0o700)
        with self.assertRaisesRegex(ValueError, "输出不得写入只读库存"):
            self.pack()
        self.conn.assert_not_called()

    def test_private_output_parent(self):
        parent = self.root / "shared"
        parent.mkdir()
        parent.chmod(0o775)
        self.out = parent / "out"
        with self.assertRaisesRegex(ValueError, "私有目录"):
            self.pack()
        parent.chmod(0o700)
        with patch.object(os, "geteuid", return_value=os.geteuid() + 1), self.assertRaisesRegex(ValueError, "自有"):
            self.pack()
        self.assertEqual(list(parent.iterdir()), [])
        self.pack()
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)

    def test_replacement_at_open(self):
        path = self.cache / self.records[0]["path"]
        original = self.root / "original"
        real_open = os.open

        def replace(name, flags, *args, **kwargs):
            if name == path.name:
                self.assertIsNotNone(kwargs.get("dir_fd"))
                self.assertTrue(flags & os.O_NOFOLLOW)
                self.assertTrue(flags & os.O_NONBLOCK)
                path.rename(original)
                substitute(path)
            return real_open(name, flags, *args, **kwargs)

        for substitute in (os.mkfifo, lambda p: p.symlink_to(original), lambda p: p.hardlink_to(original),
                           lambda p: p.write_bytes(b"abcd")):
            with self.subTest(kind=substitute), patch.object(os, "open", replace), self.assertRaises(ValueError):
                self.pack()
            self.assertFalse(self.out.exists())
            path.unlink()
            original.rename(path)
        self.conn.assert_not_called()

    def test_replaced_directory_is_not_followed(self):
        folder = (self.cache / self.records[0]["path"]).parent
        real_open = os.open

        def replace(name, flags, *args, **kwargs):
            if name == folder.name:
                self.assertIsNotNone(kwargs.get("dir_fd"))
                self.assertTrue(flags & os.O_DIRECTORY)
                self.assertTrue(flags & os.O_NOFOLLOW)
                moved = folder.rename(self.root / "moved")
                folder.symlink_to(moved)
            return real_open(name, flags, *args, **kwargs)

        with patch.object(os, "open", replace), self.assertRaises(ValueError):
            self.pack()
        self.assertTrue(folder.is_symlink())
        self.assertFalse(self.out.exists())

    def test_strict_readback_even_with_recomputed_external_hash(self):
        self.pack()
        path = self.out / M["ARCHIVE"]
        original = path.read_bytes()
        with tarfile.open(path) as archive:
            first, second, long, metadata, sums = archive.getmembers()
        reordered = (original[second.offset:long.offset] + original[:second.offset] + original[long.offset:])
        changed_mode = tarfile.TarInfo(first.name)
        changed_mode.mode = 0o600
        changed_mode.size = first.size
        for data in (reordered, changed_mode.tobuf() + original[512:], original[:-1],
                     original + bytes(512), original[:-1] + b"x"):
            self.reject(path, data)
        for offset in (first.offset_data, first.offset_data + first.size, long.offset + 512,
                       metadata.offset_data, sums.offset_data):
            data = bytearray(original)
            data[offset] ^= 1
            self.reject(path, data)

    def reject(self, path, data):
        path.write_bytes(data)
        (self.out / "SHA256SUMS").write_bytes(M["checksums"](self.metadata, hashlib.sha256(data).hexdigest()))
        with self.assertRaises(ValueError):
            self.verify()

    def test_external_attachments(self):
        self.pack()
        for name in ("inventory.json", "SHA256SUMS"):
            path = self.out / name
            data = path.read_bytes()
            path.write_bytes(b"x" + data[1:])
            with self.assertRaises(ValueError):
                self.verify()
            path.write_bytes(data)
        (self.out / "extra").touch()
        with self.assertRaises(ValueError):
            self.verify()
