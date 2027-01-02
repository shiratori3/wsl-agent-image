"""验证配方声明与纯内存模拟，不启动 just、Shell 或实例。"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import importlib.util
from pathlib import Path
import re
import sys
import termios
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from preview_recipes import DIAGNOSTICS, DemoTools, RECIPES, commands, list_recipes, parse_recipe
from preview_instance import ASSETS, DemoMemory, DemoServices


class RecipeTests(unittest.TestCase):
    def test_all_public_declarations(self):
        source = (Path(__file__).resolve().parents[1] / "assets/base/instance.just").read_text()
        signatures = re.findall(r"^([a-z][^:\n]*):$", source, re.M)
        self.assertEqual([s.split()[0] for s in signatures if s != "default"], list(RECIPES))
        output = StringIO()
        with redirect_stdout(output):
            list_recipes()
        text = output.getvalue()
        self.assertNotIn("  default ", text)
        self.assertNotIn("/usr/local/bin/", text)
        for line in text.splitlines():
            self.assertLessEqual(commands.columns(line), 78, line)
        for name, recipe in RECIPES.items():
            self.assertIn(f"[{recipe.group}]", text)
            self.assertRegex(text, rf"{re.escape(recipe.signature)}\s+# {re.escape(recipe.description)}")
            self.assertRegex(recipe.description, "[一-龥]")
            args = ["demo"] * recipe.minimum
            self.assertEqual(parse_recipe(" ".join([name, *args])), (name, args))

    def test_routes_match_original_recipes_and_argument_bounds(self):
        groups = {key for key in commands.GROUPS if " " not in key}
        targets = {name for name, _ in commands.ACTIONS.values()}
        quick = {commands.ACTIONS[path][0] if path in commands.ACTIONS else path for path in commands.QUICK}
        self.assertTrue(set(DIAGNOSTICS) <= quick)
        entries = targets | quick
        self.assertEqual(set(RECIPES), entries | groups | {"list"})
        self.assertEqual(len(entries), 60)
        for path, (name, _) in commands.ACTIONS.items():
            self.assertIn(path.rpartition(" ")[0], commands.GROUPS)
            recipe = RECIPES[name]
            _, low, high = commands.PARAMETERS.get(name, ("", 0, 0))
            self.assertEqual((low, high), (recipe.minimum, recipe.maximum), path)
            args = ["a b"] * low
            self.assertEqual(commands.resolve([*path.split(), *args]), (name, args))

    def test_diagnostic_signatures_match_lean_recipes(self):
        source = (ASSETS / "lean/instance.just").read_text()
        signatures = re.findall(r"^([a-z][^:\n]*):$", source, re.M)
        for name in (*DIAGNOSTICS, "services"):
            self.assertIn(RECIPES[name].signature, signatures)

    def test_navigation_width_and_hierarchical_examples(self):
        self.assertEqual(commands.columns("a中1"), 4)
        for group in ("", "list", *commands.GROUPS):
            text = commands.resolve(group.split())
            self.assertNotIn("config-diff", text)
            for line in text.splitlines():
                self.assertLessEqual(commands.columns(line), 78, line)
            for section in text.split("\n\n"):
                offsets = {commands.columns(line[:match.end()]) for line in section.splitlines()
                           if line.startswith("  just -g ") and (match := re.search(r"(?<=\S)  +", line))}
                self.assertLessEqual(len(offsets), 1, section)
        self.assertIn("just -g config diff", commands.menu())
        with self.assertRaisesRegex(ValueError, "示例：just -g service status paseo.service"):
            commands.resolve(["service", "status"])
        self.assertIn("请勿在命令行", commands.menu("passwd magpie"))
        self.assertIn("勿把订阅链接写入命令行", commands.menu("proxy sub"))

    def test_memory_help_and_bounds(self):
        text = commands.resolve(["memory"])
        for action in ("status", "limits", "top", "pressure", "high", "swap", "reset", "auto"):
            self.assertIn("just -g memory " + action, text)
        self.assertLessEqual(len(text.splitlines()), 15)
        for term in ("MemTotal ≥ 7680 MiB 用 80% / 1024M，否则 60% / 512M", "软限", "不创建 Swap",
                     "抖动", "不接管外部服务", "独立保存", "下次用户管理器启动或重载", "不改 Windows"):
            self.assertIn(term, text)
        for args in (["high"], ["swap", "1G", "0"], ["auto", "75"], ["reload"]):
            with self.assertRaises(ValueError):
                commands.resolve(["memory", *args])

    def test_restore_exact_zsh_names(self):
        menu = commands.menu("config")
        self.assertIn("restore [模块…]", menu)
        for term in ("Windows 向导选项 5", "stable", "旧版 main", "latest", "Git 提交号不是模板版本",
                     ".p10k.zsh", "~/.config/zsh/99.local.sh", "$XDG_CONFIG_HOME/zsh/99.local.sh",
                     "早于 Mihomo 和主题", "NO_PROXY 或 no_proxy", "含空值", "localhost,127.0.0.1,::1"):
            self.assertIn(term, menu)
        for name in (".zshenv", ".zshrc", "01.core.sh", "12.proxy-mihomo.sh", "50.aliases.sh",
                     "80.completion.sh", "85.login.sh", "90.theme.zshrc", "zsh"):
            self.assertIn(name, menu)
            self.assertEqual(commands.resolve(["config", "restore", name]), ("config-restore", [name]))
        for name in ("99.local.sh", ".p10k.zsh", "--yes", "../.zshrc", ""):
            with self.assertRaises(ValueError):
                commands.resolve(["config", "restore", "zsh", name])

    def test_signatures_and_untrusted_input(self):
        for line in ("", " ", "just -g"):
            self.assertEqual(parse_recipe(line), ("", []))
        for line, result in [
            ("just -g sub-add", ("sub-add", [])),
            ("just -g --list", ("--list", [])),
            ("sub-file 'a b' '工作 1'", ("sub-file", ["a b", "工作 1"])),
            (r"windows-bind 'D:\My Windows'", ("windows-bind", [r"D:\My Windows"])),
            ("service-status a b", ("service-status", ["a", "b"])),
            ("node-select", ("node-select", [])),
            ("fcitx-run app --flag '$(false)'", ("fcitx-run", ["app", "--flag", "$(false)"])),
        ]:
            self.assertEqual(parse_recipe(line), result)
        for line in ("just", "just -g default", "SECRET", "agent-password SECRET", "sub-file",
                     "sub-file a b SECRET", "sub-add 'SECRET", "sub-add SECRET\x1b[31m",
                     "sub-use a\nSECRET", "fcitx-run", "service-status", "help && SECRET"):
            with self.subTest(line=line), self.assertRaises(ValueError) as exc:
                parse_recipe(line)
            self.assertNotIn("SECRET", str(exc.exception))


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tools = DemoTools()
        self.preview = SimpleNamespace(mode="none", port=7890, installed=set(), panel=False,
                                       has_core_config=False, change=Mock())
        for target in ("builtins.open", "builtins.input", "subprocess.Popen", "os.system", "socket.socket"):
            self.enterContext(patch(target, side_effect=AssertionError("模拟不得执行外部操作")))

    def command(self, line):
        output = StringIO()
        with redirect_stdout(output):
            self.assertTrue(self.tools.run(self.preview, *parse_recipe(line)))
        text = output.getvalue()
        self.assertNotIn("SECRET", text)
        return text

    def test_credentials_and_reset(self):
        self.assertFalse(self.tools.run(self.preview, "services", []))
        for tool in ("paseo", "magpie"):
            self.command(tool + "-hide")
            self.assertIn(tool, self.tools.hidden)
            self.assertIn("DEMO-", self.command(tool + "-show"))
        self.command("paseo-password")
        self.assertNotIn("DEMO-", self.command("paseo-show"))
        previous = self.command("magpie-show")
        self.command("magpie-key")
        self.assertNotEqual(previous, self.command("magpie-show"))
        self.assertNotIn(self.tools.magpie_key, self.command("magpie-open"))
        for user in ("agent", "root"):
            self.assertIn("无需输入密码", self.command(user + "-password"))
        self.assertFalse(DemoTools().hidden)

    def add(self, name="", value="demo"):
        with patch("sys.stdin", StringIO()), patch("builtins.input", return_value=value) as read:
            result = self.command("sub-add " + name)
        read.assert_called_once()
        self.assertIn("勿用真实", read.call_args.args[0])
        return result

    def test_subscription_prompt_discards_source_and_empty_input(self):
        self.preview.installed.add("mihomo")
        self.assertIn("跳过", self.add(value="  "))
        self.preview.change.assert_not_called()
        self.assertFalse(self.tools.subscriptions)
        self.add("工作", "https://example.invalid/SECRET")
        self.preview.change.assert_called_once_with("add", "工作", "https://preview.invalid/demo")
        self.assertNotIn("SECRET", repr(vars(self.tools)))
        self.assertIn("跳过", self.add("工作", ""))
        self.preview.change.assert_called_once()
        self.assertEqual(self.tools.active, "工作")

    def test_subscription_terminal_restores_echo(self):
        self.preview.installed.add("mihomo")
        stream = Mock()
        stream.readline.return_value = "SECRET\n"
        flags = [0, 0, 0, termios.ECHO | termios.ICANON]
        with patch("sys.stdin", stream), patch("termios.tcgetattr", return_value=flags), \
                patch("termios.tcsetattr") as set_attr:
            self.command("sub-add")
        stream.readline.assert_called_once()
        hidden, restored = set_attr.call_args_list
        self.assertEqual(hidden.args[2][3], termios.ICANON)
        self.assertEqual(restored.args[2], flags)

    def test_background_preflight_is_silent_but_updates_provider(self):
        def main(args):
            print("检查", args[0])
            print("诊断", file=sys.stderr)
            return int(bool(services.fault))

        services = DemoServices(SimpleNamespace(HOME="/home/agent", main=main), fail=True)
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            services.restart()
            self.assertIn("自管进程", services.provider)
            services.fault = None
            services.restart()
            self.assertEqual(services.provider, "共享服务")
            self.assertEqual(output.getvalue(), "")
            for mode in ("status", "ready"):
                self.assertTrue(services.discover(mode))
                self.assertIn("检查 " + mode, output.getvalue())
        self.assertEqual(output.getvalue().count("诊断"), 2)

    def test_memory_preview_uses_shared_output_without_reading_the_host(self):
        spec = importlib.util.spec_from_file_location("memory_policy", ASSETS / "setup/memory_policy.py")
        policy = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(policy)
        demo = DemoMemory(policy)

        def run(action, *args, owner=DemoServices.INSTANCE):
            with redirect_stdout(StringIO()) as output:
                demo.run(action, list(args), owner=owner)
            text = output.getvalue()
            self.assertIn("【模拟】", text)
            for line in text.splitlines():
                self.assertLessEqual(commands.columns(line), 78, line)
            return text

        with patch.object(Path, "open", side_effect=AssertionError("不得读取实际状态")), \
                patch.object(Path, "stat", side_effect=AssertionError("不得查询实际状态")):
            saved = run("swap", "1024G")
            self.assertIn("START 【模拟】", saved)
            self.assertIn("RESULT 【模拟】仅更新本轮内存", saved)
            self.assertNotIn("当前", saved)
            self.assertIn("high 自动，swap 自定义", saved)
            self.assertIn("下次应用：软阈值 60%，交换上限 1048576 MiB", saved)
            self.assertNotIn("当前", run("high", "75"))
            status = run("status")
            self.assertIn("agentapps.slice 当前内存：820 MiB", status)
            self.assertIn("Swap 用量：0 MiB", status)
            limits = run("limits")
            self.assertIn("省略祖先委派树", limits)
            self.assertIn("目标：软限 75%（4608 MiB）", limits)
            for text in (status, limits):
                self.assertIn("当前软限：3686.40 MiB", text)
                self.assertIn("当前 Swap 上限：512 MiB", text)
                self.assertIn("软限不匹配", text)
                self.assertIn("Swap 上限不匹配", text)
                self.assertIn("不会创建 Swap", text)
            run("reload")
            active = run("status", owner=DemoServices.EXTERNAL)
            self.assertIn("当前内存：400 MiB", active)
            self.assertIn("当前软限：4608 MiB", active)
            self.assertIn("当前 Swap 上限：1048576 MiB", active)
            self.assertNotIn("不匹配", active)

    def test_subscriptions_and_panel(self):
        p = self.preview
        self.assertIn("离线安装", self.command("sub-add"))
        p.installed.add("mihomo")
        p.panel = p.has_core_config = True
        first = self.command("zashboard-show")
        self.command("zashboard-reset")
        self.assertNotEqual(first, self.command("zashboard-show"))
        self.assertIn("暂无", self.command("sub-list"))
        self.add()
        self.command("sub-file '' 'SECRET 1'")
        self.assertEqual(self.tools.subscriptions, {"default": "default"})
        self.assertEqual(self.tools.active, "default")
        self.command("sub-file '/never-read/SECRET.yaml' 'SECRET 1'")
        self.assertIn("* DEMO-", self.command("sub-list"))
        self.command("sub-use default")
        self.assertIn("* default", self.command("sub-list"))
        self.command("sub-update")
        self.assertIn("DEMO-B", self.command("node-select DEMO DEMO-B"))
        self.command("clash-mode global")
        self.assertIn("global", self.command("clash-mode"))
        before = self.command("zashboard-show")
        self.command("clash-off")
        self.assertFalse(p.panel)
        self.assertEqual(p.mode, "none")
        self.assertIn("确认面板", self.command("zashboard-reset"))
        p.change.side_effect = RuntimeError("SECRET")
        self.assertIn("失败", self.add("SECRET"))
        self.assertEqual(p.mode, "none")
        self.assertEqual(len(self.tools.subscriptions), 2)
        p.change.side_effect = None
        self.command("clash-on")
        self.assertTrue(p.panel and p.has_core_config)
        self.assertEqual((p.mode, p.port), ("mihomo", 7890))
        self.assertNotEqual(before, self.command("zashboard-show"))

    def test_existing_proxy_and_recovery(self):
        self.tools = DemoTools(has_subscription=True)
        self.preview.installed.add("mihomo")
        self.preview.mode = "mihomo"
        self.assertIn("* default", self.command("sub-list"))
        self.assertIn("未访问", self.command(r"windows-bind 'C:\SECRET'"))
        self.assertIn("核对", self.command(r"windows-bind 'C:\SECRET'"))
        self.assertIn("显式重绑", self.command(r"windows-bind 'D:\SECRET'"))
        self.assertIn("已绑定", self.command(r"windows-rebind 'D:\SECRET'"))
        self.assertIn("不执行", self.command("fcitx-run SECRET '$(false)'"))
        self.assertIn("检查通过", self.command("wslg-check"))
        self.assertIn("所有发行版", self.command("wslg-restart"))
