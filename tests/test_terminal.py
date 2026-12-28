"""用隔离的伪终端与命令替身验证系统级启动入口，不运行 WSL。"""

import errno
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import os
from pathlib import Path
import pty
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]
LOADER = SourceFileLoader("terminal", str(PROJECT / "assets/base/debian13-agent-terminal"))
terminal = module_from_spec(spec_from_loader(LOADER.name, LOADER))
LOADER.exec_module(terminal)


class TerminalTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        workspace = tempfile.TemporaryDirectory(dir=tmp, prefix="debian13-agent-terminal.")
        self.addCleanup(workspace.cleanup)
        self.home = Path(workspace.name)
        self.enterContext(patch.multiple(terminal, READY=self.home / "ready", MARKER=self.home / "image"))
        terminal.MARKER.write_bytes(b"debian13-agent-v1\n")
        self.stdout = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.enterContext(patch.object(terminal, "os"))
        self.enterContext(patch.object(terminal, "pwd"))
        self.enterContext(patch.object(terminal, "CONFIGURED", self.home / "configured"))
        self.enterContext(patch.object(terminal, "grp"))
        self.flush = self.enterContext(patch.object(terminal.termios, "tcflush"))
        terminal.os.getuid.return_value = terminal.os.geteuid.return_value = 1000
        terminal.os.isatty.return_value = terminal.os.access.return_value = True
        terminal.os.stat.return_value = SimpleNamespace(st_dev=42)
        terminal.os.getpid.return_value = 123
        terminal.os.tcgetpgrp.return_value = terminal.os.getpgrp.return_value = 123
        terminal.os.environ = {"WSL_DISTRO_NAME": "Test's Copy", "WSL_INTEROP": "/run/WSL/3_interop",
                               "WSLENV": "UNTRUSTED/u", "PATH": "/untrusted"}
        terminal.pwd.getpwuid.return_value.pw_name = "agent"
        terminal.grp.getgrnam.return_value.gr_gid = 27
        terminal.os.getgroups.return_value = [1000]

    def test_agent_uses_exact_argv_and_checks_local_result_on_retry(self):
        with patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "未完成"):
                terminal.main()
            run.assert_called_once_with([
                "/usr/local/bin/wsl.exe", "--distribution", "Test's Copy",
                "--user", "root", "--cd", "/", "--exec",
                "/usr/local/sbin/debian13-agent-init", "--root-device=42", "--terminal-pid=123",
            ], cwd="/", env={**terminal.ENV, "WSL_INTEROP": "/run/WSL/3_interop"},
               stdin=subprocess.DEVNULL, check=True)
            def launch(args, **kwargs):
                if args[0] == terminal.WSL:
                    terminal.READY.touch()
                elif args[0].endswith("agent-setup"):
                    terminal.CONFIGURED.touch()
                    return SimpleNamespace(returncode=10)
            run.side_effect = launch
            terminal.main()
            self.assertEqual([c.args[0] for c in run.call_args_list[2:]], [
                ["/usr/local/bin/debian13-agent-setup", "--first", "--report-panel"],
                [terminal.HELP, "--services", "--wait"],
                ["/home/agent/.local/bin/paseo-password", "--first"],
                ["/home/agent/.local/bin/magpie-password", "--first"],
                [terminal.HELP, "--panel-footer"],
            ])
            self.assertEqual(self.stdout.getvalue().count("RESULT"), 1)
            self.assertIn("手动使用 sudo", self.stdout.getvalue())
            self.assertNotIn("重启", self.stdout.getvalue())
            self.assertEqual(self.flush.call_count, 3)
            terminal.os.getgroups.return_value = [1000, 27]
            terminal.main()
            self.assertEqual(run.call_count, 7)

    def test_optional_and_service_failures_do_not_reenter_account_setup(self):
        def launch(args, **kwargs):
            if args[0] == terminal.WSL:
                terminal.READY.touch()
            elif args[0].startswith("/usr/local/bin"):
                raise subprocess.CalledProcessError(1, args)
        with patch.object(subprocess, "run", side_effect=launch) as run:
            terminal.main()
            self.assertFalse(any("--first" in c.args[0] and c.args[0][0].endswith("-password")
                                 for c in run.call_args_list))
            self.assertIn("服务尚未确认就绪", self.stdout.getvalue())
            self.assertIn("部分可选配置未完成", self.stdout.getvalue())
            run.reset_mock()
            terminal.main()
            self.assertEqual([c.args[0][0] for c in run.call_args_list],
                             ["/usr/local/bin/debian13-agent-setup", terminal.HELP, terminal.HELP])
            self.assertEqual(run.call_args.args[0], [terminal.HELP, "--footer"])

    def test_concurrent_setup_already_completed_does_not_reveal(self):
        with patch.object(subprocess, "run") as run:
            run.return_value.returncode = 0
            terminal.setup(just_initialized=True)
            self.assertEqual([c.args[0][0] for c in run.call_args_list],
                             ["/usr/local/bin/debian13-agent-setup", terminal.HELP, terminal.HELP])
            self.assertIn("just -g passwd paseo show", self.stdout.getvalue())
            self.assertIn("just -g passwd magpie show", self.stdout.getvalue())

    def test_noncontrolling_pty_skips_hook_but_manual_reports(self):
        terminal.os.tcgetpgrp.side_effect = OSError(errno.ENOTTY, "not a controlling terminal")
        with patch.object(subprocess, "run") as run, patch("sys.stderr", new_callable=io.StringIO) as err:
            for uid in (0, 1000):
                terminal.os.getuid.return_value = terminal.os.geteuid.return_value = uid
                with patch("sys.argv", ["terminal"]):
                    self.assertIsNone(terminal.entry())
            self.assertEqual(err.getvalue(), "")
            with patch("sys.argv", ["terminal", "--manual"]):
                self.assertEqual(terminal.entry(), 1)
            self.assertIn("前台", err.getvalue())
            self.assertNotIn("停止输入密码", err.getvalue())
            run.assert_not_called()
            self.flush.assert_not_called()

    def test_lost_foreground_after_service_wait_skips_all_credentials(self):
        terminal.os.tcgetpgrp.side_effect = [123, OSError(errno.ENOTTY, "detached"), 321]
        with patch.object(subprocess, "run") as run:
            terminal.show_services(True, True)
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                [terminal.HELP, "--services", "--wait"], [terminal.HELP, "--footer"]])

    def test_lost_foreground_before_interop_skips_without_flushing(self):
        terminal.os.tcgetpgrp.side_effect = [123] * 3 + [OSError(errno.ENOTTY, "detached")]
        with patch.object(subprocess, "run") as run:
            self.assertIsNone(terminal.main())
            run.assert_not_called()
            self.flush.assert_not_called()

    def test_resumed_nonlogin_setup_does_not_replay_account_passwords(self):
        terminal.READY.touch()
        terminal.os.getgroups.return_value = [1000, 27]
        with patch.object(Path, "read_bytes", return_value=b"zsh\0"), patch.object(subprocess, "run") as run:
            terminal.os.path.basename.side_effect = os.path.basename
            run.return_value.returncode = 11
            terminal.main()
            self.assertEqual([c.args[0] for c in run.call_args_list], [
                ["/usr/local/bin/debian13-agent-setup", "--first", "--report-panel"],
                [terminal.HELP, "--services", "--wait"], [terminal.HELP, "--panel-footer"]])
            self.assertIn("部分可选配置未完成", self.stdout.getvalue())
            terminal.os.tcgetpgrp.return_value = 321
            terminal.main()
            self.assertEqual(run.call_count, 3)

    def test_resumed_login_zsh_displays_credentials_once_after_services(self):
        terminal.READY.touch()
        terminal.os.getgroups.return_value = [1000, 27]
        terminal.os.path.basename.side_effect = os.path.basename
        with patch.object(Path, "read_bytes", return_value=b"-zsh\0"), patch.object(subprocess, "run") as run:
            run.return_value.returncode = 10
            run.return_value.stdout = b"agent P 2026-12-10 0 99999 7 -1"
            terminal.main()
            self.assertEqual([c.args[0] for c in run.call_args_list[1:]], [
                ["/usr/bin/passwd", "-S", "agent"], [terminal.HELP, "--services", "--wait"],
                ["/home/agent/.local/bin/paseo-password", "--first"],
                ["/home/agent/.local/bin/magpie-password", "--first"], [terminal.HELP, "--panel-footer"]])
            for status in (b"agent L 2026-12-10", b"agent P 1970-01-01", b""):
                run.return_value.stdout = status
                self.assertFalse(terminal.resumed_login())

    def test_resumed_login_only_crosses_fixed_just_hook(self):
        terminal.os.path.basename.side_effect = os.path.basename
        hook = b"/usr/bin/just\0--no-dotenv\0--justfile\0/usr/local/share/debian13-agent/instance.just\0init\0"
        with patch.object(Path, "read_bytes", side_effect=[hook, b"zsh\0-il\0", b"just\0-g\0init\0"]), \
                patch.object(Path, "read_text", return_value="Name:\tjust\nPPid:\t127\n"), \
                patch.object(subprocess, "run") as run:
            run.return_value.stdout = b"agent P 2026-12-10"
            self.assertTrue(terminal.resumed_login())
            self.assertFalse(terminal.resumed_login())
            run.assert_called_once()

    def test_manual_init_is_idempotent_and_reports_setup_failure(self):
        terminal.READY.touch()
        with patch.object(subprocess, "run") as run:
            run.return_value.returncode = 11
            self.assertEqual(terminal.main(manual=True), 1)
            terminal.CONFIGURED.touch()
            run.reset_mock()
            self.assertEqual(terminal.main(manual=True), 0)
            self.assertIn("初始化已完成", self.stdout.getvalue())
            run.assert_not_called()

    def test_root_direct_and_interrupted(self):
        terminal.os.getuid.return_value = terminal.os.geteuid.return_value = 0
        terminal.os.access.return_value = False
        terminal.os.environ.clear()
        with patch.object(subprocess, "run", side_effect=KeyboardInterrupt) as run:
            terminal.main()
            run.assert_not_called()
            terminal.os.environ["WSL_DISTRO_NAME"] = "Test"
            with self.assertRaises(KeyboardInterrupt):
                terminal.main()
            run.assert_called_once_with([terminal.INIT, "--root-device=42"], cwd="/",
                                        env=terminal.ENV, check=True)
            self.flush.assert_called_once()

    def test_account_failure_preserves_error_and_only_prints_short_recovery(self):
        with (patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["wsl.exe"])) as run,
              patch("sys.stderr", new_callable=io.StringIO) as err):
            self.assertEqual(terminal.entry(), 1)
        self.assertEqual(run.call_count, 1)
        self.flush.assert_called_once()
        self.assertLessEqual(len(err.getvalue().splitlines()), 3)
        self.assertIn("代码 1", err.getvalue())
        self.assertIn("just -g init", err.getvalue())
        self.assertIn("just -g help", err.getvalue())
        self.assertNotIn("Test's Copy", err.getvalue())

    def test_interrupt_has_a_readable_reason(self):
        with (patch.object(terminal, "start", side_effect=KeyboardInterrupt),
              patch("sys.stderr", new_callable=io.StringIO) as err):
            self.assertEqual(terminal.entry(), 1)
        self.assertIn("操作已取消", err.getvalue())
        self.assertEqual(len(err.getvalue().splitlines()), 3)

    def test_no_launch_without_terminal_valid_name_or_interop(self):
        with patch.object(subprocess, "run") as run:
            terminal.os.isatty.return_value = False
            terminal.main()
            terminal.os.isatty.return_value = True
            terminal.os.tcgetpgrp.return_value = 321
            terminal.main()
            with patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(terminal.main(manual=True), 1)
                self.assertIn("前台", err.getvalue())
            terminal.os.tcgetpgrp.return_value = 123
            for name in ("--help", "bad\nname", "x\u2028y", "x’", "a/b", 'x"y'):
                terminal.os.environ["WSL_DISTRO_NAME"] = name
                with self.assertRaisesRegex(RuntimeError, "名称"):
                    terminal.main()
            terminal.os.environ = {"WSL_DISTRO_NAME": "valid"}
            with self.assertRaisesRegex(RuntimeError, "互操作"):
                terminal.main()
            terminal.os.environ.update(WSL_INTEROP="/run/WSL/mock", PATH="/untrusted")
            terminal.os.access.return_value = False
            with self.assertRaisesRegex(RuntimeError, "向导选 3.*手动绑定"):
                terminal.main()
            terminal.os.access.assert_called_with("/usr/local/bin/wsl.exe", terminal.os.X_OK)
            run.assert_not_called()

    @unittest.skipUnless(shutil.which("zsh"), "需要 Zsh 验证启动入口")
    def test_system_hooks_in_interactive_shells(self):
        home = self.home
        (home / "zsh").mkdir()
        (home / "profile").write_text("  . /etc/bash.bashrc\n")
        env = {"HOME": str(home), "ZDOTDIR": str(home), "PATH": "/usr/bin:/bin",
               "TERM": "dumb", "HISTFILE": "/dev/null"}
        subprocess.run(["/bin/bash", "-c", 'source "$1"; install_terminal_hooks "$2"',
                        "test", PROJECT / "lib/base.sh", home], check=True, env=env)
        log = home / "calls"
        stub = home / "stub"
        stub.write_text('#!/bin/sh\necho called >> "$HOME/calls"\nexit "${FAIL:-0}"\n')
        stub.chmod(0o755)
        for shell, path in (("bash", home / "bash.bashrc"), ("zsh", home / "zsh/zshrc")):
            source = path.read_text()
            hook = "/usr/bin/just --no-dotenv --justfile /usr/local/share/debian13-agent/instance.just init"
            commands = [line for line in source.splitlines() if "/usr/bin/just" in line]
            self.assertEqual(len(commands), 2)
            for line in commands:
                self.assertIn(hook, line)
                self.assertNotIn(" -g", line)
                self.assertNotIn("/home/agent", line)
            path.write_text(source.replace(hook, '"$HOME/stub"')
                            .replace("$EUID == 0", "$EUID == -1")
                            .replace("$EUID == 1000", f"$EUID == {os.geteuid()}"))
            if shell == "zsh":
                (home / ".zshrc").symlink_to(path)
            for flags, fail, expected in (("-i", 0, 1), ("-il", 0, 1), ("-i", 1, 1),
                                          ("-ic", 0, 0), ("-c", 0, 0)):
                with self.subTest(shell=shell, flags=flags, fail=fail):
                    log.write_text("")
                    cmd = [shell, "--noprofile", "--rcfile", str(path)] if shell == "bash" else [shell, "-d"]
                    cmd.append(flags)
                    # --noprofile 隔离宿主；登录 Bash 手动重现 Debian profile 的 source。
                    commands = f'source "{path}"\n' if (shell == "bash" and "l" in flags) or flags == "-c" else ""
                    commands += 'echo shell >> "$HOME/calls"\nexit 0\n'
                    master, slave = pty.openpty()
                    try:
                        if "c" in flags:
                            cmd.append(commands)
                        else:
                            os.write(master, commands.encode())
                        proc = subprocess.run(cmd, env={**env, "FAIL": str(fail)}, cwd=home,
                                              stdin=slave, stdout=slave, stderr=slave, timeout=5)
                    finally:
                        os.close(master)
                        os.close(slave)
                    self.assertEqual(log.read_text().splitlines(),
                                     ["called"] * expected + ([] if fail else ["shell"]))
                    self.assertEqual(proc.returncode, fail)
