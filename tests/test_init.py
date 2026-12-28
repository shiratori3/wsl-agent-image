"""隔离账号命令、终端和系统路径，不操作宿主账号。"""

from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch


PROJECT = Path(__file__).resolve().parents[1]
LOADER = SourceFileLoader("agent_init", str(PROJECT / "assets/base/debian13-agent-init"))
init = module_from_spec(spec_from_loader(LOADER.name, LOADER))
LOADER.exec_module(init)


class PasswordTests(unittest.TestCase):
    def test_only_confirmed_mismatch_is_retryable(self):
        child = MagicMock()
        child.wait.return_value = 10
        with patch.object(subprocess, "Popen") as popen, patch("sys.stderr") as err:
            popen.return_value.__enter__.return_value = child
            child.stderr.read1.side_effect = [b"New password: ", b"Sorry, passwords do ",
                                            b"not match.\n", b""]
            self.assertFalse(init.change_password("agent"))
            self.assertNotIn("stdin", popen.call_args.kwargs)
            self.assertEqual(err.buffer.flush.call_count, 3)
            child.stderr.read1.side_effect = [b"passwd: Authentication token manipulation error\n", b""]
            with self.assertRaises(subprocess.CalledProcessError):
                init.change_password("agent")


class InitTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        workspace = tempfile.TemporaryDirectory(dir=tmp, prefix="debian13-agent-init.")
        self.addCleanup(workspace.cleanup)
        base = Path(workspace.name)
        self.enterContext(patch.multiple(init, MARKER=base / "marker", READY=base / "ready",
                                         SUDOERS=base / "sudoers"))
        init.MARKER.write_bytes(b"debian13-agent-v1\n")
        init.MARKER.chmod(0o644)
        init.SUDOERS.write_text("%sudo ALL=(ALL:ALL) ALL\n")
        (base / "sudoers.d").mkdir()
        self.stdout = self.enterContext(patch("sys.stdout", new_callable=io.StringIO))
        self.enterContext(patch("sys.argv", ["debian13-agent-init"]))
        self.enterContext(patch.object(init, "os", wraps=init.os,
                                      O_NOFOLLOW=init.os.O_NOFOLLOW, O_NONBLOCK=init.os.O_NONBLOCK))
        init.os.getuid.return_value = init.os.geteuid.return_value = 0
        init.os.isatty.return_value = True
        init.os.fstat.return_value = SimpleNamespace(st_uid=0, st_mode=init.MARKER.stat().st_mode)
        init.os.chdir.return_value = init.os.umask.return_value = None
        self.enterContext(patch.object(subprocess, "run", side_effect=self.command))
        self.enterContext(patch.object(init, "change_password", side_effect=self.change_password))
        self.bus = self.enterContext(patch.object(Path, "is_socket", return_value=True))
        self.enterContext(patch.object(init.time, "sleep"))
        self.enterContext(patch.object(init.time, "monotonic", side_effect=iter(range(0, 500, 12))))
        self.services = []
        self.summary_error = None
        self.start_error = None
        self.status = {"root": "L 2026-12-10", "agent": "L 1970-01-01"}
        self.sudo = False
        self.policy = "User agent may run the following commands:\n    (ALL : ALL) ALL\n"
        self.fail = None
        self.interrupt_policy = False
        self.interrupt_usermod = False
        self.ignore_removal = False
        self.changes = []

    def change_password(self, user):
        init.run("/usr/bin/passwd", user)
        return True

    def command(self, args, **kwargs):
        if args[0] in ("/usr/bin/systemctl", "/usr/local/bin/debian13-agent-help"):
            self.assertTrue(init.READY.is_file())
            self.assertTrue(self.sudo or not self.changes)
            self.assertEqual(kwargs["cwd"], "/")
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.assertLessEqual(kwargs["timeout"], 60)
            self.services.append(args)
            if args == ["/usr/bin/systemctl", "--no-ask-password", "start", "user@1000.service"]:
                self.assertEqual(kwargs["env"], init.ENV)
                self.assertTrue(kwargs["check"])
                if self.start_error:
                    raise self.start_error
                return subprocess.CompletedProcess(args, 0)
            self.assertEqual((kwargs["user"], kwargs["group"], kwargs["extra_groups"]), (1000, 1000, ()))
            self.assertEqual(kwargs["env"]["HOME"], "/home/agent")
            if args[0] == "/usr/bin/systemctl":
                self.assertEqual(args, ["/usr/bin/systemctl", "--user", "--no-block", "start", "paseo.service"])
                self.assertEqual(kwargs["env"]["DBUS_SESSION_BUS_ADDRESS"], "unix:path=/run/user/1000/bus")
                self.assertTrue(self.bus.called)
                return subprocess.CompletedProcess(args, 0)
            self.assertEqual(args, ["/usr/local/bin/debian13-agent-help", "--services", "--wait"])
            if self.summary_error:
                raise self.summary_error
            return subprocess.CompletedProcess(args, 0)
        self.assertEqual(kwargs["env"], {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
                                         "HOME": "/root", "LC_ALL": "C"})
        self.assertEqual(kwargs["cwd"], "/")
        output = ""
        if args == ("/usr/sbin/visudo", "-cq"):
            pass
        elif args == ("/usr/bin/id", "-nG", "agent"):
            output = "agent sudo" if self.sudo else "agent"
        elif args == ("/usr/bin/sudo", "-n", "-l", "-U", "agent"):
            if self.interrupt_policy:
                raise KeyboardInterrupt
            output = self.policy
        elif args[:2] == ("/usr/bin/passwd", "-S"):
            output = f"{args[2]} {self.status[args[2]]} 0 99999 7 -1"
        else:
            self.assertIsNone(kwargs["stdout"])
            self.assertNotIn("stdin", kwargs)
            self.changes.append(args)
            if args == self.fail:
                raise subprocess.CalledProcessError(1, args)
            if args == ("/usr/sbin/usermod", "-aG", "sudo", "agent"):
                self.sudo = True
                if self.interrupt_usermod:
                    raise KeyboardInterrupt
            elif args == ("/usr/bin/gpasswd", "-d", "agent", "sudo"):
                self.sudo = self.ignore_removal
            else:
                self.assertIn(args, [("/usr/bin/passwd", "root"), ("/usr/bin/passwd", "agent")])
                self.status[args[1]] = "P 12/10/2026"
        return subprocess.CompletedProcess(args, 0, output)

    def test_first_use_names_accounts_and_distinguishes_existing_passwords(self):
        self.status["root"] = "P 2026-12-10"
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            init.main()
        text = output.getvalue()
        self.assertIn("用户名：root", text)
        self.assertIn("root 已有有效密码", text)
        self.assertIn("用户名：agent", text)
        self.assertIn("输入 agent 的密码，不是 root 的密码", text)
        self.assertNotIn("New password:", text)
        self.assertNotIn(str(init.MARKER), text)

    def test_manual_root_waits_for_bus_and_delegates_summary_as_agent(self):
        self.bus.side_effect = [False, True]
        init.main()
        self.assertEqual(len(self.services), 3)
        self.assertEqual(self.bus.call_count, 2)
        text = self.stdout.getvalue()
        self.assertIn("无需重启即可", text)
        self.assertIn("新开 agent 登录会话", text)
        self.assertEqual(text.count("RESULT"), 1)

    def test_automatic_agent_requests_paseo_after_bus_without_waiting_for_summary(self):
        init.os.stat.return_value = SimpleNamespace(st_dev=42)
        self.bus.side_effect = [False, True]
        with patch("sys.argv", ["init", "--root-device=42", "--terminal-pid=123"]), patch.object(init, "attach_terminal"):
            init.main()
        self.assertEqual(self.bus.call_count, 2)
        self.assertEqual(len(self.services), 2)
        self.assertEqual(self.services[-1][-2:], ["start", "paseo.service"])
        self.assertTrue(init.READY.exists() and self.sudo)
        for premature in ("RESULT", "就绪", "Paseo", "Magpie", "新开"):
            self.assertNotIn(premature, self.stdout.getvalue())
        self.start_error = subprocess.TimeoutExpired("systemctl", 15)
        init.finish_setup(agent_terminal=True)
        self.assertIn("代理配置可能受影响", self.stdout.getvalue())
        self.assertTrue(init.READY.exists() and self.sudo)

    def test_service_failure_never_rolls_back_or_reprompts_on_manual_retry(self):
        self.start_error = subprocess.CalledProcessError(1, "systemctl")
        init.main()
        self.assertTrue(init.READY.exists())
        self.assertTrue(self.sudo)
        self.assertIn("just -g service manager status", self.stdout.getvalue())
        self.assertNotIn("无需重启即可", self.stdout.getvalue())
        self.changes.clear()
        self.start_error = None
        with patch.object(init, "initialize", side_effect=AssertionError("不得再次设置账号")):
            init.main()
        self.assertEqual(self.changes, [])
        self.assertIn("无需重启即可", self.stdout.getvalue())

    def test_failed_summary_keeps_account_ready(self):
        self.summary_error = subprocess.CalledProcessError(1, "help")
        init.main()
        self.assertTrue(init.READY.exists() and self.sudo)
        self.assertIn("服务尚未确认就绪", self.stdout.getvalue())
        self.assertNotIn("无需重启即可", self.stdout.getvalue())

    def test_timeout_and_interrupt_keep_account_ready(self):
        for error in (subprocess.TimeoutExpired("systemctl", 15), KeyboardInterrupt()):
            with self.subTest(error=error), patch("sys.stdout", new_callable=io.StringIO) as output:
                self.start_error = error
                init.main()
                self.assertIn("无需重新设置密码", output.getvalue())
                self.assertIn("已取消等待" if isinstance(error, KeyboardInterrupt) else "等待服务超时",
                              output.getvalue())
                self.assertTrue(init.READY.is_file())
                self.assertTrue(self.sudo)

    def test_confirmation_retries_only_current_account(self):
        attempts = iter([False, True, False, False, True])
        def attempt(user):
            self.assertFalse(self.sudo)
            self.assertFalse(init.READY.exists())
            prompt = self.stdout.getvalue().rsplit("START [账号", 1)[1]
            self.assertIn("root 用于系统维护" if user == "root" else "agent 用于日常开发和 sudo", prompt)
            for part in ("New password", "Retype new password", "不显示字符或星号"):
                self.assertIn(part, prompt)
            if not next(attempts):
                return False
            init.run("/usr/bin/passwd", user)
            return True
        with patch.object(init, "change_password", side_effect=attempt) as change:
            init.main()
        self.assertEqual([c.args[0] for c in change.call_args_list],
                         ["root", "root", "agent", "agent", "agent"])
        self.assertEqual(self.stdout.getvalue().count("两次输入的密码不一致"), 3)
        self.assertTrue(init.READY.exists())

    def test_retry_after_each_failure_and_no_reset_when_complete(self):
        steps = [("/usr/bin/passwd", "root"), ("/usr/bin/passwd", "agent"),
                 ("/usr/sbin/usermod", "-aG", "sudo", "agent")]
        for step in steps:
            self.fail = step
            with self.assertRaises(subprocess.CalledProcessError):
                init.main()
            self.assertFalse(init.READY.exists())
        self.fail = None
        init.main()
        init.main()
        self.assertTrue(init.READY.exists())
        self.assertEqual(self.changes, [step for step in steps for _ in range(2)])

    def test_forced_expiry_and_failed_policy_check_after_group_change(self):
        self.status.update(root="P 2026-12-10", agent="P 01/01/1970")
        self.policy += "    (ALL) NOPASSWD: ALL\n"
        with self.assertRaisesRegex(RuntimeError, "有效授权"):
            init.main()
        self.assertFalse(init.READY.exists())
        self.assertFalse(self.sudo)
        self.policy = "(ALL : ALL) ALL"
        init.main()
        self.assertEqual(self.changes, [("/usr/bin/passwd", "agent"),
                                       ("/usr/sbin/usermod", "-aG", "sudo", "agent"),
                                       ("/usr/bin/gpasswd", "-d", "agent", "sudo"),
                                       ("/usr/sbin/usermod", "-aG", "sudo", "agent")])

    def test_interrupt_only_revokes_new_membership_and_keeps_passwords(self):
        self.interrupt_policy = True
        with self.assertRaises(KeyboardInterrupt):
            init.main()
        self.assertFalse(self.sudo)
        self.assertFalse(init.READY.exists())
        self.assertEqual(self.changes[-1], ("/usr/bin/gpasswd", "-d", "agent", "sudo"))
        self.changes.clear()
        self.sudo = True
        with self.assertRaises(KeyboardInterrupt):
            init.main()
        self.interrupt_policy = False
        self.policy = "(ALL) NOPASSWD: ALL"
        with self.assertRaisesRegex(RuntimeError, "有效授权"):
            init.main()
        self.assertTrue(self.sudo)
        self.assertFalse(init.READY.exists())
        self.assertEqual(self.changes, [])

    def test_rechecks_membership_after_removal(self):
        self.ignore_removal = True
        self.policy = ""
        with self.assertRaisesRegex(RuntimeError, "人工检查"):
            init.main()
        self.assertTrue(self.sudo)
        self.assertFalse(init.READY.exists())

    def test_usermod_interrupted_after_writing_group(self):
        self.interrupt_usermod = True
        with self.assertRaises(KeyboardInterrupt):
            init.main()
        self.assertFalse(self.sudo)
        self.assertFalse(init.READY.exists())
        self.interrupt_usermod = False
        self.changes.clear()
        init.main()
        self.assertEqual(self.changes, [("/usr/sbin/usermod", "-aG", "sudo", "agent")])

    def test_refuse_before_mutation(self):
        init.os.getuid.return_value = 1000
        with self.assertRaisesRegex(RuntimeError, "root"):
            init.main()
        init.os.getuid.return_value = 0
        init.os.isatty.return_value = False
        with self.assertRaisesRegex(RuntimeError, "终端"):
            init.main()
        init.os.isatty.return_value = True
        (init.SUDOERS.parent / "sudoers.d/override").write_text("%sudo ALL=(ALL) NOPASSWD: ALL\n")
        with self.assertRaisesRegex(RuntimeError, "认证规则"):
            init.main()
        init.MARKER.write_text("other")
        with self.assertRaisesRegex(RuntimeError, "标记"):
            init.main()
        self.assertEqual(self.changes, [])

    def test_terminal_bridge_rejects_invalid_process_or_device(self):
        for value in ("0", "01", "../1", "1/fd/0", "-1"):
            with self.assertRaisesRegex(RuntimeError, "进程参数"):
                init.attach_terminal("--terminal-pid=" + value)
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_uid=0)):
            with self.assertRaisesRegex(RuntimeError, "不属于 agent"):
                init.attach_terminal("--terminal-pid=123")
        with patch.object(Path, "stat", return_value=SimpleNamespace(st_uid=1000)):
            init.os.readlink.return_value = "/dev/null"
            with self.assertRaisesRegex(RuntimeError, "伪终端"):
                init.attach_terminal("--terminal-pid=123")
        init.os.dup2.assert_not_called()

    def test_automatic_entry_binds_current_device_before_any_mutation(self):
        init.os.stat.return_value = SimpleNamespace(st_dev=42)
        init.READY.touch()
        for args in (["--root-device=43"], ["--root-device=042"], ["--root-device=42", "extra"]):
            with patch("sys.argv", ["init", *args]), self.assertRaisesRegex(RuntimeError, "根文件系统"):
                init.main()
            self.assertTrue(init.READY.exists())
        with patch("sys.argv", ["init", "--root-device=42"]):
            init.main()
            self.assertEqual(self.changes, [])
            init.READY.unlink()
            init.main()
            self.assertTrue(self.sudo)
