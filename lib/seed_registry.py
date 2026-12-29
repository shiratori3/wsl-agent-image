"""种子专用的私有 GHCR 传输；不读取 Docker 配置，也不使用环境代理。"""

import base64
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import ssl
import stat
from urllib.parse import urlencode, urlsplit


REGISTRY = "ghcr.io"
CDN = "pkg-containers.githubusercontent.com"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
LIMIT = 64 * 1024
BLOCK = 1024 * 1024
OWNER = r"[a-z0-9](?:-?[a-z0-9])*"


def _require(ok, message="GHCR 响应不符合预期"):
    if not ok:
        raise ValueError(message)


def _digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _check_digest(digest):
    _require(re.fullmatch(r"sha256:[0-9a-f]{64}", digest), "种子摘要格式错误")


def _check_blob(digest, size):
    _check_digest(digest)
    _require(type(size) is int and 0 < size <= 2**63 - 1, "种子大小无效")


@contextmanager
def _request(host, method, target, headers, statuses, body=None):
    # 直接发起单次 HTTPS 请求。异常可能夹带签名 URL、响应头或认证字段。
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    # Debian / Ubuntu 系统证书包；不让 SSL_CERT_FILE 或 SSL_CERT_DIR 替换信任根。
    context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    connection = http.client.HTTPSConnection(host, timeout=120, context=context)
    try:
        connection.request(method, target, body=body, headers=headers)
        with connection.getresponse() as response:
            _require(response.status in statuses, f"GHCR 请求失败（HTTP {response.status}）")
            yield response
    except (OSError, http.client.HTTPException, UnicodeError, OverflowError):
        raise ValueError("GHCR 传输失败") from None
    finally:
        connection.close()


def _length(response):
    length = response.getheader("Content-Length")
    encoding = response.getheader("Transfer-Encoding")
    _require(encoding is None or (encoding.lower() == "chunked" and length is None))
    _require(response.getheader("Content-Encoding", "identity").lower() == "identity")
    if length is not None:
        _require(re.fullmatch(r"[0-9]{1,19}", length))
        return int(length)


def _small(response):
    length = _length(response)
    _require(length is None or length <= LIMIT, "GHCR 响应过大")
    raw = response.read(LIMIT + 1)
    _require(len(raw) <= LIMIT and (length is None or len(raw) == length))
    return raw


def _unique_object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _json(raw):
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise ValueError("GHCR JSON 响应无效") from None
    _require(isinstance(data, dict))
    return data


def _location(response, host, *, relative=False):
    values = response.headers.get_all("Location", [])
    _require(len(values) == 1)
    url = values[0]
    _require(re.fullmatch(r"[\x21-\x7e]+", url) and "\\" not in url and "#" not in url)
    _require(url.startswith(f"https://{host}/") or (relative and url.startswith("/") and not url.startswith("//")))
    parts = urlsplit(url)
    _require(parts.netloc in ("", host) and parts.path.startswith("/") and not parts.path.startswith("//"))
    return parts.path, parts.query


def _blocks(stream, size, digest):
    sha = hashlib.sha256()
    while size:
        block = stream.read(min(size, BLOCK))
        _require(block, "种子内容截断")
        size -= len(block)
        sha.update(block)
        yield block
    _require(not stream.read(1) and "sha256:" + sha.hexdigest() == digest, "种子大小或摘要不符")


class Registry:
    """写入需显式 write=True，凭据需对目标包有读写权限；Colab 必须用 readonly_pat=True。"""

    def __init__(self, repository, username, token, *, write=False, readonly_pat=False):
        owner, _, name = repository.partition("/")
        _require(len(owner) <= 39 and re.fullmatch(OWNER, owner) and len(repository) <= 255
                 and re.fullmatch(r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*", name),
                 "GHCR 仓库必须为小写 owner/name")
        _require(re.fullmatch(r"[A-Za-z0-9_-]{1,100}(?:\[bot\])?", username)
                 and re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", token), "GHCR 认证参数无效")
        _require(type(write) is bool and type(readonly_pat) is bool and not (write and readonly_pat),
                 "GHCR 权限模式冲突")
        self._readonly_pat = readonly_pat
        self._owner, self._name = owner, name
        self._repository = repository
        self._root = f"/v2/{repository}"
        self._username, self._token = username, token
        self._write = write
        self._package_id = None

    @property
    def package_id(self):
        """仅在服务端确认私有包后可与独立审批的包 ID 对照。"""
        return self._package_id

    def private(self):
        """个人私有包需所有者本人的令牌；两种入口均核验实际所有者并锁定包 ID。"""
        headers = {"Authorization": f"Bearer {self._token}", "User-Agent": "wsl-agent-image",
                   "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        account = "user" if self._username.lower() == self._owner else f"orgs/{self._owner}"
        target = f"/{account}/packages/container/{self._name}"
        with _request("api.github.com", "GET", target, headers, (200,)) as response:
            scopes = sorted(item.strip() for item in response.getheader("X-OAuth-Scopes", "").split(","))
            if self._readonly_pat:
                _require(scopes == ["read:packages"],
                         "必须使用仅含 read:packages 权限的 classic PAT")
            elif self._write and self._token.startswith("ghp_"):
                _require(scopes in (["write:packages"], ["read:packages", "write:packages"]),
                         "写入用 classic PAT 必须有 write:packages，且只能附加 read:packages")
            package = _json(_small(response))
        owner = package.get("owner")
        _require(isinstance(owner, dict) and isinstance(owner.get("login"), str)
                 and owner["login"].lower() == self._owner and package.get("name") == self._name
                 and package.get("package_type") == "container" and package.get("visibility") == "private",
                 "GitHub 包身份或私有可见性不符")
        package_id = package.get("id")
        _require(type(package_id) is int and package_id > 0 and self._package_id in (None, package_id),
                 "GitHub 包 ID 无效或已变化")
        self._package_id = package_id
        return True

    def _auth(self, *, push=False):
        _require(not push or self._write, "只读 GHCR 会话")
        self.private()
        scope = "pull,push" if push else "pull"
        query = urlencode({"service": REGISTRY, "scope": f"repository:{self._repository}:{scope}"})
        basic = base64.b64encode(f"{self._username}:{self._token}".encode()).decode()
        with _request(REGISTRY, "GET", "/token?" + query, {"Authorization": "Basic " + basic}, (200,)) as response:
            token = _json(_small(response)).get("token")
        _require(isinstance(token, str) and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token))
        return {"Authorization": "Bearer " + token}

    def manifest(self, digest) -> bytes:
        _check_digest(digest)
        headers = {**self._auth(), "Accept": MANIFEST}
        with _request(REGISTRY, "GET", f"{self._root}/manifests/{digest}", headers, (200,)) as response:
            raw = _small(response)
            _require(raw and _digest(raw) == digest and response.getheader("Docker-Content-Digest", digest) == digest,
                     "种子清单摘要不符")
            _json(raw)
            return raw

    @contextmanager
    def _blob(self, digest):
        target = f"{self._root}/blobs/{digest}"
        with _request(REGISTRY, "GET", target, self._auth(), (200, 302, 307)) as response:
            if response.status == 200:
                yield response
                return
            path, query = _location(response, CDN)
        # 只接受一次到固定 CDN 的跳转，签名参数原样保留，不继承任何请求头。
        with _request(CDN, "GET", path + ("?" + query if query else ""), {}, (200,)) as response:
            yield response

    def download(self, digest, size, dest: Path):
        _check_blob(digest, size)
        with self._blob(digest) as response:
            _require(_length(response) in (None, size), "种子大小不符")
            _require(response.getheader("Docker-Content-Digest", digest) == digest, "种子响应摘要不符")
            output = open(dest, "xb", opener=lambda path, flags: os.open(path, flags, 0o600))
            try:
                with output:
                    for block in _blocks(response, size, digest):
                        output.write(block)
            except BaseException:
                dest.unlink(missing_ok=True)
                raise

    def _upload_target(self, response, digest):
        path, query = _location(response, REGISTRY, relative=True)
        prefix = self._root + "/blobs/uploads/"
        _require(path.startswith(prefix) and re.fullmatch(r"[A-Za-z0-9_-]+", path[len(prefix):]))
        # 不改写服务端状态或接受第二个摘要、挂载和跨库参数。
        if query:
            _require(re.fullmatch(r"_state=[A-Za-z0-9_~.+/%=-]+", query))
        return path + "?" + (query + "&" if query else "") + urlencode({"digest": digest})

    def upload(self, digest, size, source: Path):
        _check_blob(digest, size)
        _require(self._write, "只读 GHCR 会话")
        with source.open("rb") as stream:
            info = os.fstat(stream.fileno())
            _require(stat.S_ISREG(info.st_mode) and info.st_size == size, "种子源文件无效")
            for _ in _blocks(stream, size, digest):
                pass
            stream.seek(0)
            headers = self._auth(push=True)
            with _request(REGISTRY, "POST", self._root + "/blobs/uploads/", headers, (202,), b"") as response:
                target = self._upload_target(response, digest)
            self.private()
            headers = {**headers, "Content-Type": "application/octet-stream", "Content-Length": str(size)}
            with _request(REGISTRY, "PUT", target, headers, (201,), _blocks(stream, size, digest)) as response:
                _require(response.getheader("Docker-Content-Digest") == digest, "上传摘要未确认")

    def publish(self, tag, raw: bytes) -> str:
        _require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", tag), "GHCR 标签无效")
        _require(isinstance(raw, bytes) and 0 < len(raw) <= LIMIT, "种子清单大小无效")
        _json(raw)
        digest = _digest(raw)
        headers = {**self._auth(push=True), "Content-Type": MANIFEST}
        with _request(REGISTRY, "PUT", f"{self._root}/manifests/{tag}", headers, (201,), raw) as response:
            _require(response.getheader("Docker-Content-Digest") == digest, "发布摘要未确认")
        return digest
