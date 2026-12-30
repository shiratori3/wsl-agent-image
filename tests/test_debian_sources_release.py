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
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
M = runpy.run_path(str(ROOT / "lib/debian_sources_release.py"))["main"].__globals__


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Response(io.BytesIO):
    def __init__(self, data=b"", status=200, location=None):
        super().__init__(data)
        self.status = status
        self.getheader = lambda name: location


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="source-release.")))
        self.conn = Mock(side_effect=AssertionError("禁止真实联网"))
        self.enterContext(patch.dict(M, HTTPSConnection=self.conn))

    def test_pins(self):
        records, meta = M["load"]()
        self.assertEqual(len(records), 559)
        self.assertEqual(sum(r["size"] for r in records), 620975504)
        self.assertEqual(sha(meta["inventory.json"]), "6104873621f0fcacb4b9f2fcbae970950c60a288133a47eafd27aa442f11e967")
        self.assertEqual(sha(meta["SHA256SUMS"]), "168185be4d2270ff44cbc9ab171c232489e6003d632ed2d9d7152e68026a76e0")
        self.assertEqual(M["SIZE"], 621578240)
        self.assertEqual(M["DIGEST"], "e3eccf229735510abb2db6c0393d4e4c34ae190e34c5a62a86960370871c7c3b")

    @unittest.skipUnless(os.environ.get("DEBIAN_SOURCE_CACHE"), "需显式指定 Debian 源码库存")
    def test_full_inventory_offline(self):
        records, metadata = M["load"]()
        out = self.root / "sources"
        M["fetch_and_pack"](out, Path(os.environ["DEBIAN_SOURCE_CACHE"]), records, metadata)
        approved = runpy.run_path(str(ROOT / "lib/debian_sources_publish.py"))["ASSETS"]
        self.assertEqual(approved, M["attachments"](metadata))
        for name, (size, digest) in approved.items():
            self.assertEqual((out / name).stat().st_size, size)
            with (out / name).open("rb") as stream:
                self.assertEqual(hashlib.file_digest(stream, "sha256").hexdigest(), digest)
        self.conn.assert_not_called()

    def test_bindings_and_groups(self):
        manifest = self.root / "plan"
        obj = json.loads(M["MANIFEST"].read_bytes())
        with patch.dict(M, MANIFEST=manifest):
            for key in ("system_lock_sha256", "archive", "inventory_sha256", "revision"):
                manifest.write_text(json.dumps({**obj, key: "wrong"}))
                with self.subTest(key=key), self.assertRaises(ValueError):
                    M["load"]()
            manifest.write_text('{"files": [], "files": []}')
            with self.assertRaisesRegex(ValueError, "重复"):
                M["load"]()
        (self.root / "lib").mkdir()
        (self.root / "lib/system.lock").write_text("changed")
        with patch.dict(M, ROOT=self.root), self.assertRaisesRegex(ValueError, "系统锁"):
            M["load"]()
        audit = json.loads((M["AUDIT"] / "debian-core-sources.json").read_bytes())
        for row in audit["debian"]:
            if "Built-Using" in row.get("referenced_by", {}):
                del row["referenced_by"]["Built-Using"]
                break
        with self.assertRaises(ValueError):
            M["groups"](audit)

    def test_paths_objects_order_and_counts(self):
        obj = json.loads(M["MANIFEST"].read_bytes())
        expected = M["groups"](json.loads((M["AUDIT"] / "debian-core-sources.json").read_bytes()))
        first, *rest = obj["files"]
        for change in (dict(path="/tmp/demo"), dict(path="direct/acl_2.3.2-2/.."),
                       dict(path="direct/acl_2.3.2-2/acl_\\evil"), dict(path="direct/acl_2.3.2-2/acl_%2F"),
                       dict(path=first["path"].replace("direct", "built-using")),
                       dict(path=rest[0]["path"]), dict(size=True), dict(size=-1),
                       dict(snapshot_sha1="../"), dict(snapshot_sha1="0" * 40),
                       dict(sha256="0" * 64), dict(url="https://example.org")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                M["validate"]({**obj, "files": [{**first, **change}, *rest]}, expected)
        for records in (rest, obj["files"][::-1], [r for r in obj["files"] if not r["path"].endswith(".dsc")]):
            with self.assertRaises(ValueError):
                M["validate"]({**obj, "files": records}, expected)

    def fixture(self):
        data = b"abc"
        folder = self.root / "cache/demo_1:2"
        folder.mkdir(parents=True)
        path = folder / "demo_2.dsc"
        path.write_bytes(data)
        record = dict(path="direct/demo_1%3A2/demo_2.dsc", size=3, sha256=sha(data),
                      snapshot_sha1=hashlib.sha1(data, usedforsecurity=False).hexdigest())
        return path, [record]

    def test_cache_closed_world(self):
        path, records = self.fixture()
        cached = M["cached"]
        self.assertEqual(cached(self.root, records), [path])
        for data in (b"bad", b"ab", b"abcd"):
            path.write_bytes(data)
            with self.assertRaises(ValueError):
                cached(self.root, records)
        path.write_bytes(b"abc")
        with self.assertRaises(ValueError):
            cached(self.root, [{**records[0], "snapshot_sha1": "0" * 40}])
        for extra in (path.parent / "extra", path.parent.parent / "extra"):
            extra.touch()
            with self.assertRaises(ValueError):
                cached(self.root, records)
            extra.unlink()
        target = path.rename(self.root / "other")
        with self.assertRaises(ValueError):
            cached(self.root, records)
        path.symlink_to(target)
        with self.assertRaises(ValueError):
            cached(self.root, records)
        path.unlink()
        path.hardlink_to(target)
        with self.assertRaises(ValueError):
            cached(self.root, records)
        target.unlink()
        folder = path.parent
        folder.symlink_to(folder.rename(self.root / "other"))
        with self.assertRaises(ValueError):
            cached(self.root, records)

    def test_reproducibility_and_verification(self):
        path, records = self.fixture()
        meta = {"inventory.json": b"{}\n", "SHA256SUMS": b"external\n"}
        archive = self.root / "reference.tar"
        M["pack"](archive, [path], records, meta)
        with tarfile.open(archive) as tar:
            self.assertEqual(tar.getnames(), [records[0]["path"], *meta])
            for item in tar:
                self.assertEqual((item.mode, item.uid, item.gid, item.mtime), (0o644, 0, 0, 0))
            self.assertEqual(tar.extractfile("SHA256SUMS").read(),
                             f"{sha(b'abc')}  {records[0]['path']}\n".encode())
        out = self.root / "out"
        build = M["fetch_and_pack"]
        with self.assertRaises(ValueError):
            build(out, self.root, records, meta)
        self.assertFalse(out.exists())
        self.assertFalse(list(self.root.glob(".sources-*")))
        with patch.dict(M, SIZE=archive.stat().st_size, DIGEST=sha(archive.read_bytes())):
            build(out, self.root, records, meta)
            self.responses(Response(b"abc"))
            online = self.root / "from-snapshot"
            build(online, None, records, meta)
            for original in out.iterdir():
                self.assertEqual((online / original.name).read_bytes(), original.read_bytes())
            with self.assertRaises(ValueError):
                build(out, self.root, records, meta)
            self.assertEqual((out / M["ARCHIVE"]).read_bytes(), archive.read_bytes())
            for p in list(out.iterdir()):
                data = p.read_bytes()
                p.write_bytes(b"!" + data[1:])
                with self.assertRaises(ValueError):
                    M["verify_local"](out, meta, records)
                p.unlink()
                with self.assertRaises(ValueError):
                    M["verify_local"](out, meta, records)
                p.write_bytes(data)
            (out / "extra").touch()
            with self.assertRaises(ValueError):
                M["verify_local"](out, meta, records)

    def test_build_rejects_bad_members_even_with_matching_archive_digest(self):
        _, records = self.fixture()
        meta = {"inventory.json": b"{}\n", "SHA256SUMS": b"external\n"}
        name = records[0]["path"]
        original = (name, b"abc", tarfile.REGTYPE)
        inventory = ("inventory.json", meta["inventory.json"], tarfile.REGTYPE)
        sums = ("SHA256SUMS", f"{sha(b'abc')}  {name}\n".encode(), tarfile.REGTYPE)
        cases = {
            "路径": [("../demo", b"abc", tarfile.REGTYPE), inventory, sums],
            "顺序": [inventory, original, sums],
            "链接": [(name, b"abc", tarfile.SYMTYPE), inventory, sums],
            "大小": [(name, b"abcd", tarfile.REGTYPE), inventory, sums],
            "摘要": [(name, b"bad", tarfile.REGTYPE), inventory, sums],
            "内嵌清单": [original, ("inventory.json", b"[]\n", tarfile.REGTYPE), sums],
            "内嵌摘要": [original, inventory, ("SHA256SUMS", b"!" + sums[1][1:], tarfile.REGTYPE)],
            "缺失": [original, inventory],
            "多余": [original, inventory, sums, original],
        }
        out = self.root / "out"
        for reason, members in cases.items():
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                for path, data, kind in members:
                    info = tarfile.TarInfo(path)
                    info.type, info.size = kind, len(data)
                    tar.addfile(info, io.BytesIO(data))
            forged = buf.getvalue()
            with self.subTest(reason=reason), patch.dict(
                    M, SIZE=len(forged), DIGEST=sha(forged), pack=lambda p, *_: p.write_bytes(forged)):
                with self.assertRaisesRegex(ValueError, "归档"):
                    M["fetch_and_pack"](out, self.root, records, meta)
                self.assertFalse(out.exists())

    def responses(self, *items):
        self.conn.side_effect = None
        self.conn.return_value.getresponse.side_effect = items

    def test_snapshot_retry_and_limits(self):
        path, records = self.fixture()
        key = records[0]["snapshot_sha1"]
        self.responses(Response(b"ab"), Response(status=429), Response(status=503), Response(b"abc"))
        with patch("time.sleep") as sleep:
            M["download"]("demo", 3, sha(b"abc"), path, key)
            self.assertEqual(path.read_bytes(), b"abc")
            self.assertEqual(sleep.call_args_list, [call(1), call(2), call(4)])
            self.responses(*[Response(status=503) for _ in range(4)])
            with self.assertRaises(ValueError):
                M["download"]("demo", 3, sha(b"abc"), path, key)
            self.assertEqual(sleep.call_args_list[-3:], [call(1), call(2), call(4)])
            sleep.reset_mock()
            for response in (Response(status=404), Response(b"abcd"), Response(b"bad")):
                self.responses(response)
                with self.assertRaises(ValueError):
                    M["download"]("demo", 3, sha(b"abc"), path, key)
            sleep.assert_not_called()
        self.conn.assert_called_with("snapshot.debian.org", timeout=90)
        self.assertEqual(self.conn.return_value.request.call_args.args, ("GET", "/file/" + key))
        self.responses(Response(status=302, location="https://snapshot.debian.org/file/" + key))
        with self.assertRaises(ValueError):
            M["download"]("demo", 3, sha(b"abc"), path, key)

    def test_public_download_restricts_redirects(self):
        host = "release-assets.githubusercontent.com"
        url = f"https://{host}/github-production-release-asset/123/abc-def?token=temporary"
        for bad in (None, url.replace("https:", "http:"), url.replace(host, host + ".evil"),
                    url.replace(host, "user@" + host), url.replace(host, host + ":443"),
                    url + "#fragment", url.replace("123", ".."), url + "\n", "//" + host):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                M["asset"](bad)
        self.responses(Response(status=302, location=url), Response(b"abc"))
        M["download"]("inventory.json", 3, sha(b"abc"))
        self.assertEqual(self.conn.call_args_list, [call("github.com", timeout=90), call(host, timeout=90)])
        first, second = self.conn.return_value.request.call_args_list
        self.assertEqual(first.args, ("GET", M["RELEASE"] + "inventory.json"))
        self.assertEqual(second.args, ("GET", url.split(host)[1]))
        for request in (first, second):
            self.assertEqual(set(request.kwargs["headers"]), {"User-Agent"})
        data = b"x" * ((1 << 20) + 1)
        self.responses(Response(status=404), Response(status=302, location=url), Response(data))
        with patch("time.sleep") as sleep:
            M["download"](M["ARCHIVE"], len(data), sha(data))
            sleep.assert_called_once_with(1)
        self.responses(Response(status=302, location=url), Response(status=302, location=url))
        with self.assertRaises(ValueError):
            M["download"]("inventory.json", 3, sha(b"abc"))

    def test_verify_release_checks_all_three(self):
        with patch.dict(M, download=Mock()), patch.object(sys, "argv", ["tool", "verify-release"]), \
                patch("sys.stdout", io.StringIO()):
            M["main"]()
            self.assertEqual(M["download"].call_args_list,
                             [call(name, *spec) for name, spec in M["attachments"](M["load"]()[1]).items()])
