"""嵌入系统命令。只输出固定标签、布尔值、计数和构建时批准的版本。"""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys


ROOT = Path("/")
ACCOUNT = Path("home/agent")
COMMANDS = ("doctor", "status", "network", "version", "plugins", "services", "upgrade-check")


def local_file(path, *, metadata=False, missing=None, link_target=None, executable=False):
    # 不跟随个人目录内的链接，不阻塞在管道上；拒绝超大或非普通配置文件。
    try:
        with ExitStack() as stack:
            parent = os.open(ROOT, os.O_DIRECTORY | os.O_RDONLY)
            stack.callback(os.close, parent)
            *dirs, leaf = Path(path).parts
            for part in dirs:
                parent = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
                stack.callback(os.close, parent)
            info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
            if link_target is not None:
                return stat.S_ISLNK(info.st_mode) and os.readlink(leaf, dir_fd=parent) == link_target
            if not stat.S_ISREG(info.st_mode):
                return None
            if executable:
                return bool(info.st_size and os.access(leaf, os.X_OK, dir_fd=parent, follow_symlinks=False))
            if metadata:
                return info
            with open(leaf, "rb", opener=lambda p, f: os.open(
                    p, f | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)) as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    return None
                data = stream.read(262145)
                return data if len(data) <= 262144 else None
    except FileNotFoundError:
        return missing
    except OSError:
        return None


def present(path):
    info = local_file(path, metadata=True)
    return bool(info and info.st_size)


def empty_marker(path):
    info = local_file(path, metadata=True)
    return bool(info and info.st_size == 0)


def executable_file(path):
    return bool(local_file(path, executable=True))


def config_object(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    try:
        obj = json.loads(local_file(path) or b"", object_pairs_hook=unique)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, RecursionError):
        return {}


def unit_state(unit, user=False):
    env = {"LC_ALL": "C", "PATH": "/usr/bin:/bin"}
    args = ["/usr/bin/systemctl", "--no-pager", "--no-ask-password"]
    if user:
        args.append("--user")
        env.update(XDG_RUNTIME_DIR="/run/user/1000", DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus")
    try:
        result = subprocess.run([*args, "is-active", unit], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=2, cwd="/", env=env)
        state = result.stdout.strip()
        if state in (b"active", b"inactive", b"failed", b"activating", b"deactivating", b"reloading"):
            return state.decode()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "unknown"


def listeners(ports):
    # 只查内核本地监听表，不连接、启动或认证服务。监听不代表进程身份。
    result = {str(port): False for port in ports}
    try:
        with (ROOT / "proc/net/tcp").open("rb") as table:
            next(table)
            for line in table:
                fields = line.split()
                addr, port = fields[1].split(b":")
                number = str(int(port, 16))
                expected = b"0D00007F" if number == "53" else b"0100007F"
                if number in result and fields[3] == b"0A" and addr in (expected, b"00000000"):
                    result[number] = True
    except (OSError, StopIteration, IndexError, ValueError):
        return dict.fromkeys(result)
    return result


def upgrade_state():
    slug = DIAG["slug"]
    system = Path("usr/local/share") / slug / "instance.just"
    personal = ACCOUNT / ".config/just/justfile"
    marker = slug + "-v1" + ("" if DIAG["plugins"] else "-" + DIAG["profile"])
    release = (local_file("usr/lib/os-release") or b"").splitlines()
    distro, version = DIAG["distro"].split("-")
    recipe = local_file(system)
    fingerprints = {"system_recipe_sha256": hashlib.sha256(recipe).hexdigest() if recipe else None}
    checks = {
        "os_release": all(any(line in (f"{k}={v}".encode(), f'{k}="{v}"'.encode()) for line in release)
                          for k, v in (("ID", distro), ("VERSION_ID", version))),
        "image_marker": local_file(f"etc/{slug}-image") == (marker + "\n").encode(),
        "initialized": empty_marker(f"etc/{slug}-initialized"),
        "system_recipe": bool(recipe),
        "just": present("usr/bin/just"),
    }
    if DIAG["plugins"]:
        templates, bundle = template_checks()
        checks.update(templates)
        fingerprints["official_bundle_sha256"] = hashlib.sha256(bundle).hexdigest() if bundle else None
    return {"marker": marker, **fingerprints, "checks": checks, "personal_matches_system": bool(
        recipe and local_file(personal) == recipe),
        "system_command": f"/usr/bin/just --no-dotenv --justfile /{system} doctor --json"}


def source_defaults(distro, files):
    # 精确比较公开出厂模板，避免误认注释、同名主机前缀、额外源或覆盖项。只返回固定标签。
    # 摘要对应 assets/base/*.sources 和 assets/apps/{npmrc,bunfig.toml,pip.conf,uv.toml}。
    defaults = {
        "apt": (("中科大", "4be50772d510f7bc3c11b03d8aedd4b62e8a3a597d067a42af9a35256a5e1878")
                if distro == "debian" else
                ("Ubuntu 官方", "2e1acb26a58d3351de57a3a72521e104a07fb8ace706e7ac5d18b051f7601187")),
        "npm": ("npmmirror", "a253aec1ecb783f5a56472a4b54cb5472ba0b27d61d3fe5c755bc333089e8e23"),
        "bun": ("npmmirror", "b81627eb96d1cea610a6a54d8203a5f02a7b58a5d691b27038c531d5f94d23ed"),
        "pip": ("清华", "d4bcb0da1ab0fea5b2203d6b00cd570cb7f8bf357af86763a7d44d108a3709c5"),
        "uv": ("清华", "c977dc50a67b3fc7d3b7c9ce631d95611556b68e21f1526b24ac5aea1bf5c4e4"),
    }
    result = {key: label if hashlib.sha256(local_file(files[key]) or b"").hexdigest() == digest else None
              for key, (label, digest) in defaults.items()}
    # 与 lib/base.sh 的锁定、滚动构建两种模板对应。
    suite = "trixie" if distro == "debian" else "noble"
    docker = local_file(files["docker"])
    result["docker"] = None
    for label, host in (("Docker 官方", "download.docker.com"), ("阿里云", "mirrors.aliyun.com/docker-ce")):
        expected = (f"Types: deb\nURIs: https://{host}/linux/{distro}\nSuites: {suite}\n"
                    "Components: stable\nArchitectures: amd64\n"
                    "Signed-By: /etc/apt/keyrings/docker.asc 9DC858229FC7DD38854AE2D88D81803C0EBFCD88\n")
        if docker == expected.encode():
            result["docker"] = label
    return result


def network_state():
    distro = DIAG["distro"].split("-")[0]
    files = {"apt": f"etc/apt/sources.list.d/{distro}.sources", "docker": "etc/apt/sources.list.d/docker.sources",
             "npm": ACCOUNT / ".npmrc", "bun": ACCOUNT / ".bunfig.toml",
             "pip": ACCOUNT / ".config/pip/pip.conf", "uv": ACCOUNT / ".config/uv/uv.toml"}
    if DIAG["plugins"]:
        mode = proxy_mode()
        setup = "just -g proxy setup"
    else:
        raw = local_file(ACCOUNT / ".local/state" / DIAG["slug"] / "windows-port", missing=b"0")
        value = (raw or b"").strip()
        mode = "unknown"
        if value.isdigit() and len(value) <= 5 and int(value) <= 65535:
            mode = "windows" if int(value) else "none"
        setup = "just -g setup windows 7890 / just -g setup none"
    keys = ("http_proxy", "https_proxy", "all_proxy")
    return {
        "dns": {"local_resolver": any(line.split()[:2] == [b"nameserver", b"127.0.0.13"]
                                      for line in (local_file("etc/resolv.conf") or b"").splitlines()),
                "service": unit_state(DIAG["slug"] + "-dnsmasq.service")},
        "proxy": {"mode": mode, "environment": any(k in os.environ or k.upper() in os.environ for k in keys),
                  "setup": setup},
        "source_files": {name: present(path) for name, path in files.items()},
        "source_defaults": source_defaults(distro, files),
    }


def report(command):
    data = {"schema_version": 1, "distro": DIAG["distro"], "profile": DIAG["profile"]}
    if command in ("network", "doctor", "status", "services"):
        data.update(network_state())
    if command in ("doctor", "status", "plugins", "version"):
        data["plugins"] = plugin_state() if DIAG["plugins"] else {}
        data["reference_versions"] = DIAG["tools"]
    if command in ("doctor", "status", "version", "upgrade-check", "services"):
        data["upgrade"] = upgrade_state()
    issues = []
    if "source_defaults" in data:
        changed = [key for key, label in data["source_defaults"].items() if not label]
        if changed:
            issues.append("请核对软件源配置是否有意自定义、缺失或不可读：" + "、".join(changed))
    if command == "network":
        data["suggestions"] = issues
    if command not in ("doctor", "status", "services"):
        return data
    try:
        disk = os.statvfs(ROOT)
        free = disk.f_bavail * disk.f_frsize // (1024 * 1024)
    except OSError:
        free = None
    apps = application_state() if DIAG["plugins"] else {
        name: {"service": "standalone", "ports": [], "required": False,
               "installed": executable_file(ACCOUNT / ".local/bin" / command)}
        for name, command in DIAG["standalone"].items()}
    ports = listeners([53, *(p for app in apps.values() for p in app["ports"])])
    system = {"systemd": (ROOT / "run/systemd/system").is_dir(),
              "wsl": b"microsoft" in (local_file("proc/sys/kernel/osrelease") or b"").lower(),
              "user_manager": unit_state("user@1000.service")}
    docker = {"installed": present("usr/bin/docker"), "service": unit_state("docker.service")}
    if not all(data["upgrade"]["checks"].values()):
        issues.append("运行 just -g upgrade-check，核对镜像标记、初始化和系统命令。")
    if not system["systemd"] or system["user_manager"] != "active":
        issues.append("检查 systemd 和 user@1000.service；未完成首次设置时运行 just -g init。")
    if not data["dns"]["local_resolver"] or data["dns"]["service"] != "active" or not ports["53"]:
        issues.append("检查 /etc/resolv.conf 和本机 DNS 服务。")
    if data["proxy"]["mode"] == "unknown":
        issues.append("检查代理配置：" + data["proxy"]["setup"])
    if not docker["installed"] or docker["service"] in ("failed", "unknown"):
        issues.append("核对 Docker 安装和 docker.service 状态；默认停用是正常的。")
    if free is None or free < 1024:
        issues.append("核对根文件系统可用空间，建议至少保留 1024 MiB。")
    for name, app in apps.items():
        if not app["installed"]:
            issues.append(f"核对 {name} 的预装入口；命令升级不会补装应用。")
        elif app["service"] == "failed" or (app["required"] and (
                app["service"] != "active" or not all(ports[str(p)] for p in app["ports"]))):
            issues.append(f"运行 just -g services 核对 {name} 的服务与端口。")
    if any(not item["present"] or item["enabled"] is None for item in data.get("plugins", {}).values()):
        issues.append("运行 just -g plugins 核对预装入口和配置；升级命令不会补装插件。")
    return {**data, "system": system, "docker": docker, "disk": {"free_mib": free}, "ports": ports,
            "applications": apps, "health": "warning" if issues else "ok", "suggestions": issues}


def yes_no(value):
    return "未知" if value is None else "是" if value else "否"


def flags(values):
    return "  ".join(f"{key}={yes_no(value)}" for key, value in values.items())


def diagnostic_command(args):
    if not args or args[0] not in COMMANDS or (len(args) != 1 and args != ["doctor", "--json"]):
        print("用法：just -g doctor [--json]；其他检查不接受参数。", file=sys.stderr)
        sys.exit(2)
    command = args[0]
    data = report(command)
    if args == ["doctor", "--json"]:
        print(json.dumps(data, ensure_ascii=False, sort_keys=True))
        return
    print(data["distro"], data["profile"])
    if command in ("doctor", "status"):
        print("健康检查：", "需核对" if data["suggestions"] else "未发现异常")
        for tip in data["suggestions"]:
            print("建议：" + tip)
        system = data["system"]
        print("根分区可用 MiB：", data["disk"]["free_mib"] if data["disk"]["free_mib"] is not None else "未知")
        print("WSL：", yes_no(system["wsl"]), "systemd：", yes_no(system["systemd"]), "用户管理器：", system["user_manager"])
    if command in ("doctor", "services", "status"):
        print("Docker 已安装：", yes_no(data["docker"]["installed"]), "服务（默认停用）：", data["docker"]["service"],
              "DNS：", data["dns"]["service"])
        for name, app in data["applications"].items():
            print(name, "入口存在：", yes_no(app["installed"]), "服务：", app["service"], "默认端口：", *app["ports"])
        if not DIAG["plugins"]:
            print("本档未预装应用用户服务。")
        print("本地 IPv4 TCP 监听（不验证进程身份）：", flags(data["ports"]))
    if command in ("doctor", "network"):
        print("使用本地 DNS：", yes_no(data["dns"]["local_resolver"]), "服务：", data["dns"]["service"])
        print("代理模式：", data["proxy"]["mode"], "环境变量已设置：", yes_no(data["proxy"]["environment"]))
        print("切换代理：", data["proxy"]["setup"])
        print("软件源配置文件存在性：", flags(data["source_files"]), "（未测试外网）")
        print("出厂配置匹配：", "  ".join(f"{key}={label or '未匹配'}" for key, label in data["source_defaults"].items()))
        if command == "network":
            for tip in data["suggestions"]:
                print("建议：" + tip)
        print("软件源配置：/etc/apt/sources.list.d/、~/.npmrc、~/.bunfig.toml、~/.config/{pip,uv}/")
    if command in ("doctor", "version"):
        print("本批工具参考版本（升级命令不替换工具，不代表实装版本）：")
        for name, version in data["reference_versions"].items():
            print(f"  {name} {version}")
    if command in ("doctor", "plugins", "version"):
        if data["plugins"]:
            for name, plugin in data["plugins"].items():
                print(name, "参考版本：", plugin["reference_version"], "版本一致：", yes_no(plugin["version_matches"]),
                      "入口存在：", yes_no(plugin["present"]), "已启用：", yes_no(plugin["enabled"]))
            if any(plugin["enabled"] is None for plugin in data["plugins"].values()):
                print("警告：部分开关状态未知，请核对系统配置工具和插件配置。")
            print("配置开关不代表已登录。切换：just -g setup → 7")
        else:
            print("本档未预装应用插件。")
    if command in ("doctor", "upgrade-check", "version"):
        print("预期标记：", data["upgrade"]["marker"], "本地检查：", flags(data["upgrade"]["checks"]))
        print("系统配方 SHA-256：", data["upgrade"]["system_recipe_sha256"] or "不可读")
        if "official_bundle_sha256" in data["upgrade"]:
            print("官方模板包 SHA-256：", data["upgrade"]["official_bundle_sha256"] or "不可读")
        print("个人配方与系统副本一致：", yes_no(data["upgrade"]["personal_matches_system"]))
        if not data["upgrade"]["personal_matches_system"]:
            print("个人配方与系统副本不同或不可读；可用：", data["upgrade"]["system_command"])
        print("不在线判断最新版。备份后使用同产品同档位的 Windows 向导选项 5，以附件检查为准。")
