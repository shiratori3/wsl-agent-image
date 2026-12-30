"""用内存 HTTPS 替身核对匿名公开包的请求边界。"""

from email.message import Message
import hashlib
import http.client
from io import BytesIO, StringIO
from pathlib import Path
import runpy
import ssl
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / "lib/public_seed_registry.py"))
PublicRegistry = MODULE["PublicRegistry"]
PACKAGE = "shiratori3/wsl-agent-image-core-public"
TOKEN = "/token?service=ghcr.io&scope=repository%3Ashiratori3%2Fwsl-agent-image-core-public%3Apull"
CDN = "pkg-containers.githubusercontent.com"
SIGNED = "/path/foo%2Fbar?sig=secret%3D&foo=a+b"
RAW = b'{"schemaVersion":2}'
DIGEST = "sha256:" + hashlib.sha256(RAW).hexdigest()
AUTH = {"Authorization": "Bearer secret+/=="}


class Response(BytesIO):
    def __init__(self, raw=b"", status=200, **headers):
        super().__init__(raw)
        self.status = status
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key] = value

    def getheader(self, key, default=None):
        values = self.headers.get_all(key)
        return ", ".join(values) if values else default


def token():
    return Response(b'{"token":"secret+/=="}')


class PublicRegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.dest = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="public-registry."))) / "seed"
        self.requests = []
        self.responses = []
        self.enterContext(patch.object(http.client, "HTTPSConnection", self.connect))
        self.sleep = self.enterContext(patch("time.sleep"))
        self.logs = self.enterContext(patch("sys.stderr", new_callable=StringIO))
        self.registry = PublicRegistry()

    def connect(self, host, *, timeout, context):
        self.assertTrue(context.check_hostname)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)
        connection = Mock()
        connection.request.side_effect = lambda method, target, headers, body: self.requests.append(
            (host, method, target, headers, body))
        connection.getresponse.side_effect = [self.responses.pop(0)]
        return connection

    def download(self):
        self.registry.download(DIGEST, len(RAW), self.dest)

    def reject(self, *responses, manifest=False):
        self.responses.extend(responses)
        with self.assertRaises(ValueError) as error:
            if manifest:
                self.registry.manifest(DIGEST)
            else:
                self.download()
        self.assertNotIn("secret", str(error.exception))
        self.assertNotIn("secret", self.logs.getvalue())
        self.assertFalse(self.dest.exists())
        self.assertFalse(self.responses)

    def test_fixed_anonymous_gets(self):
        self.assertEqual(MODULE["PACKAGE"], PACKAGE)
        with self.assertRaises(TypeError):
            PublicRegistry("another/repository")
        for name in ("private", "publish", "upload", "push"):
            self.assertFalse(hasattr(self.registry, name))
        self.responses.extend([token(), Response(RAW), token(),
                               Response(status=307, Location=f"https://{CDN}{SIGNED}"), Response(RAW)])
        self.assertEqual(self.registry.manifest(DIGEST), RAW)
        self.download()
        self.assertEqual(self.dest.read_bytes(), RAW)
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
        self.assertEqual(self.requests, [
            ("ghcr.io", "GET", TOKEN, {}, None),
            ("ghcr.io", "GET", f"/v2/{PACKAGE}/manifests/{DIGEST}",
             {**AUTH, "Accept": "application/vnd.oci.image.manifest.v1+json"}, None),
            ("ghcr.io", "GET", TOKEN, {}, None),
            ("ghcr.io", "GET", f"/v2/{PACKAGE}/blobs/{DIGEST}", AUTH, None),
            (CDN, "GET", SIGNED, {}, None),
        ])

    def test_direct_and_exclusive(self):
        self.responses.extend([token(), Response(RAW, **{"Content-Length": str(len(RAW))})])
        self.download()
        with self.assertRaises(FileExistsError):
            self.download()
        self.assertEqual(self.dest.read_bytes(), RAW)
        self.assertEqual(len(self.requests), 2)

    def test_invalid_inputs_before_io(self):
        for digest, size in [("latest", 3), (DIGEST + "\r\nX: secret", 3), (DIGEST, True), (DIGEST, 0)]:
            with self.assertRaises(ValueError):
                self.registry.download(digest, size, self.dest)
        with self.assertRaises(ValueError):
            self.registry.manifest("latest")
        self.assertFalse(self.requests)
        self.assertFalse(self.dest.exists())

    def test_no_challenge_or_token_injection(self):
        for response in [
            Response(status=401, **{"WWW-Authenticate": 'Bearer realm="https://evil.invalid/secret"'}),
            Response(status=302, Location=f"https://{CDN}{SIGNED}"),
            Response(b'{"token":"secret\\r\\nX: injected"}'), Response(b'{"token":"secret","token":"other"}'),
            Response(b'{"token":1}'), Response(b"x" * 65537), http.client.BadStatusLine("secret"),
        ]:
            self.reject(response)
        self.assertTrue(all(req == ("ghcr.io", "GET", TOKEN, {}, None) for req in self.requests))

    def test_manifest_errors(self):
        for response in [Response(status=307, Location=f"https://{CDN}{SIGNED}"), Response(RAW + b" "),
                         Response(RAW, **{"Docker-Content-Digest": "secret"}), Response(b"x" * 65537)]:
            self.reject(token(), response, manifest=True)

    def test_only_one_cdn_redirect(self):
        url = f"https://{CDN}{SIGNED}"
        for location in ["/secret", f"http://{CDN}/secret", f"https://{CDN}@other.invalid/secret",
                         f"https://{CDN}:443/secret", f"https://{CDN}//other.invalid", url + "#secret",
                         url + "\\secret", url + "\r\nX: secret", url + " secret"]:
            self.reject(token(), Response(status=302, Location=location))
        duplicate = Response(status=307, Location=url)
        duplicate.headers["Location"] = url
        self.reject(token(), duplicate)
        for failure in [Response(status=302, Location=url), ValueError(url), OSError(url)]:
            self.reject(token(), Response(status=302, Location=url), failure)
            self.assertEqual(self.requests[-1], (CDN, "GET", SIGNED, {}, None))

    def test_bad_blob_cleanup(self):
        for raw in [RAW + b"x", b"x" * len(RAW)]:
            self.reject(token(), Response(raw))
        for headers in [{"Content-Length": "1"}, {"Content-Encoding": "gzip"},
                        {"Docker-Content-Digest": "secret"}, {"Content-Length": str(len(RAW)),
                                                              "Transfer-Encoding": "chunked"}]:
            self.reject(token(), Response(RAW, **headers))

    def test_resume_refreshes_auth_and_redirect(self):
        first = Response()
        first.read = Mock(side_effect=[RAW[:3], TimeoutError(SIGNED)])
        last = Response(RAW[3:], 206, **{"Content-Range": f"bytes 3-{len(RAW)-1}/{len(RAW)}",
                                        "Content-Length": str(len(RAW)-3)})
        self.responses.extend([token(), Response(status=307, Location=f"https://{CDN}{SIGNED}"), first,
                               Response(b'{"token":"newsecret"}'),
                               Response(status=302, Location=f"https://{CDN}/newsecret"), last])
        self.download()
        self.assertEqual(self.dest.read_bytes(), RAW)
        self.assertEqual(self.requests[3:], [
            ("ghcr.io", "GET", TOKEN, {}, None),
            ("ghcr.io", "GET", f"/v2/{PACKAGE}/blobs/{DIGEST}",
             {"Authorization": "Bearer newsecret", "Range": "bytes=3-"}, None),
            (CDN, "GET", "/newsecret", {"Range": "bytes=3-"}, None),
        ])
        self.sleep.assert_called_once_with(1)
        logs = self.logs.getvalue()
        self.assertIn("阶段=CDN/读取 HTTP=200 异常=TimeoutError 已收字节=3 耗时=", logs)
        self.assertIn("HTTP=206 异常=- 已收字节=" + str(len(RAW)), logs)
        self.assertIn("速率=", logs)
        self.assertNotIn("secret", logs)

    def test_expired_cdn_signature_refreshes_without_losing_range(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.sleep.reset_mock()
                self.responses.extend([
                    token(), Response(RAW[:3]),
                    token(), Response(status=307, Location=f"https://{CDN}{SIGNED}"), Response(status=status),
                    Response(b'{"token":"freshsecret"}'), Response(status=302, Location=f"https://{CDN}/freshsecret"),
                    Response(RAW[3:], 206, **{"Content-Range": f"bytes 3-{len(RAW)-1}/{len(RAW)}"}),
                ])
                self.download()
                self.assertEqual(self.dest.read_bytes(), RAW)
                self.dest.unlink()
                ranges = {"Range": "bytes=3-"}
                self.assertEqual(self.requests[-4:], [
                    (CDN, "GET", SIGNED, ranges, None),
                    ("ghcr.io", "GET", TOKEN, {}, None),
                    ("ghcr.io", "GET", f"/v2/{PACKAGE}/blobs/{DIGEST}",
                     {**ranges, "Authorization": "Bearer freshsecret"}, None),
                    (CDN, "GET", "/freshsecret", ranges, None),
                ])
                self.assertEqual([call.args for call in self.sleep.call_args_list], [(1,), (2,)])
                self.assertIn(f"阶段=CDN/响应头 HTTP={status}", self.logs.getvalue())
                self.assertNotIn("secret", self.logs.getvalue())

    def test_direct_multiple_interruptions(self):
        def partial(start, end):
            return Response(RAW[start:end], 206, **{"Content-Range": f"bytes {start}-{len(RAW)-1}/{len(RAW)}"})

        second = partial(3, 7)
        second.read = Mock(side_effect=[RAW[3:7], http.client.IncompleteRead(b"secret")])
        self.responses.extend([token(), Response(RAW[:3]), token(), second, token(), partial(7, None)])
        self.download()
        self.assertEqual(self.dest.read_bytes(), RAW)
        self.assertEqual([req[3].get("Range") for req in self.requests[1::2]], [None, "bytes=3-", "bytes=7-"])

    def test_reject_invalid_ranges_and_cumulative_digest(self):
        span = f"bytes 3-{len(RAW)-1}/{len(RAW)}"
        self.reject(token(), Response(RAW, 206, **{"Content-Range": span}))
        self.reject(token(), Response(RAW, **{"Content-Range": span}))
        duplicate = Response(RAW[3:], 206, **{"Content-Range": span})
        duplicate.headers["Content-Range"] = span
        for last in [
            Response(RAW), Response(status=416), Response(RAW[3:], 206), duplicate,
            Response(RAW[3:], 206, **{"Content-Range": span, "Content-Length": str(len(RAW))}),
            Response(RAW[3:] + b"x", 206, **{"Content-Range": span}),
            Response(b"x" + RAW[4:], 206, **{"Content-Range": span}),
            *(Response(RAW[3:], 206, **{"Content-Range": value}) for value in (
                span.replace("3-", "2-"), f"bytes 3-{len(RAW)-2}/{len(RAW)}", span + "0", "secret")),
        ]:
            self.reject(token(), Response(RAW[:3]), token(), Response(status=307, Location=f"https://{CDN}{SIGNED}"),
                        last)
        self.reject(token(), Response(b"bad"), token(), Response(RAW[3:], 206, **{"Content-Range": span}))
        self.reject(token(), Response(RAW[:3]), token(), Response(RAW))

    def test_bounded_retries_and_safe_diagnostics(self):
        class secret(ConnectionError):
            pass

        self.reject(secret(SIGNED), token(), Response(status=503), token(), Response(RAW[:-1]),
                    token(), ConnectionResetError(SIGNED))
        self.assertEqual([call.args for call in self.sleep.call_args_list], [(1,), (2,), (4,)])
        self.assertIn("HTTP=503", self.logs.getvalue())
        self.assertIn("异常=ConnectionResetError 已收字节=" + str(len(RAW)-1), self.logs.getvalue())
        self.assertEqual(self.requests[-1][3]["Range"], f"bytes={len(RAW)-1}-")

    def test_manifest_retry_and_permanent_errors(self):
        self.reject(ssl.SSLCertVerificationError(SIGNED))
        self.reject(Response(status="secret"))
        for status in (401, 403):
            self.reject(Response(status=status))
            self.reject(token(), Response(status=status))
            self.reject(token(), Response(status=status), manifest=True)
        self.sleep.assert_not_called()
        self.responses.extend([token(), http.client.RemoteDisconnected(SIGNED), token(), Response(RAW)])
        self.assertEqual(self.registry.manifest(DIGEST), RAW)
        self.sleep.assert_called_once_with(1)
        self.assertNotIn("secret", self.logs.getvalue())

    def test_local_error_not_retried(self):
        self.responses.extend([token(), Response(RAW)])
        with self.dest.open("xb") as output, patch("builtins.open", return_value=output), \
                patch.object(output, "write", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                self.download()
        self.assertFalse(self.dest.exists())
        self.sleep.assert_not_called()

    def test_no_retry_after_last_byte_or_cancellation(self):
        response = Response()
        response.read = Mock(side_effect=[RAW[:3], RAW[3:], TimeoutError(SIGNED)])
        with patch("time.monotonic", side_effect=[0, 62, 62, 62, 64]):
            self.reject(token(), response)
        self.assertIn("已收字节=3 耗时=62.00s", self.logs.getvalue())
        self.responses.extend([token(), InterruptedError(SIGNED)])
        with self.assertRaises(InterruptedError) as error:
            self.download()
        self.assertNotIn("secret", str(error.exception))
        self.assertFalse(self.dest.exists())
        self.sleep.assert_not_called()
