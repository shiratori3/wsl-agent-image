"""客体浏览器门禁：只使用合成输入和客户端替身，不打开套接字或运行下载程序。"""

import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile


ROOT = Path(__file__).resolve().parents[1]
B = runpy.run_path(str(ROOT / "lib/kvm_browser.py"))


class BrowserTests(unittest.TestCase):
    def test_driver_pins(self):
        wheels = B["WHEELS"]
        self.assertEqual(len(wheels), 4)
        self.assertEqual(len({w[2] for w in wheels}), 4)
        for url, size, digest in wheels:
            self.assertRegex(url, r"^[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/[\w.-]+\.whl$")
            self.assertRegex(digest, "^[a-f0-9]{64}$")
            self.assertTrue(0 < size < 50 << 20)
        with tempfile.TemporaryDirectory() as tmp:
            def fetch(url, dest, size):
                self.assertTrue(url.startswith("https://files.pythonhosted.org/packages/"))
                dest.write_bytes(b"bad")

            with self.assertRaises(ValueError):
                B["prepare"](Path(tmp) / "media", fetch)

    def test_guest_refuses_tampering_and_parent_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "fake.whl"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("../escape", b"bad")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            for pin in ("0" * 64, digest):
                with patch.dict(B["unpack"].__globals__, WHEELS=[(path.name, path.stat().st_size, pin)]):
                    with self.assertRaises(ValueError):
                        B["unpack"](path.parent, path.parent / "packages")
                    self.assertFalse((path.parent / "escape").exists())

    def test_runtime_from_target_only(self):
        app = runpy.run_path(str(ROOT / "assets/apps/provision.py"))
        self.assertIn(app["UPSTREAM_SHA256"]["lightpanda"], (ROOT / "lib/kvm_browser.py").read_text())
        for distro, libs in B["LIBS"].items():
            self.assertEqual(set(libs), {B["LOADER"], "libm.so.6", "libc.so.6"})
            for kind in (tarfile.REGTYPE, tarfile.SYMTYPE, None):
                data = io.BytesIO()
                with tarfile.open(fileobj=data, mode="w:gz") as archive:
                    if kind:
                        member = tarfile.TarInfo("./" + B["APP"])
                        member.type, member.size = kind, 3
                        archive.addfile(member, io.BytesIO(b"bad"))
                data.seek(0)
                with tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                    B["runtime"](data, Path(tmp), distro)

    def test_playwright_and_cdp_are_both_required(self):
        server = Mock(server_port=8123)
        driver = Mock()
        connect = driver.chromium.connect_over_cdp
        browser = connect.return_value
        page = browser.new_page.return_value
        session = page.context.new_cdp_session.return_value
        proc = Mock()
        for failure in ("goto", "javascript", "cdp", "exception", "dead", None):
            browser.reset_mock()
            proc.poll.return_value = 1 if failure == "dead" else None
            server.fetched.wait.return_value = failure != "goto"
            page.evaluate.return_value = "pending" if failure == "javascript" else "ready:42"
            reply = {"result": {"value": "wrong" if failure == "cdp" else "ready:42:cdp"}}
            if failure == "exception":
                reply["exceptionDetails"] = {}
            session.send.return_value = reply
            if failure:
                with self.assertRaises(ValueError):
                    B["exercise"](driver, server, proc)
                browser.close.assert_not_called()
            else:
                B["exercise"](driver, server, proc)
                connect.assert_called_with("ws://127.0.0.1:9222", timeout=15000)
                self.assertEqual(page.goto.call_args.args[0], "http://127.0.0.1:8123/probe")
                self.assertEqual(session.send.call_args.args[0], "Runtime.evaluate")
                browser.close.assert_called_once()

    def test_no_host_fallback(self):
        with patch("os.getuid", return_value=0), patch("subprocess.Popen") as start:
            self.assertEqual(B["main"](), 80)
            start.assert_not_called()
