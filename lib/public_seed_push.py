"""固定目标的公开瘦种子上传。只复用公开清单和静态校验，不复用私有包认证。"""

import base64
import gzip
import http.client
import io
import os
from pathlib import Path
import re
import runpy
import ssl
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
AUTH = "/token?" + urlencode({"service": HOST, "scope": f"repository:{PACKAGE}:pull,push"})


class PushError(Exception):
    """只携带本地阶段和已确认进度，不抄录服务端内容。"""


def require(condition):
    if not condition:
        raise ValueError("公开种子上传契约不符")


def session(response):
    path, query = WIRE["_location"](response, HOST, relative=True)
    require(path.startswith(UPLOADS) and re.fullmatch(r"[A-Za-z0-9_-]+", path[len(UPLOADS):]))
    require(not query or re.fullmatch(r"_state=(?:[A-Za-z0-9_~.+=/-]|%[0-9a-fA-F]{2})+", query))
    return path + ("?" + query if query else "")


def offset(response):
    match = re.fullmatch(r"0-(0|[1-9][0-9]{0,9})", response.getheader("Range", ""))
    require(match)
    return int(match[1]) + 1


class Client:
    def __init__(self, timeout, retries):
        self.timeout = timeout
        self.retries = retries
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
        self.stage = "认证"
        self.confirmed = self.size = 0

    def request(self, method, target, status, body=None, **headers):
        # 不跟随任何跳转，不使用环境代理或外部认证配置。响应体只读取有界的认证 JSON。
        connection = http.client.HTTPSConnection(HOST, timeout=self.timeout, context=self.context)
        try:
            connection.request(method, target, body=body, headers={"Authorization": self.auth, **headers})
            with connection.getresponse() as response:
                if response.status in (408, 429, 500, 502, 503, 504) or (method == "PATCH" and response.status == 416):
                    raise ConnectionError()
                require(response.status == status)
                if target == AUTH:
                    return WIRE["_json"](WIRE["_small"](response)).get("token")
                return response
        finally:
            connection.close()

    def login(self, token):
        require(re.fullmatch(r"[A-Za-z0-9_.-]{1,4096}", token))
        self.auth = "Basic " + base64.b64encode(("shiratori3:" + token).encode()).decode()
        bearer = self.request("GET", AUTH, 200)
        require(isinstance(bearer, str) and re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", bearer))
        self.auth = "Bearer " + bearer

    def blob(self, stage, stream, size, digest, chunk):
        self.stage, self.size, self.confirmed = stage, size, 0
        response = self.request("POST", UPLOADS, 202, b"")
        target = session(response)
        require(response.getheader("Range") in (None, "0-0"))
        retries = self.retries
        while self.confirmed < size:
            start = self.confirmed
            end = min(start + chunk, size)
            stream.seek(start)
            data = stream.read(end - start)
            require(len(data) == end - start)
            try:
                response = self.request("PATCH", target, 202, data, **{
                    "Content-Type": "application/octet-stream", "Content-Length": str(len(data)),
                    "Content-Range": f"{start}-{end - 1}"})
                target = session(response)
                require(offset(response) == end)
                self.confirmed = end
            except InterruptedError:
                raise
            except (OSError, http.client.HTTPException):
                # PATCH 结果未知：只允许查询旧会话，不能直接重放，也不新建会话。
                while True:
                    require(retries > 0)
                    retries -= 1
                    try:
                        response = self.request("GET", target, 204)
                        break
                    except InterruptedError:
                        raise
                    except (OSError, http.client.HTTPException):
                        continue
                target = session(response)
                position = offset(response)
                # 初始 0-0 也可代表尚未收取任何字节；此时不能推断已收到一字节。
                require(start <= position <= end and not (start == 0 and position == 1))
                self.confirmed = position
        target += ("&" if "?" in target else "?") + urlencode({"digest": digest})
        response = self.request("PUT", target, 201, b"", **{"Content-Type": "application/octet-stream"})
        require(response.getheader("Docker-Content-Digest") == digest)

    def publish(self, read_token, stream, size, seed_digest, raw, digest, chunk):
        try:
            self.login(read_token())
            self.blob("空配置", io.BytesIO(b"{}"), 2, WIRE["_digest"](b"{}"), chunk)
            self.blob("瘦种子", stream, size, seed_digest, chunk)
            self.stage, self.size, self.confirmed = "清单", len(raw), 0
            response = self.request("PUT", ROOT + "/manifests/" + digest, 201, raw,
                                    **{"Content-Type": OCI["MANIFEST"]})
            require(response.getheader("Docker-Content-Digest") == digest)
        except (Exception, KeyboardInterrupt):
            raise PushError(f"上传失败：{self.stage} 已确认 {self.confirmed}/{self.size} 字节；"
                            "未确认发布成功。") from None


def push(args, read_token):
    PUBLIC["PLAN"]["ordinary_user"]()
    require(PUBLIC["PACKAGE"] == PUBLIC["WIRE"]["PACKAGE"] == PACKAGE == "shiratori3/wsl-agent-image-core-public")
    require(args.seed.name == PUBLIC["NAME"] and 1 <= args.chunk_mib <= 32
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
