#!/usr/bin/env python3
"""WSL Agent Image：封包与离线验收指定产品的 RootFS。"""

import argparse
import configparser
import fnmatch
from functools import cache
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib


HERE = Path(__file__).resolve().parent
TARGETS = runpy.run_path(str(HERE / "lib/targets.py"))
DISTRO = globals().get("DISTRO", "debian-13")
PROFILE = globals().get("PROFILE", "full")
PLAN = runpy.run_path(str(HERE / "lib/profiles.py"))["plan"](PROFILE)
FULL = PROFILE == "full"
SPEC = TARGETS["target"](DISTRO)
SLUG = SPEC["slug"]
OTHER = TARGETS["target"]("debian-13" if DISTRO == "ubuntu-24.04" else "ubuntu-24.04")
BASE_AUDIT = runpy.run_path(str(HERE / "lib/base_audit.py"))
TEAM = runpy.run_path(str(HERE / "lib/team.py"), init_globals={"DISTRO": DISTRO, "PROFILE": PROFILE})
TEAM_FILES = TEAM["payload"]()
OPTIONAL_FILES = TEAM["optional_hashes"]()
SKILL_LINKS = TEAM["skill_links"]()
SKILL_HASHES = {name: spec["sha256"] for name, spec in TEAM["SKILLS"].items()}
CHEZ_PACKAGE = json.loads(TEAM["LOCK"].read_bytes())["packages"]["chezmoi"]
CHEZ_FILES = {TEAM["CHEZ"]: (CHEZ_PACKAGE["sha256"], 0o755),
              TEAM["LICENSE"]: (CHEZ_PACKAGE["licenses"]["chezmoi.LICENSE"]["sha256"], 0o644)}
TOOL_FILES = (runpy.run_path(str(HERE / "lib/noble_tools.py"))["files"]()
              if DISTRO == "ubuntu-24.04" else {})
SOURCE = TEAM["SOURCE"]
SOURCE_DIRS = {p.as_posix() for name in TEAM_FILES if name.startswith(SOURCE)
               for p in PurePosixPath(name).parents}
WINDOWS_SETUP = "Prepare-WSL.ps1"
WINDOWS_BAT = "Prepare-WSL.bat"
WINDOWS_ROOT = f"etc/{SLUG}-windows-root"
WINDOWS_BIND = f"usr/local/sbin/{SLUG}-bind-windows"
WINDOWS_LINKS = {
    f"usr/local/bin/{PurePosixPath(target).name}": f"/{WINDOWS_ROOT}/{target}"
    for target in ("System32/wsl.exe", "System32/WindowsPowerShell/v1.0/powershell.exe",
                   "System32/cmd.exe", "System32/clip.exe", "explorer.exe")
}
PACKAGES = "packages.json"
MARKER = SPEC["marker"]
MARKER_TEXT = f"{SLUG}-v1" + ("" if FULL else f"-{PROFILE}") + "\n"
INIT = f"usr/local/sbin/{SLUG}-init"
TERMINAL = f"usr/local/bin/{SLUG}-terminal"
INIT_HOOK = f"/usr/bin/just --no-dotenv --justfile /usr/local/share/{SLUG}/instance.just init"
ROOT_INIT_HOOK = ('/usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 '
                  'WSL_DISTRO_NAME="${WSL_DISTRO_NAME-}" ' + INIT_HOOK)
INIT_BRANCH = ("if [[ $EUID == 0 ]]; then", ROOT_INIT_HOOK + " || exit 1",
               "else", INIT_HOOK + " || exit 1", "fi")
WSLG_RESTART = "usr/local/bin/wslg-restart"
WSLG_SOURCE = HERE / "assets/base/wslg-restart"
PINNED_SCRIPTS = {
    WSLG_RESTART: (WSLG_SOURCE, "WSLg 脚本"),
    f"etc/systemd/system/{SLUG}-dnsmasq.service": (HERE / "assets/base/debian13-agent-dnsmasq.service", "DNS 单元"),
    f"etc/{SLUG}-dnsmasq.conf": (HERE / "assets/base/dnsmasq.conf", "DNS 配置"),
    WINDOWS_BIND: (HERE / "assets/base/debian13-agent-bind-windows", "Windows 绑定脚本"),
}
if FULL:
    PINNED_SCRIPTS[INIT] = (HERE / "assets/base/debian13-agent-init", "首次初始化脚本")
    PINNED_SCRIPTS["home/agent/.local/lib/magpie-windows-web/bridge.py"] = (
        HERE / "assets/apps/bridge.py", "Magpie Web 脚本")
LINGER = "var/lib/systemd/linger/agent"
SHELL_STARTUP = ("etc/bash.bashrc", "etc/zsh/zshrc")
AGENT = "home/agent/"
MAX_CONFIG_SIZE = 1024 * 1024
EXECUTABLES = (
    "usr/bin/zsh", "usr/lib/systemd/systemd", "usr/bin/docker", TEAM["CHEZ"],
    AGENT + ".local/bin/lightpanda",
    "usr/bin/git", "usr/bin/just", "usr/sbin/dnsmasq", f"usr/local/bin/{SLUG}-help", INIT, TERMINAL,
    WSLG_RESTART, WINDOWS_BIND,
    AGENT + ".local/bin/mise", AGENT + ".local/bin/bun", AGENT + ".local/bin/uv",
)
MODEL_ROOT = AGENT + ".local/share/magpie/models/astrlink-guard/"
MODEL_FILES = ("model_int8.onnx", "model_int8.onnx_data", "tokenizer.json",
               "LICENSE", "licenses/MiniLM-MIT.txt")
MISE_CONFIG = AGENT + ".config/mise/config.toml"
PACKAGE_SOURCES = {
    AGENT + ".npmrc": "npmrc",
    AGENT + ".bunfig.toml": "bunfig.toml",
    AGENT + ".config/uv/uv.toml": "uv.toml",
    AGENT + ".config/pip/pip.conf": "pip.conf",
}
PROVISION = runpy.run_path(str(HERE / "assets/apps/provision.py"))
LIGHTPANDA_FILES = {
    AGENT + ".local/bin/lightpanda": PROVISION["UPSTREAM_SHA256"]["lightpanda"],
    AGENT + f".local/share/doc/{SLUG}-apps/lightpanda.txt": PROVISION["LIGHTPANDA_LICENSE_SHA256"],
    AGENT + f".local/share/doc/{SLUG}-apps/" + PROVISION["LIGHTPANDA_SOURCE"]: PROVISION["LIGHTPANDA_SOURCE_SHA256"],
}
PASEO_PLUGINS = AGENT + ".local/share/paseo-plugins/"
BETTER_PASEO_ID = PROVISION["BETTER_PASEO_ID"]
BETTER_PASEO_TREE = PROVISION["BETTER_PASEO_TREE"]
BETTER_PASEO_DIR = PASEO_PLUGINS + BETTER_PASEO_ID
BETTER_PASEO_MANIFEST = BETTER_PASEO_DIR + "/paseo-plugin.json"
BETTER_PASEO_PACKAGE = BETTER_PASEO_DIR + "/package.json"
# 单独报告关键入口缺失；完整文件集合及内容由运行时树摘要核对。
BETTER_PASEO_FILES = (
    "index.client.ts", "index.server.ts", "server/tasks-chunk.ts", "server/highlight-worker-source.ts",
    "server/highlight-dependencies.ts", "server/locale-packs.ts", "THIRD-PARTY-NOTICES.txt", "LICENSE",
    "shared/highlight-rpc.ts", "shared/tasks-rpc.ts",
)
BETTER_PASEO_TOP_LEVEL = {
    ".gitignore", "LICENSE", "OVERVIEW.md", "README-zh.md", "README.md", "THIRD-PARTY-NOTICES.txt",
    "assets", "index.client.ts", "index.server.ts", "package.json", "paseo-plugin.json", "server",
    "shared", "tsconfig.json",
}
MAGPIE_LOCK = PROVISION["MAGPIE_PLUGINS"]
MAGPIE_DIR = AGENT + MAGPIE_LOCK["directory"]
MAGPIE_CONFIG = AGENT + ".config/magpie/plugins.json"
MAGPIE_FILES = {f"{MAGPIE_DIR}/{slug}/{name}" for slug, spec in MAGPIE_LOCK["packages"].items()
                for name in PROVISION["magpie_files"](slug, spec)}
MAGPIE_DIRS = {str(parent) for name in MAGPIE_FILES for parent in PurePosixPath(name).parents}
REQUIRED_FILES = (
    TEAM["LICENSE"],
    AGENT + f".local/share/doc/{SLUG}-apps/" + PROVISION["LIGHTPANDA_SOURCE"],
    f"etc/systemd/system/{SLUG}-dnsmasq.service",
    f"etc/{SLUG}-dnsmasq.conf",
    AGENT + ".zshrc", AGENT + ".p10k.zsh", AGENT + ".tmux.conf",
)
if "opencode" in PLAN["roles"]:
    EXECUTABLES += (AGENT + ".local/bin/opencode",)
if "rtk" in PLAN["roles"]:
    EXECUTABLES += (AGENT + ".local/libexec/rtk/rtk",)
    REQUIRED_FILES += (AGENT + ".local/libexec/rtk/LICENSE", AGENT + ".local/libexec/rtk/LICENSE-ENGINE")
UNIT_PATH = AGENT + ".config/systemd/user/"
SERVICE_UNITS = ("paseo.service", "magpie-windows-web.service")
USER_UNITS = SERVICE_UNITS if FULL else ()
if FULL:
    REQUIRED_FILES += (AGENT + f".local/share/doc/{SLUG}-apps/lightpanda.txt",)
    EXECUTABLES += tuple(AGENT + ".local/bin/" + name for name in
                         ("paseo-password", "magpie-password", "magpie-open", "magpie", "dsh"))
    REQUIRED_FILES += (
        AGENT + ".local/lib/magpie-windows-web/bridge.py",
        AGENT + f".local/share/pnpm/{SLUG}-apps/paseo/node_modules/@opencode/client/dist/promise/service.js",
        AGENT + ".config/magpie/settings.json",
        *(BETTER_PASEO_DIR + "/" + name for name in BETTER_PASEO_FILES),
    )
else:
    # 精简档没有完整服务树。仅放行本档模板、装配入口和锁定版本的上游运行时目录。
    MISE = AGENT + ".local/share/mise/"
    THEME = AGENT + ".local/share/zinit/plugins/" + PROVISION["P10K"]
    ZINIT = AGENT + ".local/share/zinit/zinit.git"
    APP_DOC = AGENT + f".local/share/doc/{SLUG}-apps/"
    RUNTIME_DIRS = (ZINIT, THEME, MISE + "installs/node/" + PROVISION["NODE"],
                    MISE + "installs/pnpm/" + PROVISION["PNPM"])
    RUNTIME_PREFIXES = tuple(path + "/" for path in RUNTIME_DIRS)
    EXECUTABLES += (AGENT + ".local/bin/uvx", THEME + "/gitstatus/usrbin/gitstatusd",
                    MISE + "installs/pnpm/" + PROVISION["PNPM"] + "/pnpm")
    REQUIRED_FILES += (
        ZINIT + "/zinit.zsh", THEME + "/powerlevel10k.zsh-theme",
        APP_DOC + "SHA256SUMS", APP_DOC + PROVISION["LIBGIT2_SOURCE"], APP_DOC + "gitstatus-v1.5.4-source.tar.gz",
        *(APP_DOC + role + ".txt" for role in sorted(PROVISION["license_roles"](PLAN["roles"]))),
    )
    LEAN_LINKS = {MISE + "shims/" + name: "../../../bin/mise" for name in ("node", "npm", "npx", "pnpm")}
    NODE_HOME = MISE + "installs/node/" + PROVISION["NODE"] + "/"
    for command in ("npm", "npx"):
        entry = f"lib/node_modules/npm/bin/{command}-cli.js"
        LEAN_LINKS[NODE_HOME + "bin/" + command] = "../" + entry
        EXECUTABLES += (NODE_HOME + entry,)
    LEAN_LINKS[AGENT + ".local/bin/bunx"] = "bun"
    if "rtk" in PLAN["roles"]:
        LEAN_LINKS[AGENT + ".local/bin/rtk"] = "../libexec/rtk/rtk"
    LEAN_FILES = {*TEAM_FILES, *OPTIONAL_FILES, *EXECUTABLES, *REQUIRED_FILES, *LEAN_LINKS, *WINDOWS_LINKS}
    LEAN_DIRS = {str(parent) for name in (*LEAN_FILES, *RUNTIME_DIRS) for parent in PurePosixPath(name).parents}
    LEAN_DIRS.update(RUNTIME_DIRS)
    LEAN_ROOTS = (AGENT + ".config/", AGENT + ".local/", AGENT + ".paseo/", AGENT + ".agents/",
                  "usr/local/bin/", "usr/local/sbin/", TEAM["LIB"], f"usr/local/share/{SLUG}/")
# 仅在派生归档中排除可再生状态，不删除构建目录中的文件。
EXCLUDES = (
    "dev/*", "proc/*", "sys/*", "run/*", "tmp/*", "var/tmp/*",
    "var/log/*", "var/cache/apt/archives/*", "var/lib/systemd/random-seed",
    "etc/shadow-", "etc/gshadow-", "etc/hostname", "etc/hosts",
    "root/.ssh", "root/.bash_history", "root/.zsh_history",
    AGENT + ".bash_history", AGENT + ".zsh_history", AGENT + ".ssh",
    AGENT + ".gnupg", AGENT + ".cache", AGENT + ".npm",
)
AGENT_CONSENT_STATE = (
    ".config/zsh/99.local.sh",
    ".paseo/server-id", ".paseo/daemon-keypair.json", ".paseo/initial-password",
    ".paseo/local-credential", ".paseo/.initial-password-hidden", ".paseo/agents",
    ".paseo/paseo.db", ".config/magpie-windows-web/web-key", ".config/magpie/redact.key",
    ".config/magpie-windows-web/.web-key-hidden",
    ".config/magpie/masking", ".config/magpie/caller-keys.json",
    ".config/magpie/plugin-auth.json", ".config/magpie/plugin-auth.json.bak",
    ".config/magpie/plugins.json.bak", ".config/magpie/plugins/node_modules",
    ".config/magpie/library.json.bak", ".config/opencode/opencode.jsonc", ".agents/skills",
    ".local/share/opencode/auth.json", ".local/share/opencode/opencode.db",
    ".local/state/opencode/service.json", ".config/opencode/service.json",
    ".config/opencode/plugins/paseo-managed-bridge",
    f".config/systemd/user/default.target.wants/{SLUG}-opencode.service",
    f".config/{SLUG}/memory.json",
    ".config/chromium", ".config/chromium-debug",
    ".git-credentials", ".netrc", ".secrets", ".local/state/chezmoi", ".config/chezmoi",
    f".local/state/{SLUG}", f".local/share/{SLUG}", ".codex", ".gemini", ".antigravity",
    ".local/bin/agy", ".local/bin/codex", ".local/bin/mihomo", ".config/mihomo",
    ".config/systemd/user/default.target.wants/mihomo.service",
)
FORBIDDEN = (f"etc/{SLUG}-initialized", WINDOWS_ROOT, OTHER["marker"],
             "root/.netrc", "root/.git-credentials", "root/.gnupg", "root/.secrets",
             # 仅验收出厂母版：三项服务和应用组不得残留会改变受管模板的本地覆盖。
             *(base + unit + ".d" for base in (UNIT_PATH, "etc/systemd/user/")
               for unit in (*SERVICE_UNITS, f"{SLUG}-opencode.service", "agentapps.slice")),
             *(AGENT + item for item in AGENT_CONSENT_STATE))


def check(condition, message):
    if not condition:
        raise ValueError(message)


def archive_name(name):
    path = PurePosixPath(name)
    check(not path.is_absolute() and ".." not in path.parts,
          f"归档包含不安全的成员路径：{name!r}")
    return path.as_posix()


def check_lean_member(name, item):
    if name in LEAN_LINKS:
        check(item.issym() and item.linkname == LEAN_LINKS[name], f"运行时命令链接不符：{name}")
    if name.startswith(LEAN_ROOTS) or name + "/" in LEAN_ROOTS:
        check(name in LEAN_FILES or (name in LEAN_DIRS and item.isdir())
              or name.startswith(RUNTIME_PREFIXES),
              f"{PROFILE} 档不允许此组件：{name}")
        if item.isdir() and not name.startswith(AGENT):
            check(item.uid == item.gid == 0 and not item.mode & 0o022, f"系统目录权限不符：{name}")
    if name.startswith(AGENT):
        owner = TEAM_FILES[AGENT + ".zshrc"][2]
        check(item.uid == item.gid == owner and not item.mode & 0o6000, f"用户文件属主或权限不符：{name}")
        if name in EXECUTABLES or name in REQUIRED_FILES:
            check(item.isfile() and not item.mode & 0o002, f"用户程序类型或权限不符：{name}")
        if name in EXECUTABLES or name == NODE_HOME + "bin/node":
            check(item.mode & 0o100, f"用户程序缺少属主执行权限：{name}")
    if name.startswith(("etc/systemd/", "usr/lib/systemd/")):
        check(not any(part in name.rsplit("/", 1)[-1] for part in
                      ("paseo", "magpie", "mihomo", "agentapps", SLUG + "-opencode",
                       SLUG + "-memory", SLUG + "-proxy")), f"{PROFILE} 档不允许此服务：{name}")


def skill_digest(files):
    # 按 prepare_skills.py 的确定性包格式复算，验收不依赖原构建目录或副本自报的清单。
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name, (data, mode) in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            archive.addfile(info, io.BytesIO(data))
    packed = subprocess.run(["gzip", "-n", "-9", "-c"], input=raw.getvalue(), stdout=subprocess.PIPE,
                            env={k: v for k, v in os.environ.items() if k != "GZIP"}, check=True)
    return hashlib.sha256(packed.stdout).hexdigest()


def magpie_digest(hashes):
    # 使用插件根目录下的相对路径，按名称排序后绑定所有运行文件和许可的原始内容。
    sums = "".join(f"{hashes[name]}  {name}\n" for name in sorted(hashes))
    return hashlib.sha256(sums.encode()).hexdigest()


def check_services(texts, members, magpie_packages):
    paseo = json.loads(texts[AGENT + ".paseo/config.json"])
    daemon = paseo["daemon"]
    check(daemon["listen"] == "127.0.0.1:6768" and daemon["relay"]["enabled"] is False
          and not daemon.get("auth", {}).get("password"), "Paseo 监听、relay 或密码配置不符合约定")
    plugin = paseo.get("plugins", {})
    check(paseo.get("pluginsEnabled") is True and plugin == {BETTER_PASEO_ID: {
        "source": "directory", "path": "/" + BETTER_PASEO_DIR, "enabled": False,
    }} and plugin[BETTER_PASEO_ID]["enabled"] is False, "Paseo 必须只预装并关闭固定的 Better Paseo 插件")
    manifest = json.loads(texts[BETTER_PASEO_MANIFEST])
    package = json.loads(texts[BETTER_PASEO_PACKAGE])
    check(manifest["id"] == BETTER_PASEO_ID and manifest["requirements"]["paseo"] == ">=0.20.0",
          "Better Paseo 插件标识或兼容要求不符")
    check((package["name"], package["version"], package["license"]) ==
          (BETTER_PASEO_ID, PROVISION["BETTER_PASEO_VERSION"], "MIT"),
          "Better Paseo 包名、版本或许可不符")
    magpie = json.loads(texts[AGENT + ".config/magpie/settings.json"])
    check(magpie.get("redactModelName") == "astrlink-guard"
          and magpie.get("redactModel") is True and magpie.get("redactModelOff") is False,
          "Magpie 本地脱敏模型未按镜像约定启用")
    check(texts[MAGPIE_CONFIG].encode() == PROVISION["magpie_defaults"](),
          "Magpie 必须只预装并关闭四个固定的本地插件")
    for name, spec in magpie_packages.items():
        PROVISION["check_magpie_package"](json.loads(texts[name]), spec)
    revision = {name[len(MODEL_ROOT):].split("/", 1)[0] for name in members
                if name.startswith(MODEL_ROOT)}
    check(len(revision) == 1 and re.fullmatch(r"[0-9a-f]{12}", next(iter(revision))),
          "缺少唯一的 AstrLink Guard 固定修订")
    model_dir = MODEL_ROOT + next(iter(revision)) + "/"
    return (*MAGPIE_FILES, *(model_dir + f for f in MODEL_FILES))


def binding_script():
    data = TEAM["runtime"](PINNED_SCRIPTS[WINDOWS_BIND][0].read_bytes())
    if not FULL:
        data = data.replace(f"{SLUG}-v1".encode(), MARKER_TEXT.strip().encode())
        data = data.replace("；已改密的 agent 可运行 just -g recover windows rebind 系统目录".encode(), b"")
    return data


def check_locked_accounts(texts, members):
    """额外约束受限装配保留的账号数据库，不改变旧交付物的验收规则。"""
    tables = {}
    for name, fields in (("passwd", 7), ("group", 4), ("shadow", 9), ("gshadow", 4)):
        path = "etc/" + name
        item = members[path]
        private = name.endswith("shadow")
        check(item.isfile() and item.uid == 0 and
              (item.gid, item.mode) == ((42, 0o640) if private else (0, 0o644)),
              f"锁定归档的账号文件权限不符：{path}")
        table = tables[name] = {}
        for line in texts[path].splitlines():
            row = line.split(":")
            check(len(row) == fields and row[0] and row[0] not in table and "\0" not in line,
                  f"账号文件格式异常或名称重复：{path}")
            check(row[1] in ("!", "!!", "*", "!*", "*!") if private else row[1] == "x",
                  f"账号文件包含非预期密码字段：{path}")
            table[row[0]] = row
        if not private:
            check(all(re.fullmatch(r"0|[1-9][0-9]*", row[2]) for row in table.values())
                  and {n: row[2] for n, row in table.items() if row[2] in ("0", "1000")}
                  == {"root": "0", "agent": "1000"}, f"root 或 agent 身份不符：{path}")
    check(tables["passwd"]["root"][3] == "0" and tables["group"]["shadow"][2] == "42"
          and tables["passwd"].keys() == tables["shadow"].keys()
          and tables["group"].keys() == tables["gshadow"].keys(), "账号与组数据库不匹配")
    for group in ("sudo", "docker", "shadow"):
        check(all("agent" not in field.split(",") for field in
                  (tables["group"][group][3], *tables["gshadow"][group][2:])),
              f"agent 不应拥有 {group} 组权限")


# 89624f2 的完整 Core 模板契约。只供已核对独立归档摘要的种子输入使用；
# 不逐文件放行旧摘要，避免系统与用户的 just 副本跨版本混搭。
SEED_TEMPLATE_SHA256 = {
    "debian-13": "17b11e388f42dbdd584904916169e713448986ce7390cbb37b65f3e22fe68ef5",
    "ubuntu-24.04": "32c691dd5254d2f6142b1baf229859c7614b38118a363df164ee68ffe4a5e070",
}


def check_templates(team_hashes, members, *, seed_input):
    if seed_input and team_hashes.keys() == TEAM_FILES.keys():
        rows = [[name, team_hashes[name].hex(), members[name].mode, members[name].uid, members[name].gid]
                for name in sorted(team_hashes)]
        if hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest() == SEED_TEMPLATE_SHA256[DISTRO]:
            return
    for name, (data, mode, owner) in TEAM_FILES.items():
        entry = members.get(name)
        check(team_hashes.get(name) == hashlib.sha256(data).digest()
              and entry.mode == mode and entry.uid == entry.gid == owner,
              f"受管配置或初始化入口与出厂模板不一致：{name}")


def verify_image(path, *, locked=False, public_seed=False, seed_input=False):
    if seed_input:
        check(locked and PROFILE == "core", "种子输入只接受锁定 Core")
    deferred = set()
    expected_marker = MARKER_TEXT
    notices = {}
    if public_seed:
        check(locked and PROFILE == "core", "公开种子只接受锁定 Core 投影")
        if DISTRO == "ubuntu-24.04":
            policy = runpy.run_path(str(HERE / "lib/noble_public_projection.py"))
            policy["check_metadata"](path)
        else:
            check(DISTRO == "debian-13", "不支持此公开种子发行版")
            policy = runpy.run_path(str(HERE / "lib/public_projection.py"))
        deferred = policy["roots"](globals())
        expected_marker = policy["MARKER"]
        notices = policy["notices"]()
    elif locked and DISTRO == "ubuntu-24.04" and PROFILE == "core":
        # 私有 Core 不经过公开投影，仍须验收三项文件能力及其程序原文。
        runpy.run_path(str(HERE / "lib/kvm_noble_audit.py"))["check_metadata"](path, "core")
    elif locked and DISTRO == "debian-13" and PROFILE == "core":
        runpy.run_path(str(HERE / "lib/native_inputs.py"))["inventory"]("baseline")
    configs = {MARKER, "usr/lib/os-release", "etc/machine-id", "etc/passwd", "etc/group", "etc/shadow", "etc/wsl.conf",
               "etc/resolv.conf", MISE_CONFIG, *PACKAGE_SOURCES, *SHELL_STARTUP}
    if locked:
        configs.add("etc/gshadow")
    if FULL:
        magpie_packages = {f"{MAGPIE_DIR}/{slug}/package.json": spec
                           for slug, spec in MAGPIE_LOCK["packages"].items()}
        configs.update({AGENT + ".paseo/config.json", AGENT + ".config/magpie/settings.json",
                        BETTER_PASEO_MANIFEST, BETTER_PASEO_PACKAGE, MAGPIE_CONFIG, *magpie_packages})
    with gzip.open(path, "rb") as decompressed, tarfile.open(fileobj=decompressed, mode="r|") as archive:
        members = {}
        texts = {}
        team_hashes = {}
        paseo_hashes = {}
        magpie_hashes = {}
        skills = {name: {} for name in SKILL_HASHES}
        skill_members = []
        for item in archive:
            name = archive_name(item.name)
            if locked and DISTRO == "debian-13" and PROFILE == "core":
                check(not any("xattr" in key.lower() or "selinux" in key.lower() or "acl" in key.lower()
                              for key in item.pax_headers), f"Debian Core 不接受扩展权限属性：{name}")
            check(name not in members, f"归档成员重复：{name}")
            check(name not in ("usr/bin/chromium", "usr/bin/chromium-browser", "snap/bin/chromium")
                  and not name.startswith(("usr/lib/chromium/", "var/lib/snapd/snaps/chromium_")),
                  f"发现已移除的浏览器：{name}")
            if public_seed:
                check(not policy["TREE"]["_selected"](name, deferred), f"公开种子夹带延后项：{name}")
                if name in notices:
                    data = notices.pop(name)
                    check(item.isfile() and (item.uid, item.gid, item.mode, item.size) == (0, 0, 0o644, len(data))
                          and archive.extractfile(item).read() == data, f"Docker 通知不符：{name}")
            if item.islnk():
                archive_name(item.linkname)
            members[name] = item
            if not FULL:
                check_lean_member(name, item)
            if name == MAGPIE_DIR or name.startswith(MAGPIE_DIR + "/"):
                check(FULL and ((name in MAGPIE_DIRS and item.isdir())
                                or (name in MAGPIE_FILES and item.isfile() and 0 < item.size <= 4 * 1024 * 1024)),
                      f"Magpie 插件路径、类型或大小异常：{name}")
                if item.isfile() and name not in configs:
                    with archive.extractfile(item) as src:
                        magpie_hashes[name.removeprefix(MAGPIE_DIR + "/")] = hashlib.file_digest(src, "sha256").hexdigest()
            if name.startswith(PASEO_PLUGINS):
                plugin_id, _, leaf = name[len(PASEO_PLUGINS):].partition("/")
                parts = leaf.split("/")
                check(plugin_id == BETTER_PASEO_ID and (not leaf or parts[0] in BETTER_PASEO_TOP_LEVEL)
                      and "node_modules" not in parts and ".git" not in parts,
                      f"发现非预置 Paseo 插件或构建残留：{name}")
                check(item.isdir() or (leaf and item.isfile()), f"Better Paseo 不允许链接或特殊文件：{name}")
                if item.isfile() and name not in configs:
                    with archive.extractfile(item) as src:
                        paseo_hashes[leaf] = hashlib.file_digest(src, "sha256").hexdigest()
            if name == BASE_AUDIT["STATUS"]:
                check(item.isfile(), "无效的 dpkg status")
                if locked:
                    check(item.size <= 32 * 1024 * 1024 and item.uid == item.gid == 0 and not item.mode & 0o022,
                          "锁定归档的 dpkg status 大小或权限异常")
                with archive.extractfile(item) as src:
                    status = src.read()
                if locked:
                    runpy.run_path(str(HERE / "lib/baseline.py"))["check_packages"](status, DISTRO)
                installed = BASE_AUDIT["_packages"](status)
                BASE_AUDIT["check_browser_packages"](installed)
                check("libatomic1" in installed, "缺少 pnpm 所需的 libatomic1")
            if name == "etc/os-release":
                if item.issym():
                    check(item.linkname in ("../usr/lib/os-release", "/usr/lib/os-release"), "os-release 链接不符")
                else:
                    configs.add(name)
            if name.startswith(TEAM["SKILL_ROOT"]):
                skill, _, leaf = name[len(TEAM["SKILL_ROOT"]):].partition("/")
                check(skill in skills, f"非预置技能：{name}")
                skill_members.append(name)
                if not item.isdir():
                    check(leaf and item.isfile() and item.mode in (0o644, 0o755),
                          f"技能文件类型或权限不符：{name}")
                    with archive.extractfile(item) as src:
                        skills[skill][leaf] = src.read(), item.mode
            if name.startswith(TEAM["OPENCODE_SKILLS"]):
                check(item.issym() and item.linkname == SKILL_LINKS.get(name), f"OpenCode 技能链接不符：{name}")
                skill_members.append(name)
            if name in PINNED_SCRIPTS:
                source, label = PINNED_SCRIPTS[name]
                expected = source.read_bytes()
                if name == WINDOWS_BIND:
                    expected = binding_script()
                elif source.parent == HERE / "assets/base" and name != WSLG_RESTART:
                    expected = TEAM["runtime"](expected)
                check(item.isfile() and item.size == len(expected), f"无效的 {label}：{name}")
                with archive.extractfile(item) as src:
                    check(src.read() == expected, f"{label}偏离源码：{name}")
            if name in CHEZ_FILES or name in TOOL_FILES:
                label = "chezmoi" if name in CHEZ_FILES else "Ubuntu 工具"
                expected, mode = (CHEZ_FILES if name in CHEZ_FILES else TOOL_FILES)[name]
                check(item.isfile() and item.mode == mode,
                      f"{label} 制品权限不符：{name}")
                with archive.extractfile(item) as src:
                    check(hashlib.file_digest(src, "sha256").hexdigest() == expected,
                          f"{label} 制品摘要不符：{name}")
            if name in LIGHTPANDA_FILES:
                owner = TEAM_FILES[AGENT + ".zshrc"][2]
                valid_mode = (item.mode == 0o755 if name in EXECUTABLES
                              else item.mode & 0o400 and not item.mode & 0o7133)
                check(item.isfile() and item.uid == item.gid == owner and valid_mode,
                      f"Lightpanda 文件类型、属主或权限不符：{name}")
                with archive.extractfile(item) as src:
                    check(hashlib.file_digest(src, "sha256").hexdigest() == LIGHTPANDA_FILES[name],
                          f"Lightpanda 制品摘要不符：{name}")
            if name.startswith(TEAM["OPTIONAL"]) and name != TEAM["OPTIONAL"] + "licenses":
                check(name in OPTIONAL_FILES and item.isfile() and item.mode == 0o644,
                      f"离线附件名称、类型或权限不符：{name}")
                with archive.extractfile(item) as src:
                    check(hashlib.file_digest(src, "sha256").hexdigest() == OPTIONAL_FILES[name],
                          f"离线附件摘要不符：{name}")
            if name == SOURCE.rstrip("/") or name.startswith(SOURCE):
                check((name in SOURCE_DIRS and item.isdir()) or (name in TEAM_FILES and item.isfile()),
                      f"发现未授权的 chezmoi 来源或 Git 历史：{name}")
            if name in configs or name in TEAM_FILES:
                check(item.isfile() and item.size <= MAX_CONFIG_SIZE, f"无效的配置文件：{name}")
                with archive.extractfile(item) as src:
                    data = src.read()
                if name in configs:
                    texts[name] = data.decode("utf-8")
                if name in MAGPIE_FILES:
                    magpie_hashes[name.removeprefix(MAGPIE_DIR + "/")] = hashlib.sha256(data).hexdigest()
                if name in (BETTER_PASEO_MANIFEST, BETTER_PASEO_PACKAGE):
                    paseo_hashes[name.removeprefix(BETTER_PASEO_DIR + "/")] = hashlib.sha256(data).hexdigest()
                if name in TEAM_FILES:
                    team_hashes[name] = hashlib.sha256(data).digest()
        check(texts.keys() == configs, "缺少镜像必要配置")
        if locked:
            check_locked_accounts(texts, members)
        check(BASE_AUDIT["STATUS"] in members, "缺少 dpkg status，无法确认 amd64")
        check("etc/os-release" in members, "缺少 /etc/os-release")
        BASE_AUDIT["_check_release"]({k: v.encode() for k, v in texts.items() if k.endswith("/os-release")}, SPEC)
        for name, asset in PACKAGE_SOURCES.items():
            check(texts[name] == (HERE / "assets/apps" / asset).read_text(),
                  f"软件源配置偏离模板，可能包含个人凭据：{name}")
        # tar 在结束块停止解析；继续读至 gzip EOF 以检查结尾和 CRC。
        while decompressed.read(1024 * 1024):
            pass
        for name, item in members.items():
            # 允许 Debian 的 usrmerge 等符号链接，但成员不能经由符号链接父目录写出。
            for parent in PurePosixPath(name).parents:
                entry = members.get(parent.as_posix())
                check(entry is None or entry.isdir(), f"成员位于非目录路径下：{name}")
            if item.islnk():
                target = members.get(archive_name(item.linkname))
                check(target is not None and target.isfile(), f"硬链接目标缺失或不是普通文件：{name}")
        check(not any(fnmatch.fnmatchcase(name, "etc/ssh/ssh_host_*") for name in members),
              "归档包含 SSH 主机密钥材料")
        for name in FORBIDDEN:
            check(not any(item == name or item.startswith(name + "/") for item in members),
                  f"发现分发时应不存在的运行状态：{name}")
        for pattern in EXCLUDES:
            check(not any(fnmatch.fnmatchcase(item, pattern) or item.startswith(pattern + "/")
                          for item in members), f"归档包含未清理的 {pattern} 内容")
        check(not notices, "公开种子缺少 Docker 通知")
        check(texts[MARKER] == expected_marker,
              "镜像构建标记不匹配")
        check(texts["etc/machine-id"] == "",
              "母版不应带有 machine-id")
        dbus_id = members.get("var/lib/dbus/machine-id")
        check(dbus_id is None or (dbus_id.issym() and dbus_id.linkname in
              ("/etc/machine-id", "../../../etc/machine-id")), "母版不应带有独立 D-Bus machine-id")
        users = dict(line.split(":", 1) for line in
                     texts["etc/passwd"].splitlines())
        check(users["agent"].split(":")[1:3] == ["1000", "1000"] and
              users["agent"].endswith(":/home/agent:/bin/zsh") and
              users["root"].endswith(":/root:/bin/bash"), "登录账号配置不符合镜像约定")
        groups = dict(line.split(":", 1) for line in texts["etc/group"].splitlines())
        for group in ("sudo", "docker"):
            check(group in groups and groups[group].split(":")[1] != users["agent"].split(":")[2]
                  and "agent" not in groups[group].split(":")[-1].split(","),
                  f"agent 不应属于 {group} 组")
        check(not any(re.fullmatch(r"etc/systemd/system/.+\.(?:wants|requires)/"
                                    r"(?:docker\.service|docker\.socket|containerd\.service)", name)
                      for name in members), "Docker 单元不应默认启用")
        shadow = dict(line.split(":", 1) for line in
                      texts["etc/shadow"].splitlines())
        check(shadow["agent"].split(":")[:2] == ["!", "0"] and
              shadow["root"].split(":")[0] in ("!", "!!", "*", "!*") and
              all(row.startswith(("!", "*")) and "$" not in row.split(":")[0]
                  for row in shadow.values()),
              "镜像携带密码或未保留首次改密状态")
        wsl = configparser.ConfigParser(interpolation=None)
        wsl.read_string(texts["etc/wsl.conf"])
        check(wsl["user"]["default"] == "agent" and wsl.getboolean("boot", "systemd")
              and not wsl.getboolean("network", "generateResolvConf"), "WSL 配置不符合约定")
        check(wsl.get("interop", "enabled", fallback="").lower() == "true"
              and wsl.get("interop", "appendWindowsPath", fallback="").lower() == "false",
              "WSL 互操作必须开启且不追加 Windows PATH")
        # 只核对归档元数据，不能在验收机上解析或执行 Windows 目标。
        check(not any(name.startswith(f"etc/.{SLUG}-windows-root.") for name in members),
              "母版包含 Windows 绑定状态")
        entries = {name for name, item in members.items() if name.rpartition("/")[0] == "usr/local/bin"
                   and (name.lower().endswith(".exe") or (item.issym() and
                        (item.linkname.startswith(f"/{WINDOWS_ROOT}/") or item.linkname.lower().endswith(".exe"))))}
        check(entries == WINDOWS_LINKS.keys(), "Windows 互操作入口清单不符")
        check(texts["etc/resolv.conf"] == "nameserver 127.0.0.13\n",
              "默认 DNS 不符合约定")
        service_files = ()
        if FULL:
            service_files = check_services(texts, members, magpie_packages)
        else:
            missing = LEAN_LINKS.keys() - members.keys() - deferred
            check(not missing, "缺少运行时命令链接：" + ", ".join(sorted(missing)))
        node = tomllib.loads(texts[MISE_CONFIG])["tools"]["node"]
        check(re.fullmatch(r"\d+\.\d+\.\d+", node), "默认 Node 版本未固定")
        executables = (*EXECUTABLES, AGENT + f".local/share/mise/installs/node/{node}/bin/node")
        for name in (*REQUIRED_FILES, *TOOL_FILES, *service_files, *(UNIT_PATH + unit for unit in USER_UNITS), *executables):
            if public_seed and policy["TREE"]["_selected"](name, deferred):
                continue
            item = members.get(name)
            check(item is not None, f"缺少必要文件：{name}")
            if name in (INIT, TERMINAL, WSLG_RESTART, WINDOWS_BIND):
                check(item.isfile() and (item.uid, item.gid, item.mode) == (0, 0, 0o755),
                      f"系统入口必须是 root:root 0755 普通文件：{name}")
            if item.islnk():
                item = members[archive_name(item.linkname)]
            check(item.isfile() and item.size > 0 and (name not in executables or item.mode & 0o111),
                  f"必要文件类型、内容或权限不符：{name}")
        if FULL:
            check(magpie_digest(magpie_hashes) == MAGPIE_LOCK["treeSha256"], "Magpie 插件运行时摘要不符")
            check(PROVISION["better_paseo_hashes"](paseo_hashes) == BETTER_PASEO_TREE,
                  "Better Paseo 运行时摘要不符")
        for name, target in WINDOWS_LINKS.items():
            link = members[name]
            check(link.issym() and link.linkname == target and link.uid == link.gid == 0,
                  f"Windows 互操作入口必须是 root:root 的指定绝对软链接：{name}")
        linger = members.get(LINGER)
        check(linger is not None and linger.isfile() and linger.size == 0
              and linger.uid == linger.gid == 0 and linger.mode == 0o644,
              f"缺少 agent 的 linger 标记或属性不符：{LINGER}")
        for name in SHELL_STARTUP:
            entry = members[name]
            lines = tuple(line.strip() for line in texts[name].splitlines())
            check(entry.uid == 0 and not entry.mode & 0o022 and
                  any(lines[i:i + len(INIT_BRANCH)] == INIT_BRANCH for i in range(len(lines))),
                  f"交互终端初始化入口缺失或权限不符：{name}")
        for name in ("usr/bin/just", f"usr/local/share/{SLUG}"):
            entry = members.get(name)
            check(entry is not None and (entry.isfile() if name == "usr/bin/just" else entry.isdir())
                  and entry.uid == 0 and not entry.mode & 0o022, f"初始化依赖必须由 root 管理：{name}")
        for unit in USER_UNITS:
            link = members.get(UNIT_PATH + "default.target.wants/" + unit)
            check(link is not None and link.issym() and link.linkname == "../" + unit,
                  f"缺少用户服务启用链接：{unit}")
        for name in CHEZ_FILES.keys() - deferred:
            check(members[name].uid == members[name].gid == 0, f"chezmoi 制品属主不符：{name}")
        for name in TOOL_FILES:
            check(members[name].uid == members[name].gid == 0, f"Ubuntu 工具制品属主不符：{name}")
        for name in OPTIONAL_FILES:
            check(name in members, f"缺少离线附件：{name}")
            check(members[name].uid == members[name].gid == 0, f"离线附件属主不符：{name}")
        check_templates(team_hashes, members, seed_input=seed_input)
        check(SKILL_LINKS.keys() <= members.keys(), "缺少 OpenCode 技能链接")
        for name in skill_members:
            skill_owner = TEAM_FILES[AGENT + ".config/magpie/library.json"][2]
            check(members[name].uid == members[name].gid == skill_owner,
                  f"技能或链接属主不符：{name}")
        for skill, files in skills.items():
            check("SKILL.md" in files and skill_digest(files) == SKILL_HASHES[skill],
                  f"技能或许可文件与锁定制品不符：{skill}")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_mounts(root):
    # --one-file-system 无法排除同文件系统 bind mount。
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        mount = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), line.split()[4])
        check(not Path(mount).is_relative_to(root),
              f"构建目录仍有挂载：{mount}")


def check_marker(root):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root_fd = os.open(root, flags)
    try:
        etc_fd = os.open("etc", flags, dir_fd=root_fd)
        try:
            fd = os.open(Path(MARKER).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=etc_fd)
            with os.fdopen(fd, "rb") as marker:
                check(stat.S_ISREG(os.fstat(fd).st_mode) and marker.read(32) == MARKER_TEXT.encode(),
                      "仅封包 build.sh 生成的独立 RootFS")
        finally:
            os.close(etc_fd)
    finally:
        os.close(root_fd)


@cache
def delivery_modules():
    """只在生成或核对交付目录时加载 Windows 附件和说明。"""
    docs = runpy.run_path(str(HERE / "lib/delivery_docs.py"))
    return docs, docs["PACKAGES"]["UPGRADE"]


def delivery_files():
    DOCS, UPGRADE = delivery_modules()
    script = (HERE / WINDOWS_SETUP).read_bytes()
    raw = (HERE / "files" / PACKAGES).read_bytes()
    pin = f"$expectedPackagesHash = '{hashlib.sha256(raw).hexdigest()}'".encode()
    check(script.count(pin) == 1, "准备脚本与安装包清单不匹配")
    data = json.loads(raw)
    if DISTRO == "ubuntu-24.04":
        # 附件逐字节共用，发行版由向导在启动 Winc 时指定。
        script = TEAM["runtime"](script)
        # 两个产品都用独立审阅的摘要，绝不从待封入的附件反向生成信任值。
        old = UPGRADE["sha"](UPGRADE["bound"]((HERE / WINDOWS_SETUP).read_bytes()))
        script = script.replace(old.encode(), b"2858cdceb46a8c25f753cce4f5cfa912108418ebad48ae102e9764eb753a1cee")
    if not FULL:
        old = UPGRADE["sha"](UPGRADE["bound"](script, DISTRO))
        script = DOCS["lean_wizard"](script, SLUG, PROFILE)
        script = script.replace(old.encode(), UPGRADE["lean_hash"](DISTRO, PROFILE).encode())
    docs = DOCS["render"](HERE, DISTRO, data, PROFILE)
    return {WINDOWS_SETUP: script, "files/" + PACKAGES: raw,
            UPGRADE["NAME"]: UPGRADE["bound"](script, DISTRO, PROFILE), **docs}


def write_delivery(product):
    """新建交付副本的配套文件，不读取旧包向导或就地更新归档。"""
    _, UPGRADE = delivery_modules()
    setup = product / WINDOWS_SETUP
    for name, data in delivery_files().items():
        (product / name).write_bytes(data)
    bat = product / WINDOWS_BAT
    source = HERE / WINDOWS_BAT
    check(not source.is_symlink() and source.is_file(), f"需要普通文件：{source}")
    shutil.copyfile(source, bat)
    packages = product / "files" / PACKAGES
    check(setup.read_bytes().startswith(b"\xef\xbb\xbf"), "Windows PowerShell 5.1 脚本需要 UTF-8 BOM")
    check(f"$expectedPackagesHash = '{digest(packages)}'" in setup.read_text(encoding="utf-8-sig"),
          "准备脚本与安装包清单不匹配")
    items = (product / SPEC["archive"], setup, packages, product / UPGRADE["NAME"], bat)
    (product / "files/SHA256SUMS.txt").write_text(
        "".join(f"{digest(item)}  {item.relative_to(product).as_posix()}\n" for item in items))


def publish(product, out):
    subprocess.run(["mv", "-nT", "--", str(product), str(out)], check=True)
    check(not product.exists(), "输出目录已出现，未覆盖")


def reuse(args):
    archive = args.archive.absolute()
    out = args.output.absolute()
    print(f"模式：沿用归档；产品：{SPEC['label']}；来源：{archive}；SHA-256={args.sha256}；输出：{out}", flush=True)
    print("START 1/2 复制并验收未初始化归档", flush=True)
    check(not os.path.lexists(out), "输出目录必须不存在")
    check(archive.name == Path(SPEC["archive"]).name and not archive.is_symlink() and archive.is_file(),
          "需要目标产品的普通 RootFS 归档")
    check(re.fullmatch("[0-9a-f]{64}", args.sha256), "需要可信的 SHA-256")
    with tempfile.TemporaryDirectory(prefix=f".{SLUG}-", dir=out.parent) as tmp:
        product = Path(tmp) / "delivery"
        (product / "files").mkdir(parents=True)
        copy = product / SPEC["archive"]
        shutil.copyfile(archive, copy)
        check(digest(copy) == args.sha256, "RootFS 与指定的可信摘要不符")
        verify_image(copy)
        print("OK 1/2 已核对归档摘要及内部状态")
        print("START 2/2 重新生成向导和绑定", flush=True)
        write_delivery(product)
        publish(product, out)
        print("OK 2/2 已生成独立基础包")


def pack(args):
    root = args.rootfs.resolve(strict=True)
    output = Path(str(args.output).replace("{product}", SLUG))
    out = output.parent.resolve(strict=True) / output.name
    check(re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,2}", args.version), "版本须为数字版本号，如 1.0")
    check(not out.is_relative_to(root) and not os.path.lexists(out), "输出目录必须不存在，且位于 RootFS 外")
    print(f"模式：封包；产品：{SPEC['label']}；来源：{root}；输出：{out}；版本：{args.version}", flush=True)
    if DISTRO == "ubuntu-24.04":
        print("Ubuntu 锁定基础包配套向导不含 Windows 安装附件；封包本身不证明锁定复现或发布就绪。", flush=True)
    print("START 1/3 检查 RootFS 挂载", flush=True)
    check_mounts(root)
    check_marker(root)
    print("OK 1/3 检查 RootFS 挂载", flush=True)
    with tempfile.TemporaryDirectory(prefix=f".{SLUG}-", dir=out.parent) as tmp:
        stage = Path(tmp)
        product = stage / "delivery"
        product.mkdir()
        # Dashboard 用归档名推导实例名，版本仅记录在封包日志中。
        files = product / "files"
        files.mkdir()
        archive = product / SPEC["archive"]
        print("START 2/3 压缩并离线验收归档", flush=True)
        flags = [f"--exclude=./{name}" for name in EXCLUDES]
        subprocess.run(["tar", "--one-file-system", "--numeric-owner", "--xattrs",
                        "-czf", str(archive), *flags, "-C", str(root), "."], check=True)
        verify_image(archive)
        print("OK 2/3 压缩并离线验收归档", flush=True)
        print("START 3/3 生成校验清单和说明", flush=True)
        write_delivery(product)
        publish(product, out)
        print("OK 3/3 生成校验清单和说明", flush=True)


def verify(args, *, locked=False):
    DOCS, UPGRADE = delivery_modules()
    # 不先解引用归档，否则会把链接目标旁的另一份交付清单误当作当前目录。
    path = args.archive.absolute()
    print(f"模式：离线验收；归档：{path}", flush=True)
    print("START 1/2 校验 SHA-256", flush=True)
    sum_path = args.checksums or path.parent / "SHA256SUMS.txt"
    lines = sum_path.read_text().splitlines()
    product = path.parent.parent
    check(path.parent.name == "files", "请指定交付目录 files/ 下的归档")
    check(path.name == SLUG + ".tar.gz" and not os.path.lexists(product / OTHER["archive"])
          and not any(line.partition("  ")[2] == OTHER["archive"] for line in lines), "交付归档与目标发行版不匹配")
    setup = product / WINDOWS_SETUP
    upgrade = product / UPGRADE["NAME"]
    for item in (path, setup, path.parent / PACKAGES, upgrade, product / WINDOWS_BAT):
        name = item.relative_to(product).as_posix()
        matches = [line.partition("  ")[0] for line in lines if line.partition("  ")[2] == name]
        # 仅旧交付物可同时缺少 BAT 文件及其摘要；悬空链接不算缺失。
        if FULL and DISTRO == "debian-13" and name == WINDOWS_BAT and not matches and not os.path.lexists(item):
            continue
        if (FULL and DISTRO == "debian-13" and item == upgrade and not matches and not os.path.lexists(item)
                and b"$expectedUpgradeHash" not in setup.read_bytes()):
            continue
        check(len(matches) == 1 and not item.is_symlink() and item.is_file()
              and digest(item) == matches[0].lower(), f"SHA-256 校验失败：{item.name}")
        if item == upgrade:
            check(item.read_bytes() == UPGRADE["bound"](setup.read_bytes(), DISTRO, PROFILE), "升级附件与源码不匹配")
    if FULL and DISTRO == "debian-13":
        check(b"ubuntu2404-agent" not in setup.read_bytes(), "向导与 Debian 目标不匹配")
        expected = DOCS["render"](HERE, DISTRO, json.loads((path.parent / PACKAGES).read_bytes()))
    else:
        expected = delivery_files()
    for name, data in expected.items():
        item = product / name
        check(not item.is_symlink() and item.is_file() and item.read_bytes() == data,
              f"交付文件与目标发行版不匹配：{name}")
    check(f"$expectedPackagesHash = '{digest(path.parent / PACKAGES)}'" in
          (product / WINDOWS_SETUP).read_text(encoding="utf-8-sig"), "准备脚本与安装包清单不匹配")
    print("OK 1/2 校验 SHA-256", flush=True)
    print("START 2/2 检查归档结构与分发状态", flush=True)
    verify_image(path, locked=locked)
    print("OK 2/2 检查归档结构与分发状态", flush=True)


def archive(args):
    # 仅分派 Ubuntu 公开种子；完整 Core 和 Debian 仍走原有验收链。
    public = any(getattr(args, field, None) is not None
                 for field in ("public_seed_sha256", "public_release_sha256"))
    name = "noble_public_archive.py" if DISTRO == "ubuntu-24.04" and public else "archive_backend.py"
    backend = runpy.run_path(str(HERE / "lib" / name))
    if not public:
        return backend["assemble"](args, globals())
    targets = runpy.run_path(str(HERE / "lib/public_targets.py"))
    with targets["CACHE"]["Cache"](args.cache, check_only=True) as cache:
        targets["check_layout"](cache, DISTRO)
        backend["assemble"](args, globals())


def runtime_command(args):
    layer = runpy.run_path(str(HERE / "lib/archive_runtime.py"))
    backend = layer["BACKEND"]
    backend["require_user"]()
    if args.action == "build-runtime":
        if args.allow_no_landlock:
            print("警告：已显式跳过 Landlock，构建进程可读写当前账号有权访问的其他文件，"
                  "失去跨域信号隔离；仅限 Colab 等无敏感数据的临时隔离环境。仍强制启用 seccomp。",
                  file=sys.stderr, flush=True)
        layer["generate"](args, globals())
    else:
        tmp = HERE / ".tmp"
        tmp.mkdir(exist_ok=True)
        with backend["workspace"](backend["directory"](tmp)) as work, backend["isolated"](work):
            layer["verify"](args.runtime, args.runtime_sha256, work / "runtime")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    build = sub.add_parser("pack", help="将已构建的 RootFS 封包，不启动 WSL")
    for name in ("rootfs", "output"):
        build.add_argument(f"--{name}", type=Path, required=True)
    build.add_argument("--version", required=True)
    existing = sub.add_parser("reuse", help="沿用已验 Ubuntu 归档生成新基础包，不运行 WSL")
    existing.add_argument("--distro", required=True, choices=("ubuntu-24.04",))
    existing.add_argument("--archive", type=Path, required=True)
    existing.add_argument("--sha256", required=True)
    existing.add_argument("--output", type=Path, required=True)
    offline = sub.add_parser("archive", allow_abbrev=False, help="无特权离线装配：可信 Core 归档和锁定本地缓存，限静态验收")
    offline.add_argument("--distro", choices=("debian-13", "ubuntu-24.04"), required=True)
    offline.add_argument("--profile", choices=("core", "agent", "full"), required=True)
    trust = offline.add_mutually_exclusive_group(required=True)
    trust.add_argument("--seed-sha256", help="独立可信的未初始化 Core 归档 SHA-256")
    trust.add_argument("--public-seed-sha256", help="独立可信的同发行版本地瘦种子归档 SHA-256，无需发布登记")
    trust.add_argument("--public-release-sha256", help="同发行版已登记的公开瘦种子摘要，不接受归档摘要")
    for name in ("seed", "cache", "output"):
        offline.add_argument("--" + name, type=Path, required=True)
    generate = sub.add_parser("build-runtime", allow_abbrev=False, help="隔离生成离线 Full 共享运行层")
    generate.add_argument("--cache", type=Path, required=True)
    generate.add_argument("--output", type=Path, required=True)
    generate.add_argument("--allow-no-landlock", action="store_true",
                          help="跳过 Landlock 文件系统和跨域隔离，仅限 Colab 等无敏感数据的临时隔离环境；仍要求 seccomp")
    validate = sub.add_parser("verify-runtime", allow_abbrev=False, help="按外部可信摘要独立验收运行层")
    for command in (offline, validate):
        command.add_argument("--runtime", type=Path, required=command is validate)
        command.add_argument("--runtime-sha256", required=command is validate)
    audit = sub.add_parser("verify", help="离线校验现有交付包，不解包到磁盘")
    audit.add_argument("archive", type=Path)
    audit.add_argument("--checksums", type=Path)
    for command in (build, audit):
        command.add_argument("--distro", choices=("debian-13", "ubuntu-24.04"), default="debian-13")
    for command in (build, existing, audit):
        command.add_argument("--profile", choices=("core", "agent", "full"), default="full")
    args = parser.parse_args()
    try:
        # 为每个目标建立独立的验收清单，不让上一次调用或外部环境改变下一次选择。
        module = globals()
        if args.action in ("build-runtime", "verify-runtime"):
            runtime_command(args)
        else:
            if (args.distro, args.profile) != (DISTRO, PROFILE):
                module = runpy.run_path(__file__, init_globals={"DISTRO": args.distro, "PROFILE": args.profile})
            module[args.action](args)
    except (ValueError, TypeError, KeyError, IndexError, OSError, EOFError, tarfile.TarError, subprocess.CalledProcessError,
            configparser.Error) as exc:
        print(f"RESULT 失败：{exc}", file=sys.stderr)
        return 1
    print("RESULT 成功；临时 workspace 已清理或未创建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
