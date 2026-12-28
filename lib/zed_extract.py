"""先核对工具归档，再将只读输入交给断网的静态提取器。"""

from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile


HERE = Path(__file__).resolve().parent
TOOLS = json.loads((HERE / "zed_extract.json").read_bytes())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("不跟随工具下载重定向")


def acquire(item, cache):
    name, size = item["name"], item["bytes"]
    if cache is None:
        stream = urllib.request.build_opener(NoRedirect).open(item["source"], timeout=90)
    else:
        path = cache / name
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"缓存不是普通文件：{path}")
        stream = path.open("rb")
    with stream:
        raw = stream.read(size + 1)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != item["sha256"]:
        raise ValueError(f"工具长度或 SHA-256 不匹配：{name}")
    print(f"OK {name} SHA-256={item['sha256']}", flush=True)
    return io.BytesIO(raw)


def prepare(tool, cache):
    print(f"START 核对静态提取工具：{cache or 'PyPI'}", flush=True)
    source, magic, msgpack = [acquire(item, cache) for item in TOOLS]
    # 只取发行包中的库目录和两个已锁定 wheel，不运行构建、安装或启动钩子。
    with tarfile.open(fileobj=source, mode="r:gz") as archive:
        for member in archive:
            _, _, rel = member.name.partition("/")
            if member.isfile() and rel.startswith("refinery/"):
                member.name = rel
                archive.extract(member, tool, filter="data")
    if not (tool / "refinery/lib/inno/archive.py").is_file():
        raise ValueError("工具归档缺少 Inno 解析库")
    for wheel in (magic, msgpack):
        with zipfile.ZipFile(wheel) as archive:
            archive.extractall(tool)
    print("OK 静态提取工具已临时解包", flush=True)


def check_owned(work, identity, records):
    dirs = {work: identity}
    files = []
    for line in records.splitlines():
        rel, inode, size, digest = json.loads(line)
        path = work / rel
        if Path(rel).is_absolute() or ".." in path.parts or path.parent not in dirs:
            raise ValueError(f"提取记录路径越界：{rel}")
        if size is None:
            dirs[path] = inode
        else:
            files.append((path, inode, size, digest))
    for path, inode in dirs.items():
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_ino != inode:
            raise ValueError(f"提取目录身份变化：{path}")
    for path, inode, size, digest in files:
        info = path.lstat()
        if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_ino == inode and info.st_size == size):
            raise ValueError(f"提取文件身份或大小变化：{path}，实际属性={info}")
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != digest:
            raise ValueError(f"提取文件 SHA-256 变化：{path}，实际={actual}")
    return files, dirs


@contextmanager
def extract(installer, zed, root, cache, stage):
    tool = stage / "tool"
    prepare(tool, cache)
    work = Path(tempfile.mkdtemp(prefix="zed-inno-", dir=root))
    info = work.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"提取临时目录异常，请核查：{work}")
    identity = info.st_ino
    print(f"START 断网静态提取：{work} inode={identity}", flush=True)
    previous = {key: os.environ.get(key) for key in ("TEMP", "TMP")}
    records = b""
    try:
        os.environ.update(TEMP=str(work), TMP=str(work))
        if not all(os.environ[key] == str(work) for key in previous):
            raise ValueError("父进程 TEMP/TMP 核验失败")
        print(f"父进程 TEMP/TMP={work}；沙箱映射为 /out", flush=True)
        command = [
            "bwrap", "--unshare-all", "--clearenv", "--die-with-parent", "--new-session",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--dev", "/dev", "--proc", "/proc",
            "--ro-bind", str(tool), "/tool", "--ro-bind", str(installer), "/input",
            "--ro-bind", str(HERE / "zed_extract_worker.py"), "/worker.py",
            "--bind", str(work), "/out", "--setenv", "TEMP", "/out", "--setenv", "TMP", "/out",
            "--chdir", "/", "/usr/bin/python3.13", "-I", "-B", "-S", "/worker.py",
        ]
        result = subprocess.run(command, input=json.dumps(zed).encode(), stdout=subprocess.PIPE)
        records = result.stdout
        print(records.decode(errors="replace"), end="", flush=True)
        result.check_returncode()
        check_owned(work, identity, records)
        print("OK 断网静态提取及读回", flush=True)
        yield work
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        try:
            files, dirs = check_owned(work, identity, records)
            for path, *_ in files:
                path.unlink()
            for path in reversed(dirs):
                path.rmdir()
            if os.path.lexists(work):
                raise ValueError("目录仍存在")
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError(f"提取目录清理未完成，请核查 {work}：{exc}") from exc
        print(f"OK 提取目录已清理：{work}", flush=True)
