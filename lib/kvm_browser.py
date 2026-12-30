"""仅供断网 Core 客体运行的浏览器验收。宿主只调用 prepare，不安装或导入 wheel。"""

import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import zipfile


# 独立来源：livekit/agents@08db4e9e727f1ff6246d89a4c50ae1e7a9984543 的 uv.lock，另核对 PyPI。
WHEELS = (
    ("ab/f8/a35bf179e4ba2522c1893635094a64e407572547bd61528820fc0abc87fe/"
     "playwright-1.61.0-py3-none-manylinux1_x86_64.whl", 47421381,
     "54f3b39f6eab832e33458c1dd7da0b5682aedab3b09ae731b5c59fa12fd2024e"),
    ("bf/87/c298cee62df1de4ad7fec32abda73526cff347fd143a6ed4ac369246668a/"
     "greenlet-3.5.3-cp313-cp313-manylinux_2_24_x86_64.manylinux_2_28_x86_64.whl", 616786,
     "915f887cf2682b66419b879423a2e072634aa7b7dce6f3ada4957cfced3f1e9a"),
    ("a0/c4/b4d4827c93ef43c01f599ef31453ccc1c132b353284fc6c87d535c233129/"
     "pyee-13.0.1-py3-none-any.whl", 15659,
     "af2f8fede4171ef667dfded53f96e2ed0d6e6bd7ee3bb46437f77e3b57689228"),
    ("49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/"
     "typing_extensions-4.16.0-py3-none-any.whl", 45571,
     "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8"),
)
APP = "home/agent/.local/bin/lightpanda"
LIB = "usr/lib/x86_64-linux-gnu/"
LOADER = "ld-linux-x86-64.so.2"
# 分别来自 Debian 锁定的原始 WSL 和 Noble 锁定的 libc6 deb，不使用 Live 的加载器代替。
LIBS = {
    "debian": {
        LOADER: "438c546d8e8cc48496bf3a95f753051afd9db66a629a74e31a9ded71586b56e0",
        "libc.so.6": "fa430b8f298f817a266046af84a77533185ad6fc4406c7d3787b5a0a0c207826",
        "libm.so.6": "6d567d53e895273ca14a1f9dc164fc6c8d39aed2f60aa46a733c2784228915f3",
    },
    "ubuntu": {
        LOADER: "f71b2e91eeb83b69f3ab1b68cb85e1092fcf7c722782f26c4621e6b4d1e0c978",
        "libc.so.6": "18840a43bdeaf17ca5ff5d8f05c1faf72eba59697d0f272594fd35aa6d3a8e8a",
        "libm.so.6": "9741a2484ff6349e54c4ad74eae707c59f8e3e8b1cc690154b0100bb04dc0bf4",
    },
}
HOST = "127.0.0.1"
PAGE = (b'<!doctype html><meta charset="utf-8"><p id="result">pending</p>'
        b'<script>document.querySelector("#result").textContent="ready:"+(6*7)</script>')


def require(ok):
    if not ok:
        raise ValueError


def verify(path, size, digest):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == size)
    with path.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == digest)


def prepare(dest, fetch):
    dest.mkdir(mode=0o700)
    for url, size, digest in WHEELS:
        path = dest / Path(url).name
        fetch("https://files.pythonhosted.org/packages/" + url, path, size)
        verify(path, size, digest)
    (dest / "probe.py").write_bytes(Path(__file__).read_bytes())


def unpack(media, dest):
    # 只读已锁定的 wheel，逐项建立普通文件；不运行 pip、安装脚本或 .pth。
    left = 256 << 20
    for url, size, digest in WHEELS:
        path = media / Path(url).name
        verify(path, size, digest)
        with zipfile.ZipFile(path) as wheel:
            for entry in wheel.infolist():
                name = entry.filename
                require(not name.startswith("/") and ".." not in name.split("/"))
                if entry.is_dir():
                    continue
                left -= entry.file_size
                require(left >= 0)
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(wheel.read(entry))
    (dest / "playwright/driver/node").chmod(0o500)
    sys.path.insert(0, str(dest))


def runtime(stream, dest, distro):
    wanted = {LIB + name: digest for name, digest in LIBS[distro].items()}
    wanted[APP] = "8734662871929c56651670a4ce382d5a08e8aa701db5cff333fff8296a1ec120"
    seen = set()
    with tarfile.open(fileobj=stream, mode="r|gz") as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if name not in wanted:
                continue
            require(name not in seen and member.isfile() and not member.issparse() and 0 < member.size <= 80 << 20)
            data = archive.extractfile(member).read()
            require(hashlib.sha256(data).hexdigest() == wanted[name])
            path = dest / Path(name).name
            with path.open("xb") as out:
                out.write(data)
            path.chmod(0o500 if name in (APP, LIB + LOADER) else 0o400)
            seen.add(name)
    require(seen == wanted.keys())


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/probe" or self.client_address[0] != HOST:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)
        self.server.fetched.set()

    def log_message(self, *args):
        pass


def exercise(driver, server, proc):
    global stage
    stage = 85
    browser = driver.chromium.connect_over_cdp(f"ws://{HOST}:9222", timeout=15000)
    stage = 86
    page = browser.new_page()
    page.goto(f"http://{HOST}:{server.server_port}/probe", wait_until="domcontentloaded", timeout=15000)
    require(server.fetched.wait(2))
    stage = 87
    require(page.evaluate("document.querySelector('#result').textContent") == "ready:42")
    stage = 88
    session = page.context.new_cdp_session(page)
    reply = session.send("Runtime.evaluate", {"expression": "document.getElementById('result').textContent + ':cdp'",
                                               "returnByValue": True})
    require("exceptionDetails" not in reply and reply["result"]["value"] == "ready:42:cdp")
    require(proc.poll() is None)
    stage = 89
    browser.close()


def run(dest):
    global stage
    stage = 83
    from playwright.sync_api import sync_playwright

    with sync_playwright() as driver, HTTPServer((HOST, 0), Fixture) as server:
        server.fetched = threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        stage = 84
        # 已有监听者时拒绝连接，避免误把其他进程当成本次浏览器。
        with socket.socket() as check:
            check.bind((HOST, 9222))
        command = [dest / LOADER, "--inhibit-cache", "--library-path", dest, dest / "lightpanda",
                   "serve", "--host", HOST, "--port", "9222"]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, cwd=dest) as proc:
            try:
                deadline = time.monotonic() + 10
                while True:
                    require(proc.poll() is None and time.monotonic() < deadline)
                    try:
                        with socket.create_connection((HOST, 9222), timeout=1):
                            break
                    except ConnectionRefusedError:
                        time.sleep(0.1)
                exercise(driver, server, proc)
            finally:
                proc.terminate()
                server.shutdown()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def main():
    global stage
    stage = 80
    try:
        require(os.getuid() == os.getgid() == 65534 and not os.getgroups() and sys.version_info[:2] == (3, 13))
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
        require(int(status["NoNewPrivs"]) == 1 and all(int(status["Cap" + s], 16) == 0
                                                      for s in ("Bnd", "Inh", "Eff", "Prm", "Amb")))
        require([name for _, name in socket.if_nameindex()] == ["lo"] and
                "systemd.run=/mnt/pilot/guest.sh" in Path("/proc/cmdline").read_text().split())
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            os.environ.update(HOME=tmp, TMPDIR=tmp, LIGHTPANDA_DISABLE_TELEMETRY="true")
            stage = 81
            with sys.stdin.buffer as stream:
                runtime(stream, dest, sys.argv[1])
            stage = 82
            unpack(Path(__file__).parent, dest / "packages")
            run(dest)
        return 0
    except BaseException:
        return stage


if __name__ == "__main__":
    sys.exit(main())
