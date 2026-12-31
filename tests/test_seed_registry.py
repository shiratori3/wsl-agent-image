"""只使用内存 HTTPS 替身和合成的种子、身份与权限。"""

from email.message import Message
import hashlib
import http.client
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / "lib/seed_registry.py"))
Registry = MODULE["Registry"]
PACKAGE = {"id": 123, "name": "test-seeds", "owner": {"login": "Demo"}, "package_type": "container",
           "visibility": "private"}
UPLOAD = "/v2/demo/test-seeds/blobs/uploads/abc-123"
RAW = b'{"schemaVersion":2}'
DIGEST = "sha256:" + hashlib.sha256(RAW).hexdigest()


class Response(BytesIO):
    def __init__(self, status=200, raw=b"", **headers):
        super().__init__(raw)
        self.status = status
        self.headers = Message()
        for key, value in headers.items():
            self.headers[key] = value

    def getheader(self, key, default=None):
        values = self.headers.get_all(key)
        return ", ".join(values) if values else default


def private(**changes):
    return Response(200, json.dumps({**PACKAGE, **changes}).encode())


def token():
    return Response(200, b'{"token":"opaque-token=="}')


def session(identifier, span="0-0"):
    return Response(202, Location="/v2/demo/test-seeds/blobs/upload/" + identifier,
                    Range=span, **{"Docker-Upload-UUID": identifier})


class RegistryTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="seed-registry."))) / "seed"
        self.requests = []
        self.responses = []
        self.enterContext(patch.dict(os.environ, HTTPS_PROXY="http://proxy.invalid",
                                     SSL_CERT_FILE=str(self.path), SSL_CERT_DIR=str(self.path.parent)))
        self.enterContext(patch.object(http.client, "HTTPSConnection", self.connect))
        self.registry = self.client()

    def client(self, repository="demo/test-seeds", username="demo", token="fake-pat", **kwargs):
        return Registry(repository, username, token, **kwargs)

    def connect(self, host, *, timeout, context):
        case = self
        self.assertTrue(context.check_hostname)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)

        class Connection:
            def request(self, method, target, *, body, headers):
                if body is not None and not isinstance(body, bytes):
                    body = b"".join(body)
                case.requests.append((host, method, target, headers, body))

            def getresponse(self):
                response = case.responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                return response

            def close(self):
                pass

        return Connection()

    def download(self):
        self.registry.download(DIGEST, len(RAW), self.path)

    def test_private_identity_and_scope(self):
        self.responses.append(private())
        self.assertTrue(self.client(username="actor").private())
        self.assertEqual(self.requests[-1][2], "/orgs/demo/packages/container/test-seeds")
        for changes in ({"name": "other"}, {"visibility": "public"}, {"visibility": "internal"},
                        {"owner": {"login": "another"}}, {"owner": None}, {"package_type": "npm"}):
            self.responses.append(private(**changes))
            with self.assertRaises(ValueError):
                self.registry.manifest(DIGEST)
        for scopes in (None, "read:packages, repo", "write:packages", "", "read:packages", "  "):
            response = private()
            if scopes is not None:
                response.headers["X-OAuth-Scopes"] = scopes
            self.responses.append(response)
            reader = self.client(readonly_pat=True)
            self.assertTrue(reader.private())
        for reader in (self.registry, self.client(readonly_pat=True, token="gho_fixture")):
            response = private()
            response.headers["X-OAuth-Scopes"] = "repo, delete:packages"
            self.responses.append(response)
            with self.assertRaisesRegex(ValueError, "read:packages"):
                reader.manifest(DIGEST)
        self.assertEqual(self.requests[-1][2], "/user/packages/container/test-seeds")
        self.assertTrue(all(req[0] == "api.github.com" for req in self.requests))

    def test_private_endpoint_no_fallback(self):
        for username, account in (("DeMo", "user"), ("actor", "orgs/demo")):
            for response in (Response(401), Response(403), Response(404), private(owner={"login": "other"})):
                self.responses.append(response)
                count = len(self.requests)
                with self.assertRaises(ValueError):
                    self.client(username=username).private()
                self.assertEqual(len(self.requests), count + 1)
                self.assertEqual(self.requests[-1][2], f"/{account}/packages/container/test-seeds")

    def test_package_id_pinned_before_blob_put(self):
        for bad in (None, True, 0, -1, "123", 123.0):
            self.responses.append(private(id=bad))
            with self.assertRaises(ValueError):
                self.registry.private()
        self.path.write_bytes(RAW)
        writer = self.client(write=True, token="ghp_fixture")
        first, replaced, retry = private(), private(id=456), private(id=456)
        for response in (first, replaced, retry):
            response.headers["X-OAuth-Scopes"] = "write:packages"
        self.responses.extend([first, token(), Response(202, Location=UPLOAD), replaced])
        with self.assertRaisesRegex(ValueError, "ID"):
            writer.upload(DIGEST, len(RAW), self.path)
        self.responses.append(retry)
        with self.assertRaisesRegex(ValueError, "ID"):
            writer.publish("v1", RAW)
        self.assertNotIn("PUT", [req[1] for req in self.requests])
        self.assertEqual(self.requests[-1][2], "/user/packages/container/test-seeds")

    def test_write_scope(self):
        for credential in ("ghp_fixture", "gho_fixture", "github_pat_fixture"):
            writer = self.client(write=True, token=credential)
            response = private()
            response.headers["X-OAuth-Scopes"] = "repo, read:packages"
            self.responses.append(response)
            with self.assertRaisesRegex(ValueError, "write:packages"):
                writer.publish("v1", RAW)
        for scopes in (None, "", "write:packages, repo", "delete:packages,write:packages",
                       "write:packages", "read:packages, write:packages"):
            response = private()
            if scopes is not None:
                response.headers["X-OAuth-Scopes"] = scopes
            self.responses.append(response)
            self.assertTrue(writer.private())
        self.responses.extend([private(), token(), Response(403)])
        with self.assertRaisesRegex(ValueError, "HTTP 403"):
            writer.publish("v1", RAW)

    def test_duplicate_json_keys(self):
        package = json.dumps(PACKAGE).encode()
        for raw in (b'{"id":999,' + package[1:], package.replace(b'"login":', b'"login":"other","login":')):
            self.responses.append(Response(200, raw))
            with self.assertRaisesRegex(ValueError, "JSON"):
                self.registry.private()
        self.responses.extend([private(), Response(200, b'{"token":"first","token":"second"}')])
        with self.assertRaisesRegex(ValueError, "JSON"):
            self.registry.manifest(DIGEST)
        raw = b'{"layers":[{"size":100,"size":1}]}'
        self.responses.extend([private(), token(), Response(200, raw)])
        with self.assertRaisesRegex(ValueError, "JSON"):
            self.registry.manifest("sha256:" + hashlib.sha256(raw).hexdigest())
        with self.assertRaisesRegex(ValueError, "JSON"):
            self.client(write=True).publish("v1", raw)

    def test_inputs_and_read_only(self):
        for repo in ("Demo/name", "demo/name/x", "ghcr.io/demo/name", "demo/..", "demo/a?b", "-demo/name"):
            with self.assertRaises(ValueError):
                self.client(repo)
        for kwargs in ({"username": "a:b"}, {"token": "fake\n"}, {"write": True, "readonly_pat": True}):
            with self.assertRaises(ValueError):
                self.client(**kwargs)
        with self.assertRaises(ValueError):
            self.registry.manifest(DIGEST + "/x")
        with self.assertRaises(ValueError):
            self.registry.download(DIGEST, True, self.path)
        with self.assertRaises(ValueError):
            self.registry.upload(DIGEST, len(RAW), self.path)
        with self.assertRaises(ValueError):
            self.registry.publish("valid", RAW)
        with self.assertRaises(ValueError):
            self.client(write=True).publish("tag?x", RAW)
        self.assertEqual(self.requests, [])

    def test_manifest_and_token_scope(self):
        self.responses.extend([private(), token(), Response(200, RAW)])
        self.assertEqual(self.registry.manifest(DIGEST), RAW)
        api, auth, get = self.requests
        self.assertEqual(api[3]["Authorization"], "Bearer fake-pat")
        self.assertTrue(auth[3]["Authorization"].startswith("Basic "))
        self.assertEqual(parse_qs(urlsplit(auth[2]).query), {
            "service": ["ghcr.io"], "scope": ["repository:demo/test-seeds:pull"]})
        self.assertEqual(get[3]["Authorization"], "Bearer opaque-token==")
        self.assertEqual(get[2], "/v2/demo/test-seeds/manifests/" + DIGEST)
        for response in (Response(200, RAW + b"x"), Response(200, b"a" * 65537),
                         Response(200, RAW, **{"Docker-Content-Digest": "wrong"}),
                         Response(200, RAW, **{"Content-Length": "99999"}), Response(307, Location="/x")):
            self.responses.extend([private(), token(), response])
            with self.assertRaises(ValueError):
                self.registry.manifest(DIGEST)

    def test_cdn_exclusive_and_integrity(self):
        url = "https://pkg-containers.githubusercontent.com/ghcr1/blobs/x?sig=a%2Fb"
        self.responses.extend([private(), token(), Response(307, Location=url), Response(200, RAW)])
        self.download()
        self.assertEqual(self.requests[-1], ("pkg-containers.githubusercontent.com", "GET",
                                             "/ghcr1/blobs/x?sig=a%2Fb", {}, None))
        self.assertEqual(self.path.read_bytes(), RAW)
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        self.responses.extend([private(), token(), Response(200, b"y" * len(RAW))])
        with self.assertRaises(ValueError):
            self.download()
        self.assertEqual(self.path.read_bytes(), RAW)
        self.path.unlink()
        for response in (Response(200, RAW[:-1]), Response(200, RAW + b"x"), Response(200, RAW.upper()),
                         Response(200, RAW, **{"Docker-Content-Digest": "wrong"}),
                         Response(206, RAW), Response(200, RAW, **{"Content-Range": "bytes 1-19/20"}),
                         Response(200, RAW, **{"Content-Length": "2"}),
                         Response(200, RAW, **{"Transfer-Encoding": "chunked", "Content-Length": str(len(RAW))})):
            self.responses.extend([private(), token(), response])
            with self.assertRaises(ValueError):
                self.download()
            self.assertFalse(self.path.exists())

    def test_redirects_and_redaction(self):
        for url in ("http://pkg-containers.githubusercontent.com/x", "https://ghcr.io/x", "/x",
                    "https://pkg-containers.githubusercontent.com.evil.invalid/a",
                    "https://pkg-containers.githubusercontent.com@evil.invalid/a"):
            self.responses.extend([private(), token(), Response(307, Location=url)])
            with self.assertRaises(ValueError):
                self.download()
        for responses in ([Response(302)], [private(), Response(307)], [private(), Response(200, b"fake-pat")],
                          [private(), Response(200, b'{"token":"fake-pat\\n"}')],
                          [private(), token(), http.client.BadStatusLine("fake-pat")],
                          [private(), token(), Response(403, b"fake-pat")],
                          [private(), token(), Response(307, Location="https://pkg-containers.githubusercontent.com/x"),
                           Response(302, Location="https://other.invalid/fake-pat")]):
            self.responses.extend(responses)
            with self.assertRaises(ValueError) as caught:
                self.download()
            self.assertNotIn("fake-pat", str(caught.exception))
            self.assertFalse(self.path.exists())

    def test_upload_and_publish(self):
        writer = self.client(write=True)
        raw = b"x" * (MODULE["BLOCK"] + 1)
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        self.path.write_bytes(raw)
        self.responses.extend([private(), token(), Response(202, Location="https://ghcr.io" + UPLOAD + "?_state=a%2Fb"),
                               private(), Response(201, **{"Docker-Content-Digest": digest}),
                               private(), token(), Response(201, **{"Docker-Content-Digest": DIGEST})])
        writer.upload(digest, len(raw), self.path)
        self.assertEqual(writer.publish("v1", RAW), DIGEST)
        self.assertEqual([req[1] for req in self.requests], ["GET", "GET", "POST", "GET", "PUT", "GET", "GET", "PUT"])
        self.assertEqual(parse_qs(urlsplit(self.requests[1][2]).query)["scope"], ["repository:demo/test-seeds:pull,push"])
        put = self.requests[4]
        self.assertEqual(put[2], UPLOAD + "?_state=a%2Fb&digest=" + digest.replace(":", "%3A"))
        self.assertEqual(put[3]["Content-Length"], str(len(raw)))
        self.assertEqual(put[4], raw)
        self.assertEqual(self.requests[-1][3]["Content-Type"], MODULE["MANIFEST"])

    def test_chunked_upload(self):
        chunk = 4 << 20
        raw = b"x" * chunk + b"yz"
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        self.path.write_bytes(raw)
        self.responses.extend([private(), token(), session("part.0"), private(),
                               session("part.1", f"0-{chunk - 1}"), session("part.2", f"0-{chunk + 1}"),
                               private(), Response(201, **{"Docker-Content-Digest": digest})])
        self.client(write=True).upload(digest, len(raw), self.path)
        first, last, check, put = self.requests[-4:]
        prefix = "/v2/demo/test-seeds/blobs/upload/part."
        for req, suffix, span, data in ((first, "0", f"0-{chunk - 1}", raw[:chunk]),
                                        (last, "1", f"{chunk}-{chunk + 1}", b"yz")):
            self.assertEqual(req[0:3], ("ghcr.io", "PATCH", prefix + suffix))
            self.assertEqual(req[3]["Content-Range"], span)
            self.assertEqual(req[3]["Content-Length"], str(len(data)))
            self.assertEqual(req[4], data)
        self.assertEqual(check[0], "api.github.com")
        self.assertEqual(put[1:3], ("PUT", prefix + "2?digest=" + digest.replace(":", "%3A")))
        self.assertEqual(put[4], b"")

    def test_chunked_upload_refusals(self):
        writer = self.client(write=True)
        self.path.write_bytes(RAW)
        span = f"0-{len(RAW) - 1}"
        wrong = session("secret")
        wrong.headers.replace_header("Docker-Upload-UUID", "other")
        for replies in ([wrong], [session("secret?")], [session("secret", "0-1")],
                        [session("first"), private(), session("secret", "0-1")],
                        [session("first"), private(), Response(416)],
                        [session("first"), private(), session("secret", span), private(id=456)]):
            self.responses.extend([private(), token(), *replies])
            with self.assertRaises(ValueError) as caught:
                writer.upload(DIGEST, len(RAW), self.path)
            self.assertNotIn("secret", str(caught.exception))
            self.assertFalse(self.responses)
        self.assertNotIn("PUT", [req[1] for req in self.requests])

    def test_upload_refusals(self):
        writer = self.client(write=True)
        self.path.write_bytes(RAW.upper())
        with self.assertRaises(ValueError):
            writer.upload(DIGEST, len(RAW), self.path)
        self.assertFalse(self.requests)
        self.path.write_bytes(RAW)
        for url in ("https://evil.invalid" + UPLOAD, "//ghcr.io" + UPLOAD, UPLOAD + "?digest=x",
                    UPLOAD + "/..", UPLOAD + "%2Ffoo", UPLOAD.replace("demo", "other")):
            self.responses.extend([private(), token(), Response(202, Location=url)])
            with self.assertRaises(ValueError):
                writer.upload(DIGEST, len(RAW), self.path)
        self.responses.extend([private(), token(), Response(202, Location=UPLOAD), private(visibility="public")])
        with self.assertRaises(ValueError):
            writer.upload(DIGEST, len(RAW), self.path)
        self.assertNotIn("PUT", [req[1] for req in self.requests])
        for response in (Response(201), Response(201, **{"Docker-Content-Digest": "wrong"}), Response(307)):
            self.responses.extend([private(), token(), response])
            with self.assertRaises(ValueError):
                writer.publish("v1", RAW)
