"""在隔离 HOME 中用替身验证全局配方的参数、目录、前台终端和退出状态。"""

import fcntl
import json
import os
from pathlib import Path
import pty
import re
import shutil
import subprocess
import tempfile
import termios
import unittest

from preview_recipes import RECIPES, commands


PROJECT = Path(__file__).resolve().parents[1]
JUST = shutil.which("just")


@unittest.skipUnless(JUST, "需要 just")
class InstanceJustTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / ".tmp"
        tmp.mkdir(exist_ok=True)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp, prefix="instance-just-")))
        self.cwd = self.home / "项目 ' $(false)"
        self.cwd.mkdir()
        (self.cwd / "justfile").write_text("init:\n    @exit 99\n")
        self.env = {"HOME": str(self.home), "PATH": f"{Path(JUST).parent}:/usr/bin:/bin", "LANG": "C.UTF-8"}
        self.record = self.home / "record"
        stub = self.home / "stub"
        stub.write_text("""#!/usr/bin/python3 -I
import json, os, sys
with open(os.environ["HOME"] + "/record", "w") as f:
    json.dump([os.getcwd(), sys.argv[1:], all(os.isatty(i) and os.tcgetpgrp(i) == os.getpgrp()
                                             for i in range(3))], f)
sys.exit(17)
""")
        stub.chmod(0o755)
        self.system = self.home / "instance.just"
        router = self.home / "instance_commands.py"
        shutil.copyfile(PROJECT / "assets/setup/managed.py", self.home / "managed.py")
        code = (PROJECT / "assets/setup/instance_commands.py").read_text()
        router.write_text(code.replace("/usr/bin/just", JUST)
                          .replace("/usr/local/share/debian13-agent/instance.just", str(self.system)))
        source = (PROJECT / "assets/base/instance.just").read_text()
        source = source.replace("/usr/local/lib/debian13-agent/instance_commands.py", str(router))
        source = source.replace("/usr/local/share/debian13-agent/instance.just", str(self.system))
        # 仅路由器使用真实 Python；改密、恢复等所有业务命令在两份配方中都替换为记录器。
        source = re.sub(r"(?m)^(    @(?:exec |cd .*? && )?)(/(?!usr/bin/python3 )\S+)",
                        rf"\g<1>{stub} \g<2>", source)
        self.system.write_text(source)
        config = self.home / ".config/just/justfile"
        config.parent.mkdir(parents=True)
        config.write_text(source)

    def invoke(self, *args):
        return subprocess.run([JUST, "-g", *args], cwd=self.cwd, env=self.env,
                              stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=5)

    def test_default_and_each_group_only_show_navigation(self):
        for path in ["", "list", *commands.GROUPS]:
            with self.subTest(path=path):
                result = self.invoke(*path.split())
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, commands.resolve(path.split()) + "\n")
                self.assertFalse(self.record.exists())
                self.assertNotIn("登录钩子", result.stdout)
        listing = self.invoke("--list")
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertNotIn("登录钩子", listing.stdout)
        for recipe in RECIPES.values():
            self.assertIn(recipe.description, listing.stdout)

    def test_memory_only_forwards_fixed_actions_and_literal_values(self):
        for args in (["high"], ["swap"], ["status", "extra"], ["reset", "extra"], ["auto", "extra"], ["unknown"]):
            self.assertNotEqual(self.invoke("memory", *args).returncode, 0)
            self.assertFalse(self.record.exists())
        for args in (["status"], ["limits"], ["pressure"], ["top"], ["high", "75"],
                     ["swap", "256M"], ["swap", "值 ' $(false); 空格"], ["reset"], ["auto"]):
            result = self.invoke("memory", *args)
            self.assertEqual(result.returncode, 17, result.stderr)
            self.assertEqual(json.loads(self.record.read_text())[1], ["/usr/local/bin/debian13-agent-memory", *args])

    def test_password_help_errors_and_legacy_equivalent(self):
        for args in (["passwd", "magpie", "show", "SECRET"], ["passwd", "magpie", "change", "SECRET"],
                     ["passwd", "magpie show"], ["passwd", "SECRET"], ["config", "restore", "yes"],
                     ["proxy", "sub", "file", "--name", "SECRET"], ["proxy", "sub", "file", ""],
                     ["proxy", "sub", "file", "https://example.invalid/SECRET"], ["recover", "windows", "bind"]):
            with self.subTest(group=args[0]):
                result = self.invoke(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("SECRET", result.stderr + result.stdout)
                self.assertFalse(self.record.exists())
        for args in (["passwd", "magpie", "show"], ["magpie-show"],
                     ["passwd", "magpie", "change"], ["magpie-key"]):
            result = self.invoke(*args)
            self.assertEqual(result.returncode, 17, result.stderr)
            _, argv, _ = json.loads(self.record.read_text())
            expected = [] if args[-1] in ("show", "magpie-show") else ["--change"]
            self.assertEqual(argv, ["/home/agent/.local/bin/magpie-password", *expected])

    def test_every_action_matches_the_original_invocation(self):
        for path, (name, _) in commands.ACTIONS.items():
            with self.subTest(path=path):
                args = ["参数 ' $(false)"] * RECIPES[name].minimum
                calls = []
                for words in ([name], path.split()):
                    result = self.invoke(*words, *args)
                    self.assertEqual(result.returncode, 17, result.stderr)
                    calls.append(json.loads(self.record.read_text()))
                    self.record.unlink()
                self.assertEqual(calls[0][1:], calls[1][1:])
                if name in ("fcitx-run", "proxy-setup", "sub-add", "sub-file", "mcp-list"):
                    self.assertEqual(calls[1][0], str(self.cwd))

    def test_restore_modules_and_flat_recipe(self):
        for invalid, reason in (("99.local.sh", "个人文件"), (".p10k.zsh", "该文件受管"),
                                ("../.zshrc", "无效模块"), ("--force", "无效模块"), ("yes", "无效模块")):
            result = self.invoke("config", "restore", ".zshrc", invalid)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(reason, result.stderr)
            self.assertNotIn("仅覆盖上述受管差异", result.stdout)
            self.assertFalse(self.record.exists())
        for route in (["config", "restore"], ["config-restore"]):
            for modules in (["zsh"], [".zshenv", "20.mise.sh", "85.login.sh"]):
                result = self.invoke(*route, *modules)
                self.assertEqual(result.returncode, 17, result.stderr)
                self.assertEqual(json.loads(self.record.read_text())[1],
                                 ["/usr/local/bin/debian13-agent-setup", "--restore", *modules])

    def test_forward_exact_arguments_and_exit_status(self):
        value = "文件 ' $(false);空 格"
        for args, expected in [
            (["mcp-list"], ["/home/agent/.local/bin/opencode", "mcp", "list"]),
            (["opencode-status"], ["/usr/local/bin/debian13-agent-opencode", "status"]),
            (["opencode-ready"], ["/usr/local/bin/debian13-agent-opencode", "ready"]),
            (["service-status", "paseo.service", "mihomo.service"],
             ["/usr/bin/systemctl", "--user", "--no-pager", "--lines=0", "status", "--",
              "paseo.service", "mihomo.service"]),
            (["magpie-instructions"], ["/home/agent/.local/bin/magpie", "library", "instructions"]),
            (["sub-file", value], ["/usr/local/bin/clash", "add", value, "default"]),
            (["fcitx-run", "app", "--foo", value], ["/usr/local/bin/fcitx-run", "app", "--foo", value]),
            (["windows-rebind", value], ["/usr/bin/sudo", "/usr/local/sbin/debian13-agent-bind-windows",
                                         "--rebind", value]),
            (["service", "mcp", "list"], ["/home/agent/.local/bin/opencode", "mcp", "list"]),
            (["service", "status", "paseo.service", value],
             ["/usr/bin/systemctl", "--user", "--no-pager", "--lines=0", "status", "--", "paseo.service", value]),
            (["config", "run", "app", "--foo", value], ["/usr/local/bin/fcitx-run", "app", "--foo", value]),
            (["proxy", "sub", "file", value, "工作 1"], ["/usr/local/bin/clash", "add", value, "工作 1"]),
            (["recover", "windows", "rebind", value],
             ["/usr/bin/sudo", "/usr/local/sbin/debian13-agent-bind-windows", "--rebind", value]),
        ]:
            with self.subTest(recipe=args[0]):
                result = subprocess.run([JUST, "-g", *args], cwd=self.cwd, env=self.env,
                                        stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 17, result.stderr)
                cwd, argv, _ = json.loads(self.record.read_text())
                self.assertEqual(argv, expected)
                if args[0] in ("mcp-list", "sub-file", "fcitx-run", "config", "proxy") or args[:2] == ["service", "mcp"]:
                    self.assertEqual(cwd, str(self.cwd))

    def test_auto_manual_init_and_password_action_in_foreground(self):
        def attach():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        terminal = "/usr/local/bin/debian13-agent-terminal"
        for args, expected in [
            (["--no-dotenv", "--justfile", self.system, "init"], [terminal]),
            (["-g", "init"], [terminal, "--manual"]),
            (["-g", "passwd", "magpie", "show"], ["/home/agent/.local/bin/magpie-password"]),
        ]:
            result = subprocess.run([JUST, *args], cwd=self.cwd, env=self.env, preexec_fn=attach,
                                    stdin=slave, stdout=slave, stderr=slave, timeout=5)
            self.assertEqual(result.returncode, 17)
            _, argv, foreground = json.loads(self.record.read_text())
            self.assertEqual(argv, expected)
            self.assertTrue(foreground)
