"""核对 Clash 附件清单、缓存和离线输出，不执行附件。"""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_prepare_components import SCRIPT, app


class ClashComponentTests(unittest.TestCase):
    def setUp(self):
        tmp = SCRIPT.parent / '.tmp'
        tmp.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.cache = self.work / 'cache'
        self.cache.mkdir()
        self.out = self.work / 'out'

    def test_lock(self):
        assets = json.loads(app.LOCK.read_text())['clash_assets']
        self.assertEqual({key for key in assets if not key.startswith('licenses/')}, {
            'clash-for-linux.tar.gz', 'yq_linux_amd64.tar.gz', 'subconverter_linux64.tar.gz',
            'Country.mmdb', 'GeoIP.dat', 'GeoSite.dat', 'geoip.metadb',
        })
        for project in ('clash-for-linux', 'yq', 'subconverter', 'meta-rules-dat'):
            self.assertIn(f'licenses/{project}.LICENSE', assets)
        self.assertEqual(len(assets), len({Path(key).name for key in assets}))
        for info in assets.values():
            self.assertIn('/' + info['version'] + '/', info['url'] + '/')
            self.assertNotIn('/latest/', info['url'])
            self.assertRegex(info['sha256'], r'^[a-f0-9]{64}$')
            self.assertTrue(info['license'])

    def test_incremental_cli(self):
        files = {'sample.tar.gz': b'archive', 'licenses/sample.LICENSE': b'license'}
        assets = {}
        for name, data in files.items():
            (self.cache / Path(name).name).write_bytes(data)
            assets[name] = dict(version='1', url='https://example.invalid/sample',
                                sha256=hashlib.sha256(data).hexdigest())
        lock = self.work / 'lock.json'
        lock.write_text(json.dumps({'clash_assets': assets}))
        with patch.object(app, 'LOCK', lock), patch.object(subprocess, 'run', side_effect=AssertionError), \
                patch.object(sys, 'argv', [str(SCRIPT), str(self.work), '--offline', '--clash-only']):
            app.main()
        for name, data in files.items():
            self.assertEqual((self.out / name).read_bytes(), data)

    def test_failure_does_not_publish(self):
        info = dict(version='1', url='https://example.invalid/sample', sha256='0' * 64)
        (self.cache / 'bad').write_bytes(b'bad')
        for name, error in [('licenses/bad', ValueError), ('missing', FileNotFoundError),
                            ('../bad', ValueError), ('licenses/../bad', ValueError)]:
            with self.subTest(name=name), self.assertRaises(error):
                app.prepare(self.work, {}, True, False, {name: info})
            self.assertFalse(self.out.exists())
