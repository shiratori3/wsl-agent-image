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
        self.ids = ("qoder", "trae", "workbuddy", "raccoon")
        self.calls.managed.PLUGIN_IDS = self.ids
        self.calls.managed.plugin_state.return_value = (frozenset(), False)
        self.enterContext(patch.dict(self.setup["first"].__globals__, check_plugin_files=MagicMock()))
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.marker = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp))) / "configured"

    def test_once_after_password(self):
        self.assertEqual(self.setup["first"](self.marker), 0)
        self.assertEqual(self.setup["first"](self.marker), 0)
        self.assertEqual(self.calls.mock_calls, [
            call.managed.snapshot(), call.proxy.configure(), call.optional.coding(),
            call.managed.plugin_state(), call.managed.write_plugins((frozenset(), False), set(self.ids), False),
            call.proxy._ctl("try-restart", "magpie-windows-web.service", capture_output=True, timeout=90),
            call.managed.snapshot_selected()])
        self.assertIn("回车默认保留当前代理", self.output.getvalue())
        self.assertIn("[1/4] 网络代理\n已跳过网络代理设置，保留当前代理。", self.output.getvalue())
        self.assertIn("[4/4] 预装插件", self.output.getvalue())

    def test_plugin_selection_and_restart_scope(self):
        self.answer.side_effect = ["1 1", "0 2", "a", "1 3", "", "y", "y"]
        self.setup["plugin_menu"]()
        self.calls.managed.write_plugins.assert_called_once_with(
            (frozenset(), False), {"trae", "raccoon"}, True)
        self.assertEqual([c.args for c in self.calls.proxy._ctl.call_args_list],
                         [("try-restart", "magpie-windows-web.service"), ("try-restart", "paseo.service")])

    def test_manual_noop_and_cancel_do_not_save(self):
        self.calls.managed.plugin_state.return_value = (frozenset({"trae"}), True)
        for answers in (["", ""], ["q"], ["0", "", "q"], ["a", "q"]):
            self.answer.side_effect = answers
            self.setup["plugin_menu"]()
        self.answer.side_effect = ["0", EOFError]
        with self.assertRaises(EOFError):
            self.setup["plugin_menu"]()
        self.calls.managed.write_plugins.assert_not_called()
        self.calls.proxy._ctl.assert_not_called()

    def test_disable_and_defer(self):
        before = (frozenset(self.ids), True)
        self.calls.managed.plugin_state.return_value = before
        self.answer.side_effect = ["7", "0", "", "n", "", "q"]
        self.assertEqual(self.setup["menu"](), 0)
        self.calls.managed.write_plugins.assert_called_once_with(before, set(), False)
        self.calls.proxy._ctl.assert_not_called()

    def test_restart_failure_keeps_choices_and_tries_next(self):
        self.answer.side_effect = ["", "y"]
        self.calls.proxy._ctl.side_effect = [OSError(), None]
        with self.assertRaisesRegex(RuntimeError, "配置已保留"):
            self.setup["plugin_menu"](True)
        self.calls.managed.write_plugins.assert_called_once()
        self.assertEqual(self.calls.proxy._ctl.call_count, 2)
        self.assertIn("just -g service magpie restart", self.output.getvalue())

    def test_only_better_changes_and_failed_write_never_restarts(self):
        self.answer.side_effect = ["", "y", "y", "", "y", "y"]
        self.calls.managed.write_plugins.side_effect = [ValueError("配置已变化"), None]
        with self.assertRaises(ValueError):
            self.setup["plugin_menu"]()
        self.calls.proxy._ctl.assert_not_called()
        self.setup["plugin_menu"]()
        self.calls.proxy._ctl.assert_called_once_with(
            "try-restart", "paseo.service", capture_output=True, timeout=90)

    def test_missing_plugin_does_not_trigger_install(self):
        self.calls.managed.HOME = self.marker.parent
        with self.assertRaisesRegex(ValueError, "预装入口缺失"):
            self.setup["check_plugin_files"]({"trae"}, False)

    def test_plugin_dependencies_checked_before_save(self):
        self.calls.managed.HOME = self.marker.parent
        share = self.marker.parent / ".local/share"
        for directory, old, new, files, extra, answers in (
            ("magpie/community-plugins/trae", "0.2.68", "0.2.115",
             ("index.mjs", "opencode.mjs", "opencode2.mjs", "agentv3.mjs", "v5template.json"),
             "v5bridge.mjs", ["2", "", ""]),
            ("paseo-plugins/better-paseo", "1.11.0", "1.12.0",
             ("index.client.ts", "index.server.ts", "paseo-plugin.json", "server/tasks-chunk.ts",
              "server/highlight-worker-source.ts", "server/highlight-dependencies.ts"),
             "server/locale-packs.ts", ["", "y"]),
        ):
            root = share / directory
            for name in files:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            package = root / "package.json"
            package.write_text('{"version":"' + old + '"}')
            check = self.setup["check_plugin_files"]
            check({"trae"} if old.startswith("0.") else set(), old.startswith("1."))
            package.write_text('{"version":"' + new + '"}')
            with patch.dict(self.setup["plugin_menu"].__globals__, check_plugin_files=check):
                for _ in range(2):
                    self.answer.side_effect = answers
                    with self.assertRaisesRegex(ValueError, Path(extra).name):
                        self.setup["plugin_menu"]()
                    (root / extra).touch()
            self.calls.managed.write_plugins.assert_not_called()
            self.calls.proxy._ctl.assert_not_called()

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
        self.answer.side_effect = ["1", "", ""]
        with patch("subprocess.run") as run:
            self.assertEqual(self.setup["first"](self.marker), 0)
            run.assert_not_called()
        text = self.output.getvalue()
        order = ["[1/4] 网络代理", "[2/4] 编程工具", "[3/4] 中文输入法", "[4/4] 预装插件", "新终端",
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
        self.answer.side_effect = ["2", "", ""]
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
