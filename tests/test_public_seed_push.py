"""全程使用内存 HTTPS 替身；只有合成归档及快照落入独立临时目录。"""

import base64
from contextlib import redirect_stderr, redirect_stdout
import getpass
import gzip
import http.client
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from test_public_seed import NAME, PUBLIC, ROOT, SHA, synthetic_core
from test_public_seed_registry import Response, token


SCRIPT = ROOT / "scripts/push_public_seed.py"
CLI = runpy.run_path(str(SCRIPT))
PUSH = CLI["PUSH"]
PACKAGE = "shiratori3/wsl-agent-image-core-public"
BASE = f"/v2/{PACKAGE}"
START = BASE + "/blobs/uploads/"
SINGLE = BASE + "/blobs/upload/"
SECRET = "ghp_PRIVATEVALUE"
CONFIG = "sha256:" + SHA(b"{}")


def session(state, last=None, status=202):
    response = Response(status=status, Location=START + "id?_state=" + state)
    if last is not None:
        response.headers["Range"] = f"0-{last}"
    return response


def done(digest):
    return Response(status=201, **{"Docker-Content-Digest": digest})


class PushTests(unittest.TestCase):
    def setUp(self):
        tmp = ROOT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="test-push.")))
        self.calls = []
        self.queue = []
        self.enterContext(patch.object(http.client, "HTTPSConnection", self.connect))
        self.enterContext(patch("socket.socket", side_effect=AssertionError("禁止真实联网")))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.diagnostics = self.enterContext(redirect_stderr(io.StringIO()))

    def connect(self, host, *, timeout, context):
        self.assertEqual((host, timeout), ("ghcr.io", 19))
        self.assertTrue(context.check_hostname)
        self.assertGreater(context.cert_store_stats()["x509_ca"], 0)
        connection = Mock()
        connection.request.side_effect = lambda method, target, body, headers: self.calls.append(
            (method, target, body, headers))
        connection.getresponse.side_effect = [self.queue.pop(0)]
        return connection

    def fixture(self):
        projection = PUBLIC["PROJECTION"]
        core = self.work / "core.tar.gz"
        core.write_bytes(synthetic_core(self.work))
        image = projection["image_module"]()
        seed = self.work / NAME
        items = {name: (data, 0o644, 0, None) for name, data in projection["notices"]().items()}
        items[image["MARKER"]] = projection["MARKER"].encode(), 0o644, 0, None
        projection["TREE"]["rewrite"](core, seed, items, projection["roots"](image) | items.keys())
        return SimpleNamespace(seed=seed, seed_sha256=SHA(seed.read_bytes()), revision="a" * 40,
                               core_sha256=SHA(core.read_bytes()), result=None, result_sha256=None,
                               chunk_mib=4, timeout=19, retries=3, dry_run=False)

    def test_both_backends_match_canonical_manifest_and_private_snapshot(self):
        args = self.fixture()
        data = args.seed.read_bytes()
        for docker in (True, False):
            if docker:
                result = PUBLIC["PROJECTION"]["docker_result"](args.core_sha256)
            else:
                result = PUBLIC["BUILD"]["result"]("core", "b" * 64, args.core_sha256, "c" * 64)
                args.core_sha256 = None
                args.result = self.work / "mkosi-result.json"
                args.result.write_bytes(PUBLIC["PLAN"]["encode"](result))
                args.result.chmod(0o600)
                args.result_sha256 = SHA(args.result.read_bytes())
            raw = PUBLIC["manifest"](args.revision, result, len(data), SHA(data))
            digest = "sha256:" + SHA(raw)
            self.calls.clear()
            self.queue = [token(), session("cfg"), session("next", 1), done(CONFIG),
                          session("seed"), session("last", len(data) - 1), done("sha256:" + SHA(data)), done(digest)]

            def credential():
                args.seed.write_bytes(b"changed")
                return SECRET

            self.assertEqual(PUSH["push"](args, credential), digest)
            args.seed.write_bytes(data)
            self.assertFalse(self.queue)
            self.assertEqual([m for m, *_ in self.calls], ["GET", "POST", "PATCH", "PUT", "POST", "PATCH", "PUT", "PUT"])
            self.assertEqual(self.calls[0][1], "/token?service=ghcr.io&scope=repository%3A"
                             "shiratori3%2Fwsl-agent-image-core-public%3Apull%2Cpush")
            basic = base64.b64encode(("shiratori3:" + SECRET).encode()).decode()
            self.assertEqual(self.calls[0][3]["Authorization"], "Basic " + basic)
            for _, target, _, headers in self.calls[1:]:
                self.assertTrue(target.startswith(BASE + "/"))
                self.assertEqual(headers["Authorization"], "Bearer secret+/==")
            self.assertEqual(self.calls[2][2], b"{}")
            self.assertEqual(self.calls[5][2], data)
            self.assertEqual(self.calls[-1][1:3], (BASE + "/manifests/" + digest, raw))
            self.assertEqual(self.calls[-1][3]["Content-Type"], PUBLIC["OCI"]["MANIFEST"])
            self.assertEqual(len(json.loads(raw)["layers"]), 1)
            self.assertNotIn(SECRET, self.output.getvalue())

    def test_dry_run_and_failures_before_credentials(self):
        args = self.fixture()
        read = Mock(side_effect=AssertionError)
        args.dry_run = True
        with patch.object(PUSH["Client"], "__init__", side_effect=AssertionError):
            digest = PUSH["push"](args, read)
        self.assertIn(digest, self.output.getvalue())
        args.dry_run = False
        for field, value in (("seed_sha256", "0" * 64), ("revision", "main"), ("core_sha256", args.seed_sha256),
                             ("result_sha256", "1" * 64), ("chunk_mib", 0), ("chunk_mib", 5),
                             ("chunk_mib", 8), ("chunk_mib", True), ("chunk_mib", 1.5),
                             ("timeout", 0), ("timeout", 601), ("retries", -1), ("retries", 11)):
            with patch.object(args, field, value), self.assertRaises(ValueError):
                PUSH["push"](args, read)
        with patch.dict(PUSH["PUBLIC"], PACKAGE="shiratori3/wsl-agent-image-seeds"), self.assertRaises(ValueError):
            PUSH["push"](args, read)
        args.seed.write_bytes((self.work / "core.tar.gz").read_bytes())
        args.seed_sha256 = SHA(args.seed.read_bytes())
        with self.assertRaisesRegex(ValueError, "延后项"):
            PUSH["push"](args, read)
        read.assert_not_called()
        self.assertFalse(self.calls)

    def test_reject_trailing_gzip_member_before_credentials(self):
        args = self.fixture()
        with args.seed.open("ab") as target:
            target.write(gzip.compress(b"x" * 512))
        args.seed_sha256 = SHA(args.seed.read_bytes())
        read = Mock(side_effect=AssertionError)
        for args.dry_run in (True, False):
            with self.assertRaisesRegex(ValueError, "tar 结束块之后包含数据"):
                PUSH["push"](args, read)
        read.assert_not_called()
        self.assertFalse(self.calls)

    def test_isolated_cli_dry_run(self):
        args = self.fixture()
        forbid = """
import getpass, runpy, socket, ssl, sys
def fail(*args, **kwargs):
    raise AssertionError("禁止网络或读取令牌")
getpass.getpass = socket.socket = fail
sys.argv.pop(0)
runpy.run_path(sys.argv[0], run_name="__main__")
"""
        command = [sys.executable, "-IBS", "-c", forbid, SCRIPT, "--seed", args.seed,
                   "--seed-sha256", args.seed_sha256, "--revision", args.revision]
        expected = PUBLIC["manifest"](args.revision, PUBLIC["PROJECTION"]["docker_result"](args.core_sha256),
                                      args.seed.stat().st_size, args.seed_sha256)
        for size in (None, 1, 4):
            extra = [] if size is None else ["--chunk-mib", str(size)]
            result = subprocess.run([*command, "--dry-run", "--core-sha256", args.core_sha256, *extra], stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"分块={size or 4} MiB", result.stdout)
            self.assertIn("sha256:" + SHA(expected), result.stdout)
            self.assertIn(f"种子计划=1 片 末片={args.seed.stat().st_size} 字节", result.stdout)
        for size in ("0", "5", "8"):
            result = subprocess.run([*command, "--core-sha256", args.core_sha256, "--chunk-mib", size],
                                    stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 2, result.stderr)
        for extra in ([], ["--result", args.seed], ["--core-sha256", args.core_sha256, "--result-sha256", "0" * 64],
                      ["--core-sha256", args.core_sha256, "--result", args.seed]):
            result = subprocess.run(command + extra, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 2, result.stderr)

    def publish(self, retries=3):
        client = PUSH["Client"](19, retries)
        client.publish(lambda: SECRET, io.BytesIO(b"abcdefghij"), 10, "sha256:" + SHA(b"abcdefghij"),
                       b"manifest", "sha256:" + SHA(b"manifest"), 4)

    def prefix(self):
        return [token(), session("a"), session("b", 1), done(CONFIG), session("c")]

    def test_ghcr_single_upload_path_bound_to_latest_uuid(self):
        first, last = "opaque_A.1-x.y", "n." + "Z" * 510
        self.queue = [token(), Response(status=202, Location="https://ghcr.io" + SINGLE + first,
                                        **{"Docker-Upload-UUID": first}),
                      Response(status=202, Location=SINGLE + last, Range="0-1", **{"Docker-Upload-UUID": last}),
                      done(CONFIG)]
        client = PUSH["Client"](19, 3)
        client.login(SECRET)
        client.blob("空配置", io.BytesIO(b"{}"), 2, CONFIG, 4 << 20)
        self.assertEqual([call[:2] for call in self.calls[1:]], [
            ("POST", START), ("PATCH", SINGLE + first),
            ("PUT", SINGLE + last + "?digest=sha256%3A" + CONFIG[7:])])
        for identifier in (first, last):
            self.assertNotIn(identifier, self.diagnostics.getvalue())

    def test_reject_unbound_or_out_of_scope_ghcr_session(self):
        identifier = "opaque.abc"
        for uuids in ([], ["wrong"], [identifier, identifier], [identifier, "other"]):
            response = Response(status=202, Location=SINGLE + identifier)
            for value in uuids:
                response.headers["Docker-Upload-UUID"] = value
            self.reject([token(), response], "0/2")
        for value in ("", ".abc", "abc.", "abc..def", "a/b", "a%2Eb", "x." + "y" * 511):
            self.reject([token(), Response(status=202, Location=SINGLE + value,
                                           **{"Docker-Upload-UUID": value})], "0/2")
        for location in (SINGLE + identifier + "?", SINGLE + identifier + "?_state=x",
                         "https://private.example" + SINGLE + identifier,
                         "/v2/shiratori3/wsl-agent-image-seeds/blobs/upload/" + identifier,
                         "/v2/other/repo/blobs/upload/" + identifier, START + identifier):
            self.reject([token(), Response(status=202, Location=location,
                                           **{"Docker-Upload-UUID": identifier})], "0/2")
        self.reject([token(), session("a"), Response(status=202, Location=SINGLE + identifier, Range="0-1",
                                                    **{"Docker-Upload-UUID": "wrong"})], "0/2")

    def test_resume_only_from_confirmed_latest_location(self):
        layer = "sha256:" + SHA(b"abcdefghij")
        self.queue = self.prefix() + [session("d", 3), TimeoutError(SECRET), ConnectionResetError(),
                                      session("e", 5, 204), session("f", 9), done(layer), done("sha256:" + SHA(b"manifest"))]
        self.publish()
        self.assertFalse(self.queue)
        diagnostics = self.diagnostics.getvalue().splitlines()
        self.assertEqual(len(diagnostics), len(self.calls))
        self.assertIn("空配置/POST/初始Range HTTP=202", diagnostics[1])
        self.assertIn("空配置/PATCH/分片Range边界 HTTP=202 响应头=Location,Range 已确认偏移=2 异常=-", diagnostics[2])
        self.assertIn("瘦种子/PATCH/接收 HTTP=- 响应头=- 已确认偏移=4 异常=TimeoutError", diagnostics[6])
        self.assertIn("瘦种子/GET/恢复Range边界 HTTP=204 响应头=Location,Range 已确认偏移=6", diagnostics[8])
        self.assertIn("清单/PUT/清单摘要 HTTP=201 响应头=Docker-Content-Digest", diagnostics[-1])
        self.assertEqual([call[0] for call in self.calls[5:]], ["PATCH", "PATCH", "GET", "GET", "PATCH", "PUT", "PUT"])
        for call, state in zip(self.calls[5:10], "cddde"):
            self.assertEqual(call[1], START + "id?_state=" + state)
        self.assertEqual(self.calls[10][1], START + "id?_state=f&digest=sha256%3A" + layer[7:])
        patches = [(body, h["Content-Range"], h["Content-Length"], h["Content-Type"])
                   for method, _, body, h in self.calls[5:] if method == "PATCH"]
        self.assertEqual(patches, [(body, span, "4", "application/octet-stream")
                                   for body, span in ((b"abcd", "0-3"), (b"efgh", "4-7"), (b"ghij", "6-9"))])

    def test_server_already_received_final_patch(self):
        self.queue = self.prefix() + [session("d", 3), session("e", 7), Response(status=416),
                                      Response(status=204, Range="0-9", Location="https://ghcr.io" + START + "confirmed"),
                                      done("sha256:" + SHA(b"abcdefghij")), done("sha256:" + SHA(b"manifest"))]
        self.publish()
        self.assertEqual([call[0] for call in self.calls[-4:]], ["PATCH", "GET", "PUT", "PUT"])
        self.assertTrue(self.calls[-2][1].startswith(START + "confirmed?digest="))

    def test_416_numeric_headers_and_error_categories_are_diagnostic_only(self):
        raw = json.dumps({"errors": [
            {"code": "BLOB_UPLOAD_INVALID", "message": "invalid content range " + SECRET,
             "detail": {"signature": SECRET}},
            {"code": "SIZE_INVALID", "message": "minimum chunk length " + SECRET},
            {"code": SECRET, "message": "https://private.example/?" + SECRET},
        ]}).encode()
        response = Response(raw, status=416, Range="0-8388607", **{
            "OCI-Chunk-Min-Length": "16777216", "Set-Cookie": SECRET, "Authorization": SECRET})
        self.reject(self.prefix() + [response, Response(status=404)], "0/10")
        self.assertEqual([c[0] for c in self.calls[-2:]], ["PATCH", "GET"])
        line = self.diagnostics.getvalue().splitlines()[-2]
        self.assertIn("HTTP=416", line)
        self.assertIn("已确认偏移=0 异常=ConnectionError Range=0-8388607 OCI-Chunk-Min-Length=16777216", line)
        self.assertIn("OCI错误=BLOB_UPLOAD_INVALID/范围,SIZE_INVALID/最小长度,其他/其他", line)
        self.assertNotIn("invalid content", line)
        self.assertNotIn("Cookie", line)
        self.assertNotIn("Authorization", line)

    def test_416_malformed_or_oversized_diagnostics_preserve_failure(self):
        for span, minimum, raw in (
            ("0-1" + SECRET, SECRET, SECRET.encode()),
            ("0-01", "+123", b'{"errors":[{"code":"SIZE_INVALID","message":{}}]}'),
            ("0-1\n", "123\n", b'{"errors":[],"errors":[]}'),
            ("0-１２", "１２", b'{"errors":[null]}'),
            ("0-12345678901", "12345678901", b"x" * 100000),
        ):
            response = Response(raw, status=416, Range=span, **{"OCI-Chunk-Min-Length": minimum})
            response.read = Mock(wraps=response.read)
            self.reject(self.prefix() + [response], "0/10", retries=0)
            response.read.assert_called_once_with(65537)
            line = self.diagnostics.getvalue().splitlines()[-1]
            self.assertIn("异常=ConnectionError Range=- OCI-Chunk-Min-Length=- OCI错误=-", line)
        response = Response(status=416, Range="0-3", **{"OCI-Chunk-Min-Length": "100"})
        response.headers["Range"] = "0-3"
        response.headers["OCI-Chunk-Min-Length"] = "100"
        response.read = Mock(side_effect=TimeoutError(SECRET))
        self.reject(self.prefix() + [response], "0/10", retries=0)
        self.assertIn("异常=ConnectionError Range=- OCI-Chunk-Min-Length=- OCI错误=-",
                      self.diagnostics.getvalue().splitlines()[-1])

    def reject(self, responses, progress, retries=3):
        self.calls.clear()
        self.queue = list(responses)
        with self.assertRaises(PUSH["PushError"]) as error:
            self.publish(retries)
        self.assertFalse(self.queue)
        self.assertEqual(len(self.calls), len(responses))
        self.assertIn(progress, str(error.exception))
        for secret in (SECRET, "secret+/==", "_state=", "private.example"):
            self.assertNotIn(secret, str(error.exception) + self.output.getvalue() + self.diagnostics.getvalue())

    def test_redacted_diagnostics_for_status_parsing_and_unknown_exception(self):
        denied = Response(SECRET.encode(), status=403, Location="https://private.example/" + SECRET,
                          **{"Set-Cookie": SECRET, "Authorization": SECRET, "Content-Type": SECRET,
                             "WWW-Authenticate": SECRET, "X-" + SECRET: "test"})
        self.reject([token(), denied], "0/2")
        self.assertEqual(self.diagnostics.getvalue().splitlines()[-1],
                         "阶段=空配置/POST/状态码 HTTP=403 响应头=Location,Content-Type 已确认偏移=0 异常=ValueError")
        for location, step in (("https://private.example", "Location格式与来源"),
                               (START + "../" + SECRET, "Location路径"),
                               (START + "id?sig=" + SECRET, "Location查询参数")):
            self.reject([token(), Response(status=202, Location=location)], "0/2")
            self.assertIn(f"空配置/POST/{step} HTTP=202", self.diagnostics.getvalue().splitlines()[-1])
        self.reject([token(), session("abc"), Response(status=202, Location=START + "id", Range=SECRET)], "0/2")
        self.assertIn("空配置/PATCH/分片Range格式", self.diagnostics.getvalue().splitlines()[-1])
        self.reject([type(SECRET, (Exception,), {})(SECRET)], "认证")
        self.assertIn("异常=Exception", self.diagnostics.getvalue().splitlines()[-1])
        for value in ("Cookie", "Authorization", "Authenticate", "https://", START, "Bearer", "Basic",
                      base64.b64encode(("shiratori3:" + SECRET).encode()).decode()):
            self.assertNotIn(value, self.diagnostics.getvalue())

    def test_invalid_range_retry_budget_and_interrupt(self):
        for response in (session("x", 2, 204), session("x", 8, 204), session("x", None, 204),
                         session("x", 5, 200), Response(status=204, Range="1-5", Location=START + "id"),
                         Response(status=204, Range="0-5"), Response(status=307, Location="https://private.example")):
            self.reject(self.prefix() + [session("ok", 3), TimeoutError(), response], "4/10")
            self.assertEqual(self.calls[-1][0], "GET")
        self.reject(self.prefix() + [TimeoutError(), session("x", 0, 204)], "0/10")
        self.reject(self.prefix() + [TimeoutError(), TimeoutError()], "0/10", retries=1)
        self.reject(self.prefix() + [TimeoutError()], "0/10", retries=0)
        self.reject(self.prefix() + [session("ok", 3), KeyboardInterrupt()], "4/10")
        self.reject(self.prefix() + [session("ok", 3), InterruptedError()], "4/10")
        self.reject(self.prefix() + [session("bad", 4)], "0/10")
        self.reject(self.prefix() + [session("bad", 2)], "0/10")

    def test_no_redirect_or_untrusted_location_or_digest(self):
        for location in ("https://private.example/" + SECRET, "//private.example/path", "http://ghcr.io" + START + "id",
                         "/v2/shiratori3/wsl-agent-image-seeds/blobs/uploads/id", "/v2/other/repo/blobs/uploads/id",
                         START + "../id", START + "%2e%2e", START + "id?digest=x", START + "id?_state=x&mount=y",
                         START + "id#secret", START + "id\\x", START + "id\r\nX: test"):
            self.reject([token(), Response(status=202, Location=location)], "0/2")
        self.reject([Response(status=302, Location="https://private.example")], "认证")
        self.reject([OSError(SECRET)], "认证")
        self.reject([Response(b'{"token":"x","token":"y"}')], "认证")
        self.reject([token(), session("a"), session("b", 1), done("wrong")], "2/2")
        def full():
            return self.prefix() + [session("d", 3), session("e", 7), session("f", 9)]

        self.reject(full() + [done("wrong")], "10/10")
        self.assertFalse(any("/manifests/" in c[1] for c in self.calls))
        self.reject(full() + [done("sha256:" + SHA(b"abcdefghij")), done("wrong")], "清单")

    def test_only_pipe_or_hidden_token_and_no_cli_echo(self):
        with patch.dict(os.environ, GH_TOKEN=SECRET, GITHUB_TOKEN=SECRET), \
                patch.object(getpass, "getpass", return_value="hidden") as hidden:
            self.assertEqual(CLI["read_token"](False), "hidden")
            hidden.assert_called_once()
        with patch("os.fstat", return_value=SimpleNamespace(st_mode=0o100600)), self.assertRaises(ValueError):
            CLI["read_token"](True)
        with patch("os.fstat", return_value=SimpleNamespace(st_mode=0o010600)), \
                patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"pipe\n"))):
            self.assertEqual(CLI["read_token"](True), "pipe")
        for flag in ("--token", "--repository", "--registry"):
            result = subprocess.run([sys.executable, "-IBS", SCRIPT, flag, SECRET], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(SECRET.encode(), result.stdout + result.stderr)
