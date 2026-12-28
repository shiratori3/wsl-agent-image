"""在已初始化的副本中按需安装输入法，不启动服务或迁移已有词库。"""

import grp
import hashlib
import os
from pathlib import Path
import platform
import pwd
import shlex
import shutil
import stat
import subprocess
import tempfile
import zipfile

import proxy


ASSETS = Path('/usr/local/lib/debian13-agent/fcitx5')
ETC = Path('/etc')
RELEASE = 'https://cnb.cool/amzxyz/rime-wanxiang/-/releases/download'
BASE = RELEASE + '/v18.4.1/rime-wanxiang-base.zip'
BASE_SHA256 = '7af62c7e50ca7f426c1d2b831831a35d465d7899d3f297d60426f904e908c702'
MODEL = RELEASE + '/model/wanxiang-lts-zh-hans.gram'
MODEL_SHA256 = '9dee9f9135e46dd953cfd4d233d566d839f2447738503d6047211b2313ef8bf6'
PACKAGES = ('fcitx5', 'fcitx5-rime', 'fcitx5-frontend-gtk3', 'rime-data-luna-pinyin', 'fonts-noto-cjk')
EXTRA = ('librime-plugin-lua', 'librime-plugin-octagram', 'curl', 'ca-certificates')
RELOGIN = ('请退出配置中心，新开 Windows PowerShell，运行 wsl.exe -d "debian13-agent" -u agent --cd /home/agent'
           '（按实际实例名替换 debian13-agent），进入后运行 just -g config input。')


def _needs_sg():
    try:
        sudo = grp.getgrnam('sudo')
        if sudo.gr_gid == os.getegid() or sudo.gr_gid in os.getgroups():
            return False
        # 首次改密后 usermod 已写入组成员，但发起向导的旧终端仍沿用原进程组。
        uid = os.getuid()
        if uid == os.geteuid() and pwd.getpwuid(uid).pw_name == 'agent' and 'agent' in sudo.gr_mem:
            return True
    except (KeyError, OSError) as exc:
        raise PermissionError('无法核实 sudo 组权限。' + RELOGIN) from exc
    raise PermissionError('未确认 agent 已加入 sudo 组。' + RELOGIN)


def _image_distro():
    info = platform.freedesktop_os_release()
    distro = info.get('ID')
    version = info.get('VERSION_ID', '')
    identity = (distro, version, info.get('VERSION_CODENAME'))
    if identity not in (('debian', '13', 'trixie'), ('ubuntu', '24.04', 'noble')):
        raise ValueError('输入法安装不支持当前发行版。')
    name = f"{distro}{version.replace('.', '')}-agent"
    marker = ETC / f'{name}-image'
    if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != f'{name}-v1\n'.encode():
        raise ValueError(f'当前发行版与镜像标记不匹配：{marker}')
    return distro


def _packages(scheme, env, needs_sg):
    distro = _image_distro()
    # 仅传递代理变量名，避免把认证信息写入 sudo 命令行。
    apt = ['/usr/bin/sudo', '--preserve-env=' + ','.join(proxy.PROXIES + proxy.BYPASS),
           'DEBIAN_FRONTEND=noninteractive', '/usr/bin/apt-get', '-qq', '-y', '-o', 'Dpkg::Use-Pty=0']
    packages = PACKAGES + (EXTRA if scheme == 'wanxiang' else ())
    install = ['install', '--no-install-recommends', *packages]
    # Noble 暂用同名候选，按方案整体试解，不能用删减插件来绕过缺包。
    steps = [['update'], ['-s', *install], install] if distro == 'ubuntu' else [['update'], install]
    for args in steps:
        if args[0] == 'install':
            print('  输入法安装中，请稍候…', flush=True)
        command = apt + args
        if needs_sg:
            # sg 使用 /bin/sh；不切换登录环境，只传固定参数，仍由 sudo 验证 agent 密码。
            command = ['/usr/bin/sg', 'sudo', '-c', 'umask 022 && exec ' + shlex.join(command)]
        try:
            # 只丢弃常规输出；保留终端认证和独立的 APT、dpkg 错误流。
            subprocess.run(command, env=env, umask=0o022, stdout=subprocess.DEVNULL, check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            if args[0] == '-s':
                raise RuntimeError('Ubuntu 24.04 输入法候选包模拟安装失败，未执行安装，请检查上方错误：'
                                   + ' '.join(packages) + (RELOGIN if needs_sg else '')) from exc
            if not needs_sg:
                raise
            reason = (f'退出码 {exc.returncode}' if isinstance(exc, subprocess.CalledProcessError)
                      else f'{type(exc).__name__}: {exc.strerror or "无法启动 sg"}')
            raise RuntimeError(f'通过 sg 执行 sudo apt-get {args[0]} 失败（{reason}），请检查上方错误。{RELOGIN}') from exc


def _seed(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    data = (ASSETS / 'templates' / source).read_bytes()
    try:
        with target.open('xb') as stream:
            stream.write(data)
    except FileExistsError:
        print(f'KEEP {target}')


def _prepare(archive, model, ready):
    for path, expected in ((archive, BASE_SHA256), (model, MODEL_SHA256)):
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != expected:
                raise ValueError(f'万象文件 SHA-256 校验失败：{path.name}')

    ready.mkdir()
    with zipfile.ZipFile(archive) as package:
        for item in package.infolist():
            parts = item.filename.removesuffix('/').split('/')
            kind = stat.S_IFMT(item.external_attr >> 16)
            if (any(part in ('', '.', '..') for part in parts) or '\\' in item.filename
                    or ':' in item.filename or item.orig_filename != item.filename
                    or kind not in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)):
                raise ValueError('万象归档含不安全的路径或文件类型。')
            if item.is_dir() or parts[0] in ('custom', 'weasel.yaml'):
                continue
            dest = ready.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with package.open(item) as src, dest.open('xb') as dst:
                shutil.copyfileobj(src, dst)
    if not (ready / 'wanxiang.schema.yaml').is_file():
        raise ValueError('万象归档缺少 wanxiang.schema.yaml。')
    shutil.copyfile(model, ready / 'wanxiang-lts-zh-hans.gram')
    shutil.copyfile(ASSETS / 'templates/wanxiang-default.custom.yaml', ready / 'default.custom.yaml')


def _wanxiang(rime, env):
    rime.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.wanxiang-', dir=rime.parent) as tmp:
        work = Path(tmp)
        archive, model, ready = work / 'base.zip', work / 'model.gram', work / 'ready'
        for url, output in ((BASE, archive), (MODEL, model)):
            subprocess.run(['/usr/bin/curl', '-q', '-fsSL', '--proto', '=https', '--max-time', '600',
                            '-o', output, url], env=env, check=True)
        _prepare(archive, model, ready)
        # 同文件系统改名，不会覆盖并发写入的非空目录。
        ready.rename(rime)


def install(scheme):
    if scheme not in ('luna', 'wanxiang'):
        raise ValueError('输入法方案只接受 luna 或 wanxiang。')
    if os.geteuid() == 0:
        raise PermissionError('请使用普通用户运行配置中心，不要使用 sudo。')
    needs_sg = _needs_sg()

    config = Path(os.getenv('XDG_CONFIG_HOME') or Path.home() / '.config') / 'fcitx5'
    rime = Path(os.getenv('XDG_DATA_HOME') or Path.home() / '.local/share') / 'fcitx5/rime'
    label = '简体拼音' if scheme == 'luna' else '万象拼音'
    print(f'输入法方案：{label}（{scheme}）\n  配置：{config}\n  数据：{rime}')
    if rime.is_symlink() or (rime.exists() and not rime.is_dir()):
        raise FileExistsError(f'保留已有 Rime 路径，不写入：{rime}')
    prepare = scheme == 'wanxiang'
    if prepare and rime.exists() and any(rime.iterdir()):
        if not all((rime / name).is_file() for name in ('wanxiang.schema.yaml', 'wanxiang-lts-zh-hans.gram')):
            raise FileExistsError(f'已有 Rime 数据，不自动迁移到万象：{rime}')
        print(f'KEEP {rime}（保留现有万象数据和方案选择）')
        prepare = False

    print('START 正在更新软件包索引，请稍候…', flush=True)
    env = proxy.download_environment()
    _packages(scheme, env, needs_sg)
    print('OK 输入法软件包已安装')
    if prepare:
        print('START 正在下载并校验万象方案与模型，请稍候…', flush=True)
        _wanxiang(rime, env)
        print('OK 万象数据已就绪，临时目录已清理')
    print('START 仅补齐缺失的输入法偏好')
    if scheme == 'luna':
        _seed('default.custom.yaml', rime / 'default.custom.yaml')
    for name in ('profile', 'config', 'conf/classicui.conf'):
        _seed(Path(name).name, config / name)
    print('OK 输入法偏好已处理')
