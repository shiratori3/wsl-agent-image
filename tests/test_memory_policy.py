"""只在独立目录模拟用户管理器加载单元和 agent 保存设置。"""

import contextlib
import fcntl
import importlib.util
import io
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
SETUP = PROJECT / "assets/setup"


def module(name):
    spec = importlib.util.spec_from_file_location(name, SETUP / f"{name}.py")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class MemoryPolicy(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="memory-policy-")))
        self.policy = module("memory_policy")
        self.report = module("memory_report")
        self.managed = module("managed")
        self.enterContext(patch.dict(sys.modules, memory_policy=self.policy, memory_report=self.report,
                                    managed=self.managed))
        self.enterContext(patch.object(sys, "path", sys.path.copy()))
        self.enterContext(patch.object(os, "getuid", return_value=1000))
        self.enterContext(patch.object(os, "geteuid", return_value=1000))
        self.enterContext(patch("subprocess.run", side_effect=AssertionError("不应调用外部程序")))
        self.enterContext(patch("builtins.input", side_effect=AssertionError("不应询问用户")))
        self.report.ROOT = self.root / "cgroup"
        self.policy.MEMINFO = self.root / "meminfo"
        self.policy.CONFIG = self.root / "config/memory.json"
        self.config = self.policy.CONFIG
        self.config.parent.mkdir()
        self.capacity(7680 * 1024)
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def capacity(self, kib, swap=0):
        self.policy.MEMINFO.write_text(f"MemTotal:    {kib} kB\nMemAvailable: 123 kB\nSwapTotal: {swap} kB\n")

    def invoke(self, *args, fail=False):
        with patch.object(sys, "argv", ["memory", *args]), contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) if fail else contextlib.nullcontext():
                runpy.run_path(str(SETUP / "debian13-agent-memory"), run_name="__main__")
        return output.getvalue()

    def boot(self, high, swap):
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            normal = Path(tmp)
            with patch.object(sys, "argv", ["generator", tmp, tmp + "/early", tmp + "/late"]):
                runpy.run_path(str(SETUP / "60-debian13-agent-memory"), run_name="__main__")
            dropin = normal / "agentapps.slice.d/00-debian13-agent.conf"
            self.assertEqual(dropin.read_text(), f"[Slice]\nMemoryHigh={high}%\nMemorySwapMax={swap}M\n")
            self.assertEqual(set(normal.rglob("*")), {dropin.parent, dropin})

    def test_boundary_is_inclusive_and_swap_is_only_a_ceiling(self):
        for kib in (6 * 1024**2, 7680 * 1024 - 1, 7680 * 1024, 8 * 1024**2, 24 * 1024**2):
            with self.subTest(kib=kib):
                self.capacity(kib)
                self.boot(*((60, 512) if kib < 7680 * 1024 else (80, 1024)))
                self.assertFalse(self.config.exists())
        self.assertIn("Swap 总量 0.0 MiB", self.invoke("status"))
        self.capacity(8 * 1024**2, 256 * 1024)
        self.boot(80, 1024)
        self.assertIn("Swap 总量 256.0 MiB", self.invoke("limits"))

    def test_cold_start_independent_overrides_and_reset(self):
        self.invoke("high", "75")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.boot(75, 1024)
        self.capacity(6 * 1024**2)
        self.boot(75, 512)
        self.invoke("swap", "0")
        self.boot(75, 0)
        self.invoke("reset")
        self.assertFalse(self.config.exists())
        self.boot(60, 512)
        self.invoke("swap", "2G")
        self.boot(60, 2048)
        self.capacity(8 * 1024**2)
        self.boot(80, 2048)
        self.invoke("auto")
        self.invoke("reset")
        self.boot(80, 1024)
        self.assertFalse(self.config.exists())

    def test_live_limits_are_not_changed_by_save_or_check(self):
        group = self.report.ROOT / self.report.GROUP
        group.mkdir(parents=True)
        (group / "memory.high").write_text(str(6144 * 1024**2))
        (group / "memory.swap.max").write_text(str(1024**3))
        self.assertEqual(self.invoke("check"), "")
        self.assertEqual(self.errors.getvalue(), "")
        saved = self.invoke("high", "45")
        self.assertEqual([line.split()[0] for line in saved.splitlines()
                          if line.startswith(("START", "OK", "RESULT"))], ["START", "OK", "RESULT"])
        self.assertIn("high 自定义，swap 自动", saved)
        self.assertIn("下次启动或重载", saved)
        self.assertIn("未重启或重载", saved)
        self.invoke("swap", "128M")
        before = self.config.read_bytes()
        text = self.invoke("status")
        self.assertIn("下次应用：软阈值 45%，交换上限 128 MiB", text)
        self.assertIn("high 自定义，swap 自定义", text)
        self.assertIn("当前软限：6144 MiB", text)
        self.assertIn("当前 Swap 上限：1024 MiB", text)
        self.assertEqual(self.invoke("check").count("不匹配"), 2)
        (group / "memory.high").unlink()
        self.assertIn("降级", self.invoke("check"))
        self.assertEqual(before, self.config.read_bytes())

    def test_invalid_values_explain_the_specific_format(self):
        for action, value, message in (("high", "45%", "不带 %"), ("high", "045", "前导零"),
                                       ("high", "101", "1 到 100"), ("swap", "1g", "大写"),
                                       ("swap", "00M", "前导零"), ("swap", "0G", "不带单位"),
                                       ("swap", "1025G", "1048576M"), ("swap", "9" * 5000 + "M", "1024G")):
            with self.subTest(value=value[:10]), self.assertRaisesRegex(self.policy.UsageError, message):
                self.policy.update({}, action, [value])

    def test_corrupt_preferences_are_reported_even_if_live_limits_match_defaults(self):
        group = self.report.ROOT / self.report.GROUP
        group.mkdir(parents=True)
        (group / "memory.high").write_text(str(6144 * 1024**2))
        (group / "memory.swap.max").write_text(str(1024**3))
        self.config.write_bytes(b"not-json")
        text = self.invoke("check")
        self.assertIn("内存偏好异常", text)
        self.assertIn("just -g memory status", text)
        self.assertEqual(self.config.read_bytes(), b"not-json")

    def test_arguments_and_identity(self):
        for pct in ("1", "100"):
            self.invoke("high", pct)
        for amount in ("1M", "1G", "1048576M", "1024G"):
            self.invoke("swap", amount)
        before = self.config.read_bytes()
        for action, values in (
            ("high", ["0", "101", "01", "-1", " 1", "20%", "80\nMemoryMax=1M", "９", "1.5"]),
            ("swap", ["0M", "1", "01G", "1GB", "1m", "1025G", "1048577M", "1" * 5000, "$(false)"]),
        ):
            for value in values:
                self.invoke(action, value, fail=True)
        for args in ([], ["reset", "x"], ["swap"], ["high", "1", "2"], ["top", "x"], ["other"]):
            self.invoke(*args, fail=True)
        with patch.object(os, "geteuid", return_value=0):
            self.invoke("reset", fail=True)
            self.policy.generate(self.root)
            self.assertFalse((self.root / "agentapps.slice.d").exists())
        self.assertEqual(before, self.config.read_bytes())

    def test_bad_preferences_are_never_replaced_or_interpreted(self):
        for data in (b"x" * 1025, b"[]", b"{}", b"not-json", b'{"format":"unknown","high":75}',
                     b'{"format":"debian13-agent-memory-v1","swap_mib":-1}',
                     b'{"format":"debian13-agent-memory-v1","high":true}',
                     b'{"format":"debian13-agent-memory-v1","high":75,"high":50}',
                     b'{"format":"debian13-agent-memory-v1","future":1}'):
            self.config.write_bytes(data)
            self.boot(80, 1024)
            self.invoke("reset", fail=True)
            self.invoke("high", "75", fail=True)
            self.assertEqual(self.config.read_bytes(), data)
        self.assertIn("采用自动模式", self.errors.getvalue())
        self.config.unlink()
        self.policy.MEMINFO.write_text("MemTotal: bad\n")
        self.boot(60, 512)

    def test_meminfo_missing_does_not_prevent_diagnosis_or_reset(self):
        self.policy.MEMINFO.unlink()
        group = self.report.ROOT / self.report.GROUP
        group.mkdir(parents=True)
        (group / "memory.high").write_text(str(4096 * 1024**2))
        (group / "memory.pressure").write_text("some avg10=0.42")
        for action in ("check", "status", "limits"):
            text = self.invoke(action)
            self.assertIn("4096 MiB", text)
            self.assertIn("MemTotal 未知", text)
        self.assertIn("avg10=0.42", self.invoke("pressure"))
        self.assertIn("paseo.service", self.invoke("top"))
        self.invoke("high", "75")
        self.boot(75, 512)
        self.invoke("reset")
        self.assertFalse(self.config.exists())

    def test_concurrent_first_creation_and_existing_edit_are_preserved(self):
        original = os.link

        def create_other(*args, **kwargs):
            self.config.write_bytes(b"other")
            original(*args, **kwargs)

        with patch.object(os, "link", create_other):
            self.invoke("high", "75", fail=True)
        self.assertEqual(self.config.read_bytes(), b"other")
        self.config.unlink()
        self.invoke("swap", "1G")
        chmod = os.fchmod

        def edit_other(fd, mode):
            self.config.write_bytes(b"other edit")
            chmod(fd, mode)

        with patch.object(os, "fchmod", edit_other):
            self.invoke("swap", "128M", fail=True)
        self.assertEqual(self.config.read_bytes(), b"other edit")
        self.assertEqual(list(self.config.parent.iterdir()), [self.config])

    def test_links_and_locked_directory(self):
        other = self.root / "other"
        self.invoke("swap", "128M")
        self.config.rename(other)
        self.config.symlink_to(other)
        self.invoke("reset", fail=True)
        self.boot(80, 1024)
        self.config.unlink()
        os.link(other, self.config)
        self.invoke("high", "75", fail=True)
        self.config.unlink()
        self.config.parent.rmdir()
        self.config.parent.symlink_to(self.root)
        self.invoke("high", "75", fail=True)
        self.assertFalse((self.root / self.config.name).exists())
        self.config.parent.unlink()
        self.config.parent.mkdir()
        with self.managed._directory(self.config.parent) as parent:
            fcntl.flock(parent, fcntl.LOCK_EX)
            self.invoke("high", "75", fail=True)
            self.boot(80, 1024)
        self.assertEqual(list(self.config.parent.iterdir()), [])
