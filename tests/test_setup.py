"""验证初次配置的顺序、失败隔离和非交互保护。"""

from contextlib import redirect_stdout
import errno
import io
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, call, patch


PROJECT = Path(__file__).resolve().parents[1]


class SetupTests(unittest.TestCase):
    def setUp(self):
        calls = self.calls = MagicMock()
        self.answer = self.enterContext(patch("builtins.input", return_value=""))
        with patch.dict(sys.modules, managed=calls.managed, optional=calls.optional, proxy=calls.proxy,
                        input_method=calls.input_method):
            self.setup = runpy.run_path(str(PROJECT / "assets/setup/debian13-agent-setup"))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.calls.optional.coding.return_value = []
        self.calls.proxy.configure.return_value = None
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.marker = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp))) / "configured"

    def test_once_after_password(self):
        self.assertEqual(self.setup["first"](self.marker), 0)
        self.assertEqual(self.setup["first"](self.marker), 0)
        self.assertEqual(self.calls.mock_calls, [call.managed.snapshot(), call.proxy.configure(),
                                                call.optional.coding(), call.managed.snapshot_selected()])
        self.assertIn("回车默认保留当前代理", self.output.getvalue())
        self.assertIn("[1/3] 网络代理\n已跳过网络代理设置，保留当前代理。", self.output.getvalue())

    def test_first_completion_is_reported_only_once_without_panel(self):
        self.assertEqual(self.setup["first"](self.marker, report_panel=True), 20)
        self.assertEqual(self.setup["first"](self.marker, report_panel=True), 0)
        self.calls.managed.snapshot.assert_called_once()

    def test_setup_rejects_noncontrolling_pty_before_lock(self):
        self.calls.managed.HOME = Path.home()
        with patch("os.getuid", return_value=1000), patch("os.geteuid", return_value=1000), \
                patch("os.isatty", return_value=True), patch.object(Path, "is_file", return_value=True), \
                patch("os.tcgetpgrp", side_effect=OSError(errno.ENOTTY, "not a controlling terminal")):
            with self.assertRaisesRegex(PermissionError, "前台终端"):
                self.setup["main"]([])
        self.calls.managed._directory.assert_not_called()

    def test_unavailable_proxy_does_not_block_agent(self):
        self.calls.proxy.configure.side_effect = RuntimeError("offline")
        self.assertEqual(self.setup["first"](self.marker), 1)
        self.calls.optional.coding.assert_called_once()
        self.calls.managed.snapshot_selected.assert_called_once()
        self.assertIn("待重试：网络代理：just -g proxy setup", self.output.getvalue())

    def test_next_steps_after_all_choices(self):
        self.calls.optional.coding.return_value = ["codex", "agy"]
        self.calls.proxy.configure.return_value = True
        self.answer.return_value = "1"
        with patch("subprocess.run") as run:
            self.assertEqual(self.setup["first"](self.marker), 0)
            run.assert_not_called()
        text = self.output.getvalue()
        order = ["[1/3] 网络代理", "[2/3] 编程工具", "[3/3] 中文输入法", "新终端",
                 "just -g service paseo restart", "just -g config run"]
        self.assertEqual([text.index(key) for key in order], sorted(text.index(key) for key in order))
        self.assertEqual(text.count("just -g service paseo restart"), 1)

    def test_direct_actions_keep_checks_and_skip_menu_prompts(self):
        self.calls.managed.HOME = Path.home()
        self.calls.managed.restore_targets.side_effect = runpy.run_path(
            str(PROJECT / "assets/setup/managed.py"))["restore_targets"]
        self.calls.managed._directory.return_value.__enter__.return_value = 12
        main = self.setup["main"]
        for args in (["--restore", "yes"], ["--restore", "zsh", "99.local.sh"],
                     ["--restore", "--proxy"], ["--restore", "../.zshrc"],
                     ["--first", "--proxy"], ["--report-panel"]):
            with self.assertRaises(ValueError):
                main(args)
        with patch("os.getuid", return_value=1000), patch("os.geteuid", return_value=1000), \
                patch("os.isatty", return_value=True), patch("os.tcgetpgrp", return_value=23), \
                patch("os.getpgrp", return_value=23), patch.object(Path, "is_file", return_value=True), \
                patch("os.umask"), patch("fcntl.flock"), patch("subprocess.run") as run:
            for option in ("--status", "--diff", "--history"):
                self.assertEqual(main([option]), 0)
            self.calls.proxy.status.assert_called_once()
            self.calls.optional.status.assert_called_once()
            self.calls.managed.show_diff.assert_called_once()
            self.calls.managed.show_history.assert_called_once()
            self.calls.managed.snapshot.assert_not_called()
            self.calls.managed.restore.return_value = None
            self.assertEqual(main(["--restore", ".zshrc", "01.core.sh"]), 0)
            self.calls.managed.restore.assert_called_once_with(".zshrc", "01.core.sh")
            self.calls.managed.snapshot.assert_not_called()
            self.calls.managed.restore.reset_mock()
            self.assertEqual(main(["--restore"]), 0)
            self.assertNotIn("重新加载", self.output.getvalue())
            self.assertNotIn("操作未完成", self.output.getvalue())
            self.calls.managed.restore.assert_called_once_with()
            self.calls.managed.restore.side_effect = RuntimeError("来源已变动")
            self.assertEqual(main(["--restore"]), 1)
            self.assertIn("操作未完成：来源已变动", self.output.getvalue())
            self.calls.proxy.configure.return_value = "installed"
            self.assertEqual(main(["--proxy"]), 0)
            run.assert_called_once_with(["/usr/local/bin/debian13-agent-help", "--panel-summary"], check=True)
            self.assertEqual(main(["--coding"]), 0)
            self.calls.optional.coding.assert_called_once()
            self.answer.assert_not_called()
            self.assertEqual(main(["--input"]), 0)
            self.answer.assert_called_once()

    def test_manual_summary_only_after_changes(self):
        self.answer.side_effect = ["1", "", "2", "q"]
        self.calls.optional.coding.return_value = ["codex"]
        with patch("subprocess.run") as run:
            self.assertEqual(self.setup["menu"](), 0)
            run.assert_called_once_with(["/usr/local/bin/debian13-agent-help", "--services"], check=True)
        for item in ("恢复全部受管差异", ".p10k.zsh", "不是升级", "just -g config restore 20.mise.sh",
                     "Windows 向导选项 5"):
            self.assertIn(item, self.output.getvalue())

    def test_install_only_is_not_a_proxy_switch(self):
        self.calls.proxy.configure.return_value = "installed"
        self.calls.proxy.main.return_value = 0
        with patch("subprocess.run") as run:
            self.assertEqual(self.setup["first"](self.marker, report_panel=True), 10)
            run.assert_not_called()
            self.answer.side_effect = ["1", "q"]
            self.assertEqual(self.setup["menu"](), 0)
            run.assert_called_once_with(["/usr/local/bin/debian13-agent-help", "--panel-summary"], check=True)
        self.assertNotIn("新终端将使用所选代理", self.output.getvalue())
        self.assertNotIn("待重试", self.output.getvalue())
        self.calls.proxy.main.assert_not_called()
        self.assertEqual(self.setup["first"](self.marker, report_panel=True), 0)

    def test_panel_report_survives_unrelated_failure(self):
        self.calls.proxy.configure.return_value = "installed"
        self.calls.optional.coding.side_effect = RuntimeError("offline")
        self.assertEqual(self.setup["first"](self.marker, report_panel=True), 11)
        self.calls.proxy.main.assert_not_called()

    def test_only_mihomo_configuration_displays_secret(self):
        self.calls.proxy.main.return_value = 0
        self.calls.proxy.configure.return_value = True
        for mode in ("windows", "none", "mihomo"):
            self.calls.proxy._config.return_value = (b"", {"mode": mode})
            self.answer.side_effect = ["1", "q"]
            with patch("subprocess.run") as run:
                self.assertEqual(self.setup["menu"](), 0)
                expected = "--panel-summary" if mode == "mihomo" else "--services"
                run.assert_called_once_with(["/usr/local/bin/debian13-agent-help", expected], check=True)
        self.calls.proxy.main.assert_not_called()

    def test_online_input_method_choices(self):
        self.answer.return_value = "2"
        self.assertEqual(self.setup["first"](self.marker), 0)
        self.calls.input_method.install.assert_called_once_with("wanxiang")
        self.answer.side_effect = ["6", "1", "q"]
        self.assertEqual(self.setup["menu"](), 0)
        self.calls.input_method.install.assert_called_with("luna")

    def test_interrupted_setup(self):
        self.calls.optional.coding.side_effect = EOFError
        with self.assertRaises(EOFError):
            self.setup["first"](self.marker)
        self.calls.managed.snapshot_selected.assert_called_once()
        self.assertFalse(self.marker.exists())

    def test_reject_root(self):
        with patch("os.getuid", return_value=0), self.assertRaises(PermissionError):
            self.setup["main"](["--first"])
        self.assertFalse(self.calls.mock_calls)
