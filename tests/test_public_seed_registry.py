"""用内存 HTTPS 替身核对匿名公开包的请求边界。"""

from email.message import Message
import hashlib
import http.client
from io import BytesIO
from pathlib import Path
import runpy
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
        for raw in [RAW[:-1], RAW + b"x", b"x" * len(RAW)]:
            self.reject(token(), Response(raw))
        for headers in [{"Content-Length": "1"}, {"Content-Encoding": "gzip"},
                        {"Docker-Content-Digest": "secret"}, {"Content-Length": str(len(RAW)),
                                                              "Transfer-Encoding": "chunked"}]:
            self.reject(token(), Response(RAW, **headers))
