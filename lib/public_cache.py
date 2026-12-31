"""公开应用原件缓存。仅在显式下载时访问锁定站点；Git 提交另由调用方验证。"""

from contextlib import closing, contextmanager, ExitStack
import errno
import fcntl
from functools import lru_cache
import hashlib
import http.client
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import stat
import sys
import threading
import time


_MAX_SIZE = 2 << 30
_BUNDLE_LIMIT = 128 << 20
_BLOCK = 1 << 20
_NPM = "registry.npmjs.org"
# 按 https://huggingface.co/.well-known/meta.json 的 cdnDomains 逐项审核；
# 边缘节点不是存储区域。不要从域名后缀推导授权，也不跟随运行时清单扩权。
_HF_XET = {
    "aws.cdn.hf.co", "us.aws.cdn.hf.co", "us-east-1.aws.cdn.hf.co", "us-west-2.aws.cdn.hf.co",
    "eu-west-3.aws.cdn.hf.co", "ap-southeast-1.aws.cdn.hf.co",
    "us.gcp.cdn.hf.co", "us-east1.us.gcp.cdn.hf.co", "us-central1.us.gcp.cdn.hf.co",
    "us-west4.us.gcp.cdn.hf.co", "europe-west4.us.gcp.cdn.hf.co", "asia-southeast1.us.gcp.cdn.hf.co",
    "cas-bridge.xethub.hf.co", "cas-bridge.xethub-eu.hf.co",
}
_HF_LFS = {"cdn-lfs.huggingface.co", "cdn-lfs.hf.co", "cdn-lfs-us-1.hf.co", "cdn-lfs-eu-1.hf.co"}
_HF_ASSETS = _HF_XET | _HF_LFS
_REDIRECTS = {
    "github.com": {"github.com", "codeload.github.com", "release-assets.githubusercontent.com",
                   "objects.githubusercontent.com"},
    "codeload.github.com": {"codeload.github.com"},
    "raw.githubusercontent.com": {"raw.githubusercontent.com"},
    "nodejs.org": {"nodejs.org"},
    "huggingface.co": {"huggingface.co"} | _HF_ASSETS,
    _NPM: set(),
}
# 分块传输与协议 API 只供诊断识别，不授权为整文件下载目标。
_DIAGNOSTIC_HOSTS = set(_REDIRECTS).union(*_REDIRECTS.values(), {
    "transfer.xethub.hf.co", "transfer.xethub-eu.hf.co",
    "cas-server.xethub.hf.co", "cas-server.xethub-eu.hf.co",
})


class _RedirectError(ValueError):
    def __init__(self, reason, host=None):
        super().__init__(reason)
        # 未知域名也可能包含令牌；只输出本地清单内的精确主机名。
        self.detail = f" 原因={reason} 目标主机={host if host in _DIAGNOSTIC_HOSTS else '-'}"


def _target(url, origin=None):
    # 不规范化用户信息、端口、控制字符或协议相对地址；签名查询串只用于跳转。
    match = re.fullmatch(r"(https?)://([a-z0-9.-]+)(/[!-~]+)", url)
    if not match or len(url) > 16384 or "#" in url or "\\" in url:
        raise _RedirectError("地址无效")
    scheme, host, target = match.groups()
    if scheme != "https":
        raise _RedirectError("协议无效", host)
    if target.startswith("//") or {"..", "."}.intersection(target.partition("?")[0].split("/")):
        raise _RedirectError("路径无效", host)
    if origin is None:
        if host not in _REDIRECTS or not re.fullmatch(r"/[a-zA-Z0-9@._+/-]+", target):
            raise ValueError("公开下载来源无效")
    elif host not in _REDIRECTS[origin]:
        raise _RedirectError("主机未授权", host)
    elif host in _HF_XET:
        if not re.fullmatch(r"/xet-bridge-(?:us|eu)/[0-9a-f]{24}/[0-9a-f]{64}\?.+", target):
            raise _RedirectError("路径无效", host)
    elif host in _HF_LFS:
        if not re.fullmatch(r"/repos/[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{64}/[0-9a-f]{64}\?.+", target):
            raise _RedirectError("路径无效", host)
    elif host == "huggingface.co":
        # resolve-cache 用 %2F 表示仓库内的目录分隔符；只检查路径，不改写签名参数。
        path = re.sub("%2f", "/", target.partition("?")[0], flags=re.I)
        if "%" in path or "//" in path or {"..", "."}.intersection(path.split("/")):
            raise _RedirectError("路径无效", host)
    return host, target


class DownloadError(ValueError):
    """仅含本地阶段名、受信主机及受限数字；供预取入口安全展示。"""


class _Retry(Exception):
    pass


class _Attempt:
    def __init__(self, host, number):
        self.host = host
        self.number = number
        self.stage = "准备缓存"
        self.status = "-"
        self.size = 0

    def describe(self, exc):
        # 不拼接异常文本、响应头、Location、请求路径或未通过白名单的主机。
        kinds = (socket.gaierror, ssl.SSLCertVerificationError, ssl.SSLEOFError, ssl.SSLError,
                 TimeoutError, ConnectionError, http.client.IncompleteRead, http.client.HTTPException,
                 OSError, ValueError, OverflowError, TypeError)
        kind = next((cls.__name__ for cls in kinds if isinstance(exc, cls)), "Exception")
        if isinstance(exc, _Retry):
            kind = "-"
        code = exc.errno if isinstance(exc, OSError) and type(exc.errno) is int else "-"
        detail = exc.detail if isinstance(exc, _RedirectError) else ""
        return (f"阶段={self.stage} 主机={self.host} HTTP={self.status} 异常={kind} "
                f"errno={code} 已收字节={self.size} 尝试={self.number}/3{detail}")


@lru_cache(maxsize=1)
def _tls():
    # 只在首次下载时加载系统 CA；后续并发请求共享不再修改的上下文。
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    return tls


def _download(origin, target, attempt):
    host = origin
    attempt.stage = "加载CA"
    try:
        tls = _tls()
        for hop in range(5):
            attempt.host, attempt.status, attempt.stage = host, "-", "HTTPS连接"
            with closing(http.client.HTTPSConnection(host, timeout=90, context=tls)) as conn:
                headers = {"User-Agent": "wsl-agent-image"}
                if attempt.number > 1 and not hop:
                    headers["Cache-Control"] = "no-cache"
                conn.request("GET", target, headers=headers)
                attempt.stage = "响应头"
                with conn.getresponse() as response:
                    if type(response.status) is not int or not (100 <= response.status <= 599 or response.status == 618):
                        raise ValueError
                    attempt.status, attempt.stage = response.status, "HTTP状态"
                    if response.status in (301, 302, 303, 307, 308):
                        attempt.stage = "跳转校验"
                        locations = response.headers.get_all("Location", [])
                        if len(locations) != 1:
                            raise _RedirectError("响应头数量")
                        url = locations[0]
                        if url.startswith("/"):
                            url = "https://" + host + url
                        next_host, target = _target(url, origin)
                        if hop == 4:
                            raise _RedirectError("跳转次数", next_host)
                        if host in _HF_ASSETS or (next_host in _HF_ASSETS and hop != 0):
                            raise _RedirectError("禁止中继", next_host)
                        host = next_host
                        continue
                    # GitHub 的签名附件地址可能过期；只从原始锁地址重新取跳转，不复用签名。
                    signed_asset = (host in {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
                                    and "?" in target)
                    if (response.status in (408, 429, 500, 502, 503, 504)
                            or signed_asset and response.status in (401, 403, 618)):
                        raise _Retry
                    if response.status != 200:
                        raise ValueError
                    attempt.stage = "响应长度"
                    lengths = response.headers.get_all("Content-Length", [])
                    encodings = response.headers.get_all("Transfer-Encoding", [])
                    if len(lengths) > 1 or len(encodings) > 1:
                        raise ValueError
                    length = lengths[0] if lengths else None
                    encoding = encodings[0] if encodings else None
                    if encoding is not None and (encoding.lower() != "chunked" or length is not None):
                        raise ValueError
                    if length is not None and (not re.fullmatch("[0-9]{1,10}", length)
                                               or not 0 < int(length) <= _MAX_SIZE):
                        raise ValueError
                    attempt.stage = "读取正文"
                    while block := response.read(_BLOCK):
                        attempt.size += len(block)
                        yield block
                        attempt.stage = "读取正文"
                    if length is not None and attempt.size != int(length):
                        attempt.stage = "长度不符"
                        raise _Retry
                    return
    except socket.gaierror as exc:
        attempt.stage = "域名解析"
        if exc.errno == socket.EAI_AGAIN:
            raise _Retry from exc
        raise
    except (ConnectionError, TimeoutError, http.client.IncompleteRead, ssl.SSLEOFError) as exc:
        raise _Retry from exc


def _safe(info):
    if info.st_uid != os.getuid() or info.st_mode & 0o7022:
        raise ValueError("缓存属主或权限异常")


def _folder(fd):
    info = os.fstat(fd)
    _safe(info)
    if info.st_mode & 0o500 != 0o500:
        raise ValueError("缓存目录不可读或不可遍历")
    return info


@contextmanager
def _walk(parts, root=None, create=False):
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags) if root is None else os.dup(root)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if root is None or create:
                    raise
                yield None
                return
            os.close(fd)
            fd = child
            if root is not None:
                _folder(fd)
        _folder(fd)
        yield fd
    finally:
        os.close(fd)


def _spec(name, digest):
    parts = name.split("/")
    if not all(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9._+-]*", part) for part in parts):
        raise ValueError("缓存路径无效")
    if digest is None:
        if not re.fullmatch(r"apps/[a-f0-9]{40}\.bundle", name):
            raise ValueError("仅 Git bundle 可省略摘要")
        return parts, None, _BUNDLE_LIMIT
    if not re.fullmatch(r"[a-f0-9]{64}(?:[a-f0-9]{64})?", digest):
        raise ValueError("缓存摘要无效")
    return parts, hashlib.sha256() if len(digest) == 64 else hashlib.sha512(), _MAX_SIZE


def _verify(hasher, digest):
    if hasher is not None and hasher.hexdigest() != digest:
        raise ValueError("缓存原件摘要不符")


def _private_parent(parent):
    if stat.S_IMODE(_folder(parent).st_mode) != 0o700:
        raise ValueError("具名暂存需要 0700 私有目录")


def _same_file(parent, name, fd):
    return os.path.samestat(os.fstat(fd), os.stat(name, dir_fd=parent, follow_symlinks=False))


@contextmanager
def _staged(parent, attempt):
    attempt.stage = "打开匿名暂存"
    name = None
    try:
        fd = os.open(".", os.O_TMPFILE | os.O_WRONLY, 0o600, dir_fd=parent)
    except OSError as exc:
        if exc.errno not in (errno.EOPNOTSUPP, errno.ENOTSUP, errno.EINVAL, errno.EISDIR):
            raise
        # 仅在文件系统不支持匿名文件时回退；不重新解析路径，不接管同名旧暂存。
        attempt.stage = "打开私有具名暂存"
        _private_parent(parent)
        name = ".part-" + secrets.token_hex(16)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
        fd = os.open(name, flags, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb", closefd=False) as dest:
            yield dest, name
    finally:
        try:
            if name is not None:
                try:
                    if not _same_file(parent, name, fd):
                        raise ValueError("具名暂存身份发生变化")
                    os.unlink(name, dir_fd=parent)
                except FileNotFoundError:
                    pass
                except (OSError, ValueError):
                    attempt.stage = "清理具名暂存"
                    raise
        finally:
            os.close(fd)


class Cache:
    def __init__(self, path: Path, check_only: bool):
        self.path = path.absolute()
        if self.path.anchor != "/" or ".." in self.path.parts:
            raise ValueError("缓存根路径无效")
        self.check_only = check_only
        # 根目录锁隔离其他进程；同一缓存的线程不能把发布中的双链接当作损坏条目。
        self._publishing = threading.Lock()
        self._fd = None

    def __enter__(self):
        if self._fd is not None:
            raise RuntimeError("缓存已打开")
        with _walk(self.path.parts[1:]) as fd:
            lock = fcntl.LOCK_SH if self.check_only else fcntl.LOCK_EX
            fcntl.flock(fd, lock | fcntl.LOCK_NB)
            self._fd = os.dup(fd)
        return self

    def __exit__(self, *exc):
        os.close(self._fd)
        self._fd = None

    def _root(self):
        if self._fd is None:
            raise RuntimeError("缓存未打开")
        with _walk(self.path.parts[1:]) as current:
            if not os.path.samestat(_folder(self._fd), os.fstat(current)):
                raise ValueError("缓存根目录发生变化")
        return self._fd

    def _confirm(self, parent, parts):
        with _walk(parts[:-1], self._root()) as current:
            if current is None or not os.path.samestat(_folder(parent), os.fstat(current)):
                raise ValueError("缓存子目录发生变化")

    def entries(self) -> set[str]:
        return set(os.listdir(self._root()))

    @contextmanager
    def workspace(self):
        """在锁定的根内提供一次性空目录，调用方须在退出前收回所有子进程。"""
        if self.check_only:
            raise ValueError("只读检查禁止创建工作目录")
        root = self._root()
        name = ".work-" + secrets.token_hex(16)
        os.mkdir(name, 0o700, dir_fd=root)
        ref = os.open(name, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        try:
            info = os.fstat(ref)
            if stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.getuid():
                os.rmdir(name, dir_fd=root)
                raise ValueError("缓存工作目录权限异常")
            try:
                # 子进程默认关闭继承的 fd，因此通过持锁进程的 proc 路径访问。
                yield Path(f"/proc/{os.getpid()}/fd/{root}") / name
            finally:
                # 保留目录引用防止 inode 复用；不通过已被替换的上级路径清理。
                if not os.path.samestat(info, os.stat(name, dir_fd=root, follow_symlinks=False)):
                    raise ValueError("缓存工作目录发生变化")
                shutil.rmtree(name, dir_fd=root)
        finally:
            os.close(ref)

    def _inspect(self, name, digest, limit):
        parts, hasher, maximum = _spec(name, digest)
        with _walk(parts[:-1], self._root()) as parent:
            if parent is None:
                return None
            try:
                ref = os.open(parts[-1], os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
            except FileNotFoundError:
                return None
            try:
                with self._publishing:
                    info = os.fstat(ref)
                _safe(info)
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o111
                        or not info.st_mode & 0o400 or not 0 < info.st_size <= maximum
                        or (limit is not None and info.st_size > limit)):
                    raise ValueError("缓存须为独立、不可执行且大小合规的普通文件")
                data = bytearray()
                with open(f"/proc/self/fd/{ref}", "rb") as src:
                    left = info.st_size
                    while left:
                        block = src.read(min(left, _BLOCK))
                        if not block:
                            raise ValueError("缓存读取不完整")
                        if hasher is not None:
                            hasher.update(block)
                        if limit is not None:
                            data.extend(block)
                        left -= len(block)
                _verify(hasher, digest)
                self._confirm(parent, parts)
                now = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
                if not os.path.samestat(info, now) or info.st_ctime_ns != now.st_ctime_ns:
                    raise ValueError("缓存原件发生变化")
                return bytes(data)
            finally:
                os.close(ref)

    def check(self, name: str, digest: str | None) -> bool:
        return self._inspect(name, digest, None) is not None

    def read(self, name: str, digest: str | None, limit: int) -> bytes:
        if not isinstance(limit, int) or limit <= 0:
            raise ValueError("缓存读取上限无效")
        data = self._inspect(name, digest, limit)
        if data is None:
            raise FileNotFoundError(name)
        return data

    def _publish(self, name, blocks, digest, attempt):
        if self.check_only:
            raise ValueError("只读检查禁止写入缓存")
        parts, hasher, maximum = _spec(name, digest)
        with _walk(parts[:-1], self._root(), create=True) as parent:
            with ExitStack() as publication, _staged(parent, attempt) as (dest, tmp_name):
                fd = dest.fileno()
                size = 0
                for block in blocks:
                    size += len(block)
                    if size > maximum:
                        attempt.stage = "大小上限"
                        raise ValueError("缓存原件过大")
                    if hasher is not None:
                        hasher.update(block)
                    attempt.stage = "写入暂存"
                    dest.write(block)
                if not size:
                    attempt.stage = "空原件"
                    raise ValueError("缓存原件为空")
                attempt.stage = "摘要校验"
                _verify(hasher, digest)
                attempt.stage = "同步暂存"
                dest.flush()
                os.fchmod(fd, 0o600)
                os.fsync(fd)
                self._confirm(parent, parts)
                attempt.stage = "无覆盖发布"
                if tmp_name is None:
                    os.link(f"/proc/self/fd/{fd}", parts[-1], dst_dir_fd=parent, follow_symlinks=True)
                else:
                    # 只在链接到暂存清理之间持锁，不串行化下载、摘要计算或文件同步。
                    publication.enter_context(self._publishing)
                    _private_parent(parent)
                    if not _same_file(parent, tmp_name, fd) or os.fstat(fd).st_nlink != 1:
                        raise ValueError("具名暂存身份或链接数异常")
                    os.link(tmp_name, parts[-1], src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                    if not _same_file(parent, parts[-1], fd):
                        raise ValueError("缓存发布身份发生变化")
            attempt.stage = "发布后同步目录"
            os.fsync(parent)

    def store(self, name: str, source: bytes, digest: str | None):
        self._publish(name, (source,), digest, _Attempt("-", 1))

    def fetch(self, name: str, url: str, digest: str):
        if digest is None:
            raise ValueError("下载必须提供摘要")
        if self.check(name, digest):
            return
        if self.check_only:
            raise FileNotFoundError(name)
        origin, target = _target(url)
        if (origin == _NPM) != (len(digest) == 128) or (name.startswith("apps/npm/") and origin != _NPM):
            raise ValueError("npm 来源或摘要无效")
        for number in range(1, 4):
            attempt = _Attempt(origin, number)
            try:
                with closing(_download(origin, target, attempt)) as blocks:
                    self._publish(name, blocks, digest, attempt)
                return
            except _Retry as exc:
                detail = attempt.describe(exc.__cause__ or exc)
                if number == 3:
                    raise DownloadError(f"公开下载重试耗尽 {detail}") from None
                try:
                    print(f"公开下载重试 {detail}", file=sys.stderr, flush=True)
                except (OSError, ValueError):
                    pass  # 日志管道关闭不能打断重试。
                time.sleep(number)
            except (OSError, ValueError, OverflowError, TypeError, http.client.HTTPException) as exc:
                if isinstance(exc, FileExistsError) and attempt.stage == "无覆盖发布":
                    # 只接受并发发布的同一原件，仍须通过完整的缓存身份和摘要校验。
                    try:
                        if self.check(name, digest):
                            return
                    except (OSError, ValueError) as check_error:
                        attempt.stage = "并发缓存校验"
                        raise DownloadError(attempt.describe(check_error)) from None
                raise DownloadError(attempt.describe(exc)) from None
