"""离线核对技能选择、归档可复现性与许可保留。"""

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / 'prepare_skills.py'
SPEC = importlib.util.spec_from_file_location('prepare_skills', SCRIPT)
app = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(app)


class SkillTests(unittest.TestCase):
    def setUp(self):
        tmp = SCRIPT.parent / '.tmp'
        tmp.mkdir(exist_ok=True)
        work = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(work.cleanup)
        self.cache = Path(work.name)
        self.out = self.cache / 'out'
        self.commit = 'a' * 40
        self.asset = self.cache / f'{self.commit}.tar.gz'
        self.files = ['LICENSE', 'skills/demo/SKILL.md', 'skills/demo/bin/script',
                      'skills/demo-other/SKILL.md']
        self.write_snapshot(self.files)
        self.skill = dict(repo='org/repo', commit=self.commit, path='skills/demo',
                          notices=['LICENSE'], license='MIT', bundle=True,
                          source_sha256=hashlib.sha256(self.asset.read_bytes()).hexdigest())

    def test_default_cache_is_project_local(self):
        self.assertEqual(app.CACHE, SCRIPT.parent / '.tmp/magpie-skills-source')

    def write_snapshot(self, files, mtime=99):
        with tarfile.open(self.asset, 'w:gz') as archive:
            for name in files:
                member = tarfile.TarInfo(f'repo-{self.commit}/{name}')
                member.uid = member.mtime = mtime
                member.size = len(name)
                member.mode = 0o775 if name.endswith('script') else 0o664
                archive.addfile(member, io.BytesIO(name.encode()))

    def pack(self, leaf):
        target = self.cache / leaf
        with tarfile.open(self.asset) as source:
            app.pack(source, self.skill, target)
        return target

    def test_lock(self):
        skills = json.loads(app.LOCK.read_text())['skills']
        self.assertEqual(len(skills), 28)
        self.assertEqual({n for n, s in skills.items() if s['repo'] == 'backnotprop/pstack'},
                         {'architect', 'bro', 'correct', 'in-your-own-words',
                          'no-prose', 'reflect', 'unslop'})
        self.assertTrue(all(s['bundle'] for s in skills.values()))
        for name, skill in skills.items():
            self.assertRegex(skill['commit'], '^[0-9a-f]{40}$')
            for field in ('sha256', 'source_sha256'):
                self.assertRegex(skill[field], '^[0-9a-f]{64}$')
            prefix = 'skills/productivity/' if skill['repo'] == 'mattpocock/skills' else 'skills/'
            self.assertEqual(skill['path'], prefix + name)
            self.assertTrue(skill['notices'])
            self.assertIn(skill['license'], ('MIT', 'Apache-2.0', 'NOASSERTION'))

    def test_reproducible_and_scoped(self):
        result = self.pack('first')
        self.write_snapshot(reversed(self.files), mtime=42)
        self.assertEqual(result.read_bytes(), self.pack('second').read_bytes())
        with tarfile.open(result) as archive:
            self.assertEqual(archive.getnames(), ['LICENSE', 'SKILL.md', 'bin/script'])
            self.assertEqual(archive.extractfile('LICENSE').read(), b'LICENSE')
            self.assertEqual(archive.getmember('bin/script').mode, 0o755)
            self.assertTrue(all(m.isfile() and m.mtime == m.uid == 0 for m in archive))

    @patch.object(app, 'snapshot', wraps=app.snapshot)
    def test_selection(self, snapshot):
        self.skill['sha256'] = hashlib.sha256(self.pack('expected').read_bytes()).hexdigest()
        skills = {'demo': self.skill, 'private': dict(self.skill, bundle=False)}
        app.prepare(self.out, skills, self.cache, offline=True)
        self.assertEqual([p.name for p in (self.out / 'magpie-skills').iterdir()], ['demo.tar.gz'])
        skills['demo']['commit'] = 'b' * 40
        personal = self.cache / 'personal'
        app.prepare(personal, skills, self.cache, offline=True, personal='private')
        self.assertEqual([p.name for p in (personal / 'magpie-skills').iterdir()], ['private.tar.gz'])
        with self.assertRaises(ValueError):
            app.prepare(personal, skills, self.cache, personal='../unknown')
        self.assertEqual(snapshot.call_count, 2)

    def test_fail_closed(self):
        self.skill['sha256'] = '0' * 64
        for field in ('sha256', 'source_sha256'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'SHA-256'):
                self.skill[field] = '0' * 64
                app.prepare(self.out, {'demo': self.skill}, self.cache, offline=True)
            self.assertEqual(list(self.out.iterdir()), [])
        for files in (self.files[1:], self.files + ['skills/demo/../escape'],
                      self.files + ['skills/demo/SKILL.md']):
            self.write_snapshot(files)
            with self.assertRaises(ValueError):
                self.pack('invalid')
