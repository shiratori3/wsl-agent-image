"""从项目内的固定模板生成实例的本地来源；从不扫描构建者或目标用户的家目录。"""

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import shutil
import subprocess
import tarfile


BASE = Path(__file__).resolve().parents[1]
PROFILE = (os.environ.get("AGENT_PROFILE", "full") if __name__ == "__main__"
           else globals().get("PROFILE", "full"))
LEAN = PROFILE != "full"
if LEAN:
    PLAN = runpy.run_path(str(BASE / "lib/profiles.py"))["plan"](PROFILE)
DISTRO = (os.environ["AGENT_DISTRO"] if __name__ == "__main__"
          else globals().get("DISTRO", "debian-13"))
if DISTRO == "debian-13":
    SLUG = "debian13-agent"
else:
    product = runpy.run_path(str(BASE / "lib/targets.py"))
    SLUG = product["target"](DISTRO)["slug"]


def runtime(data):
    return data if DISTRO == "debian-13" else product["render"](data, DISTRO)


def runtime_name(name):
    return name.replace("debian13-agent", SLUG)


ASSETS = BASE / "assets"
SETUP = ASSETS / "setup"
LOCK = BASE / "components.lock.json"
HOME = "home/agent/"
SOURCE = HOME + ".local/share/chezmoi/"
LIB = f"usr/local/lib/{SLUG}/"
TARGETS = {} if LEAN else runpy.run_path(str(SETUP / "managed.py"))["TARGETS"]
CHEZ = "usr/local/bin/chezmoi"
LICENSE = "usr/local/share/doc/chezmoi/LICENSE"
OPTIONAL = f"usr/local/share/{SLUG}/optional/"
SKILL_LOCK = ASSETS / "apps/magpie-skills.lock.json"
SKILLS = {} if LEAN else {name: spec for name, spec in sorted(json.loads(SKILL_LOCK.read_bytes())["skills"].items())
          if spec["bundle"] is True}
SKILL_ROOT = HOME + ".config/magpie/library/skills/"
OPENCODE_SKILLS = HOME + ".config/opencode/skills/"
if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", name) for name in SKILLS):
    raise ValueError("Magpie 技能名称不是单个安全路径分量")


def skill_links():
    return {OPENCODE_SKILLS + name: "/" + SKILL_ROOT + name for name in SKILLS}


def skill_payload(inputs):
    if LEAN:
        return {}
    directory = inputs / "magpie-skills"
    if directory.is_symlink():
        raise ValueError(f"拒绝链接目录：{directory}")
    items = {}
    for name, spec in SKILLS.items():
        path = directory / f"{name}.tar.gz"
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少普通制品：{path}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != spec["sha256"]:
            raise ValueError(f"技能制品摘要不符：{name}")
        # 只读取已校验快照中的普通文件，不执行脚本，也不使用包内属主或特殊权限。
        prefix = SKILL_ROOT + name + "/"
        seen = set()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            for entry in archive:
                rel = PurePosixPath(entry.name)
                if (not rel.parts or rel.is_absolute() or ".." in rel.parts or rel in seen
                        or not (entry.isfile() or entry.isdir())):
                    raise ValueError(f"技能归档成员无效或重复：{name}/{entry.name}")
                seen.add(rel)
                if entry.isfile():
                    with archive.extractfile(entry) as stream:
                        items[prefix + str(rel)] = stream.read(), 0o755 if entry.mode & 0o111 else 0o644, 1000
        if not items.get(prefix + "SKILL.md", (b"",))[0]:
            raise ValueError(f"技能缺少 SKILL.md：{name}")
    return items


def templates():
    files = {f".{name}": ASSETS / "base" / name for name in ("zshenv", "zshrc", "p10k.zsh", "tmux.conf")}
    files[".config/just/justfile"] = ASSETS / "base/instance.just"
    files.update({name: ASSETS / "base/zsh" / Path(name).name for name in TARGETS if name.startswith(".config/zsh/")})
    for target, name in {
        ".npmrc": "npmrc", ".bunfig.toml": "bunfig.toml", ".config/uv/uv.toml": "uv.toml",
        ".config/pip/pip.conf": "pip.conf", ".config/mise/config.toml": "mise.toml",
        ".paseo/config.json": "paseo.json", ".config/magpie/settings.json": "magpie-settings.json",
    }.items():
        files[target] = ASSETS / "apps" / name
    for unit in ("paseo.service", "magpie-windows-web.service", "mihomo.service",
                 "debian13-agent-proxy.service", "debian13-agent-opencode.service", "agentapps.slice"):
        files[".config/systemd/user/" + unit] = (SETUP if (SETUP / unit).exists() else ASSETS / "apps") / unit
    data = {name: path.read_bytes() for name, path in files.items()}
    provision = runpy.run_path(str(ASSETS / "apps/provision.py"))
    data[".config/magpie/plugins.json"] = provision["magpie_defaults"]()
    data[".config/debian13-agent/proxy.json"] = b'{"mode":"none"}\n'
    if data.keys() != TARGETS.keys():
        raise ValueError("镜像模板与 chezmoi 白名单不一致")
    return data


HISTORY = None if LEAN else runpy.run_path(str(BASE / "lib/official_history.py"), init_globals={"DISTRO": DISTRO})
BUNDLE = f"usr/local/share/{SLUG}/official.bundle"


def checked_history():
    # 此摘要在审阅导出的历史模板后更新。封包不依赖 Git 工作树、用户配置或网络。
    raw = (SETUP / "official-templates.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != "4925dc9bfe718d4c5f28ef36a64ab3cd40d8a0c601945f600b1651654d2de72d":
        raise ValueError("官方模板历史摘要不符")
    return raw


def versions(section="versions"):
    raw = checked_history()
    tree = {}
    result = []
    for version, changes in json.loads(raw)[section]:
        tree.update({path: "".join(lines).encode() for path, lines in changes.items()})
        if DISTRO == "ubuntu-24.04":
            # 从指定的公开模板快照派生独立首版，不继承 Debian 的提交或旧版兼容基线。
            if section == "versions" and (result or version == "5b4a0724a09589dfe63acf0894b6139cc3277863"):
                snapshot = {runtime_name(k): runtime(v) for k, v in tree.items()}
                if result and snapshot == result[-1][1]:
                    continue
                state = {k: hashlib.sha256(v).hexdigest() for k, v in snapshot.items()}
                # 保留首版身份；后续关联 Ubuntu 自己的父版本，回退到同一内容也不复用版本号。
                identity = [DISTRO, state] if not result else [DISTRO, result[-1][0], state]
                material = json.dumps(identity, sort_keys=True).encode()
                result.append((hashlib.sha256(material).hexdigest()[:40], snapshot))
            continue
        result.append((version, tree.copy()))
    if DISTRO == "ubuntu-24.04" and section == "versions" and not result:
        raise ValueError("缺少已审核的 Ubuntu 起始模板")
    return tuple(result)


def diagnostics():
    """只嵌入本档发行参考值；命令升级不代表实例内的应用也已升级。"""
    app = runpy.run_path(str(ASSETS / "apps/provision.py"))
    tools = {"chezmoi": json.loads(LOCK.read_bytes())["packages"]["chezmoi"]["version"]}
    for name, role in app["FILES"].items():
        if role in {"mise", "node", "pnpm", "bun", "uv", "lightpanda", "rtk", "opencode", "magpie"}:
            if not LEAN or role in PLAN["roles"]:
                tools[role] = re.match(r"[^-]+-v?(\d+\.\d+\.\d+)-", name)[1]
    plugins = {}
    if not LEAN:
        tools.update(paseo=app["PASEO"], dsh=app["DSH"])
        plugins = {key: spec["version"] for key, spec in app["MAGPIE_PLUGINS"]["packages"].items()}
        plugins[app["BETTER_PASEO_ID"]] = app["BETTER_PASEO_VERSION"]
    settings = {"distro": DISTRO, "profile": PROFILE, "slug": SLUG, "tools": tools, "plugins": plugins,
                "standalone": {"OpenCode": "opencode"} if PROFILE == "agent" else {}}
    return f"DIAG = {settings!r}\n" + (ASSETS / "base/diagnostics.py").read_text() + "\n"


def payload():
    if LEAN:
        build = runpy.run_path(str(ASSETS / "lean/build.py"))["build"]
        return build(PLAN, SLUG, runtime, LOCK, diagnostics())
    items = {}
    defaults = {}
    # 与用户全局配方同源，登录时只信任这份不受用户恢复操作影响的系统副本。
    items[f"usr/local/share/{SLUG}/instance.just"] = (runtime((ASSETS / "base/instance.just").read_bytes()), 0o644, 0)
    items[f"usr/local/bin/{SLUG}-opencode"] = (runtime((ASSETS / "apps/debian13-agent-opencode").read_bytes()), 0o755, 0)
    for key, data in templates().items():
        source = runtime_name(TARGETS[key])
        key, data = runtime_name(key), runtime(data)
        mode = 0o600 if Path(source).name.startswith("private_") else 0o644
        items[HOME + key] = (data, mode, 1000)
        items[SOURCE + source] = (data, mode, 1000)
        defaults[key] = hashlib.sha256(data).hexdigest()
    history = versions()
    bundle = HISTORY["official_build"](history)
    if (history[-1][1].keys() != HISTORY["_OFFICIAL_FULL"] | HISTORY["_OFFICIAL_ZSH"]
            or any(items[SOURCE + key][0] != data for key, data in history[-1][1].items())):
        raise ValueError("当前模板不同于已审核版本，须先更新官方历史")
    items[BUNDLE] = (bundle, 0o644, 0)
    # 副本运行后配置可能含凭据，只在母版预置，不纳入 chezmoi 或恢复默认值。
    library = json.loads((ASSETS / "apps/magpie-library.json").read_bytes())
    instructions = (ASSETS / "apps/magpie-instructions.md").read_bytes()
    block = ("<!-- magpie:begin · written by magpie from its Library -->\n"
             + instructions.decode().strip() + "\n<!-- magpie:end -->\n")
    items[HOME + ".config/magpie/library/instructions.md"] = (instructions, 0o600, 1000)
    items[HOME + ".config/opencode/AGENTS.md"] = (block.encode(), 0o600, 1000)
    library["skills"] = [{"name": name, "agents": ["opencode"]} for name in SKILLS]
    library["applied"]["opencode"]["instrHash"] = hashlib.sha256(instructions.strip()).hexdigest()[:16]
    library["applied"]["opencode"]["skills"] = list(SKILLS)
    items[HOME + ".config/magpie/library.json"] = ((json.dumps(library, indent=2) + "\n").encode(), 0o600, 1000)
    items[HOME + ".config/opencode/opencode.json"] = ((ASSETS / "apps/opencode.json").read_bytes(), 0o600, 1000)
    items[LIB + "defaults.json"] = ((json.dumps(defaults, indent=2) + "\n").encode(), 0o644, 0)
    items[LIB + "components.lock.json"] = (LOCK.read_bytes(), 0o644, 0)
    for module in ("managed.py", "optional.py", "proxy.py", "input_method.py", "instance_commands.py",
                   "memory_policy.py", "memory_report.py", "clash_runtime.py", "clash_install.py", "clash-bridge.sh"):
        data = (SETUP / module).read_bytes()
        if module == "instance_commands.py":
            data = diagnostics().encode() + data
            compile(data, module, "exec")
        items[LIB + module] = (runtime(data), 0o644, 0)
    fcitx = SETUP / "fcitx5"
    for name in ("profile", "config", "classicui.conf", "default.custom.yaml", "wanxiang-default.custom.yaml"):
        items[LIB + "fcitx5/templates/" + name] = ((fcitx / "templates" / name).read_bytes(), 0o644, 0)
    for path, root in [
        ("usr/local/bin/fcitx-run", SETUP),
        ("usr/local/bin/clash", SETUP),
        ("usr/local/bin/debian13-agent-setup", SETUP),
        ("usr/local/bin/debian13-agent-memory", SETUP),
        ("usr/local/bin/debian13-agent-terminal", ASSETS / "base"),
        ("usr/local/bin/debian13-agent-help", ASSETS / "base"),
        ("etc/systemd/user-environment-generators/60-debian13-agent-proxy", SETUP),
        ("etc/systemd/user-generators/60-debian13-agent-memory", SETUP),
    ]:
        leaf = Path(path).name
        if BASE == Path("/tmp/debian13-agent-build") and root == ASSETS / "base":
            leaf = runtime_name(leaf)
        items[runtime_name(path)] = (runtime((root / leaf).read_bytes()), 0o755, 0)
    return items


def optional_hashes():
    lock = json.loads(LOCK.read_bytes())
    packages = lock["packages"]
    if LEAN:
        if "codex" not in PLAN["packages"]:
            return {}
        codex = packages["codex"]
        return {OPTIONAL + "codex": codex["sha256"],
                **{OPTIONAL + "licenses/" + name: codex["licenses"][name]["sha256"]
                   for name in ("codex.LICENSE", "codex.NOTICE")}}
    hashes = {
        "codex": packages["codex"]["sha256"],
        "mihomo": packages["mihomo"]["sha256"],
        "zashboard.zip": packages["zashboard"]["sha256"],
        "agy_cli_linux_x64.tar.gz": packages["agy"]["download_sha256"],
    }
    for package in packages.values():
        for leaf, spec in package.get("licenses", {}).items():
            if PurePosixPath(leaf).name != leaf or leaf in ("", ".."):
                raise ValueError(f"许可文件名无效：{leaf}")
            hashes["licenses/" + leaf] = spec["sha256"]
    assets = lock["clash_assets"]
    if not {"clash-for-linux.tar.gz", "yq_linux_amd64.tar.gz", "subconverter_linux64.tar.gz",
            "GeoIP.dat", "GeoSite.dat", "Country.mmdb", "geoip.metadb"} <= assets.keys():
        raise ValueError("缺少 Clash for Linux 离线组件")
    for leaf, spec in assets.items():
        if leaf in hashes or not re.fullmatch(r"(?:licenses/)?[A-Za-z0-9][A-Za-z0-9._-]*", leaf):
            raise ValueError(f"离线文件名无效或重复：{leaf}")
        hashes[leaf] = spec["sha256"]
    return {OPTIONAL + name: sha for name, sha in hashes.items()}


def optional_sources(inputs):
    """按锁返回归档路径到本地普通文件的映射，不加载整份附件。"""
    if (inputs / "licenses").is_symlink():
        raise ValueError(f"拒绝链接目录：{inputs / 'licenses'}")
    sources = {}
    for name, sha in optional_hashes().items():
        path = inputs / name.removeprefix(OPTIONAL)
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少普通制品：{path}")
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
                raise ValueError(f"离线附件摘要不符：{path}")
        sources[name] = path
    return sources


def installation(inputs):
    items = payload()
    package = json.loads(LOCK.read_bytes())["packages"]["chezmoi"]
    for name, target, mode, sha in [
        ("chezmoi", CHEZ, 0o755, package["sha256"]),
        ("licenses/chezmoi.LICENSE", LICENSE, 0o644, package["licenses"]["chezmoi.LICENSE"]["sha256"]),
    ]:
        path = inputs / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"缺少普通制品：{path}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"制品摘要不符：{name}")
        items[target] = data, mode, 0
    for name, path in optional_sources(inputs).items():
        items[name] = path, 0o644, 0
    return items


def check_instance_navigation():
    # 在副本首次登录前，用镜像自己的 just 检查全局查找、层级参数及帮助；
    # 不以 root 加载用户配方，也不执行 show 或任何初始化动作。
    checks = (([], "just -g list"), (["list"], "just -g setup")) if LEAN else (
        ([], "just -g list"), (["passwd", "magpie"], "just -g passwd magpie show"),
        (["memory"], "just -g memory status"))
    for args, expected in checks:
        result = subprocess.run(
            ["/usr/bin/just", "--no-dotenv", "-g", *args], user=1000, group=1000, extra_groups=(),
            cwd="/home/agent", env={"PATH": "/usr/bin:/bin", "HOME": "/home/agent", "LANG": "C.UTF-8"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, encoding="utf-8", check=True, timeout=10,
        )
        if expected not in result.stdout:
            raise RuntimeError("镜像内 just 未显示预期的实例命令导航")


def replace_base_template(name, target, data):
    # 只允许精简档从本次 staging 已安装的公共入口去掉完整档专属的加载阶段。
    if (not LEAN or name != HOME + ".zshrc" or target.stat().st_nlink != 1
            or target.read_bytes() != (ASSETS / "base/zshrc").read_bytes()):
        raise ValueError(f"已有文件与模板冲突：{target}")
    target.unlink()
    with target.open("xb") as stream:
        stream.write(data)


def install():
    if BASE != Path("/tmp/debian13-agent-build") or os.environ.get("SYSTEMD_OFFLINE") != "1" or os.path.samefile("/", "/proc/1/root"):
        raise RuntimeError("只允许在构建 staging chroot 内安装")
    inputs = Path("/tmp/debian13-agent-inputs")
    items = installation(inputs / "components")
    items.update(skill_payload(inputs))
    links = skill_links()
    for name in (*items, *links):
        owner = 1000 if name in links else items[name][2]
        target = Path("/") / name
        for parent in reversed(target.parents):
            if parent.is_symlink():
                raise ValueError(f"拒绝链接目录：{parent}")
            if not parent.exists():
                parent.mkdir(mode=0o700 if owner else 0o755)
                os.chown(parent, owner, owner)
        if name in links:
            target.symlink_to(links[name])
            os.lchown(target, owner, owner)
            continue
        data, mode, owner = items[name]
        if isinstance(data, Path):
            with data.open("rb") as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
        elif os.path.lexists(target):
            if target.is_symlink() or not target.is_file():
                raise ValueError(f"已有文件与模板冲突：{target}")
            if target.read_bytes() != data:
                replace_base_template(name, target, data)
        else:
            with target.open("xb") as stream:
                stream.write(data)
        os.chown(target, owner, owner)
        target.chmod(mode)
    check_instance_navigation()


if __name__ == "__main__":
    install()
