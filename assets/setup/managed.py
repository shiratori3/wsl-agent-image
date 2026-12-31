"""副本内的普通文件来源。仅使用白名单，不加载用户的 chezmoi 或 Git 配置。"""

import fcntl
import hashlib
import json
import os
import secrets
import stat
import subprocess
import tempfile
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path


HOME = Path("/home/agent")
SOURCE = HOME / ".local/share/chezmoi"
DEFAULTS = Path("/usr/local/lib/debian13-agent/defaults.json")
OFFICIAL_BUNDLE = Path("/usr/local/share/debian13-agent/official.bundle")
ZSH_FILES = (
    ".zshenv", ".zshrc",
    *(f".config/zsh/{name}" for name in (
        "00.helper.sh", "01.core.sh", "10.path.sh", "11.proxy-wsl.sh", "12.proxy-mihomo.sh",
        "20.mise.sh", "40.mise-pnpm.sh", "50.aliases.sh", "80.completion.sh", "85.login.sh",
        "90.theme.zshrc")),
)
OFFICIAL_FILES = (
    ".config/just/justfile",
    ".config/systemd/user/paseo.service",
    ".config/systemd/user/magpie-windows-web.service",
    ".config/systemd/user/agentapps.slice",
    ".config/systemd/user/debian13-agent-opencode.service",
    *ZSH_FILES,
)
PASEO = ".paseo/config.json"
MAGPIE_PLUGINS = ".config/magpie/plugins.json"
PLUGIN_IDS = ("qoder", "trae", "workbuddy", "raccoon")
_SPECS = {f"/home/agent/.local/share/magpie/community-plugins/{slug}": slug for slug in PLUGIN_IDS}
_BETTER_PATH = "/home/agent/.local/share/paseo-plugins/better-paseo"
PROXY = ".config/debian13-agent/proxy.json"
TARGETS = {
    **{name: "dot_" + name[1:] for name in ZSH_FILES},
    ".p10k.zsh": "dot_p10k.zsh",
    ".tmux.conf": "dot_tmux.conf",
    ".config/just/justfile": "dot_config/just/justfile",
    ".npmrc": "private_dot_npmrc",
    ".bunfig.toml": "private_dot_bunfig.toml",
    ".config/uv/uv.toml": "dot_config/uv/private_uv.toml",
    ".config/pip/pip.conf": "dot_config/pip/private_pip.conf",
    ".config/mise/config.toml": "dot_config/mise/config.toml",
    PASEO: "dot_paseo/private_config.json",
    ".config/magpie/settings.json": "dot_config/magpie/private_settings.json",
    MAGPIE_PLUGINS: "dot_config/magpie/private_plugins.json",
    PROXY: "dot_config/debian13-agent/private_proxy.json",
    ".config/systemd/user/agentapps.slice": "dot_config/systemd/user/agentapps.slice",
    **{f".config/systemd/user/{unit}.service": f"dot_config/systemd/user/{unit}.service"
       for unit in ("paseo", "magpie-windows-web", "mihomo", "debian13-agent-proxy", "debian13-agent-opencode")},
}


@dataclass
class _Initial:
    pid: int
    identity: tuple
    files: dict
    git: dict
    written: dict = field(default_factory=dict)


_initial = None


@contextmanager
def _directory(path, create=False):
    # 每一级都从已打开的目录继续，避免检查后又经替换的父链接访问其它位置。
    fd = os.open("/", os.O_DIRECTORY)
    try:
        for name in path.relative_to("/").parts:
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _session():
    if os.getuid() != 1000 or os.geteuid() != 1000:
        raise PermissionError("仅允许 agent 运行配置管理。")
    with _directory(SOURCE) as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd


def _read(path, *, limit=None):
    try:
        with _directory(path.parent) as parent:
            fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"不是独立普通文件：{path}")
        data = stream.read() if limit is None else stream.read(limit + 1)
        if limit is not None and len(data) > limit:
            raise ValueError(f"配置文件过大：{path}")
        return data, stat.S_IMODE(info.st_mode)


def _replace(path, before, after, *, limit=None, exclusive=False):
    with _directory(path.parent, create=True) as parent, ExitStack() as stack:
        if path == HOME / PASEO:
            # 与 paseo-password 共用初始化锁，在锁内复核确认时的版本，避免丢失并发改密。
            lock = os.open(".debian13-init.lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                           0o600, dir_fd=parent)
            stack.callback(os.close, lock)
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Paseo 初始化锁不是独立普通文件。")
            fcntl.flock(lock, fcntl.LOCK_EX)
        def recheck():
            if _read(path, limit=limit) != before:
                raise RuntimeError(f"文件已变动，请重新检查：{path}")

        if after is None:  # 回滚新建的文件或显式清除已校验的个人偏好。
            recheck()
            os.unlink(path.name, dir_fd=parent)
            return
        data, mode = after
        tmp = ".managed-" + secrets.token_hex(12)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fchmod(fd, mode)
            if exclusive:
                # 首次保存个人偏好时，不替换其他程序在检查后刚创建的同名文件。
                os.link(tmp, path.name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                os.unlink(tmp, dir_fd=parent)
            else:
                recheck()
                os.replace(tmp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
        except BaseException:
            os.unlink(tmp, dir_fd=parent)
            raise


def _apply(changes):
    done = []
    try:
        for path, before, after in changes:
            if before != after:
                _replace(path, before, after)
                done.append((path, after, before))
    except BaseException:
        failures = []
        for change in reversed(done):
            try:
                _replace(*change)
            except Exception:
                failures.append(str(change[0]))
        if failures:
            raise RuntimeError("回滚未完成，请检查：" + "、".join(failures))
        raise


def _run(argv, cwd, env=None):
    result = subprocess.run(argv, cwd=cwd, env={"HOME": str(cwd), "PATH": "/usr/bin:/bin", **(env or {})},
                            stdin=subprocess.DEVNULL, capture_output=True)
    if result.returncode:
        raise RuntimeError(f"{argv[0]} 操作失败（退出码 {result.returncode}）。")
    return result.stdout


def _render(relative, data):
    # 只交给 chezmoi 一个普通文件，不让其扫描真实来源的模板、脚本和外部资源。
    with tempfile.TemporaryDirectory(prefix="debian13-agent-", dir="/tmp") as tmp:
        root = Path(tmp)
        source = root / "source"
        item = source / TARGETS[relative]
        item.parent.mkdir(parents=True)
        item.write_bytes(data)
        config = root / "empty.json"
        config.write_text("{}")
        result = _run(["/usr/local/bin/chezmoi", "--config", str(config), "--source", str(source),
                       "--destination", str(root), "cat", str(root / relative)], root)
        if result != data:
            raise RuntimeError(f"普通文件渲染结果不一致：{relative}")
        return result


def _source(relative):
    item = _read(SOURCE / TARGETS[relative])
    if item is None:
        raise FileNotFoundError(f"缺少受管来源：{relative}")
    if relative == PASEO and "auth" in json.loads(item[0])["daemon"]:
        raise ValueError("Paseo 来源不可包含运行时认证配置。")
    return item


def _desired(relative, data, current):
    if relative == PASEO and current is not None:
        # 密码由 paseo-password 独立维护。配置损坏时不能假定密码不存在。
        active = json.loads(current[0])
        daemon = active["daemon"]
        config = json.loads(data)
        if "auth" in daemon:
            config["daemon"]["auth"] = daemon["auth"]
            data = (json.dumps(config, indent=2) + "\n").encode()
        if active == config:
            data = current[0]
    mode = 0o600 if Path(TARGETS[relative]).name.startswith("private_") else 0o644
    return data, mode


def restore_targets(modules):
    if not modules:
        return tuple(TARGETS)
    names = {Path(path).name for path in ZSH_FILES}
    for name in modules:
        if name == "zsh" or name in names:
            continue
        if name == "99.local.sh":
            raise ValueError("99.local.sh 是个人文件，不受管。请从自己的备份恢复。")
        if name in {Path(path).name for path in TARGETS}:
            raise ValueError("该文件受管，但不在 Zsh 分组内，不能单独恢复。请先用 just -g config diff 核对差异。")
        raise ValueError("无效模块。只接受 zsh 或 just -g config 列出的文件名，不接受路径、通配符或选项。")
    return tuple(path for path in ZSH_FILES if "zsh" in modules or Path(path).name in modules)


def _diff(targets):
    changes = []
    for relative in targets:
        source = _source(relative)
        current = _read(HOME / relative)
        if current != _desired(relative, source[0], current):
            changes.append((relative, source, current))
            print(f"{'缺失' if current is None else '已修改'}：{relative}")
    if not changes:
        print("受管配置与本地来源一致。" if len(targets) == len(TARGETS) else "所选文件与本地来源一致。")
    return changes


def show_diff():
    with _session():
        _diff(TARGETS)


def _confirm():
    return input("仅覆盖上述受管差异？输入 yes 确认，其它输入取消：").strip() == "yes"


def restore(*modules):
    targets = restore_targets(modules)
    with _session():
        print(f"当前本地来源：{SOURCE}（不回退 Git 历史）")
        changes = _diff(targets)
        if not changes:
            return
        if modules:
            print(f"仅补齐或覆盖以上 {len(changes)} 个 Zsh 文件，不改其他配置。")
            if len(targets) != len(ZSH_FILES) and any(
                    Path(key).name in (".zshrc", "01.core.sh", "80.completion.sh", "12.proxy-mihomo.sh",
                                       "85.login.sh") for key, _, _ in changes):
                print("请核对入口和片段是否配套：旧版 .zshrc 不启用分阶段片段，新入口也可能缺少片段。")
        else:
            print(f"全量恢复将补齐或覆盖以上 {len(changes)} 个受管文件，保留 Paseo 现有认证。")
            print("只想恢复单个 Zsh 文件？请取消，再运行 just -g config restore 20.mise.sh（示例）。")
            print("不恢复密码、订阅、登录态、OpenCode 配置或个人内存设置。")
        print("覆盖无法自动撤销。请先核对来源，另行备份要保留的修改。")
        if not _confirm():
            print("已取消，未写入配置。")
            return
        plan = []
        entry = None
        last_fragment = -1
        for relative, source, current in changes:
            if _source(relative) != source:
                raise RuntimeError(f"来源已变动，请重新检查：{relative}")
            data = _render(relative, source[0])
            if relative == ".zshrc":
                entry = len(plan)
            elif relative.startswith(".config/zsh/"):
                last_fragment = len(plan)
            plan.append((HOME / relative, current, _desired(relative, data, current)))
        # 先补齐本次要写的片段，再切换入口；_apply 失败时会反序恢复。
        if entry is not None and entry < last_fragment:
            plan.insert(last_fragment, plan.pop(entry))
        _apply(plan)
        restored = {key for key, _, _ in changes}
        print(f"已恢复 {len(plan)} 个受管文件。")
        if restored.intersection(ZSH_FILES) or restored.intersection({".p10k.zsh", PROXY}):
            print("请新开终端验证，当前终端的环境未变。")
        if restored.intersection({PASEO, PROXY}) or any(
                key.startswith((".config/systemd/user/", ".config/magpie/")) for key in restored):
            print("未重启或重载服务。请核对相关配置，保存工作后按需重新加载或重启对应服务。")


def write_config(relative: str, data: bytes):
    if relative not in (PROXY, PASEO):
        raise ValueError("不是向导可写的配置。")
    with _session():
        source = _source(relative)
        current = _read(HOME / relative)
        if current != _desired(relative, source[0], current):
            print(f"目标存在自定义差异：{relative}")
            if not _confirm():
                raise RuntimeError("已取消，未写入配置。")
        config = json.loads(data)
        if relative == PASEO:
            config["daemon"].pop("auth", None)
            data = (json.dumps(config, indent=2) + "\n").encode()
        elif (not isinstance(config, dict) or set(config) - {"mode", "port"}
              or config.get("mode") not in ("none", "windows", "mihomo")
              or type(config.get("port", 7890)) is not int or not 1 <= config.get("port", 7890) <= 65535):
            raise ValueError("代理来源只接受模式和端口。")
        else:
            # 不保留重复键中被覆盖的原始内容。
            data = (json.dumps(config, separators=(",", ":")) + "\n").encode()
        rendered = _render(relative, data)
        _apply([(SOURCE / TARGETS[relative], source, (data, 0o600)),
                (HOME / relative, current, _desired(relative, rendered, current))])
        if _initial is not None and source[0] != data:
            _initial.written[relative] = (data, 0o600)


def _plugin_config(relative, data):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("插件配置包含重复键。")
        return obj

    config = json.loads(data, object_pairs_hook=unique)
    if not isinstance(config, dict):
        raise ValueError(f"插件配置必须为对象：{relative}")
    json.dumps(config, allow_nan=False)
    plugins = config.get("plugins")
    if relative == PASEO:
        better = plugins.get("better-paseo") if isinstance(plugins, dict) else None
        if (not isinstance(config.get("daemon"), dict) or type(config.get("pluginsEnabled")) is not bool
                or not isinstance(better, dict) or better.get("source") != "directory"
                or better.get("path") != _BETTER_PATH or type(better.get("enabled")) is not bool):
            raise ValueError("缺少预装 Better Paseo 配置或配置不符合预期。")
        return config, better

    if not isinstance(plugins, list):
        raise ValueError("缺少 Magpie 插件列表。")
    entries = {}
    for item in plugins:
        if not isinstance(item, dict) or not isinstance(item.get("spec"), str):
            raise ValueError("Magpie 插件条目无效。")
        slug = _SPECS.get(item["spec"])
        if slug is None:
            continue
        if slug in entries or type(item.get("off", False)) is not bool or item.get("autoUpdate") != "off":
            raise ValueError(f"预装 Magpie 插件条目重复或配置不符合预期：{slug}")
        entries[slug] = item
    if len(entries) != len(PLUGIN_IDS):
        raise ValueError("缺少预装 Magpie 插件配置。")
    return config, entries


def _plugin_files():
    files = {}
    for relative in (MAGPIE_PLUGINS, PASEO):
        for path in (SOURCE / TARGETS[relative], HOME / relative):
            item = _read(path)
            if item is None:
                raise FileNotFoundError(f"缺少插件配置：{path}")
            config, entries = _plugin_config(relative, item[0])
            if relative == PASEO and path != HOME / relative and "auth" in config["daemon"]:
                raise ValueError("Paseo 来源不可包含运行时认证配置。")
            files[path] = (item, config, entries)
    return files


def _active_plugins(files):
    _, _, entries = files[HOME / MAGPIE_PLUGINS]
    _, config, better = files[HOME / PASEO]
    enabled = config["pluginsEnabled"] and better["enabled"]
    return frozenset(key for key, item in entries.items() if not item.get("off")), enabled


def plugin_state():
    """校验两侧配置，按活动配置的总开关和单项开关显示状态。"""
    with _session():
        files = _plugin_files()
        if not files[HOME / PASEO][1]["pluginsEnabled"]:
            print("Paseo 全局插件开关已关闭，Better Paseo 不生效。本菜单不会打开全局开关。")
        return _active_plugins(files)


def _set_magpie(entries, toggles):
    changed = False
    for slug, enabled in toggles.items():
        entry = entries[slug]
        if enabled and "off" in entry:
            del entry["off"]
            changed = True
        elif not enabled and not entry.get("off"):
            entry["off"] = True
            changed = True
    return changed


def write_plugins(before, selected, better):
    if (not isinstance(selected, (set, frozenset)) or selected.difference(PLUGIN_IDS) or type(better) is not bool
            or not isinstance(before, tuple) or len(before) != 2 or not isinstance(before[0], frozenset)
            or before[0].difference(PLUGIN_IDS) or type(before[1]) is not bool):
        raise ValueError("插件选择无效。")
    with _session():
        files = _plugin_files()
        if _active_plugins(files) != before:
            raise RuntimeError("插件开关已变动，请重新选择。")
        toggles = {slug: slug in selected for slug in before[0] ^ selected}
        changes = []
        written = {}
        # 来源与活动配置各自打补丁，不能将认证、插件选项或其他差异带到另一侧。
        for relative in (MAGPIE_PLUGINS, PASEO):
            source = SOURCE / TARGETS[relative]
            for path in (source, HOME / relative):
                item, config, entries = files[path]
                changed = False
                if relative == MAGPIE_PLUGINS:
                    changed = _set_magpie(entries, toggles)
                elif better != before[1]:
                    if better and not config["pluginsEnabled"]:
                        raise ValueError("Paseo 全局插件开关已关闭，不能启用 Better Paseo。")
                    if entries["enabled"] != better:
                        entries["enabled"] = better
                        changed = True
                if changed:
                    data = (json.dumps(config, indent=2) + "\n").encode()
                    if path == source:
                        _render(relative, data)
                        written[relative] = (data, 0o600)
                    changes.append((path, item, (data, 0o600)))
        if changes:
            if any(_read(path) != item for path, (item, _, _) in files.items()):
                raise RuntimeError("插件配置已变动，请重新检查。")
            _apply(changes)
            if _initial is not None:
                _initial.written.update(written)


def _git(root, *args):
    # Noble 的 Git 2.43 不接受 --no-lazy-fetch；环境变量同样禁止隐式补取对象，不影响显式导入本地 Bundle。
    return _run(["/usr/bin/git", "-c", "core.hooksPath=/dev/null",
          "-c", "user.name=Debian 13 Agent", "-c", "user.email=agent@localhost",
          *args], root, {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                         "GIT_ATTR_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file", "GIT_NO_LAZY_FETCH": "1"})


def show_history():
    # 固定本地仓库和分支，不读取上层仓库、不按需下载、不输出可能含敏感信息的提交说明。
    with _session(), _directory(SOURCE / ".git"):
        options = ("--git-dir=.git", "--no-pager")
        # 旧实例未迁移时仍可查看 main，不能随当前检出的分支切换到官方历史。
        refs = _git(SOURCE, *options, "for-each-ref", "--format=%(refname)",
                    "refs/heads/stable", "refs/heads/latest").splitlines()
        branch = "stable" if b"refs/heads/stable" in refs else "main"
        log = (*options, "log", "--no-show-signature", "--no-decorate", "--no-patch", "--no-notes")
        history = _git(SOURCE, *log, "--format=%h %ci", "refs/heads/" + branch, "--")
        print(f"本地 chezmoi 来源 {branch}：提交号和时间，最新在前。")
        print("首次向导会记录出厂配置，可能另有选装记录；后续修改不自动备份。")
        print("若由选项 5 补建历史，起点只含旧版官方模板，不是个人配置备份。")
        print(history.decode("ascii"), end="")
        if b"refs/heads/latest" in refs:
            print("官方模板 latest：合成提交号，最新在前。")
            print(_git(SOURCE, *log, "--format=%h", "refs/heads/latest", "--").decode("ascii"), end="")
        print("以上是 Git 提交号，不是 Windows 向导选项 5 显示的模板版本。")
        print("just -g config restore 使用当前本地来源，不回退到这些提交。")


def _metadata(root):
    # 只遍历隔离目录内由本进程 Git 生成的元数据，不扫描实例仓库。
    directory = root / ".git"
    metadata = {}
    for path in (directory, *directory.rglob("*")):
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o022:
            mode &= ~0o022
            path.chmod(mode)
        if path.is_file():
            metadata[path.relative_to(directory)] = path.read_bytes(), mode
    return metadata


def _import_latest(root, files):
    # 只导入系统出厂包的官方分支，不写远端、标签或 FETCH_HEAD，不检出其工作树。
    ref = "refs/heads/latest"
    _git(root, "-c", "pack.writeReverseIndex=false", "fetch",
         "--no-tags", "--no-write-fetch-head", "--no-auto-maintenance",
         "--no-recurse-submodules", str(OFFICIAL_BUNDLE), f"{ref}:{ref}")
    expected = {TARGETS[key]: files[key][0] for key in OFFICIAL_FILES}
    listing = _git(root, "ls-tree", "-rz", "--format=%(objectmode) %(objecttype) %(path)", ref)
    if listing != b"".join(b"100644 blob " + name.encode() + b"\0" for name in sorted(expected)):
        raise ValueError("官方历史与出厂文件清单不一致。")
    for name, data in expected.items():
        if _git(root, "cat-file", "blob", f"{ref}:{name}") != data:
            raise ValueError(f"官方历史与出厂配置不一致：{name}")


def _identity(fd):
    info = os.stat(".git", dir_fd=fd, follow_symlinks=False)
    return info.st_dev, info.st_ino


def snapshot():
    """首次初始化时冻结干净来源。已有 Git 目录一律不打开、不重写。"""
    global _initial
    with _session() as fd:
        _initial = None
        try:
            info = os.stat(".git", dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("来源的 .git 不是普通目录。")
            return
        # 同一文件系统中完成初始化后再发布，失败不留下半成品 .git。
        defaults = json.loads(DEFAULTS.read_bytes())
        if defaults.keys() != TARGETS.keys():
            raise ValueError("出厂摘要清单与受管范围不一致。")
        with tempfile.TemporaryDirectory(dir=f"/proc/self/fd/{fd}", prefix=".baseline-") as tmp:
            root = Path(tmp)
            files = {}
            for relative, name in TARGETS.items():
                files[relative] = _source(relative)
                data = files[relative][0]
                if hashlib.sha256(data).hexdigest() != defaults[relative]:
                    raise ValueError(f"来源与出厂摘要不一致，未创建基线：{relative}")
                item = root / name
                item.parent.mkdir(parents=True, exist_ok=True)
                item.write_bytes(data)

            _git(root, "init", "--template=", "--initial-branch=stable")
            _import_latest(root, files)
            _git(root, "add", "--", *TARGETS.values())
            _git(root, "commit", "--no-gpg-sign", "-m", "记录实例初始受管配置")
            metadata = _metadata(root)
            os.rename(root / ".git", ".git", dst_dir_fd=fd)
            _initial = _Initial(os.getpid(), _identity(fd), files, metadata)


def _selected(relative, before, after):
    if relative == PROXY:
        # write_config 已校验模式、端口并重新编码，排除其它字段及重复键。
        return json.loads(before) != json.loads(after)
    if relative not in (PASEO, MAGPIE_PLUGINS):
        return False
    try:
        original, entries = _plugin_config(relative, before)
        config, selected = _plugin_config(relative, after)
    except ValueError:
        return False
    if relative == MAGPIE_PLUGINS:
        toggles = {slug: not entry.get("off") for slug, entry in selected.items()
                   if entries[slug].get("off") != entry.get("off")}
        changed = _set_magpie(entries, toggles)
    else:
        changed = entries["enabled"] != selected["enabled"]
        entries["enabled"] = selected["enabled"]
        if not isinstance(original.get("agents"), dict) or not isinstance(config.get("agents"), dict):
            return False
        providers = original["agents"].get("providers")
        proposed = config["agents"].get("providers")
        if not isinstance(providers, dict) or not isinstance(proposed, dict):
            return False
        known = {"antigravity": ["/home/agent/.local/bin/agy", "acp"],
                 "codex": ["/home/agent/.local/bin/codex"]}
        for key, command in known.items():
            if key in proposed and key not in providers:
                providers[key] = {"enabled": True, "command": command}
                changed = True
    # 严格比较类型，不能把 JSON 的 1 当成 true。
    return changed and json.dumps(original, sort_keys=True) == json.dumps(config, sort_keys=True)


def snapshot_selected():
    """初创进程只可追加一次，任何已有历史、暂存区或未确认的来源变化都不代为提交。"""
    global _initial
    with _session() as fd:
        state, _initial = _initial, None
        if not state or state.pid != os.getpid() or not state.written or _identity(fd) != state.identity:
            return
        for relative, expected in (state.files | state.written).items():
            if _source(relative) != expected:
                return
        selected = {TARGETS[key]: data for key, (data, _) in state.written.items()
                    if _selected(key, state.files[key][0], data)}
        if not selected:
            return

        # 只用初创时缓存的可信 Git 数据，不读取实例中的 attributes、filter、hooks 等指令。
        directory = SOURCE / ".git"
        with tempfile.TemporaryDirectory(dir=f"/proc/self/fd/{fd}", prefix=".selected-") as tmp:
            root = Path(tmp)
            for name, (data, mode) in state.git.items():
                path = root / ".git" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(mode)
            for name, data in selected.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            _git(root, "add", "--", *selected)
            _git(root, "commit", "--no-gpg-sign", "-m", "记录首次向导的非敏感配置")
            updated = _metadata(root)

        # 同时占用 Git 的索引和分支锁，复核原值后才发布新增对象、索引和分支。
        with ExitStack() as stack:
            for name in ("index.lock", "refs/heads/stable.lock"):
                path = directory / name
                parent = stack.enter_context(_directory(path.parent))
                lock = os.open(path.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
                os.close(lock)
                stack.callback(os.unlink, path.name, dir_fd=parent)
            if _identity(fd) != state.identity or any(_read(directory / name) != item
                                                      for name, item in state.git.items()):
                return
            branch = Path("refs/heads/stable")
            order = sorted(updated, key=lambda name: (name == branch, name in state.git))
            _apply([(directory / name, state.git.get(name), updated[name]) for name in order])
