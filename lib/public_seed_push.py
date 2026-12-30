"""固定目标的公开瘦种子上传。只复用公开清单和静态校验，不复用私有包认证。"""

import base64
from contextlib import contextmanager
import gzip
import http.client
import io
import os
from pathlib import Path
import re
import runpy
import ssl
import sys
import tempfile
from urllib.parse import urlencode


LIB = Path(__file__).resolve().parent
PUBLIC = runpy.run_path(str(LIB / "public_seed.py"))
OCI = PUBLIC["OCI"]
WIRE = PUBLIC["WIRE"]["_wire"]
HOST = "ghcr.io"
PACKAGE = "shiratori3/wsl-agent-image-core-public"
ROOT = "/v2/" + PACKAGE
UPLOADS = ROOT + "/blobs/uploads/"
GHCR_SESSION = ROOT + "/blobs/upload/"
CHUNK_MIB = range(1, 5)
AUTH = "/token?" + urlencode({"service": HOST, "scope": f"repository:{PACKAGE}:pull,push"})
SAFE_HEADERS = ("Location", "Range", "Content-Length", "Content-Type", "Docker-Content-Digest",
                "Docker-Upload-UUID", "OCI-Chunk-Min-Length", "Retry-After")
SAFE_ERRORS = (ValueError, TypeError, OSError, InterruptedError, KeyboardInterrupt, TimeoutError,
               ConnectionError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError,
               ssl.SSLError, ssl.SSLCertVerificationError, http.client.HTTPException,
               http.client.RemoteDisconnected, http.client.BadStatusLine, http.client.IncompleteRead)
OCI_CODES = frozenset({
    "BLOB_UNKNOWN", "BLOB_UPLOAD_INVALID", "BLOB_UPLOAD_UNKNOWN", "DIGEST_INVALID", "MANIFEST_BLOB_UNKNOWN",
    "MANIFEST_INVALID", "MANIFEST_UNKNOWN", "NAME_INVALID", "NAME_UNKNOWN", "SIZE_INVALID", "UNAUTHORIZED",
    "DENIED", "UNSUPPORTED", "TOOMANYREQUESTS",
})


class PushError(Exception):
    """只携带本地阶段和已确认进度，不抄录服务端内容。"""


def require(condition):
    if not condition:
        raise ValueError("公开种子上传契约不符")


def offset(response):
    match = re.fullmatch(r"0-(0|[1-9][0-9]{0,9})", response.getheader("Range", ""))
    require(match)
    return int(match[1]) + 1


def error_summary(item):
    require(isinstance(item, dict))
    code, message = item.get("code"), item.get("message")
    require(isinstance(code, str) and isinstance(message, str))
    # 消息可能拼入签名、路径或请求内容；只返回固定分类，不摘录原文和 detail。
    text = message.lower()
    categories = (("offset", "偏移"), ("range", "范围"), ("minimum", "最小长度"),
                  ("too small", "过小"), ("too large", "过大"), ("length", "长度"),
                  ("size", "大小"), ("chunk", "分片"), ("digest", "摘要"))
    category = next((label for word, label in categories if word in text), "其他")
    return (code if code in OCI_CODES else "其他") + "/" + category


def diagnostic_416(response):
    # 仅供诊断，不作为会话确认位置或分片大小的依据。重复头合并后也不能通过正则。
    span = response.getheader("Range", "")
    minimum = response.getheader("OCI-Chunk-Min-Length", "")
    if not re.fullmatch(r"0-(?:0|[1-9][0-9]{0,9})", span):
        span = "-"
    if not re.fullmatch(r"[1-9][0-9]{0,9}", minimum):
        minimum = "-"
    try:
        # 复用 64 KiB 上限及重复键检查，最多输出四项分类。
        errors = WIRE["_json"](WIRE["_small"](response)).get("errors")
        require(isinstance(errors, list) and errors)
        summary = ",".join(error_summary(item) for item in errors[:4])
    except InterruptedError:
        raise
    except (ValueError, OSError, http.client.HTTPException, OverflowError):
        summary = "-"
    return f" Range={span} OCI-Chunk-Min-Length={minimum} OCI错误={summary}"


class Client:
    def __init__(self, timeout, retries):
        self.timeout = timeout
        self.retries = retries
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
        self.stage = "认证"
        self.confirmed = self.size = 0

    def session(self, response):
        self.step = "Location格式与来源"
        path, query = WIRE["_location"](response, HOST, relative=True)
        self.step = "Location路径"
        if path.startswith(GHCR_SESSION):
            # GHCR 的单数路径以响应头绑定不透明会话标识，不接受查询串（包括空问号）。
            identifier = path[len(GHCR_SESSION):]
            require(len(identifier) <= 512 and re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*", identifier))
            self.step = "Location查询参数"
            require("?" not in response.getheader("Location"))
            self.step = "会话标识绑定"
            require(response.headers.get_all("Docker-Upload-UUID", []) == [identifier])
            return path
        require(path.startswith(UPLOADS) and re.fullmatch(r"[A-Za-z0-9_-]+", path[len(UPLOADS):]))
        self.step = "Location查询参数"
        require(not query or re.fullmatch(r"_state=(?:[A-Za-z0-9_~.+=/-]|%[0-9a-fA-F]{2})+", query))
        return path + ("?" + query if query else "")

    @contextmanager
    def request(self, method, target, status, body=None, **headers):
        # 除状态码和 416 的严格数字字段外，只输出本地固定名称与分类。
        stage = self.stage if self.stage in ("认证", "空配置", "瘦种子", "清单") else "对象"
        verb = method if method in ("GET", "POST", "PATCH", "PUT") else "请求"
        self.step = "连接"
        code = keys = error = "-"
        detail = ""
        try:
            with self.exchange(method, target, body, headers) as response:
                self.step = "状态码"
                if type(response.status) is int and 100 <= response.status <= 599:
                    code = response.status
                keys = ",".join(k for k in SAFE_HEADERS if k in response.headers) or "-"
                if code == 416:
                    detail = diagnostic_416(response)
                if response.status in (408, 429, 500, 502, 503, 504) or (method == "PATCH" and response.status == 416):
                    raise ConnectionError()
                require(response.status == status)
                yield response
                parsed = self.step
                self.step = "关闭"
            self.step = parsed
        except (Exception, KeyboardInterrupt) as exc:
            error = next((cls.__name__ for cls in SAFE_ERRORS if type(exc) is cls), "Exception")
            raise
        finally:
            try:
                print(f"阶段={stage}/{verb}/{self.step} HTTP={code} 响应头={keys} "
                      f"已确认偏移={self.confirmed} 异常={error}{detail}", file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass  # 诊断输出失败不能触发请求重试。

    @contextmanager
    def exchange(self, method, target, body, headers):
        # 不跟随任何跳转，不使用环境代理或外部认证配置。只有限读取认证与 416 响应体。
        connection = http.client.HTTPSConnection(HOST, timeout=self.timeout, context=self.context)
        try:
            self.step = "发送"
            connection.request(method, target, body=body, headers={"Authorization": self.auth, **headers})
            self.step = "接收"
            with connection.getresponse() as response:
                yield response
        finally:
            connection.close()

    def login(self, token):
        require(re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", token))
        self.auth = "Basic " + base64.b64encode(("shiratori3:" + token).encode()).decode()
        with self.request("GET", AUTH, 200) as response:
            self.step = "读取认证响应"
            raw = WIRE["_small"](response)
            self.step = "解析认证JSON"
            bearer = WIRE["_json"](raw).get("token")
            self.step = "校验认证结果"
            require(isinstance(bearer, str) and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", bearer))
        self.auth = "Bearer " + bearer

    def blob(self, stage, stream, size, digest, chunk):
        self.stage, self.size, self.confirmed = stage, size, 0
        with self.request("POST", UPLOADS, 202, b"") as response:
            target = self.session(response)
            self.step = "初始Range"
            require(response.getheader("Range") in (None, "0-0"))
        retries = self.retries
        while self.confirmed < size:
            start = self.confirmed
            end = min(start + chunk, size)
            stream.seek(start)
            data = stream.read(end - start)
            require(len(data) == end - start)
            try:
                with self.request("PATCH", target, 202, data, **{
                    "Content-Type": "application/octet-stream", "Content-Length": str(len(data)),
                    "Content-Range": f"{start}-{end - 1}"}) as response:
                    target = self.session(response)
                    self.step = "分片Range格式"
                    position = offset(response)
                    self.step = "分片Range边界"
                    require(position == end)
                    self.confirmed = end
            except InterruptedError:
                raise
            except (OSError, http.client.HTTPException):
                # PATCH 结果未知：只允许查询旧会话，不能直接重放，也不新建会话。
                while True:
                    require(retries > 0)
                    retries -= 1
                    try:
                        with self.request("GET", target, 204) as response:
                            target = self.session(response)
                            self.step = "恢复Range格式"
                            position = offset(response)
                            self.step = "恢复Range边界"
                            # 初始 0-0 也可代表尚未收取任何字节；此时不能推断已收到一字节。
                            require(start <= position <= end and not (start == 0 and position == 1))
                            self.confirmed = position
                        break
                    except InterruptedError:
                        raise
                    except (OSError, http.client.HTTPException):
                        continue
        target += ("&" if "?" in target else "?") + urlencode({"digest": digest})
        with self.request("PUT", target, 201, b"", **{"Content-Type": "application/octet-stream"}) as response:
            self.step = "对象摘要"
            require(response.getheader("Docker-Content-Digest") == digest)

    def publish(self, read_token, stream, size, seed_digest, raw, digest, chunk):
        try:
            self.login(read_token())
            self.blob("空配置", io.BytesIO(b"{}"), 2, WIRE["_digest"](b"{}"), chunk)
            self.blob("瘦种子", stream, size, seed_digest, chunk)
            self.stage, self.size, self.confirmed = "清单", len(raw), 0
            with self.request("PUT", ROOT + "/manifests/" + digest, 201, raw,
                              **{"Content-Type": OCI["MANIFEST"]}) as response:
                self.step = "清单摘要"
                require(response.getheader("Docker-Content-Digest") == digest)
                self.confirmed = len(raw)
        except (Exception, KeyboardInterrupt):
            raise PushError(f"上传失败：{self.stage} 已确认 {self.confirmed}/{self.size} 字节；"
                            "未确认发布成功。") from None


def push(args, read_token):
    PUBLIC["PLAN"]["ordinary_user"]()
    require(PUBLIC["PACKAGE"] == PUBLIC["WIRE"]["PACKAGE"] == PACKAGE == "shiratori3/wsl-agent-image-core-public")
    require(args.seed.name == PUBLIC["NAME"] and type(args.chunk_mib) is int and args.chunk_mib in CHUNK_MIB
            and 1 <= args.timeout <= 600 and 0 <= args.retries <= 10)
    require((args.result is None) == (args.result_sha256 is None))
    require((args.result is None) != (args.core_sha256 is None))
    OCI["require_hash"](args.seed_sha256)
    OCI["require_hash"](args.revision, 40)
    if args.result is None:
        result = PUBLIC["PROJECTION"]["docker_result"](args.core_sha256)
    else:
        result = PUBLIC["BUILD"]["record"](args.result, args.result_sha256)
        require(result.get("format") == "wsl-agent-mkosi-result-v1")
    tmp = LIB.parent / ".tmp"
    tmp.mkdir(mode=0o700, exist_ok=True)
    with PUBLIC["_termination_guard"](), PUBLIC["PLAN"]["directory"](tmp), \
            tempfile.TemporaryDirectory(dir=tmp, prefix="public-push.") as work:
        seed = Path(work) / PUBLIC["NAME"]
        OCI["BACKEND"]["snapshot"](args.seed, args.seed_sha256, seed, local_public=True)
        seed.chmod(0o600)
        # 与离线装配使用同一严格解析器，检查双结束块及全部尾随数据，不落盘展开。
        with gzip.open(seed, "rb") as source, open(os.devnull, "wb") as discard:
            PUBLIC["PROJECTION"]["TREE"]["_copy_seed"](source, discard, set())
        PUBLIC["PROJECTION"]["verify"](seed, args.seed_sha256)
        size = seed.stat().st_size
        raw = PUBLIC["manifest"](args.revision, result, size, args.seed_sha256)
        digest = WIRE["_digest"](raw)
        chunk = args.chunk_mib << 20
        print(f"目标={HOST}/{PACKAGE} 后端={result['format']} 分块={args.chunk_mib} MiB "
              f"种子计划={(size + chunk - 1) // chunk} 片 末片={size % chunk or chunk} 字节 "
              f"空配置={WIRE['_digest'](b'{}')} 唯一层=sha256:{args.seed_sha256} 字节={size} "
              f"预期清单={digest}", flush=True)
        if args.dry_run:
            print("仅静态核验，未读取令牌、未联网、未上传。")
            return digest
        with seed.open("rb") as stream:
            seed.unlink()
            Client(args.timeout, args.retries).publish(read_token, stream, size, "sha256:" + args.seed_sha256,
                                                       raw, digest, chunk)
        print(f"已确认清单={digest}；未修改可见性或登记。")
        return digest
