#!/usr/bin/env python3
"""从固定发行资产准备 Linux amd64 离线组件，不执行下载内容。"""

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import zipfile


LOCK = Path(__file__).with_name('components.lock.json')


def check(path, expected):
    with path.open('rb') as src:
        actual = hashlib.file_digest(src, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError(f'{path}: SHA-256 不匹配，实际为 {actual}')


def obtain(cache, name, url, expected, offline):
    path = cache / name
    if path.is_symlink():
        raise ValueError(f'缓存不是普通文件：{path}')
    if path.exists() or offline:
        check(path, expected)
    else:
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            part = Path(tmp) / 'download'
            subprocess.run(['curl', '-q', '-fsSL', '--proto', '=https', '--max-time', '600',
                            '-o', str(part), url], check=True)
            check(part, expected)
            part.rename(path)
    return path


def elf_digest(src, dst=None):
    header = src.read(20)
    if (header[:6] != b'\x7fELF\x02\x01' or header[16:18] not in (b'\x02\0', b'\x03\0')
            or header[18:20] != b'\x3e\0'):
        raise ValueError('需要 x86-64 小端 ELF 可执行文件')
    digest = hashlib.sha256()
    chunk = header
    while chunk:
        digest.update(chunk)
        if dst is not None:
            dst.write(chunk)
        chunk = src.read(1024 * 1024)
    return digest.hexdigest()


def unpack(name, package, asset, stage):
    if name == 'zashboard':
        with zipfile.ZipFile(asset) as archive:
            archive.getinfo('dist/index.html')
            if archive.testzip() is not None:
                raise ValueError('Zashboard ZIP 损坏')
        output = stage / 'zashboard.zip'
        shutil.copyfile(asset, output)
        check(output, package['sha256'])
        return

    output = stage / name
    if name == 'mihomo':
        with gzip.open(asset) as src, output.open('xb') as dst:
            actual = elf_digest(src, dst)
    else:
        with tarfile.open(asset, 'r:gz') as archive:
            members = [m for m in archive if m.name == package['member']]
            if len(members) != 1 or not members[0].isfile():
                raise ValueError(f'{name}: 归档中必须有唯一的指定普通文件')
            with archive.extractfile(members[0]) as src:
                if package.get('archive_only'):
                    actual = elf_digest(src)
                else:
                    with output.open('xb') as dst:
                        actual = elf_digest(src, dst)
    if actual != package['sha256']:
        raise ValueError(f'{name}: ELF SHA-256 不匹配，实际为 {actual}')
    if not package.get('archive_only'):
        output.chmod(0o755)


def prepare(work, packages, offline, verify_agy, clash_assets=None, *, cache=None):
    if cache is None:
        cache = work / 'cache'
    out = work / 'out'
    if out.exists() or out.is_symlink():
        raise FileExistsError(f'不覆盖既有目录：{out}')
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp) / 'out'
        (stage / 'licenses').mkdir(parents=True)
        for name, package in packages.items():
            archive_only = package.get('archive_only', False)
            if archive_only != (name == 'agy'):
                raise ValueError(f'{name}: 原版归档标记错误')
            if archive_only and not verify_agy:
                continue
            print(f"START {name} {package['version']}", flush=True)
            url = package['url']
            asset = obtain(cache, Path(url).name, url, package['download_sha256'], offline)
            unpack(name, package, asset, stage)
            if archive_only:
                # 随包分发的是官方原版归档，不解压 ELF，便于使用者核对来源。
                shutil.copyfile(asset, stage / Path(url).name)
            else:
                for leaf, info in package['licenses'].items():
                    source = obtain(cache, leaf, info['url'], info['sha256'], offline)
                    shutil.copyfile(source, stage / 'licenses' / leaf)
            print(f'OK {name}' + ('（官方原版归档）' if archive_only else ''))
        for name, info in (clash_assets or {}).items():
            leaf = Path(name).name
            if not leaf or leaf == '..' or name not in (leaf, f'licenses/{leaf}'):
                raise ValueError(f'无效的 Clash 附件路径：{name}')
            print(f"START {name} {info['version']}", flush=True)
            source = obtain(cache, leaf, info['url'], info['sha256'], offline)
            with source.open('rb') as src, (stage / name).open('xb') as dst:
                shutil.copyfileobj(src, dst)
            check(stage / name, info['sha256'])
            print(f'OK {name}')
        stage.rename(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('work', type=Path, help='专用目录，保留 cache/，新建 out/')
    parser.add_argument('--offline', action='store_true', help='只读已有缓存，不联网')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--verify-agy', action='store_true', help='额外核验 AGY 并输出其官方原版归档')
    mode.add_argument('--clash-only', action='store_true', help='仅准备 clash-for-linux 新增附件')
    args = parser.parse_args()
    print(f'工作目录={args.work} 离线={args.offline} 核验 AGY={args.verify_agy} '
          f'仅 Clash 附件={args.clash_only} 锁={LOCK}')
    try:
        lock = json.loads(LOCK.read_text())
        packages = {} if args.clash_only else lock['packages']
        prepare(args.work, packages, args.offline, args.verify_agy, lock['clash_assets'])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError,
            tarfile.TarError, zipfile.BadZipFile, EOFError) as exc:
        parser.exit(1, f'失败：{exc}；请检查工作目录，缓存保留。\n')
    print(f'完成：{args.work / "out"}；临时目录已清理，缓存保留。')


if __name__ == '__main__':
    main()
