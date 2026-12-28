import contextlib
import importlib.util
import io
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("memory_report", PROJECT / "assets/setup/memory_report.py")
memory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(memory)


class MemoryReport(unittest.TestCase):
    def setUp(self):
        temporary = PROJECT / ".tmp"
        temporary.mkdir(exist_ok=True)
        root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=temporary, prefix="memory-report-")))
        self.enterContext(patch.object(memory, "ROOT", root))
        self.group = root / "user.slice/user-1000.slice/user@1000.service/agentapps.slice"
        self.group.mkdir(parents=True)

    def output(self, action, total=2049):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            memory.report(action, 50, 0, total)
        return output.getvalue()

    def test_check(self):
        (self.group / "memory.high").write_text("1048576\n")
        (self.group / "memory.swap.max").write_text("0\n")
        self.assertEqual(self.output("check"), "")
        self.assertIn("无法核对", self.output("check", 0))
        (self.group / "memory.high").write_text("max")
        (self.group / "memory.swap.max").write_text("1048576")
        text = self.output("check")
        self.assertEqual(text.count("不匹配"), 2)
        self.assertIn("just -g memory status", text)
        self.assertIn("当前软限：max", text)
        self.assertIn("当前 Swap 上限：1 MiB", text)

    def test_unavailable(self):
        self.group.rmdir()
        self.assertIn("委派路径", self.output("check"))
        self.assertIn("just -g memory limits", self.output("status"))
        self.assertNotIn("just -g memory limits", self.output("limits"))
        self.group.mkdir()
        (self.group / "memory.high").write_bytes(b"\xff")
        (self.group / "memory.swap.max").write_text("1" * 5000)
        self.assertEqual(self.output("check").count("异常"), 2)
        (self.group / "memory.current").write_text("0")
        status = self.output("status")
        self.assertIn("当前内存：0 MiB", status)
        self.assertIn("Swap 用量：缺失", status)
        self.assertIn("Swap 上限：缺失", status)

    def test_limits(self):
        parent = self.group.parent
        (parent / "cgroup.subtree_control").write_text("cpu memory")
        (parent.parent / "cgroup.subtree_control").write_text("")
        (parent / "memory.max").write_text("2097152")
        (self.group / "memory.high").write_text("524288")
        limits = self.output("limits")
        self.assertIn("user@1000.service → agentapps.slice：已开启", limits)
        self.assertIn("未开启", limits)
        self.assertIn("memory.max=2 MiB", limits)
        self.assertIn("目标：软限 50%", limits)
        self.assertIn("软限不匹配", limits)
        self.assertIn("用户管理器重载或启动后生效", limits)
        self.assertNotIn("just -g memory limits", limits)

    def test_top(self):
        for name, value in (("paseo.service", "0"), ("magpie-windows-web.service", "1048576")):
            service = self.group / name
            service.mkdir()
            (service / "memory.current").write_text(value)
        top = self.output("top")
        self.assertLess(top.index("magpie-windows-web.service"), top.index("paseo.service"))
        self.assertLess(top.index("paseo.service"), top.index("debian13-agent-opencode.service：缺失"))

    def test_diagnostics_fit_terminal_width(self):
        def read(path):
            if path.name == "cgroup.controllers":
                return "cpuset cpu io memory hugetlb pids rdma misc dmem " * 3
            if path.name.endswith(".pressure"):
                return "some avg10=100.00 avg60=100.00 avg300=100.00 total=" + "9" * 30
            return "18446744073709551615"

        with patch.object(memory, "ROOT", Path("/sys/fs/cgroup")), patch.object(memory, "_read", read), \
                patch.object(Path, "stat"), patch.object(Path, "open", side_effect=AssertionError):
            for action in ("limits", "status", "check", "top", "pressure"):
                for line in self.output(action).splitlines():
                    width = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line)
                    self.assertLessEqual(width, 78, line)

    def test_pressure(self):
        (self.group / "memory.pressure").write_text("some avg10=0.01\nfull avg10=0.00")
        (self.group / "memory.events").write_text("high 12\noom 0")
        pressure = self.output("pressure")
        self.assertIn("some avg10=0.01", pressure)
        self.assertIn("high 12", pressure)
        self.assertIn("memory.swap.events：\n缺失", pressure)
