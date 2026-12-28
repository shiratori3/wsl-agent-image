"""在私有暂存目录装配 clash-for-linux，不执行上游脚本或二进制。"""

import hashlib
import json
import os
import re
import shutil
import stat
import tarfile


NAME = 'clash-for-linux'
SOURCE = NAME + '.tar.gz'
YQ = 'yq_linux_amd64.tar.gz'
CONVERTER = 'subconverter_linux64.tar.gz'
GEO = ('Country.mmdb', 'geoip.metadb', 'GeoIP.dat', 'GeoSite.dat')
ASSETS = (SOURCE, YQ, CONVERTER, *GEO)
MARK = 'user.debian13-agent.clash-lock'
TREE = 'user.debian13-agent.clash-files'
DIRECTORIES = ('scripts/core', 'scripts/init', 'config', 'resources/geo', 'runtime/bin',
               'runtime/subconverter', 'runtime/logs', 'runtime/tmp', 'runtime/subscriptions')
EXECUTABLES = ('runtime/bin/yq', 'runtime/subconverter/subconverter')
REQUIRED = ('LICENSE', '.env', 'config/template.yaml', 'config/profiles.yaml', 'config/mixin.yaml',
            'scripts/core/clashctl.sh', 'scripts/core/common.sh', 'scripts/core/config.sh',
            'scripts/init/systemd-user.sh', 'runtime/install.env',
            *('runtime/subconverter/pref.' + ext for ext in ('ini', 'toml', 'yml')),
            *EXECUTABLES, *('resources/geo/' + name for name in GEO))


def _references(home):
    return {'runtime/bin/mihomo': home / '.local/bin/mihomo',
            'runtime/dashboard': home / '.local/share/debian13-agent/zashboard'}


def _lock_id(lock):
    assets = lock.get('clash_assets', {})
    if any(not assets.get(name, {}).get('sha256') for name in ASSETS):
        raise ValueError('镜像锁缺少 clash-for-linux 必需附件。')
    values = [lock['packages']['mihomo']['version'], *(assets[key]['sha256'] for key in ASSETS)]
    return hashlib.sha256(json.dumps(values).encode()).digest()


def _files_id(root):
    # 不把订阅、日志、密钥、安装状态和其他运行期配置纳入固定文件摘要。
    digest = hashlib.sha256()
    fixed = ['LICENSE', '.env', 'config/template.yaml', *EXECUTABLES]
    for prefix in ('scripts', 'resources/geo', 'runtime/subconverter'):
        for path in (root / prefix).rglob('*'):
            rel = str(path.relative_to(root))
            if rel.startswith('runtime/subconverter/cache/'):
                continue
            if not stat.S_ISDIR(path.lstat().st_mode):
                fixed.append(rel)
    for name in sorted(set(fixed)):
        path = root / name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('上游组件存在链接或特殊文件。')
        digest.update(os.fsencode(name) + b'\0')
        with path.open('rb') as stream:
            digest.update(hashlib.file_digest(stream, 'sha256').digest())
    return digest.digest()


def ready(root, home, lock, *, verify=False):
    try:
        if not stat.S_ISDIR(root.lstat().st_mode) or os.getxattr(root, MARK, follow_symlinks=False) != _lock_id(lock):
            return False
        for directory in ('scripts', 'resources', 'runtime', *DIRECTORIES):
            if not stat.S_ISDIR((root / directory).lstat().st_mode):
                return False
        for name, target in _references(home).items():
            if os.readlink(root / name) != str(target):
                return False
        for name in REQUIRED:
            path = root / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
                return False
            if name in EXECUTABLES and not os.access(path, os.X_OK):
                return False
        return not verify or os.getxattr(root, TREE, follow_symlinks=False) == _files_id(root)
    except (OSError, ValueError):
        return False


def _extract(archive, root, name):
    with tarfile.open(archive, 'r:gz') as tar:
        for member in tar:
            entry = member.name.removeprefix('./')
            if (not (member.isfile() or member.isdir()) or '\\' in entry or ':' in entry
                    or any(part in ('', '.', '..') for part in entry.split('/'))):
                raise ValueError(f'{name} 包含不安全的路径或文件类型。')
            if member.isdir():
                continue
            if name == SOURCE:
                top, _, rel = entry.partition('/')
                if not top.startswith('clash-for-linux-') or not (
                        rel == 'LICENSE' or rel.startswith(('scripts/core/', 'scripts/init/', 'config/'))):
                    continue
            elif name == YQ:
                if entry != 'yq_linux_amd64':
                    continue
                rel = 'runtime/bin/yq'
            else:
                if not entry.startswith('subconverter/'):
                    raise ValueError('subconverter 目录结构不符。')
                rel = 'runtime/' + entry
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, path.open('xb') as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            if rel in EXECUTABLES:
                with path.open('rb') as src:
                    if src.read(4) != b'\x7fELF':
                        raise ValueError(f'{rel} 不是 ELF 文件。')
                path.chmod(0o700)
            elif rel.startswith('scripts/') and member.mode & 0o111:
                path.chmod(0o700)


def _adapt(root):
    # 上游会将旧版回环地址迁回公网；同步调整模板、迁移和配置生成逻辑。
    for name in ('config/template.yaml', 'scripts/core/common.sh', 'scripts/core/config.sh'):
        path = root / name
        text = path.read_text().replace('0.0.0.0:', '127.0.0.1:').replace('allow-lan: true', 'allow-lan: false')
        text = text.replace('  auto-route: true', '  auto-route: false')
        if name == 'config/template.yaml':
            for line in ('allow-lan: false', 'external-controller: 127.0.0.1:9090', '  listen: 127.0.0.1:1053'):
                if line not in text.splitlines():
                    raise ValueError('clash-for-linux 模板监听设置不符。')
        if name == 'scripts/core/config.sh':
            # 本地转换请求不经环境代理、用户 curl 配置或重定向。
            request = 'curl -sS -L -G -A "$subscription_ua" "$api"'
            if text.count(request) != 1:
                raise ValueError('无法识别本地订阅转换请求。')
            text = text.replace(request, 'curl -q --noproxy "*" -sS -G -A "$subscription_ua" "$api"')
        path.write_text(text)
    converter = root / 'runtime/subconverter'
    for suffix in ('ini', 'toml', 'yml'):
        example = converter / ('pref.example.' + suffix)
        text, count = re.subn(r'(?m)^(\s*listen\s*[:=]\s*"?)0\.0\.0\.0("?)$', r'\g<1>127.0.0.1\2',
                              example.read_text())
        if count != 1:
            raise ValueError('无法识别 subconverter 监听设置。')
        example.write_text(text)
        with (converter / ('pref.' + suffix)).open('x') as dst:
            dst.write(text)


def _version(value):
    if not re.fullmatch(r'v?[0-9][0-9A-Za-z.+_-]*', value):
        raise ValueError('镜像组件版本格式不符。')
    return 'v' + value.removeprefix('v')


def stage(root, home, lock, bundled, copy):
    mark = _lock_id(lock)
    assets = lock['clash_assets']
    root.mkdir(mode=0o700)
    for directory in DIRECTORIES:
        (root / directory).mkdir(parents=True, exist_ok=True)
    for name in ASSETS:
        path = root / 'resources/geo' / name if name in GEO else root.parent / name
        copy(bundled / name, path)
        with path.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != assets[name]['sha256'].lower():
                raise ValueError(f'{name} SHA-256 与镜像不符。')
        if name not in GEO:
            _extract(path, root, name)
    _adapt(root)
    for name, target in _references(home).items():
        (root / name).symlink_to(target)
    env = {
        'KERNEL_TYPE': 'mihomo', 'MIHOMO_VERSION': _version(lock['packages']['mihomo']['version']),
        'YQ_VERSION': _version(assets[YQ]['version']), 'SUBCONVERTER_VERSION': _version(assets[CONVERTER]['version']),
        'MIXED_PORT': '7890', 'EXTERNAL_CONTROLLER': '127.0.0.1:9090', 'CLASH_DNS_PORT': '1053',
        'CLASH_OFFLINE': 'true', 'CLASH_GH_PROXY_ENABLED': 'false', 'CLASH_BUNDLED_ASSET_ENABLED': 'false',
        'CLASH_AUTO_UPDATE_SUBSCRIPTIONS': 'false', 'CLASH_SHELL_AUTO_RESTORE_PROXY': 'false',
        'CLASH_TUN_AUTO_ROUTE': 'false', 'CLASH_TUN_AUTO_REDIRECT': 'false',
    }
    (root / '.env').write_text(''.join(f'export {key}="{value}"\n' for key, value in env.items()))
    (root / 'runtime/install.env').write_text('RUNTIME_BACKEND="systemd-user"\nINSTALL_SCOPE="user"\n')
    os.setxattr(root, MARK, mark)
    if not ready(root, home, lock):
        raise ValueError('clash-for-linux 组件不完整。')
    os.setxattr(root, TREE, _files_id(root))
