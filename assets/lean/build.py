"""精简版只从明确列出的公共素材装配，不生成完整版本的配置快照。"""

import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
BASE = HERE.parent / "base"


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"公共模板锚点不唯一或缺失：{old}")
    return text.replace(old, new)


def section(text, start, end, replacement):
    if text.count(start) != 1 or text.count(end) != 1:
        raise ValueError(f"公共模板片段边界有变化：{start} → {end}")
    return text[:text.index(start)] + replacement + text[text.index(end, text.index(start)):]


def build(plan, slug, runtime, lock, diagnostics):
    profile = plan["profile"]
    items = {}

    def put(path, data, mode=0o644):
        owner = 1000 if path.startswith("home/agent/") else 0
        items[path.replace("debian13-agent", slug)] = runtime(data), mode, owner

    def script(name, text):
        data = runtime(text.encode())
        compile(data, name, "exec")
        items[f"usr/local/{name}"] = data, 0o755, 0

    def common(name):
        # Ubuntu 的 staging 已将公共脚本改名并展开；仓库内离线核验则从原件展开。
        path = BASE / f"debian13-agent-{name}"
        if not path.exists():
            path = BASE / f"{slug}-{name}"
        text = runtime(path.read_bytes()).decode()
        return replace(text, f'b"{slug}-v1\\n"', f'b"{slug}-v1-{profile}\\n"')

    # 保留整个账号校验、锁、改密、sudo 回滚及用户总线等待逻辑，只去掉应用服务启动和检查。
    init = replace(common("init"), "查看服务入口", "查看常用命令")
    init = section(init, "    # linger 可能已在 READY", "def main():",
                   (HERE / "finish.py").read_text() + "\n\n")
    script(f"sbin/{slug}-init", init)

    terminal = section(common("terminal"), "VIEW_CREDENTIALS =", "def foreground():", "\n\n")
    terminal = section(terminal, "def resumed_login():", "def main(*, manual=False):",
                       (HERE / "terminal.py").read_text() + "\n\n")
    terminal = section(terminal, "                print(\"初始化已完成。", "            code = setup()",
                       "                print('初始化已完成。输入 just -g 查看常用命令。')\n")
    terminal = replace(terminal, "显示初始凭据", "继续可选配置")
    script(f"bin/{slug}-terminal", terminal)

    recipes = (HERE / "instance.just").read_bytes()
    put("home/agent/.config/just/justfile", recipes)
    put(f"usr/local/share/{slug}/instance.just", recipes)
    help_text = (HERE / "help.txt").read_text().replace("@PROFILE@", profile)
    setup = (HERE / "setup.py").read_text()
    if "codex" in plan["packages"]:
        help_text += "  opencode、rtk 已安装；just -g setup codex 离线安装 Codex CLI\n"
        script(f"lib/{slug}/codex.py", (HERE / "codex.py").read_text().replace(
            "@SHA256@", json.loads(lock.read_bytes())["packages"]["codex"]["sha256"]))
        setup = replace(setup, "OPTIONS = {}", "OPTIONS = {'codex': '离线安装 Codex CLI'}")
    script(f"bin/{slug}-help", "#!/usr/bin/python3 -I\n" + diagnostics +
           f"if sys.argv[1:]:\n    diagnostic_command(sys.argv[1:])\nelse:\n    print({help_text!r}, end='')\n")
    script(f"bin/{slug}-setup", setup)
    put(f"usr/local/lib/{slug}/proxy.py", (HERE / "proxy.py").read_bytes())
    zshrc = replace((BASE / "zshrc").read_text(), "|12.proxy-mihomo.sh|85.login.sh", "")
    zshrc = section(zshrc, "_agent_zsh_phase=late", 'if [[ -r "$HOME/.local/share/zinit/', "")
    put("home/agent/.zshrc", zshrc.encode())
    for name in ("zshenv", "p10k.zsh", "tmux.conf"):
        put("home/agent/." + name, (BASE / name).read_bytes())
    for name in ("00.helper.sh", "01.core.sh", "10.path.sh", "11.proxy-wsl.sh", "20.mise.sh",
                 "40.mise-pnpm.sh", "80.completion.sh", "90.theme.zshrc"):
        put("home/agent/.config/zsh/" + name, (BASE / "zsh" / name).read_bytes())
    for path, name in ((".npmrc", "npmrc"), (".bunfig.toml", "bunfig.toml"),
                       (".config/uv/uv.toml", "uv.toml"), (".config/pip/pip.conf", "pip.conf"),
                       (".config/mise/config.toml", "mise.toml")):
        put("home/agent/" + path, (HERE.parent / "apps" / name).read_bytes(),
            0o644 if name == "mise.toml" else 0o600)
    return items
