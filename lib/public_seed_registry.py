"""仅按摘要匿名读取固定的 GHCR 公开种子包。"""

from contextlib import closing, contextmanager
import hashlib
import http.client
import os
from pathlib import Path
import re
import runpy
import ssl
import sys
import time
from urllib.parse import urlencode


PACKAGE = "shiratori3/wsl-agent-image-core-public"
_wire = runpy.run_path(str(Path(__file__).resolve().with_name("seed_registry.py")))
_require = _wire["_require"]
_registry = _wire["REGISTRY"]
_cdn = _wire["CDN"]
_token_path = "/token?" + urlencode({"service": _registry, "scope": f"repository:{PACKAGE}:pull"})


_RETRIES = 3
_TRANSIENT = (TimeoutError, ConnectionError, ssl.SSLEOFError, http.client.IncompleteRead)
_SAFE_ERRORS = (*_TRANSIENT, ConnectionResetError, ConnectionRefusedError, BrokenPipeError,
                http.client.RemoteDisconnected, http.client.BadStatusLine, http.client.HTTPException,
                ssl.SSLError, ssl.SSLCertVerificationError, OSError, ValueError, OverflowError)


class _Transfer:
    def __init__(self):
        self.offset = 0
        self.started = time.monotonic()
        self.next_report = self.started + 60
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")

    def report(self, error="-"):
        elapsed = time.monotonic() - self.started
        rate = self.offset / elapsed if elapsed else 0
        try:
            print(f"阶段={self.stage}/{self.step} HTTP={self.status} 异常={error} "
                  f"已收字节={self.offset} 耗时={elapsed:.2f}s 速率={rate:.0f}B/s",
                  file=sys.stderr, flush=True)
        except InterruptedError:
            raise
        except (OSError, ValueError):
            pass  # 诊断输出不能触发网络重试。

    def receive(self, operation, size):
        # 整次传输共用重试预算。写入方在生成器外执行，本地错误不会被当作断线。
        for attempt in range(_RETRIES + 1):
            try:
                yield from operation()
                self.report()
                return
            except InterruptedError:
                raise InterruptedError("公开种子请求已中止") from None
            except (OSError, http.client.HTTPException, ValueError, OverflowError) as exc:
                self.report(next((cls.__name__ for cls in _SAFE_ERRORS if type(exc) is cls), "Exception"))
                if attempt == _RETRIES or self.offset == size or not isinstance(exc, _TRANSIENT):
                    raise ValueError("公开种子请求失败或响应无效") from None
            time.sleep(2 ** attempt)

    @contextmanager
    def get(self, stage, host, target, headers, statuses=(200,)):
        # 私有客户端会折叠所有传输异常；此处保留类型直到重试决策，绝不输出原文。
        self.stage, self.step, self.status = stage, "连接", "-"
        with closing(http.client.HTTPSConnection(host, timeout=120, context=self.context)) as connection:
            connection.request("GET", target, body=None, headers=headers)
            self.step = "响应头"
            with connection.getresponse() as response:
                _require(type(response.status) is int and 100 <= response.status <= 599)
                self.status = response.status
                # 仅 CDN 的拒绝可能源于签名过期，沿用本次传输的剩余预算刷新签名。
                if self.status in (408, 429, 500, 502, 503, 504) or (host == _cdn and self.status in (401, 403)):
                    raise ConnectionError()
                _require(self.status in statuses)
                self.step = "读取"
                yield response

    def auth(self):
        with self.get("认证", _registry, _token_path, {}) as response:
            token = _wire["_json"](_wire["_small"](response)).get("token")
            _require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token))
            return {"Authorization": "Bearer " + token}

    def manifest(self, digest):
        headers = {**self.auth(), "Accept": _wire["MANIFEST"]}
        with self.get("清单", _registry, f"/v2/{PACKAGE}/manifests/{digest}", headers) as response:
            raw = _wire["_small"](response)
            _require(_wire["_digest"](raw) == digest and response.getheader("Docker-Content-Digest", digest) == digest)
            _wire["_json"](raw)
        self.offset = len(raw)
        yield raw

    @contextmanager
    def blob(self, digest):
        ranges = {"Range": f"bytes={self.offset}-"} if self.offset else {}
        status = 206 if self.offset else 200
        headers = {**self.auth(), **ranges}
        with self.get("GHCR", _registry, f"/v2/{PACKAGE}/blobs/{digest}", headers, (status, 302, 307)) as response:
            if response.status == status:
                yield response
                return
            self.step = "跳转"
            path, query = _wire["_location"](response, _cdn)
        # CDN 只接收本轮签名路径及本地生成的 Range，不继承认证，也不再跳转。
        with self.get("CDN", _cdn, path + ("?" + query if query else ""), ranges, (status,)) as response:
            yield response

    def blocks(self, digest, size, sha):
        with self.blob(digest) as response:
            self.step = "校验响应头"
            expected = f"bytes {self.offset}-{size - 1}/{size}" if self.offset else None
            _require(response.getheader("Content-Range") == expected)
            _require(_wire["_length"](response) in (None, size - self.offset))
            _require(response.getheader("Docker-Content-Digest", digest) == digest)
            self.step = "读取"
            while self.offset < size:
                block = response.read(min(size - self.offset, _wire["BLOCK"]))
                if not block:
                    raise http.client.IncompleteRead(b"")
                _require(len(block) <= size - self.offset)
                yield block
                sha.update(block)
                self.offset += len(block)
                if self.offset < size and time.monotonic() >= self.next_report:
                    self.report()
                    self.next_report = time.monotonic() + 60
            self.step = "校验长度和摘要"
            _require(not response.read(1) and "sha256:" + sha.hexdigest() == digest)


class PublicRegistry:
    def manifest(self, digest) -> bytes:
        _wire["_check_digest"](digest)
        transfer = _Transfer()
        raw, = transfer.receive(lambda: transfer.manifest(digest), None)
        return raw

    def download(self, digest, size, dest: Path):
        _wire["_check_blob"](digest, size)
        output = open(dest, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
        try:
            with output:
                transfer = _Transfer()
                sha = hashlib.sha256()
                with closing(transfer.receive(lambda: transfer.blocks(digest, size, sha), size)) as blocks:
                    for block in blocks:
                        if output.write(block) != len(block):
                            raise OSError("公开种子写入不完整")
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
