#!/usr/bin/env python3
"""从固定 GitHub 快照准备 Magpie 技能包，不解压到文件系统或执行上游代码。"""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile


SCRIPT = Path(__file__).resolve()
LOCK = SCRIPT.parent / 'assets/apps/magpie-skills.lock.json'
CACHE = SCRIPT.parent / '.tmp/magpie-skills-source'


def check(path, expected):
    with path.open('rb') as stream:
        actual = hashlib.file_digest(stream, 'sha256').hexdigest()
    if actual != expected:
        raise ValueError(f'{path}: SHA-256 不匹配，实际为 {actual}')


def snapshot(cache, repo, commit, digest, offline):
    target = cache / f'{commit}.tar.gz'
    if target.is_symlink():
        raise ValueError(f'缓存不能是符号链接：{target}')
    if target.exists() or offline:
        check(target, digest)
    else:
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            part = Path(tmp) / 'source'
            subprocess.run(['curl', '-q', '-fsSL', '--proto', '=https', '--max-time', '600',
                            '-o', str(part), f'https://codeload.github.com/{repo}/tar.gz/{commit}'],
                           check=True)
            check(part, digest)
            part.rename(target)
    return target


def pack(source, skill, target):
    root = f"{skill['repo'].split('/')[-1]}-{skill['commit']}/"
    prefix = root + skill['path'] + '/'
    extras = {root + leaf: leaf for leaf in skill['notices']}
    files = {}
    for member in source.getmembers():
        if member.name.startswith(prefix):
            if member.isdir():
                continue
            name = member.name[len(prefix):]
        elif member.name in extras:
            name = extras[member.name]
        else:
            continue
        if (not member.isfile() or name in files or '\\' in name
                or any(part in ('', '.', '..') for part in name.split('/'))):
            raise ValueError(f'异常归档成员：{member.name}')
        files[name] = member

    required = {'SKILL.md', *extras.values()}
    if skill['license'] == 'Apache-2.0':
        required.add('LICENSE.txt')
    if missing := required.difference(files):
        raise ValueError(f'技能或许可缺失：{sorted(missing)}')

    # 固定顺序和元数据；使用 GNU gzip 不写时间戳和文件名，避免 Python 版本差异。
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w', format=tarfile.USTAR_FORMAT) as archive:
        for name, member in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = member.size
            info.mode = 0o755 if member.mode & 0o111 else 0o644
            with source.extractfile(member) as stream:
                archive.addfile(info, stream)
    with target.open('xb') as dst:
        subprocess.run(['gzip', '-n', '-9', '-c'], input=raw.getvalue(), stdout=dst,
                       env={k: v for k, v in os.environ.items() if k != 'GZIP'}, check=True)


def prepare(out, skills, cache, offline=False, personal=None):
    if personal is not None and personal not in skills:
        raise ValueError(f'未锁定的技能：{personal}')
    directory = out / 'magpie-skills'
    if directory.is_symlink() or (personal is None and directory.exists()):
        raise FileExistsError(f'请使用独立输出目录，不混入既有技能：{directory}')
    selected = [personal] if personal else [n for n, s in skills.items() if s['bundle'] is True]
    groups = {}
    for name in selected:
        skill = skills[name]
        if not re.fullmatch(r'[\w-]+', name) or not re.fullmatch(r'[0-9a-f]{40}', skill['commit']):
            raise ValueError(f'技能名或固定版本无效：{name}')
        key = skill['repo'], skill['commit'], skill['source_sha256']
        groups.setdefault(key, []).append(name)

    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        stage = Path(tmp)
        for key, names in groups.items():
            print(f'START {key[0]}@{key[1]}：{", ".join(names)}', flush=True)
            with tarfile.open(snapshot(cache, *key, offline), 'r:gz') as source:
                for name in names:
                    target = stage / f'{name}.tar.gz'
                    pack(source, skills[name], target)
                    check(target, skills[name]['sha256'])
            print(f'OK {key[0]}')
        if personal is None:
            stage.rename(directory)
        else:
            directory.mkdir(exist_ok=True)
            leaf = f'{personal}.tar.gz'
            os.link(stage / leaf, directory / leaf)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path, help='输出到其下的 magpie-skills/')
    parser.add_argument('--personal', metavar='NAME', help='仅准备指定个人使用项，不随镜像分发')
    parser.add_argument('--cache', type=Path, default=CACHE, help='固定版本的上游快照缓存')
    parser.add_argument('--offline', action='store_true', help='仅使用已核验的本地快照')
    args = parser.parse_args()
    print(f'输出={args.out} 个人项={args.personal} 离线={args.offline} 缓存={args.cache} 锁={LOCK}')
    try:
        prepare(args.out, json.loads(LOCK.read_text())['skills'], args.cache,
                args.offline, args.personal)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError,
            tarfile.TarError, EOFError) as exc:
        parser.exit(1, f'失败：{exc}；请核对输出与临时目录，保留缓存。\n')
    print(f'完成：{args.out / "magpie-skills"}；临时目录已清理，保留缓存。')


if __name__ == '__main__':
    main()
