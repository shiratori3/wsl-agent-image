"""实例命令导航。正式入口和离线演练共用路径、帮助与参数检查。"""

from contextlib import redirect_stderr, redirect_stdout
import os
from pathlib import Path
import runpy
import sys
import unicodedata


QUICK = {
    "init": "继续首次设置",
    "doctor": "只读诊断（可追加 --json）",
    "status": "健康摘要",
    "version": "工具和插件的发行参考版本",
    "network": "网络和代理设置入口",
    "plugins": "预装插件和切换入口",
    "upgrade-check": "本地核对升级前提",
    "services": "服务状态和网址",
    "setup": "配置中心",
    "config diff": "检查受管配置差异",
    "help": "使用和排障",
}

# 分组没有默认动作。只有完整路径才能选中固定配方，绝不把用户输入当配方名。
GROUPS = {
    "passwd": "查看、修改密码和密钥，或关闭自动显示",
    "service": "服务、OpenCode 和 MCP",
    "memory": "服务组内存和交换空间",
    "config": "配置备份与恢复、编程工具和输入法",
    "proxy": "网络代理和 Clash 订阅",
    "recover": "Windows 目录和 WSLg 恢复",
    "passwd paseo": "Paseo 密码",
    "passwd magpie": "Magpie Web Key",
    "passwd zashboard": "Zashboard 密钥",
    "passwd agent": "日常账号密码",
    "passwd root": "管理员密码",
    "service manager": "用户服务管理器",
    "service paseo": "Paseo",
    "service magpie": "Magpie 网页、技能和 MCP 工具",
    "service opencode": "共享 OpenCode 服务",
    "service mcp": "项目 MCP 连接",
    "proxy sub": "管理 Clash 订阅",
    "recover windows": "Windows 系统目录",
    "recover wslg": "图形窗口",
}

ACTIONS = {
    "passwd paseo show": ("paseo-show", "查看尚未更改的初始密码"),
    "passwd paseo change": ("paseo-password", "修改密码并重启 Paseo"),
    "passwd paseo hide": ("paseo-hide", "关闭自动显示，不改密码"),
    "passwd magpie show": ("magpie-show", "在本机终端查看密钥"),
    "passwd magpie change": ("magpie-key", "修改密钥，关闭回显并重启 Magpie Web"),
    "passwd magpie hide": ("magpie-hide", "关闭自动显示，不改密钥"),
    "passwd zashboard show": ("zashboard-show", "在本机终端查看密钥"),
    "passwd zashboard reset": ("zashboard-reset", "重置并显示新密钥，重启 Mihomo"),
    "passwd agent change": ("agent-password", "修改登录和 sudo 密码"),
    "passwd root change": ("root-password", "改 root 密码，sudo 验证用 agent 密码"),
    "service status": ("service-status", "查用户单元，如 paseo.service"),
    "service manager status": ("manager-status", "查看用户管理器状态"),
    "service manager start": ("manager-start", "用 sudo 启动用户管理器"),
    "service paseo restart": ("paseo-restart", "重启 Paseo，请先保存工作"),
    "service magpie restart": ("magpie-restart", "重启 Magpie Web"),
    "service magpie open": ("magpie-open", "打开网页，链接含密钥，勿转发"),
    "service magpie library": ("magpie-library", "管理技能和 MCP 路由"),
    "service magpie instructions": ("magpie-instructions", "管理工具库指令"),
    "service opencode status": ("opencode-status", "查找已有服务，不启动"),
    "service opencode ready": ("opencode-ready", "检查就绪状态，按需启动"),
    "service mcp list": ("mcp-list", "查本目录连接，可能启动 OpenCode"),
    "memory status": ("memory-status", "查看内存概况"),
    "memory limits": ("memory-limits", "对照当前限制与下次设置"),
    "memory top": ("memory-top", "按内存占用查看组内服务"),
    "memory pressure": ("memory-pressure", "查看内存和 I/O 压力"),
    "memory high": ("memory-high", "整数 1 到 100，不带 %，如 75"),
    "memory swap": ("memory-swap", "0 或正整数加 M/G，如 256M、1G"),
    "memory reset": ("memory-reset", "清除两项覆盖，恢复自动设置"),
    "memory auto": ("memory-auto", "同 reset，恢复自动设置"),
    "config status": ("config-status", "查看代理和工具配置"),
    "config diff": ("config-diff", "对照本地来源列出差异，不显示内容"),
    "config history": ("config-history", "查看本地和官方 Git 提交记录"),
    "config restore": ("config-restore", "确认后按当前来源恢复，不回退历史"),
    "config coding": ("coding-install", "离线选装 AGY 或 Codex"),
    "config input": ("input-install", "联网选装中文输入法，需要 sudo"),
    "config run": ("fcitx-run", "用中文输入法启动图形应用"),
    "proxy setup": ("proxy-setup", "选代理或离线装 Clash，回车保留原值"),
    "proxy sub list": ("sub-list", "列出订阅，星号标记当前项"),
    "proxy sub add": ("sub-add", "按提示添加，同名替换并立即启用"),
    "proxy sub file": ("sub-file", "从本地 YAML 添加或替换并立即启用"),
    "proxy sub use": ("sub-use", "使用缓存切换订阅"),
    "proxy sub update": ("sub-update", "刷新当前订阅"),
    "proxy select": ("node-select", "选择节点"),
    "proxy mode": ("clash-mode", "查看或切换路由模式"),
    "proxy on": ("clash-on", "启用当前订阅"),
    "proxy off": ("clash-off", "关闭代理和面板"),
    "recover windows bind": ("windows-bind", "用 sudo 绑定或核对 Windows 系统目录"),
    "recover windows rebind": ("windows-rebind", "用 sudo 重新绑定，请先核实目录"),
    "recover wslg check": ("wslg-check", "只读检查图形进程"),
    "recover wslg restart": ("wslg-restart", "断开所有发行版图形窗口，先保存工作"),
}

# 与原配方的必填、可选及可变参数一一对应。凭据操作一律不收参数。
PARAMETERS = {
    "service-status": ("单元…", 1, None),
    "memory-high": ("百分比", 1, 1),
    "memory-swap": ("容量", 1, 1),
    "config-restore": ("[模块…]", 0, None),
    "fcitx-run": ("应用 [参数…]", 1, None),
    "sub-add": ("[名称]", 0, 1),
    "sub-file": ("文件 [名称]", 1, 2),
    "sub-use": ("名称", 1, 1),
    "node-select": ("[参数…]", 0, None),
    "clash-mode": ("[模式…]", 0, None),
    "windows-bind": ("绝对路径", 1, 1),
    "windows-rebind": ("绝对路径", 1, 1),
}


def usage(path):
    params = PARAMETERS.get(ACTIONS[path][0], ("", 0, 0))[0] if path in ACTIONS else ""
    return f"just -g {path} {params}".rstrip()


def columns(text):
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)


def rows(entries):
    items = [(usage(path), description) for path, description in entries]
    width = max(columns(command) for command, _ in items)
    for command, description in items:
        gap = " " * (width - columns(command) + 2)
        yield f"  {command}{gap}{description}"


def restore_scope(modules):
    # 路由器在隔离模式下运行，直接复用同目录的出厂白名单，不搜索调用者的模块路径。
    managed = runpy.run_path(str(Path(__file__).with_name("managed.py")))
    return managed["restore_targets"](modules)


def menu(group=""):
    if not group:
        lines = ["常用命令", *rows(QUICK.items()), "", "分组（只显示帮助）"]
    else:
        lines = [f"{GROUPS[group]} · just -g {group}"]
    entries = [(k, v) for k, v in GROUPS.items() if k.rpartition(" ")[0] == group]
    entries.extend((k, v) for k, (_, v) in ACTIONS.items() if k.rpartition(" ")[0] == group)
    lines.extend(rows(entries))
    if not group:
        lines.extend(["", "完整清单：just -g list    示例：just -g passwd magpie"])
    elif group.split()[0] == "passwd":
        lines.append("仅在本机终端操作。请勿在命令行输入密码或密钥。")
    elif group == "proxy sub":
        lines.append("链接或文件路径请在 add 提示后输入。勿把订阅链接写入命令行。")
    elif group == "config":
        lines.extend([
            "", "升级官方命令和模板：Windows 向导选项 5。下列操作只用本地配置。",
            "history 显示 stable（旧版 main）和已有的 latest，Git 提交号不是模板版本。",
            "", "只恢复一个文件：just -g config restore 20.mise.sh（可追加其他文件名）。",
            "整组：just -g config restore zsh，不含 .p10k.zsh。",
            "不带参数检查全部受管项，包括 .p10k.zsh。输入 yes 才覆盖列出的差异。",
            "请先用 just -g config diff 核对。以下是 Zsh 分组的文件名：",
        ])
        names = [Path(path).name for path in restore_scope(["zsh"])]
        lines.extend("  " + "  ".join(names[i:i + 4]) for i in range(0, len(names), 4))
        lines.extend([
            "", "个人扩展：自行创建 ~/.config/zsh/99.local.sh，不纳管、不升级、不恢复。",
            "若自定义 XDG_CONFIG_HOME，改放在 $XDG_CONFIG_HOME/zsh/99.local.sh。",
            "新开交互式 Zsh 时自动加载，早于 Mihomo 和主题，不要再手动 source。",
            "导出 NO_PROXY 或 no_proxy（含空值）后，不再补默认绕过项或另一种大小写。",
            "需要本机绕过时请保留 localhost,127.0.0.1,::1。终端设置不同步到用户服务。",
        ])
    elif group == "memory":
        lines.extend([
            "",
            "仅限镜像启动的 Paseo、共享 OpenCode、Magpie 和组内后代，不接管外部服务。",
            "自动（high / swap）：MemTotal ≥ 7680 MiB 用 80% / 1024M，否则 60% / 512M。",
            "high 是软限，过低会引起频繁回收和抖动。swap 只设上限，不创建 Swap。",
            "两项独立保存，不改 Windows，不重启。下次用户管理器启动或重载时应用。",
        ])
    return "\n".join(lines)


def resolve(words):
    """返回静态帮助文本或单个已验证的配方和原始参数。"""
    if not words:
        return menu()
    if words == ["list"]:
        lines = ["常用命令", *rows(QUICK.items())]
        for group, description in GROUPS.items():
            if " " not in group:
                lines.extend(["", description])
                lines.extend(rows((k, v) for k, (_, v) in ACTIONS.items() if k.startswith(group + " ")))
        lines.extend(["", "请勿在命令行输入密码、密钥或订阅链接。"])
        return "\n".join(lines)
    path = ""
    for index, word in enumerate(words):
        if not word or any(c.isspace() for c in word):
            raise ValueError("未知子命令。\n" + menu(path))
        child = f"{path} {word}" if path else word
        if child in ACTIONS:
            name = ACTIONS[child][0]
            args = words[index + 1:]
            _, minimum, maximum = PARAMETERS.get(name, ("", 0, 0))
            if len(args) < minimum or (maximum is not None and len(args) > maximum):
                example = {"service-status": "paseo.service", "windows-bind": r"'C:\Windows'",
                           "memory-high": "75", "memory-swap": "256M"}.get(name)
                hint = f"\n示例：just -g {child} {example}" if example else ""
                raise ValueError("参数数量不符，用法：" + usage(child) + hint)
            if name == "sub-file" and args[0] in ("", "--name"):
                # clash add 将 --name 当成提示输入的开关，而非文件名。
                raise ValueError("请指定本地 YAML 路径；文件名为 --name 时请写 ./--name。")
            if name == "config-restore" and args:
                restore_scope(args)
            if name in ("sub-file", "sub-add") and any(
                    arg.strip().lower().startswith(("http://", "https://")) for arg in args):
                raise ValueError("请运行 just -g proxy sub add，在提示后输入订阅链接。")
            return name, args
        if child not in GROUPS:
            raise ValueError("未知子命令。\n" + menu(path))
        path = child
    return menu(path)


def template_checks():
    bundle = local_file(f"usr/local/share/{DIAG['slug']}/official.bundle")
    return {
        "configured": empty_marker(ACCOUNT / ".local/state" / DIAG["slug"] / "configured"),
        "official_templates": bool(bundle),
        "local_template": present(ACCOUNT / ".local/share/chezmoi/dot_config/just/justfile"),
    }, bundle


def proxy_mode():
    config = config_object(ACCOUNT / ".config" / DIAG["slug"] / "proxy.json")
    port = config.get("port", 7890)
    if (config.get("mode") in ("none", "windows", "mihomo") and not config.keys() - {"mode", "port"}
            and type(port) is int and 1 <= port <= 65535):
        return config["mode"]
    return "unknown"


def paseo_installed():
    # 逐段核对装配器和 npm 创建的相对链接，不解析或跟随其他目标。
    base = ACCOUNT / ".local/share/pnpm"
    modules = f"{DIAG['slug']}-apps/paseo/node_modules"
    target = "@getpaseo/cli/bin/paseo"
    return bool(local_file(base / "bin/paseo", link_target=f"../{modules}/.bin/paseo")
                and local_file(base / modules / ".bin/paseo", link_target="../" + target)
                and executable_file(base / modules / target))


def application_state():
    # 共享服务按需启动；不执行发现客户端，也不把动态端口或注册内容当作诊断数据。
    return {name: {"service": unit_state(unit, user=True), "ports": ports, "required": required,
                   "installed": installed}
            for name, unit, ports, required, installed in (
                ("OpenCode", DIAG["slug"] + "-opencode.service", [49374], False,
                 executable_file(ACCOUNT / ".local/bin/opencode")),
                ("Paseo", "paseo.service", [6768], True, paseo_installed()),
                ("Magpie", "magpie-windows-web.service", [3431, 3426], True,
                 executable_file(ACCOUNT / ".local/bin/magpie")))}


def plugin_switches():
    # 只加载系统固定文件。旧版或受损的校验器不能向诊断流写入内容，也不能泄露异常参数。
    path = Path("usr/local/lib") / DIAG["slug"] / "managed.py"
    if not present(path):
        return {}
    try:
        with redirect_stdout(None), redirect_stderr(None):
            managed = runpy.run_path(str(ROOT / path))
            validate = managed["_plugin_config"]
            if (not callable(validate) or managed["PASEO"] != ".paseo/config.json"
                    or managed["MAGPIE_PLUGINS"] != ".config/magpie/plugins.json"):
                return {}
    except (Exception, SystemExit):
        return {}
    enabled = {}
    for key in ("PASEO", "MAGPIE_PLUGINS"):
        relative = managed[key]
        try:
            with redirect_stdout(None), redirect_stderr(None):
                config, entries = validate(relative, local_file(ACCOUNT / relative) or b"")
                if key == "PASEO":
                    if type(config["pluginsEnabled"]) is bool and type(entries["enabled"]) is bool:
                        enabled["better-paseo"] = config["pluginsEnabled"] and entries["enabled"]
                else:
                    switches = {slug: entries[slug].get("off", False) for slug in DIAG["plugins"]
                                if slug != "better-paseo"}
                    if all(type(off) is bool for off in switches.values()):
                        enabled.update({slug: not off for slug, off in switches.items()})
        except (Exception, SystemExit):
            continue
    return enabled


def plugin_state():
    enabled = plugin_switches()
    plugins = {}
    for slug, version in DIAG["plugins"].items():
        if slug == "better-paseo":
            directory = ACCOUNT / ".local/share/paseo-plugins" / slug
            files = ("paseo-plugin.json", "index.client.ts", "index.server.ts")
        else:
            directory = ACCOUNT / ".local/share/magpie/community-plugins" / slug
            files = ("index.mjs", "opencode.mjs", "opencode2.mjs")
        metadata = config_object(directory / "package.json")
        plugins[slug] = {"enabled": enabled.get(slug), "reference_version": version,
                         "version_matches": metadata.get("version") == version,
                         "present": bool(metadata) and all(present(directory / name) for name in files)}
    return plugins


if __name__ == "__main__":
    if sys.argv[1:2] and sys.argv[1] in ("doctor", "status", "version", "network", "plugins", "upgrade-check"):
        diagnostic_command(sys.argv[1:])
        sys.exit(0)
    try:
        result = resolve(sys.argv[1:])
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(2)
    if isinstance(result, str):
        print(result)
    else:
        name, args = result
        # 保留调用目录、前台终端和退出码；不再搜索项目或解析用户提供的配方名。
        os.execv("/usr/bin/just", ["just", "--no-dotenv", "--justfile",
                                  "/usr/local/share/debian13-agent/instance.just", "--", name, *args])
