"""固定归档、派生摘要与受限组件的离线回归。"""

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'prepare_components.py'
SPEC = importlib.util.spec_from_file_location('prepare_components', SCRIPT)
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


class PrepareTests(unittest.TestCase):
    def setUp(self):
        tmp = SCRIPT.parent / '.tmp'
        tmp.mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        cache = self.work / 'cache'
        cache.mkdir()
        self.asset = cache / 'test.tar.gz'
        self.elf = b'\x7fELF\x02\x01' + bytes(10) + b'\x03\x00\x3e\x00fixture'
        with tarfile.open(self.asset, 'w:gz') as archive:
            member = tarfile.TarInfo('binary')
            member.size = len(self.elf)
            archive.addfile(member, io.BytesIO(self.elf))
        self.package = dict(version='1', member='binary', licenses={},
                            url='https://example.invalid/test.tar.gz',
                            download_sha256=hashlib.sha256(self.asset.read_bytes()).hexdigest(),
                            sha256=hashlib.sha256(self.elf).hexdigest())
        self.out = self.work / 'out'

    def test_offline_and_no_overwrite(self):
        packages = {'codex': self.package}
        with patch.object(app.subprocess, 'run', side_effect=AssertionError):
            app.prepare(self.work, packages, True, False)
            with self.assertRaises(FileExistsError):
                app.prepare(self.work, packages, True, False)
        self.assertEqual((self.out / 'codex').read_bytes(), self.elf)

    def test_both_hashes_required(self):
        for key in ('download_sha256', 'sha256'):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'SHA-256'):
                app.prepare(self.work, {'codex': {**self.package, key: '0' * 64}}, True, False)
            self.assertFalse(self.out.exists())

    def test_agy_publishes_official_archive_only(self):
        agy = json.loads(app.LOCK.read_text())['packages']['agy']
        self.assertIs(agy['archive_only'], True)
        self.assertEqual(agy['member'], 'antigravity')
        releases = 'https://github.com/google-antigravity/antigravity-cli/releases'
        self.assertEqual(agy['release'], f"{releases}/tag/{agy['version']}")
        self.assertEqual(agy['url'], f"{releases}/download/{agy['version']}/agy_cli_linux_x64.tar.gz")
        self.assertEqual(agy['terms'], ['https://antigravity.google/terms', 'https://policies.google.com/terms'])
        with self.assertRaises(ValueError):
            app.prepare(self.work, {'agy': self.package}, True, True)
        self.package['archive_only'] = True
        app.prepare(self.work, {'agy': self.package}, True, True)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ['licenses', 'test.tar.gz'])
        self.assertEqual((self.out / 'test.tar.gz').read_bytes(), self.asset.read_bytes())
        self.assertFalse((self.out / 'agy').exists())

    def test_failed_download_not_cached(self):
        def corrupt(argv, check):
            Path(argv[argv.index('-o') + 1]).write_bytes(b'bad')

        with patch.object(app.subprocess, 'run', side_effect=corrupt), self.assertRaises(ValueError):
            app.obtain(self.asset.parent, 'new', self.package['url'], '0' * 64, False)
        self.assertEqual(list(self.asset.parent.iterdir()), [self.asset])
