"""公开缓存的文件描述符、发布和匿名 HTTPS 边界；不访问真实网络或现有缓存。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr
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
from threading import Event
import unittest
from unittest.mock import ANY, Mock, call, patch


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
HF_MODEL = "QuantumNous/astrlink-guard"
HF_COMMIT = "a" * 40
HF_URL = f"https://huggingface.co/{HF_MODEL}/resolve/{HF_COMMIT}/int8/tokenizer.json"
HF_CACHE = f"/api/resolve-cache/models/{HF_MODEL}/{HF_COMMIT}/int8%2Ftokenizer.json?etag=x"
XET_HOST = "us.aws.cdn.hf.co"
XET_HOSTS = (
    "aws.cdn.hf.co", XET_HOST, "us-east-1.aws.cdn.hf.co", "us-west-2.aws.cdn.hf.co",
    "eu-west-3.aws.cdn.hf.co", "ap-southeast-1.aws.cdn.hf.co", "us.gcp.cdn.hf.co",
    "us-east1.us.gcp.cdn.hf.co", "us-central1.us.gcp.cdn.hf.co", "us-west4.us.gcp.cdn.hf.co",
    "europe-west4.us.gcp.cdn.hf.co", "asia-southeast1.us.gcp.cdn.hf.co", "cas-bridge.xethub.hf.co",
    "cas-bridge.xethub-eu.hf.co",
)
LFS_HOSTS = ("cdn-lfs.huggingface.co", "cdn-lfs.hf.co", "cdn-lfs-us-1.hf.co", "cdn-lfs-eu-1.hf.co")
XET_PATH = f"/xet-bridge-us/{'b' * 24}/{D256}"
XET_URL = f"https://{XET_HOST}{XET_PATH}?X-Amz-Signature=secret&Policy=a%2Fb"
LFS_PATH = f"/repos/aa/bb/{'aabb' + 'c' * 60}/{D256}"
LFS_URL = f"https://cdn-lfs-eu-1.hf.co{LFS_PATH}?Signature=secret"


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
                (HF_URL, XET_URL.replace(XET_HOST, "cas-bridge.xethub.hf.co")),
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

    def test_huggingface_redirects_preserve_request_target(self):
        cases = [(307, "huggingface.co", HF_CACHE, HF_CACHE)]
        for hosts, paths in ((XET_HOSTS, (XET_PATH, XET_PATH.replace("-us/", "-eu/"))),
                             (LFS_HOSTS, (LFS_PATH,))):
            for host in hosts:
                for path in paths:
                    target = path + "?X-Amz-Signature=secret&Policy=a%2Fb"
                    cases.append((302, host, "https://" + host + target, target))
        with Cache(self.root, False) as cache:
            for i, (status, host, location, target) in enumerate(cases):
                with self.subTest(host=host, target=target):
                    self.responses.extend([Response(status=status, Location=location), Response()])
                    cache.fetch(str(i), HF_URL, D256)
                    self.assertEqual(self.requests[-1][:3], (host, "GET", target))
                    self.assertEqual(cache.read(str(i), D256, 100), DATA)
        self.assertEqual(len(self.requests), 2 * len(cases))

    def assert_redirect_rejected(self, cache, origin, locations, reason, host):
        before = len(self.requests)
        self.responses.extend(Response(status=302, Location=url) for url in locations)
        with self.assertRaisesRegex(MODULE["DownloadError"], "跳转校验") as error:
            cache.fetch("bad", origin, D256)
        self.assertEqual(len(self.requests), before + len(locations))
        message = str(error.exception)
        self.assertIn(f"原因={reason} 目标主机={host}", message)
        self.assertNotRegex(message, "secret|Signature|xet-bridge|/repos|invalid|private|etag=|a{24}|b{24}")
        self.assertEqual(cache.entries(), set())

    def test_huggingface_attachment_hosts(self):
        with Cache(self.root, False) as cache:
            for url in (XET_URL, LFS_URL):
                with self.assertRaises(ValueError):
                    cache.fetch("bad", url.partition("?")[0], D256)
            self.connect.assert_not_called()
            for api in ("transfer.xethub.hf.co", "transfer.xethub-eu.hf.co",
                        "cas-server.xethub.hf.co", "cas-server.xethub-eu.hf.co"):
                self.assert_redirect_rejected(cache, HF_URL, [XET_URL.replace(XET_HOST, api)], "主机未授权", api)
            for fake in (XET_HOST + ".invalid", "fake." + XET_HOST, "us-east-2.aws.cdn.hf.co",
                         "us-east1.gcp.cdn.hf.co", "cdn-lfs-ap-1.hf.co", "cdn-lfs.hf.co.invalid"):
                with self.subTest(fake=fake):
                    base = LFS_URL if fake.startswith("cdn-lfs") else XET_URL
                    url = base.replace(base.split("/")[2], fake)
                    self.assert_redirect_rejected(cache, HF_URL, [url], "主机未授权", "-")
            for url in (XET_URL, LFS_URL):
                with self.subTest(url=url):
                    host = url.split("/")[2]
                    self.assert_redirect_rejected(cache, GITHUB, [url], "主机未授权", host)
                    self.assert_redirect_rejected(cache, HF_URL, [url.replace("https:", "http:")], "协议无效", host)
                    userinfo = url.replace("https://", "https://private:secret@")
                    self.assert_redirect_rejected(cache, HF_URL, [userinfo], "地址无效", "-")

    def test_huggingface_attachment_paths(self):
        with Cache(self.root, False) as cache:
            for url, path in ((XET_URL, XET_PATH), (LFS_URL, LFS_PATH)):
                host = url.split("/")[2]
                for bad in (url.partition("?")[0], url.partition("?")[0] + "?",
                            url.replace(D256, D256 + "0"), url.replace(D256, D256.upper()),
                            url.replace(path, path + "/extra"), url.replace(path, "/../private" + path),
                            url.replace(path, "/%2e%2e%2fprivate" + path),
                            url.replace(path, LFS_PATH if path == XET_PATH else XET_PATH)):
                    with self.subTest(location=bad):
                        self.assert_redirect_rejected(cache, HF_URL, [bad], "路径无效", host)
            for bad in (XET_URL.replace("xet-bridge-us", "xet-bridge-asia"),
                        XET_URL.replace("b" * 24, "b" * 23), XET_URL.replace("b" * 24, "B" * 24),
                        "https://cas-bridge.xethub.hf.co/x?key=private",
                        LFS_URL.replace("/aa/", "/a/"), LFS_URL.replace("/bb/", "/zz/"),
                        LFS_URL.replace("c" * 60, "c" * 59), LFS_URL.replace("/repos/", "/other/")):
                with self.subTest(location=bad):
                    self.assert_redirect_rejected(cache, HF_URL, [bad], "路径无效", bad.split("/")[2])

    def test_huggingface_attachments_forbid_relay(self):
        with Cache(self.root, False) as cache:
            for first in (HF_CACHE, XET_URL, LFS_URL):
                for second in (XET_URL, LFS_URL, HF_URL):
                    if first == HF_CACHE and second == HF_URL:
                        continue
                    with self.subTest(first=first, second=second):
                        self.assert_redirect_rejected(cache, HF_URL, [first, second], "禁止中继", second.split("/")[2])

    def test_redirect_location_count(self):
        duplicate = Response(status=302, Location=XET_URL)
        duplicate.headers["Location"] = LFS_URL
        with Cache(self.root, False) as cache:
            for response in (Response(status=302), duplicate):
                self.responses.append(response)
                with self.assertRaisesRegex(MODULE["DownloadError"], "原因=响应头数量 目标主机=-") as error:
                    cache.fetch("bad", HF_URL, D256)
                self.assertNotRegex(str(error.exception), "secret|Signature|xet-bridge|/repos")
            self.assertEqual(len(self.requests), 2)

    def test_huggingface_rejects_relative_path_escape(self):
        with Cache(self.root, False) as cache:
            for location in ("//invalid.invalid/private", "/%2Finvalid.invalid/private",
                             "/../private", "/api/./private",
                             "/api/%2e%2E/private", "/api/.%2e/private", "/api/%2E/private",
                             "/api/int8%2F..%2Fprivate", "/api/%2e%2e%2fprivate",
                             "/api/%5cprivate", "/api/%zz/private"):
                with self.subTest(location=location):
                    before = len(self.requests)
                    self.responses.append(Response(status=307, Location=location))
                    with self.assertRaisesRegex(MODULE["DownloadError"], "原因=路径无效 目标主机=huggingface.co") as error:
                        cache.fetch("bad", HF_URL, D256)
                    self.assertEqual(len(self.requests), before + 1)
                    self.assertNotRegex(str(error.exception), "private|invalid")
            self.assertEqual(cache.entries(), set())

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

    @contextmanager
    def staging_error(self, code=errno.EOPNOTSUPP):
        real_open = os.open
        attempts = []
        created = []

        def unsupported(path, flags, mode=0o777, *, dir_fd=None):
            if flags & os.O_TMPFILE == os.O_TMPFILE:
                attempts.append(dir_fd)
                raise OSError(code, "private")
            if flags & os.O_CREAT:
                self.assertIn(dir_fd, attempts)
                self.assertEqual(os.fstat(dir_fd).st_mode & 0o7777, 0o700)
                self.assertRegex(path, r"^\.[^/]+$")
                required = os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                self.assertEqual(flags & required, required)
                self.assertEqual(flags & os.O_ACCMODE, os.O_WRONLY)
                self.assertEqual(mode, 0o600)
                created.append((path, dir_fd))
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with patch("os.open", side_effect=unsupported):
            yield created
        self.assertTrue(attempts)

    def test_named_staging_publication(self):
        names = set()
        with Cache(self.root, False) as cache:
            for code in (errno.EOPNOTSUPP, errno.ENOTSUP, errno.EISDIR, errno.EINVAL):
                with self.subTest(code=code), self.staging_error(code) as created:
                    for name, digest in (("apps/item", D256), (GIT, None)):
                        target = self.root / name
                        events = Mock()
                        with (patch("os.link", wraps=os.link) as link,
                              patch("os.unlink", wraps=os.unlink) as unlink,
                              patch("os.fsync", wraps=os.fsync) as sync):
                            events.attach_mock(link, "link")
                            events.attach_mock(unlink, "unlink")
                            events.attach_mock(sync, "sync")
                            if digest is None:
                                cache.store(name, DATA, digest)
                            else:
                                self.responses.append(Response())
                                cache.fetch(name, GITHUB, digest)
                        temp, parent = created.pop()
                        self.assertNotIn(temp, names)
                        names.add(temp)
                        events.assert_has_calls([
                            call.sync(ANY),
                            call.link(temp, target.name, src_dir_fd=parent, dst_dir_fd=parent,
                                      follow_symlinks=False),
                            call.unlink(temp, dir_fd=parent),
                            call.sync(parent),
                        ])
                        self.assertEqual(os.listdir(target.parent), [target.name])
                        self.assertEqual(target.stat().st_mode & 0o7777, 0o600)
                        self.assertEqual(cache.read(name, digest, 100), DATA)
                        target.unlink()
        self.assertEqual(len(self.requests), 4)

    def test_named_staging_cleanup(self):
        with Cache(self.root, False) as cache, self.staging_error() as created:
            self.responses.append(Response(b"wrong"))
            with self.assertRaisesRegex(MODULE["DownloadError"], "摘要校验"):
                cache.fetch("item", GITHUB, D256)
            self.assertEqual(cache.entries(), set())
            with self.assertRaises(ValueError):
                cache.store("item", b"wrong", D256)
            self.assertEqual(cache.entries(), set())
            for error in (OSError(errno.EIO, "private"), KeyboardInterrupt()):
                with patch("os.link", side_effect=error), self.assertRaises(type(error)):
                    cache.store(GIT, DATA, None)
                self.assertEqual(os.listdir(self.root / "apps"), [])
            self.assertEqual(len(created), 4)

    def test_named_staging_read_during_publication(self):
        linked = Event()
        waiting = Event()
        unlink = os.unlink

        def pause_cleanup(*args, **kwargs):
            self.assertEqual((self.root / "item").stat().st_nlink, 2)
            linked.set()
            self.assertTrue(waiting.wait(5), "读取未进入发布窗口")
            unlink(*args, **kwargs)

        with Cache(self.root, False) as cache, self.staging_error():
            lock = cache._publishing

            # 观察真实锁的竞争，确保读线程已尝试进入临界区才放行清理。
            class ObservedLock:
                def __enter__(self):
                    if not lock.acquire(blocking=False):
                        waiting.set()
                        if not lock.acquire(timeout=5):
                            raise AssertionError("发布锁未释放")

                def __exit__(self, *exc):
                    lock.release()

            with (patch.object(cache, "_publishing", ObservedLock()),
                  patch("os.unlink", side_effect=pause_cleanup), ThreadPoolExecutor(max_workers=1) as pool):
                writer = pool.submit(cache.store, "item", DATA, D256)
                self.assertTrue(linked.wait(5), "未进入双链接窗口")
                try:
                    self.assertEqual(cache.read("item", D256, 100), DATA)
                finally:
                    waiting.set()
                writer.result(timeout=5)
            self.assertEqual(cache.entries(), {"item"})

    def test_named_staging_unlink_error(self):
        def fail(name, *, dir_fd):
            raise OSError(errno.EIO, "private", str(self.root / name))

        self.responses.append(Response())
        with Cache(self.root, False) as cache, self.staging_error() as created:
            with patch("os.unlink", side_effect=fail), self.assertRaisesRegex(
                    MODULE["DownloadError"], "阶段=清理具名暂存") as raised:
                cache.fetch("item", GITHUB, D256)
            message = str(raised.exception)
            self.assertIn(f"errno={errno.EIO}", message)
            temp, _ = created.pop()
            for private in (temp, str(self.root), "private"):
                self.assertNotIn(private, message)
            self.assertEqual(cache.entries(), {"item", temp})
            self.assertTrue((self.root / "item").samefile(self.root / temp))
            with self.assertRaises(ValueError):
                cache.check("item", D256)

    def test_named_staging_already_unlinked(self):
        unlink = os.unlink

        def disappear(name, *, dir_fd):
            unlink(name, dir_fd=dir_fd)
            raise FileNotFoundError(errno.ENOENT, "private", name)

        self.responses.append(Response())
        with Cache(self.root, False) as cache, self.staging_error():
            with patch("os.unlink", side_effect=disappear) as cleanup:
                cache.fetch("item", GITHUB, D256)
                cleanup.assert_called_once()
            self.assertEqual(cache.entries(), {"item"})
            self.assertTrue(cache.check("item", D256))

    def test_named_staging_races(self):
        target = self.root / "item"
        link = os.link
        winner_info = None

        def race(*args, **kwargs):
            nonlocal winner_info
            target.write_bytes(winner)
            target.chmod(0o600)
            winner_info = target.stat()
            link(*args, **kwargs)

        with Cache(self.root, False) as cache, self.staging_error() as created:
            for store, winner in ((True, b"winner"), (False, DATA), (False, b"winner")):
                with self.subTest(store=store, winner=winner), patch("os.link", side_effect=race):
                    if store:
                        with self.assertRaises(FileExistsError):
                            cache.store("item", DATA, D256)
                    else:
                        self.responses.append(Response())
                        if winner == DATA:
                            cache.fetch("item", GITHUB, D256)
                        else:
                            with self.assertRaises(MODULE["DownloadError"]):
                                cache.fetch("item", GITHUB, D256)
                    self.assertEqual(cache.entries(), {"item"})
                    self.assertTrue(os.path.samestat(winner_info, target.stat()))
                    self.assertEqual(target.read_bytes(), winner)
                    target.unlink()
            self.assertEqual(len(created), 3)

    def test_named_staging_requires_private_parent(self):
        parent = self.root / "apps"
        parent.mkdir()
        parent.chmod(0o755)
        with Cache(self.root, False) as cache, self.staging_error() as created:
            with self.assertRaises(MODULE["DownloadError"]):
                cache.fetch("apps/item", GITHUB, D256)
            with self.assertRaises(ValueError):
                cache.store(GIT, DATA, None)
            self.assertEqual(created, [])
            self.assertEqual(os.listdir(parent), [])
            self.connect.assert_not_called()

    def test_local_staging_failure_precedes_network(self):
        with Cache(self.root, False) as cache:
            for code in (errno.EACCES, errno.ENOSPC):
                with self.subTest(code=code), self.staging_error(code) as created:
                    with self.assertRaisesRegex(MODULE["DownloadError"], "HTTP=-") as raised:
                        cache.fetch("item", GITHUB, D256)
                    self.assertIn(f"errno={code}", str(raised.exception))
                    self.assertNotIn("private", str(raised.exception))
                    with self.assertRaises(OSError) as error:
                        cache.store("item", DATA, D256)
                    self.assertEqual(error.exception.errno, code)
                    self.assertEqual(created, [])
            self.assertEqual(cache.entries(), set())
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
            with self.assertRaisesRegex(MODULE["DownloadError"], "原因=跳转次数 目标主机=github.com"):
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
