"""在副本内按镜像锁定的摘要安装可选组件，仅按明确选择下载 AGY，不执行制品。"""

import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path

import clash_install
import managed

LOCK = Path('/usr/local/lib/debian13-agent/components.lock.json')
MARK = 'user.debian13-agent.sha256'
ARCHIVE_MARK = 'user.debian13-agent.archive-sha256'
PASEO = '.paseo/config.json'
NAMES = ('agy', 'codex', 'mihomo', 'zashboard', clash_install.NAME)
BUNDLED = Path('/usr/local/share/debian13-agent/optional')
RECOVERY = '请联系维护者从同版可信交付包恢复内置附件后重试。'


def clash_root():
    return Path.home() / '.local/share/debian13-agent' / clash_install.NAME


def _target(name):
    if name in clash_install.GEO:
        return clash_root().parent / 'mihomo' / name
    if name == clash_install.NAME:
        return clash_root()
    if name == 'zashboard':
        return Path.home() / '.local/share/debian13-agent/zashboard'
    return Path.home() / '.local/bin' / name


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').digest()


def _tree(root):
    digest = hashlib.sha256()
    for path in sorted(root.rglob('*')):
        digest.update(os.fsencode(path.relative_to(root)) + b'\0')
        mode = path.lstat().st_mode
        if stat.S_ISREG(mode):
            digest.update(b'f' + _digest(path))
        elif stat.S_ISDIR(mode):
            digest.update(b'd')
        else:
            raise ValueError(f'面板含特殊文件：{path}')
    return digest.digest()


def _owned(path, lock=None):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if path.name == clash_install.NAME:
        if clash_install.ready(path, Path.home(), lock or json.loads(LOCK.read_bytes()), verify=True):
            return True
        raise FileExistsError(f'上游目录非本工具管理、版本不符或已变动，不覆盖：{clash_root()}')
    ui = path.name == 'zashboard'
    valid = stat.S_ISDIR(info.st_mode) if ui else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if valid:
        try:
            mark = os.getxattr(path, MARK, follow_symlinks=False)
        except OSError:
            mark = None
        if mark and mark == (_tree(path) if ui else _digest(path)):
            return True
    raise FileExistsError(f'入口非本工具管理或已变动，不覆盖：{_target(path.name)}')


def _usable(path):
    ui = path.name == 'zashboard'
    if ui and not stat.S_ISDIR(path.lstat().st_mode):
        return False
    entry = path / 'index.html' if ui else path
    info = entry.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size > 0
            and os.access(entry, os.R_OK if ui or path.name in clash_install.GEO else os.R_OK | os.X_OK)
            and len(os.getxattr(path, MARK, follow_symlinks=False)) == 32)


def mihomo_installed():
    """帮助页只检查受管入口，不遍历面板、不读订阅；安装时再校验完整摘要。"""
    try:
        for name in ('mihomo', 'zashboard', *clash_install.GEO):
            with managed._directory(_target(name).parent) as fd:
                if not _usable(Path(f'/proc/self/fd/{fd}') / name):
                    return False
        with managed._directory(clash_root().parent) as fd:
            return clash_install.ready(Path(f'/proc/self/fd/{fd}') / clash_install.NAME,
                                       Path.home(), json.loads(LOCK.read_bytes()))
    except (OSError, ValueError, KeyError):
        return False


def _current(path, package):
    try:
        mark = ARCHIVE_MARK if path.name == 'zashboard' else MARK
        return (_usable(path) and os.getxattr(path, mark, follow_symlinks=False).hex()
                == package['sha256'].lower())
    except OSError:
        return False


def _unpack(source, root):
    with zipfile.ZipFile(source) as archive:
        files = []
        for item in archive.infolist():
            parts = item.filename.removesuffix('/').split('/')
            kind = stat.S_IFMT(item.external_attr >> 16)
            if (any(part in ('', '.', '..') for part in parts) or '\\' in item.filename
                    or ':' in item.filename or item.orig_filename != item.filename
                    or kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)):
                raise ValueError('Zashboard 包含不安全的路径或文件类型。')
            if not item.is_dir():
                files.append(item)
        if not files:
            raise ValueError('Zashboard 归档为空。')
        prefix = os.path.commonpath([Path(item.filename).parent for item in files])
        root.mkdir()
        for item in files:
            dest = root / Path(item.filename).relative_to(prefix)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as src, dest.open('xb') as dst:
                shutil.copyfileobj(src, dst)
        index = root / 'index.html'
        if not index.is_file() or not index.stat().st_size:
            raise ValueError('Zashboard 的 index.html 缺失或为空。')
    os.setxattr(root, MARK, _tree(root))


def _copy(path, staged):
    # 将外部输入只读一次，校验和安装使用同一份私有副本。
    try:
        with managed._directory(path.parent) as parent:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except OSError as exc:
        if path.parent == BUNDLED:
            raise ValueError(f'无法打开 {path}：{exc}') from exc
        raise
    with ExitStack() as stack:
        stack.callback(os.close, fd)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError(f'制品不是普通文件：{path}')
        with os.fdopen(fd, 'rb', closefd=False) as src, staged.open('xb') as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)


def _agy_source(package):
    # 仅整个附件目录不存在的旧镜像允许用户另选来源，单个附件缺损不回退。
    try:
        BUNDLED.lstat()
    except FileNotFoundError:
        print(f'未找到内置附件目录 {BUNDLED}。{RECOVERY}')
    else:
        return BUNDLED / 'agy_cli_linux_x64.tar.gz'
    while True:
        choice = input('AGY 安装来源：\n  1  官方联网下载\n  2  本地官方 tar.gz\n  0  跳过\n请选择 [回车跳过]：').strip()
        if choice in ('', '0'):
            return None
        if choice == '1':
            return package['url']
        if choice == '2':
            import proxy
            value = input('AGY 官方 tar.gz 路径（Windows 盘符或 WSL 绝对路径）：').strip().strip('"')
            if value.startswith(('\\\\', '//')):
                raise ValueError('UNC 文件请先复制到本地。')
            path = proxy.local_path(value)
            if not path.is_absolute() or '..' in path.parts:
                raise ValueError('请提供本地绝对路径。')
            return path
        print('请输入有效选项。')


def _agy(source, staged, package):
    asset = staged.with_suffix('.tar.gz')
    if isinstance(source, Path):
        _copy(source, asset)
    else:
        import proxy
        env = proxy.download_environment()
        with asset.open('xb') as dst:
            subprocess.run(['/usr/bin/curl', '-q', '-fsL', '--proto', '=https', '--max-time', '600', source],
                           env=env, check=True, stdout=dst)
    if _digest(asset).hex() != package['download_sha256']:
        raise ValueError('AGY 官方归档 SHA-256 与镜像不符。')
    with tarfile.open(asset, 'r:gz') as archive:
        matches = [item for item in archive if item.name == package['member']]
        if len(matches) != 1 or not matches[0].isfile():
            raise ValueError('AGY 归档需要唯一的指定普通文件。')
        with archive.extractfile(matches[0]) as src, staged.open('xb') as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)


def _stage(source, tmp, name, package):
    ui = name == 'zashboard'
    filename = 'zashboard.zip' if ui else name
    staged = tmp / filename
    if name == 'agy':
        _agy(source, staged, package)
    else:
        _copy(source / filename, staged)
    digest = _digest(staged)
    if digest.hex() != package['sha256'].lower():
        raise ValueError(f'{filename} SHA-256 与镜像不符。')
    if name in clash_install.GEO:
        staged.chmod(0o600)
        os.setxattr(staged, MARK, digest)
    elif ui:
        _unpack(staged, tmp / name)
        os.setxattr(tmp / name, ARCHIVE_MARK, digest)
    else:
        with staged.open('rb') as src:
            if src.read(4) != b'\x7fELF':
                raise ValueError(f'{name} 不是 ELF 文件。')
        staged.chmod(0o755)
        os.setxattr(staged, MARK, digest)


def _provider(name):
    config = json.loads(managed._source(PASEO)[0])
    providers = config.setdefault('agents', {}).setdefault('providers', {})
    # Paseo 内置 antigravity 与 codex；后者由原生客户端追加 app-server 参数。
    key = 'antigravity' if name == 'agy' else 'codex'
    command = [str(_target(name))] + (['acp'] if name == 'agy' else [])
    provider = providers.setdefault(key, {})
    if 'extends' in provider or provider.get('command', command) != command:
        raise ValueError(f'已有自定义 Paseo provider，不覆盖：{key}')
    provider.update(enabled=True, command=command)
    return (json.dumps(config, indent=2) + '\n').encode()


def _publish(src, dst, exists):
    # Debian 13 / WSL 2：已有目录用 RENAME_EXCHANGE，新装用 RENAME_NOREPLACE。
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(src), -100, os.fsencode(dst), 2 if exists else 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(dst))


def install(name, *, preserve_existing=False):
    if name not in ('agy', 'codex', 'mihomo'):
        raise ValueError('未知的可选组件。')
    if os.geteuid() != 1000 or os.getuid() != 1000:
        raise PermissionError('请以普通用户 agent 运行。')
    lock = json.loads(LOCK.read_bytes())
    packages = dict(lock['packages'])
    names = (name,)
    if name == 'mihomo':
        assets = lock.get('clash_assets', {})
        if any(key not in assets for key in clash_install.ASSETS):
            raise ValueError(f'镜像锁缺少 clash-for-linux 必需附件。{RECOVERY}')
        packages[clash_install.NAME] = assets[clash_install.SOURCE]
        packages.update((key, assets[key]) for key in clash_install.GEO)
        names = (name, 'zashboard', clash_install.NAME, *clash_install.GEO)
        print('START 离线准备 Clash for Linux、Mihomo 和 Zashboard…', flush=True)
    source = _agy_source(packages[name]) if name == 'agy' else BUNDLED
    if source is None:
        return
    with ExitStack() as stack:
        plan = []
        for key in names:
            target = _target(key)
            fd = stack.enter_context(managed._directory(target.parent, create=True))
            parent = Path(f'/proc/self/fd/{fd}')
            dest = parent / key
            exists = _owned(dest, lock)
            upstream = key == clash_install.NAME
            version = packages[key]['version']
            if name == 'mihomo' and exists and (upstream or _current(dest, packages[key])):
                continue
            if name != 'mihomo':
                print(f"START 安装 {key} {version} → {target}")
            tmp = stack.enter_context(tempfile.TemporaryDirectory(dir=parent, prefix='.optional-'))
            plan.append((Path(tmp) / key, dest, exists))
        if not plan:
            print('OK 已复用本机组件。')
            return name
        if name != 'mihomo':
            print(f'安装来源：{source}')
        for src, _, _ in plan:
            try:
                if src.name == clash_install.NAME:
                    clash_install.stage(src, Path.home(), lock, BUNDLED, _copy)
                else:
                    _stage(source, src.parent, src.name, packages[src.name])
            except (ValueError, FileNotFoundError, tarfile.TarError, zipfile.BadZipFile) as exc:
                if isinstance(source, Path) and (source == BUNDLED or source.parent == BUNDLED):
                    raise ValueError(f'内置附件 {src.name} 安装失败：{exc}；{RECOVERY}') from exc
                raise
        config = None if name == 'mihomo' else _provider(name)
        with ExitStack() as rollback:
            for src, dest, exists in plan:
                if _owned(dest, lock) != exists:
                    raise RuntimeError('安装期间入口发生变化。')
                # 旧版面板只有目录摘要，解包比对相同则保留原目录。
                if (exists and src.name == 'zashboard' and _usable(dest)
                        and os.getxattr(src, MARK) == os.getxattr(dest, MARK)):
                    continue
                if exists and preserve_existing:
                    raise RuntimeError('当前已启用 Mihomo，不替换已有组件。请先切换到其他代理模式再安装。')
                _publish(src, dest, exists)
                rollback.callback(_publish, dest, src, exists)
            if config is not None:
                managed.write_config(PASEO, config)
            rollback.pop_all()
    print('OK 已安装 ' + ('Clash for Linux、Mihomo 和 Zashboard' if name == 'mihomo' else name) + '，临时目录已清理。')
    return name


def status():
    for name in NAMES:
        target = _target(name)
        try:
            with managed._directory(target.parent) as fd:
                state = '已安装' if _owned(Path(f'/proc/self/fd/{fd}') / name) else '未安装'
        except FileNotFoundError:
            state = '未安装'
        except (OSError, ValueError):
            state = '未受管或已变动'
        print(f'{name}：{state}（{target}）')


def coding():
    while True:
        answer = input('安装/升级：\n  1  Google Antigravity CLI（AGY）\n  2  Codex\n'
                       '  3  全部\n  0  跳过\n请选择 [回车跳过]：').strip()
        if answer in ('', '0'):
            return []
        choices = set(re.split(r'[\s,，]+', answer))
        if choices <= {'1', '2', '3'}:
            break
        print('请输入有效选项。')
    selected = [name for key, name in [('2', 'codex'), ('1', 'agy')] if key in choices or '3' in choices]
    if 'agy' in selected:
        agy = json.loads(LOCK.read_bytes())['packages']['agy']
        print(f"AGY {agy['version']} 适用许可，请确认：", agy['license'], *agy['terms'], sep='\n')
    installed = []
    labels = '、'.join(label for name, label in [('agy', 'AGY'), ('codex', 'Codex')] if name in selected)
    if input(f'确认安装/升级并配置 Paseo：{labels}？[y/N]：').strip().lower() not in ('y', 'yes'):
        return installed
    try:
        for name in selected:
            if install(name):
                installed.append(name)
    except (Exception, KeyboardInterrupt):
        if installed:
            print('已安装 ' + '、'.join(installed) + '，请在本机终端登录。')
            print('保存工作后重启 Paseo：just -g service paseo restart')
        raise
    return installed
