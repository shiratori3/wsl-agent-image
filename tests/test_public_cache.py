"""公开缓存的文件描述符、发布和匿名 HTTPS 边界；不访问真实网络或现有缓存。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from email.message import Message
import errno
import hashlib
import http.client
from io import BytesIO, StringIO
import os
from pathlib import Path
import runpy
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / "lib/public_cache.py"))
Cache = MODULE["Cache"]
DATA = b"public"
D256 = hashlib.sha256(DATA).hexdigest()
D512 = hashlib.sha512(DATA).hexdigest()
GIT = "apps/" + "a" * 40 + ".bundle"
NPM = f"apps/npm/_cacache/content-v2/sha512/{D512[:2]}/{D512[2:4]}/{D512[4:]}"
REGISTRY = "https://registry.npmjs.org/@scope/pkg/-/pkg-1.0.0.tgz"
GITHUB = "https://github.com/user/repo/releases/download/v1/pkg"


class Response(BytesIO):
    def __init__(self, data=DATA, status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key] = value

    def getheader(self, key):
        return self.headers.get(key)


class PublicCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="public-cache.")))
        self.root = self.work / "cache"
        self.root.mkdir(mode=0o700)
        self.connect = self.enterContext(patch("http.client.HTTPSConnection"))
        self.sleep = self.enterContext(patch("time.sleep"))
        self.responses = []
        self.requests = []

        def connect(host, *, timeout, context):
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertGreater(timeout, 0)
            conn = Mock()
            conn.request.side_effect = lambda method, target, headers: self.requests.append(
                (host, method, target, headers))
            conn.getresponse.side_effect = lambda: self.responses.pop(0)
            return conn

        self.connect.side_effect = connect

    def test_root_and_locks(self):
        for path in (self.work / "missing", self.root / ".." / "cache"):
            with self.assertRaises((OSError, ValueError)), Cache(path, False):
                pass
        self.assertFalse((self.work / "missing").exists())
        (self.work / "link").symlink_to(self.work)
        with self.assertRaises(OSError), Cache(self.work / "link/cache", True):
            pass
        for mode in (0o770, 0o707, 0o2700):
            self.root.chmod(mode)
            with self.assertRaises(ValueError), Cache(self.root, False):
                pass
        self.root.chmod(0o700)
        with patch("os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(ValueError), Cache(self.root, False):
                pass
        with Cache(self.root, True), Cache(self.root, True):
            with self.assertRaises(BlockingIOError), Cache(self.root, False):
                pass
        with Cache(self.root, False) as cache:
            for check in (True, False):
                with self.assertRaises(BlockingIOError), Cache(self.root, check):
                    pass
            self.root.rename(self.work / "old")
            self.root.mkdir()
            with self.assertRaises(ValueError):
                cache.store("bad", DATA, D256)
        with self.assertRaises(RuntimeError):
            cache.check("bad", D256)

    def test_read_only(self):
        (self.root / "item").write_bytes(DATA)
        (self.root / "item").chmod(0o600)
        with Cache(self.root, True) as cache:
            self.assertEqual(cache.entries(), {"item"})
            with patch("os.mkdir", side_effect=AssertionError), self.assertRaises(ValueError), cache.workspace():
                pass
            cache.fetch("item", GITHUB, D256)
            self.assertTrue(cache.check("item", D256))
            self.assertFalse(cache.check(NPM, D512))
            self.assertEqual(cache.read("item", D256, len(DATA)), DATA)
            with self.assertRaises(ValueError):
                cache.read("item", D256, len(DATA) - 1)
            with self.assertRaises(FileNotFoundError):
                cache.read(NPM, D512, 20)
            with self.assertRaises(FileNotFoundError):
                cache.fetch(NPM, REGISTRY, D512)
            with self.assertRaises(ValueError):
                cache.store(NPM, DATA, D512)
            (self.root / "item").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                cache.read("item", D256, 20)
        self.connect.assert_not_called()
        self.assertEqual(os.listdir(self.root), ["item"])

    def test_workspace_subprocess_and_parent_replacement(self):
        parent = self.work / "parent"
        parent.mkdir()
        root = self.root.rename(parent / "cache")
        moved = self.work / "moved"
        other = self.work / "other"
        (other / "cache").mkdir(parents=True)
        with Cache(root, False) as cache:
            with cache.workspace() as work:
                self.assertEqual(cache.entries(), {work.name})
                self.assertEqual(work.stat().st_mode & 0o7777, 0o700)
                self.assertFalse(work.is_symlink())
                self.assertFalse(list(work.iterdir()))
                parent.rename(moved)
                parent.symlink_to(other)
                with self.assertRaises((ValueError, OSError)):
                    cache.entries()
                with self.assertRaises((ValueError, OSError)), cache.workspace():
                    pass
                script = ("from pathlib import Path; import sys; p = Path(sys.argv[1]); "
                          "assert p.samefile('.'); (p/'result').write_bytes(b'ok')")
                subprocess.run([sys.executable, "-IBS", "-c", script, work], cwd=work,
                               env={"HOME": str(work)}, check=True, timeout=10)
                self.assertEqual((moved / "cache" / work.name / "result").read_bytes(), b"ok")
                self.assertEqual(os.listdir(other / "cache"), [])
            self.assertEqual(os.listdir(moved / "cache"), [])
            self.assertEqual(os.listdir(other / "cache"), [])

    def test_workspace_cleanup_on_failure_and_replaced_leaf(self):
        keep = self.work / "keep"
        keep.mkdir()
        (keep / "item").write_bytes(DATA)
        with Cache(self.root, False) as cache:
            with self.assertRaisesRegex(RuntimeError, "中止"), cache.workspace() as work:
                (work / "repo").mkdir()
                (work / "repo/link").symlink_to(keep)
                raise RuntimeError("中止")
            self.assertEqual(cache.entries(), set())
            with self.assertRaises(ValueError), cache.workspace() as work:
                work.rename(self.root / "old")
                work.symlink_to(keep)
            self.assertEqual(cache.entries(), {"old", work.name})
            self.assertTrue(work.is_symlink())
        self.assertEqual((keep / "item").read_bytes(), DATA)

    def test_paths_and_files(self):
        item = self.root / "item"
        item.write_bytes(DATA)
        item.chmod(0o600)
        (self.root / "folder").mkdir(mode=0o700)
        (self.root / "link").symlink_to(item)
        (self.root / "redirect").symlink_to(self.work)
        (self.root / "dangling").symlink_to("missing")
        (self.root / "empty").touch()
        os.mkfifo(self.root / "pipe")
        with Cache(self.root, False) as cache:
            for name in ("", ".", "..", "../out", "/out", "a//b", "a/./b", "a/", "a\\b",
                         "folder", "link", "dangling", "redirect/file", "empty", "pipe"):
                with self.subTest(name=name), self.assertRaises((ValueError, OSError)):
                    cache.fetch(name, GITHUB, D256)
            for digest in ("wrong", "z" * 64, None, "0" * 128):
                with self.assertRaises(ValueError):
                    cache.check("item", digest)
            for mode in (0o000, 0o644 | 0o020, 0o606, 0o700, 0o4600):
                item.chmod(mode)
                with self.assertRaises(ValueError):
                    cache.check("item", D256)
            item.chmod(0o600)
            os.link(item, self.root / "second")
            with self.assertRaises(ValueError):
                cache.fetch("item", GITHUB, D256)
            (self.root / "folder").chmod(0o777)
            with self.assertRaises(ValueError):
                cache.store("folder/sub/item", DATA, D256)
            with self.assertRaises(OSError):
                cache.store("redirect/out", DATA, D256)
        self.assertFalse((self.work / "out").exists())
        self.connect.assert_not_called()

    def test_store_and_races(self):
        with Cache(self.root, False) as cache:
            with patch.dict(Cache.store.__globals__, _BUNDLE_LIMIT=3), self.assertRaises(ValueError):
                cache.store(GIT, DATA, None)
            cache.store(GIT, DATA, None)
            self.assertEqual(cache.read(GIT, None, 100), DATA)
            with self.assertRaises(ValueError):
                cache.fetch(GIT, GITHUB, None)
            for bad in (b"", b"wrong"):
                with self.assertRaises(ValueError):
                    cache.store("item", bad, D256)
            self.assertFalse(cache.check("item", D256))
            target = self.root / "item"
            link = os.link

            def race(*args, **kwargs):
                target.write_bytes(b"winner")
                link(*args, **kwargs)

            with patch("os.link", side_effect=race), self.assertRaises(FileExistsError):
                cache.store("item", DATA, D256)
            self.assertEqual(target.read_bytes(), b"winner")
            self.assertEqual(sorted(os.listdir(self.root)), ["apps", "item"])
            with self.assertRaises(ValueError):
                cache.fetch("item", GITHUB, D256)
            self.connect.assert_not_called()

            def swap():
                (self.root / "apps").rename(self.root / "old")
                (self.root / "apps").symlink_to(self.work)
                return Response()

            conn = Mock()
            conn.getresponse.side_effect = swap
            self.connect.side_effect = None
            self.connect.return_value = conn
            with self.assertRaises((ValueError, OSError)):
                cache.fetch("apps/new", GITHUB, D256)
            self.assertFalse((self.work / "new").exists())
            self.assertFalse((self.root / "old/new").exists())

    def test_concurrent_publication(self):
        with Cache(self.root, False) as cache, ThreadPoolExecutor(max_workers=8) as pool:
            names = [f"apps/shared/{i}" for i in range(64)]
            list(pool.map(lambda name: cache.store(name, DATA, D256), names))
            for name in names:
                self.assertEqual(cache.read(name, D256, 20), DATA)
                self.assertEqual((self.root / name).stat().st_mode & 0o7777, 0o600)

    def test_official_redirects(self):
        MODULE["_tls"].cache_clear()
        with Cache(self.root, False) as cache, patch.dict(os.environ, {
            "HTTPS_PROXY": "https://invalid.invalid", "SSL_CERT_FILE": "/invalid",
            "SSLKEYLOGFILE": str(self.work / "keylog"),
        }):
            for i, (url, location) in enumerate((
                (GITHUB, "https://release-assets.githubusercontent.com/asset?sig=private"),
                (GITHUB, "https://codeload.github.com/u/r/tar.gz/tag"),
                ("https://huggingface.co/model/resolve/id/file", "/api/resolve-cache/file?etag=x"),
                ("https://huggingface.co/model/resolve/id/file", "https://cas-bridge.xethub.hf.co/x?key=private"),
                ("https://nodejs.org/dist/node", "/download/release/node"),
            )):
                self.responses.extend([Response(status=302, Location=location), Response()])
                cache.fetch(str(i), url, D256)
                self.assertEqual(self.requests[-1][2], "/" + location.split("/", 3)[3]
                                 if location.startswith("https:") else location)
            self.responses.append(Response(**{"Content-Length": str(len(DATA))}))
            cache.fetch(NPM, REGISTRY, D512)
            cache.fetch(NPM, REGISTRY, D512)
            self.assertEqual(cache.read(NPM, D512, 20), DATA)
        self.assertEqual(len(self.requests), 11)
        self.assertFalse((self.work / "keylog").exists())
        for host, method, _, headers in self.requests:
            self.assertNotIn("invalid", host)
            self.assertEqual(method, "GET")
            self.assertEqual(set(headers), {"User-Agent"})

    def test_expired_github_asset_refreshes_only_from_origin(self):
        cdn = "https://release-assets.githubusercontent.com/private?sig="
        with Cache(self.root, False) as cache, redirect_stderr(StringIO()) as log:
            for status in (401, 403, 618):
                self.responses.extend([Response(status=302, Location=cdn + "old-secret"),
                                       Response(status=status),
                                       Response(status=302, Location=cdn + "new-secret"), Response()])
                cache.fetch(str(status), GITHUB, D256)
                self.assertEqual(self.requests[-2][:3], self.requests[-4][:3])
                self.assertEqual(self.requests[-2][3]["Cache-Control"], "no-cache")
                self.assertEqual(self.requests[-1][2], "/private?sig=new-secret")
                self.assertIn(f"HTTP={status}", log.getvalue())
            self.assertNotRegex(log.getvalue(), "private|secret|sig=")
            self.responses.append(Response(status=403))
            with self.assertRaisesRegex(MODULE["DownloadError"], "主机=github.com HTTP=403"):
                cache.fetch("forbidden", GITHUB, D256)
            self.assertEqual(self.sleep.call_count, 3)

    def test_signed_retry_scope_and_budget(self):
        cdn = "https://release-assets.githubusercontent.com/private"
        with Cache(self.root, False) as cache, redirect_stderr(StringIO()) as log:
            for location in (cdn, "https://codeload.github.com/private?sig=secret"):
                self.responses.extend([Response(status=302, Location=location), Response(status=403)])
                with self.assertRaisesRegex(MODULE["DownloadError"], "HTTP=403"):
                    cache.fetch("bad", GITHUB, D256)
            self.sleep.assert_not_called()
            for _ in range(3):
                self.responses.extend([Response(status=302, Location=cdn + "?sig=secret"), Response(status=403)])
            with self.assertRaisesRegex(MODULE["DownloadError"], "重试耗尽.*尝试=3/3") as raised:
                cache.fetch("bad", GITHUB, D256)
            self.assertEqual(len(self.requests), 10)
            self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
            self.assertNotRegex(log.getvalue() + str(raised.exception), "private|secret|sig=")
            self.assertFalse(cache.check("bad", D256))

    def test_closed_stderr_does_not_interrupt_retry(self):
        self.responses.extend([Response(status=503), Response()])
        with Cache(self.root, False) as cache, patch("sys.stderr.write", side_effect=BrokenPipeError):
            cache.fetch("ok", GITHUB, D256)
            self.assertTrue(cache.check("ok", D256))

    def test_failures_identify_stage_without_location_or_body(self):
        duplicate = Response(**{"Content-Length": "6"})
        duplicate.headers["Content-Length"] = "6"
        with Cache(self.root, False) as cache:
            for response, stage in (
                (Response(status=302, Location="http://github.com/private?token=secret"), "跳转校验"),
                (Response(status=307, Location="https://secret.invalid/private"), "跳转校验"),
                (duplicate, "响应长度"), (Response(b"private"), "摘要校验"),
            ):
                self.responses.append(response)
                with self.assertRaisesRegex(MODULE["DownloadError"], stage) as raised:
                    cache.fetch("bad", GITHUB, D256)
                self.assertNotRegex(str(raised.exception), "private|secret|token=")
            self.assertFalse(cache.check("bad", D256))
            self.assertEqual(len(self.requests), 4)

    def test_local_staging_failure_precedes_network(self):
        real_open = os.open

        def unsupported(path, flags, *args, **kwargs):
            if flags & os.O_TMPFILE == os.O_TMPFILE:
                raise OSError(errno.EOPNOTSUPP, "private")
            return real_open(path, flags, *args, **kwargs)

        with Cache(self.root, False) as cache, patch("os.open", side_effect=unsupported):
            with self.assertRaisesRegex(MODULE["DownloadError"], "打开匿名暂存.*HTTP=-") as raised:
                cache.fetch("item", GITHUB, D256)
            self.assertIn(f"errno={errno.EOPNOTSUPP}", str(raised.exception))
            self.assertNotIn("private", str(raised.exception))
            self.connect.assert_not_called()

    def test_reject_untrusted_sources_and_redirects(self):
        with Cache(self.root, False) as cache:
            for url in ("http://github.com/a", "https://user@github.com/a", "https://github.com:443/a",
                        "https://github.com.evil/a", "https://github.com/../secret", GITHUB + "?secret",
                        "https://release-assets.githubusercontent.com/secret", GITHUB + "\n"):
                with self.assertRaises(ValueError):
                    cache.fetch("item", url, D256)
            for url in (GITHUB, REGISTRY.replace(".org/", ".org.evil/")):
                with self.assertRaises(ValueError):
                    cache.fetch(NPM, url, D512)
            self.connect.assert_not_called()
            for url, digest, redirect in ((REGISTRY, D512, REGISTRY), (GITHUB, D256, REGISTRY),
                                          (GITHUB, D256, "//evil.invalid/secret"),
                                          (GITHUB, D256, "https://huggingface.co/secret"),
                                          (GITHUB, D256, "https://github.com@evil.invalid/secret")):
                self.responses.append(Response(status=307, Location=redirect))
                with self.assertRaises(ValueError) as error:
                    cache.fetch("item", url, digest)
                self.assertNotIn("secret", str(error.exception))
            self.responses.extend(Response(status=301, Location=GITHUB) for _ in range(5))
            with self.assertRaises(ValueError):
                cache.fetch("item", GITHUB, D256)
        self.assertEqual(len(self.requests), 10)
        self.sleep.assert_not_called()

    def test_bounded_downloads_and_retries(self):
        with Cache(self.root, False) as cache:
            self.responses.extend([Response(status=503), Response(b"partial", **{"Content-Length": "10"}),
                                   Response()])
            cache.fetch("ok", GITHUB, D256)
            self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
            self.assertEqual(cache.read("ok", D256, 20), DATA)
            self.responses.extend(Response(status=429) for _ in range(3))
            with self.assertRaises(ValueError):
                cache.fetch("bad", GITHUB, D256)
            self.assertEqual(len(self.requests), 6)
            for response in (Response(status=404), Response(b"wrong"), Response(b""),
                             Response(**{"Content-Length": "9999999999"}),
                             Response(**{"Content-Length": "6", "Transfer-Encoding": "chunked"}),
                             Response(**{"Content-Length": "-1"})):
                self.responses.append(response)
                with self.assertRaises(ValueError):
                    cache.fetch("bad", GITHUB, D256)
            self.responses.append(Response())
            with patch.dict(Cache.fetch.__globals__, _MAX_SIZE=3), self.assertRaises(ValueError):
                cache.fetch("bad", GITHUB, D256)
            self.connect.side_effect = http.client.BadStatusLine("secret")
            with self.assertRaises(ValueError) as error:
                cache.fetch("bad", GITHUB, D256)
            self.assertNotIn("secret", str(error.exception))
        self.assertEqual(os.listdir(self.root), ["ok"])

    def test_dns_retry_only_temporary_failure(self):
        with Cache(self.root, False) as cache:
            self.connect.side_effect = socket.gaierror(socket.EAI_AGAIN, "secret")
            with self.assertRaises(ValueError) as error:
                cache.fetch("item", GITHUB, D256)
            self.assertNotIn("secret", str(error.exception))
            self.assertEqual(self.connect.call_count, 3)
            self.assertEqual(self.sleep.call_args_list, [call(1), call(2)])
            self.connect.reset_mock()
            self.sleep.reset_mock()
            self.connect.side_effect = socket.gaierror(socket.EAI_NONAME, "secret")
            with self.assertRaises(ValueError) as error:
                cache.fetch("item", GITHUB, D256)
            self.assertNotIn("secret", str(error.exception))
            self.connect.assert_called_once()
            self.sleep.assert_not_called()
            self.assertEqual(cache.entries(), set())
