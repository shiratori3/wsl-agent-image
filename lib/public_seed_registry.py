"""仅按摘要匿名读取固定的 GHCR 公开种子包。"""

from contextlib import contextmanager
import http.client
import os
from pathlib import Path
import re
import runpy
from urllib.parse import urlencode


PACKAGE = "shiratori3/wsl-agent-image-core-public"
_wire = runpy.run_path(str(Path(__file__).resolve().with_name("seed_registry.py")))
_require = _wire["_require"]
_registry = _wire["REGISTRY"]
_cdn = _wire["CDN"]
_token_path = "/token?" + urlencode({"service": _registry, "scope": f"repository:{PACKAGE}:pull"})


@contextmanager
def _get(host, target, headers, statuses=(200,)):
    # 包括创建连接、解析响应及关闭连接时携带签名 URL 或令牌的底层异常。
    try:
        with _wire["_request"](host, "GET", target, headers, statuses) as response:
            yield response
    except (ValueError, OSError, http.client.HTTPException, OverflowError):
        raise ValueError("公开种子请求失败或响应无效") from None


def _auth():
    # 不解析认证挑战，不接受调用方指定的凭据、服务或权限。
    with _get(_registry, _token_path, {}) as response:
        token = _wire["_json"](_wire["_small"](response)).get("token")
        _require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token))
        return {"Authorization": "Bearer " + token}


@contextmanager
def _blob(digest):
    with _get(_registry, f"/v2/{PACKAGE}/blobs/{digest}", _auth(), (200, 302, 307)) as response:
        if response.status == 200:
            yield response
            return
        path, query = _wire["_location"](response, _cdn)
    # CDN 只接收原始签名路径，不继承 GHCR 请求头，也不再跳转。
    with _get(_cdn, path + ("?" + query if query else ""), {}) as response:
        yield response


class PublicRegistry:
    def manifest(self, digest) -> bytes:
        _wire["_check_digest"](digest)
        headers = {**_auth(), "Accept": _wire["MANIFEST"]}
        with _get(_registry, f"/v2/{PACKAGE}/manifests/{digest}", headers) as response:
            raw = _wire["_small"](response)
            _require(_wire["_digest"](raw) == digest and response.getheader("Docker-Content-Digest", digest) == digest)
            _wire["_json"](raw)
            return raw

    def download(self, digest, size, dest: Path):
        _wire["_check_blob"](digest, size)
        output = open(dest, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
        try:
            with output, _blob(digest) as response:
                _require(_wire["_length"](response) in (None, size))
                _require(response.getheader("Docker-Content-Digest", digest) == digest)
                for block in _wire["_blocks"](response, size, digest):
                    output.write(block)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
