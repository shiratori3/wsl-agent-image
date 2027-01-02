"""只读实例配方的声明；模拟操作只使用本轮内存中的演示数据。"""

import ast
from dataclasses import dataclass
from functools import lru_cache
import importlib.util
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import runpy
import shlex
import sys
import termios
from types import SimpleNamespace


ASSETS = Path(__file__).resolve().parents[1] / "assets"
spec = importlib.util.spec_from_file_location("instance_commands", ASSETS / "setup/instance_commands.py")
commands = importlib.util.module_from_spec(spec)
spec.loader.exec_module(commands)


@dataclass(frozen=True)
class Recipe:
    group: str
    description: str
    signature: str
    minimum: int
    maximum: int | None


def _recipes():
    # 只支持本模板使用的声明子集。新语法应显式适配，不能静默漏掉命令或解释配方正文。
    source = ASSETS / "base/instance.just"
    recipes = {}
    group = ""
    comments = []
    private = False
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line or line[0].isspace():
            continue
        if line.startswith("# "):
            comments.append(line[2:])
        elif match := re.fullmatch(r"\[group\('([^']+)'\)\]", line):
            group = match[1]
        elif line == "[private]":
            private = True
        elif line in ("[positional-arguments]", "[no-cd]"):
            continue
        elif re.fullmatch(r'[a-z][a-z0-9-]*(?: [a-z]+(?:="[^"]*")?)*(?: [*+][a-z]+)?:', line):
            name, *params = shlex.split(line[:-1])
            if not private:
                if not group or not comments or name in recipes:
                    raise ValueError("实例配方缺少分组或说明，或名称重复。")
                minimum = sum("=" not in p and not p.startswith("*") for p in params)
                maximum = None if params and params[-1][0] in "*+" else len(params)
                recipes[name] = Recipe(group, comments[-1], line[:-1], minimum, maximum)
            group, comments, private = "", [], False
        else:
            raise ValueError("实例配方声明已变化，请更新预览解析器。")
    return recipes


RECIPES = _recipes()


def list_recipes():
    print('Available recipes:')
    for group in sorted({recipe.group for recipe in RECIPES.values()}):
        print(f"\n    [{group}]")
        for _, recipe in sorted(RECIPES.items()):
            if recipe.group == group:
                line = f"    {recipe.signature:<28} # {recipe.description}"
                if commands.columns(line) > 78:
                    line = f"    {recipe.signature}\n        # {recipe.description}"
                print(line)


def split_recipe(line):
    if not isinstance(line, str) or not line.replace("\t", " ").isprintable():
        raise ValueError("命令中不能包含控制字符或换行。")
    try:
        words = shlex.split(line)
    except ValueError:
        raise ValueError("请检查引号和转义。") from None
    if words[:2] == ["just", "-g"]:
        words = words[2:]
    return words


def parse_recipe(line):
    words = split_recipe(line)
    if not words:
        return "", []
    if words == ["--list"]:
        return "--list", []
    name, *args = words
    recipe = RECIPES.get(name)
    if not recipe:
        raise ValueError("未知实例命令，请用 just -g 查看分组。")
    if len(args) < recipe.minimum or (recipe.maximum is not None and len(args) > recipe.maximum):
        raise ValueError(f"参数数量不符，用法：just -g {recipe.signature}")
    return name, args


DIAGNOSTICS = ("doctor", "status", "version", "network", "plugins", "upgrade-check")


class DemoRoot(PurePosixPath):
    def is_dir(self):
        return str(self) == "/run/systemd/system"


@lru_cache(maxsize=3)
def diagnostic_settings(profile):
    # 只取构建模板中的发行参考值，不执行生成的脚本。
    team = runpy.run_path(str(ASSETS.parent / "lib/team.py"), init_globals={"PROFILE": profile})
    assignment = team["diagnostics"]().splitlines()[0]
    return ast.literal_eval(assignment.removeprefix("DIAG = "))


def demo_diagnostic(name, args, profile, preview=None):
    """复用正式报告与排版，所有系统查询均替换为本轮内存中的数据。"""
    if args and not (name == "doctor" and args == ["--json"]):
        raise ValueError("用法：just -g doctor [--json]；其他检查不接受参数。")
    spec = importlib.util.spec_from_file_location("diagnostics", ASSETS / "base/diagnostics.py")
    diag = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(diag)
    diag.DIAG = diagnostic_settings(profile)
    initialized = bool(preview and preview.account_ready)
    running = bool(preview and preview.services.owner == preview.services.INSTANCE)
    files = {
        "usr/lib/os-release": b"ID=debian\nVERSION_ID=13\n",
        "etc/debian13-agent-image": ("debian13-agent-v1" + ("" if preview else "-" + profile) + "\n").encode(),
        "etc/debian13-agent-initialized": b"" if initialized else None,
        "etc/resolv.conf": b"nameserver 127.0.0.13\n",
        "proc/sys/kernel/osrelease": b"microsoft-standard-WSL2",
        "usr/local/share/debian13-agent/instance.just": b"demo",
        "home/agent/.config/just/justfile": b"demo",
    }
    diag.local_file = lambda path, *, metadata=False, missing=None: files.get(str(path), missing)
    diag.present = lambda path: True
    diag.executable_file = lambda path: True
    diag.empty_marker = lambda path: files.get(str(path)) == b""
    diag.source_defaults = lambda distro, files: {
        "apt": "中科大", "npm": "npmmirror", "bun": "npmmirror", "pip": "清华", "uv": "清华", "docker": "Docker 官方"}
    diag.unit_state = lambda unit, user=False: "inactive" if unit == "docker.service" else "active"
    diag.listeners = lambda ports: {str(p): p == 53 or (running if p == 49374 else initialized) for p in ports}
    diag.os = SimpleNamespace(environ={}, statvfs=lambda root: SimpleNamespace(f_bavail=8192, f_frsize=1024**2))
    diag.subprocess = None
    diag.ROOT = DemoRoot("/")
    if preview:
        diag.template_checks = lambda: ({"configured": preview.marker.exists(), "official_templates": True,
                                         "local_template": True}, b"demo-bundle")
        diag.proxy_mode = lambda: preview.mode

        def plugins():
            selected, better = preview.managed.plugin_state()
            return {key: {"enabled": better if key == "better-paseo" else key in selected,
                          "reference_version": version, "version_matches": True, "present": True}
                    for key, version in diag.DIAG["plugins"].items()}

        diag.plugin_state = plugins
        shared = "failed" if preview.services.fault == "fail" else "active" if running else "inactive"
        service = "active" if initialized else "inactive"
        diag.application_state = lambda: {
            app: {"installed": True, "ports": ports, "required": app != "OpenCode", "service": state}
            for app, ports, state in (("OpenCode", [49374], shared), ("Paseo", [6768], service),
                                      ("Magpie", [3431, 3426], service))}
    report = diag.report
    diag.report = lambda command: {**report(command), "simulation": True}
    if not args:
        print(f"【模拟】{name} · {profile}（未探测系统）")
    diag.diagnostic_command([name, *args])


def practice_lean(profile):
    """精简档仅演练只读入口，不进入 Full 的账号、服务及配置流程。"""
    help_text = (ASSETS / "lean/help.txt").read_text().replace("@PROFILE@", profile)
    print(f"【实例演练】{profile} 仅模拟只读查询，just -g 查看帮助，q 退出。")
    while True:
        line = input("\n模拟 agent@demo (:help / q) › ").strip()
        if line.lower() == "q":
            print("已退出实例演练，模拟状态不保留。")
            return
        try:
            name, *args = split_recipe(line) or ["help"]
            if name in (*DIAGNOSTICS, "services"):
                demo_diagnostic(name, args, profile)
            elif name in (":help", "help", "list", "--list") and not args:
                print(help_text, end="")
            else:
                print("【模拟】仅支持只读演练：doctor [--json]、status、version、network、plugins、upgrade-check、services。")
        except ValueError as exc:
            print("【模拟】", exc)


def demo_subscription_input():
    """只判断演示输入是否为空，不保留来源，也不另开控制终端。"""
    prompt = "【模拟】订阅链接或本地 YAML 路径请填 demo，勿用真实凭据（回车跳过）："
    if not sys.stdin.isatty():
        return "demo" if input(prompt).strip() else ""
    original = termios.tcgetattr(sys.stdin)
    hidden = original.copy()
    hidden[3] &= ~termios.ECHO
    try:
        termios.tcsetattr(sys.stdin, termios.TCSANOW, hidden)
        print(prompt, end="", flush=True)
        line = sys.stdin.readline()
        if not line:
            raise EOFError
        return "demo" if line.strip() else ""
    finally:
        termios.tcsetattr(sys.stdin, termios.TCSANOW, original)
        print()


class DemoTools:
    def __init__(self, *, has_subscription=False):
        self.hidden = set()
        self.paseo_changed = False
        self.magpie_key = "DEMO-MAGPIE-KEY"
        self.zashboard_key = "DEMO-ZASHBOARD-KEY"
        self.changes = {}
        self.windows = None
        self.subscriptions = {"default": "default"} if has_subscription else {}
        self.active = "default" if has_subscription else None
        self.node = "DEMO-A"
        self.route = "rule"

    def _next(self, name):
        self.changes[name] = self.changes.get(name, 0) + 1
        return self.changes[name]

    def run(self, preview, name, args):
        if name in ("agent-password", "root-password"):
            print(f"【模拟】{name.split('-')[0]} 密码已修改（第 {self._next(name)} 次），无需输入密码。")
        elif name in ("paseo-hide", "magpie-hide"):
            self.hidden.add(name.split("-")[0])
            print("【模拟】已关闭登录回显，仍可手动查看。")
        elif name == "paseo-show":
            print("初始密码不存在或已更改。" if self.paseo_changed else "Paseo 初始密码：DEMO-PASEO-PASSWORD")
        elif name == "paseo-password":
            self.paseo_changed = True
            print("【模拟】Paseo 密码已更新，已重启 paseo.service。")
        elif name == "magpie-show":
            print("Magpie Web Key：" + self.magpie_key)
        elif name == "magpie-key":
            self.hidden.add("magpie")
            self.magpie_key = f"DEMO-MAGPIE-KEY-{self._next(name)}"
            print("【模拟】Magpie Web Key 已更新，已关闭登录回显并重启 Magpie Web。")
        elif name == "magpie-open":
            print("【模拟】使用当前演示密钥打开 Magpie Web，不启动浏览器。")
        elif name == "fcitx-run":
            if "fcitx5" not in preview.installed:
                print("【模拟】请先运行 just -g config input，本次不执行命令。")
            else:
                print("【模拟】仅演示用 Fcitx5 启动图形应用，不执行命令。")
        elif name in ("windows-bind", "windows-rebind"):
            directory = PureWindowsPath(args[0])
            if not directory.is_absolute() or ".." in directory.parts:
                print("需要绝对 Windows 系统目录，请用单引号包住示例路径。")
            elif directory == self.windows:
                print("【模拟】绑定已核对，无需更改。")
            elif self.windows and name == "windows-bind":
                print("【模拟】目录已变化，核实后请用 just -g recover windows rebind 显式重绑。")
            else:
                self.windows = directory
                print("【模拟】已绑定 Windows 系统目录，未访问文件。")
        elif name == "wslg-check":
            print("【模拟】WSLg 图形进程检查通过，不发送信号。")
        elif name == "wslg-restart":
            print(f"【模拟】第 {self._next(name)} 次重建 WSLg。实际操作会断开所有发行版的图形窗口，请先保存工作。")
        elif name in ("zashboard-show", "zashboard-reset", "clash-on", "clash-off", "clash-mode",
                      "sub-add", "sub-file", "sub-list", "sub-use", "sub-update", "node-select"):
            self._clash(preview, name, args)
        else:
            return False
        return True

    def _clash(self, preview, name, args):
        if "mihomo" not in preview.installed:
            print("请先运行 just -g proxy setup → 3 离线安装。")
            return
        if name == "sub-list":
            if not self.subscriptions:
                print("暂无订阅，请运行 just -g proxy sub add。")
            elif any(key != "default" for key in self.subscriptions):
                print("【模拟】自定义名称用 DEMO 编号显示，切换时请用添加时的原名。")
            for key, label in self.subscriptions.items():
                print("* " if key == self.active else "  ", label, sep="")
        elif name == "clash-off":
            preview.mode, preview.panel, preview.port = "none", False, 7890
            print("【模拟】已切换为无代理，面板已停用。")
        elif name in ("zashboard-show", "zashboard-reset"):
            if not preview.has_core_config or (name == "zashboard-reset" and not preview.panel):
                print("请先确认面板已运行。")
                return
            if name == "zashboard-reset":
                self._rotate()
                print("【模拟】已重启 Mihomo。")
            print("Zashboard 密钥：" + self.zashboard_key)
        elif name in ("node-select", "clash-mode"):
            if preview.mode != "mihomo" or not preview.panel:
                print("请先用 just -g proxy sub add 添加订阅并启动代理。")
            elif name == "clash-mode":
                if args and args not in (["rule"], ["global"], ["direct"]):
                    print("演示模式仅支持 rule、global 或 direct。")
                    return
                if args:
                    self.route = args[0]
                print("【模拟】路由模式：" + self.route)
            else:
                if len(args) == 2 and args[0] == "DEMO" and args[1] in ("DEMO-A", "DEMO-B"):
                    self.node = args[1]
                print(f"【模拟】DEMO 组当前节点：{self.node}。可用 proxy select DEMO DEMO-A 或 proxy select DEMO DEMO-B。")
        else:
            self._subscription(preview, name, args)

    def _rotate(self):
        self.zashboard_key = f"DEMO-ZASHBOARD-KEY-{self._next('zashboard')}"

    def _subscription(self, preview, name, args):
        key = self.active
        if name in ("sub-add", "sub-file"):
            if name == "sub-add" and not demo_subscription_input():
                print("【模拟】已跳过订阅配置。")
                return
            if name == "sub-file" and not args[0]:
                return
            names = args[1:] if name == "sub-file" else args
            key = names[0] if names else "default"
            if not re.fullmatch(r"[\w .-]+", key) or not key.strip(". "):
                print("订阅名称请使用文字、数字、空格、点、下划线或短横线。")
                return
            print("【模拟】仅使用 DEMO 订阅。")
            change = ("add", key, "https://preview.invalid/demo")
        else:
            if name == "sub-use":
                key = args[0]
            if key not in self.subscriptions:
                print("未找到订阅，请先运行 just -g proxy sub add。")
                return
            change = {"sub-use": ("use", key), "clash-on": ("build",), "sub-update": ("update",)}[name]
        before = self.zashboard_key
        try:
            preview.change(*change)
        except RuntimeError:
            print("【模拟】订阅应用失败，保留原配置。")
            return
        preview.mode, preview.port = "mihomo", 7890
        preview.panel = preview.has_core_config = True
        if before == self.zashboard_key:
            self.record_subscription(key)
        print("【模拟】当前订阅：" + self.subscriptions[key] + "，面板密钥已更新。")

    def record_subscription(self, key="default"):
        """配置向导成功启用订阅时也可调用；不记录来源，不回显原名。"""
        if key not in self.subscriptions:
            self.subscriptions[key] = "default" if key == "default" else f"DEMO-{len(self.subscriptions) + 1}"
        self.active = key
        self.route, self.node = "rule", "DEMO-A"
        self._rotate()
