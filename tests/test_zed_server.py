"""在临时目录执行向导内嵌的 Linux 接收端，不启动 WSL。"""

import gzip
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform == "linux", "需要 Linux 目录句柄语义")
class ZedServerTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="agent-zed.")))
        source = (PROJECT / "Prepare-WSL.ps1").read_text(encoding="utf-8-sig")
        code = source.split("function Get-WslZedServerScript {", 1)[1].split("return @'\n", 1)[1].split("\n'@", 1)[0]
        # 只替换身份检查与主目录，不依赖测试机存在 agent 账号。
        self.assertEqual(code.count('os.open("/home/agent", directory)'), 1)
        self.code = code.replace('os.open("/home/agent", directory)', 'os.open(".", directory)').replace(
            'os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != "agent"', "False")
        version = "1.29.3+stable.395." + "d" * 40
        self.directory = self.home / ".zed_server"
        self.target = self.directory / ("zed-remote-server-stable-" + version)
        self.binary = b"\x7fELF\x02\x01" + bytes(10) + b"\x03\x00\x3e\x00" + bytes(range(256))
        self.args = [version, hashlib.sha256(self.binary).hexdigest()]

    def receive(self, payload=None, expected=None):
        mode = "check" if payload is None else "install"
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", self.code, mode, *self.args],
                                input=payload or b"", cwd=self.home, capture_output=True, timeout=10)
        if expected:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, f"ZED_SERVER:{expected}\n".encode())
        else:
            self.assertNotEqual(result.returncode, 0)
        self.assertFalse(list(self.directory.glob(".server-*")))

    def test_gzip_and_windows_preamble(self):
        self.receive(expected="Absent")
        self.assertFalse(self.directory.exists())
        for prefix in (b"", b"\xef\xbb\xbf"):
            with self.subTest(prefix=prefix):
                self.receive(prefix + gzip.compress(self.binary), "Installed")
                self.assertEqual(self.target.read_bytes(), self.binary)
                self.assertEqual(self.target.stat().st_mode & 0o777, 0o700)
                self.receive(expected="Ready")
                self.target.unlink()

    def test_reject_corruption_and_preserve_conflicts(self):
        self.receive(gzip.compress(self.binary + b"bad"))
        self.assertFalse(self.target.exists())
        self.target.write_bytes(b"local")
        self.receive(gzip.compress(self.binary))
        self.assertEqual(self.target.read_bytes(), b"local")
        self.target.unlink()
        self.target.symlink_to("missing")
        self.receive(gzip.compress(self.binary))
        self.assertTrue(self.target.is_symlink())
        self.assertFalse((self.directory / "missing").exists())
