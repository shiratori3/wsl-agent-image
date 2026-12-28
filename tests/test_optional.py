import hashlib
import importlib.util
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch


PROJECT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, PROJECT / 'assets/setup' / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


managed = load('managed')
clash = load('clash_install')
with patch.dict(sys.modules, managed=managed, clash_install=clash):
    optional = load('optional')


class OptionalTests(unittest.TestCase):
    def setUp(self):
        temporary = PROJECT / ".tmp"
        temporary.mkdir(exist_ok=True)
        tmp = self.enterContext(tempfile.TemporaryDirectory(dir=temporary))
        self.home = Path(tmp) / 'home'
        self.root = Path(tmp) / '交付 目录'
        self.files = self.root / 'files/optional'
        self.files.mkdir(parents=True)
        self.lock = Path(tmp) / 'components.lock.json'
        self.source = self.home / '.local/share/chezmoi'
        self.config = self.source / managed.TARGETS[optional.PASEO]
        self.config.parent.mkdir(parents=True)
        self.config.write_bytes((PROJECT / 'assets/apps/paseo.json').read_bytes())
        self.active = self.home / optional.PASEO
        self.active.parent.mkdir()
        config = json.loads(self.config.read_bytes())
        config['daemon']['auth'] = {'password': 'runtime-only'}
        self.active.write_text(json.dumps(config))
        self.active.chmod(0o600)
        self.enterContext(patch.multiple(managed, HOME=self.home, SOURCE=self.source,
                                         _render=lambda key, data: data))
        self.enterContext(patch.multiple(optional, LOCK=self.lock, BUNDLED=self.files))
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.multiple(os, getuid=lambda: 1000, geteuid=lambda: 1000))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.prompt = self.enterContext(patch('builtins.input', side_effect=AssertionError('意外提示')))
        self.packages = {}
        self.assets = {}
        self.agy = self.files / 'agy_cli_linux_x64.tar.gz'
        self.agy_archive()
        for key in ('codex', 'mihomo'):
            self.artifact(key, b'\x7fELF' + key.encode())
        self.archive(['dist/index.html', 'dist/js/main.js'])
        self.clash_archives()

    def write_lock(self):
        self.lock.write_text(json.dumps({'packages': self.packages, 'clash_assets': self.assets}))

    def clash_asset(self, name, data):
        (self.files / name).write_bytes(data)
        self.assets[name] = {'version': 'v1', 'sha256': hashlib.sha256(data).hexdigest()}
        self.write_lock()

    def tar(self, name, files):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
            for entry, value in files.items():
                item = tarfile.TarInfo(entry)
                if value is None:
                    item.type = tarfile.SYMTYPE
                    item.linkname = '../escape'
                else:
                    item.size = len(value)
                tar.addfile(item, io.BytesIO(value or b''))
        self.clash_asset(name, buf.getvalue())

    def clash_archives(self):
        files = {
            'LICENSE': b'fixture', 'install.sh': b'not installed', 'config/mixin.yaml': b'{}',
            'config/profiles.yaml': b'{}', 'scripts/init/systemd-user.sh': b'fixture',
            'config/template.yaml': b'allow-lan: true\nexternal-controller: 0.0.0.0:9090\ndns:\n  listen: 0.0.0.0:1053\n',
            'scripts/core/clashctl.sh': b'fixture', 'scripts/core/common.sh': b'EXTERNAL_CONTROLLER="0.0.0.0:9090"',
            'scripts/core/config.sh': b'curl -sS -L -G -A "$subscription_ua" "$api"',
        }
        self.tar(clash.SOURCE, {'clash-for-linux-v1/' + key: value for key, value in files.items()})
        self.tar(clash.YQ, {'./yq_linux_amd64': b'\x7fELFyq'})
        self.tar(clash.CONVERTER, {'subconverter/subconverter': b'\x7fELFconverter',
                                   'subconverter/pref.example.yml': b'  listen: 0.0.0.0\n',
                                   'subconverter/pref.example.toml': b'listen = "0.0.0.0"\n',
                                   'subconverter/pref.example.ini': b'listen=0.0.0.0\n'})
        for name in clash.GEO:
            self.clash_asset(name, name.encode())

    def artifact(self, key, data):
        (self.files / ('zashboard.zip' if key == 'zashboard' else key)).write_bytes(data)
        self.packages[key] = {'version': '1', 'sha256': hashlib.sha256(data).hexdigest()}
        self.write_lock()

    def agy_archive(self, data=b'\x7fELFagy'):
        with tarfile.open(self.agy, 'w:gz') as archive:
            item = tarfile.TarInfo('antigravity')
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))
        self.packages['agy'] = dict(version='1', url='https://example.invalid/agy.tar.gz',
                                    member='antigravity', license='fixture', terms=['fixture terms'],
                                    sha256=hashlib.sha256(data).hexdigest(),
                                    download_sha256=hashlib.sha256(self.agy.read_bytes()).hexdigest())
        self.write_lock()

    def archive(self, names):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            for name in names:
                archive.writestr(name, b'fixture')
        self.artifact('zashboard', buf.getvalue())

    def test_menu_and_native_providers(self):
        self.prompt.side_effect = ['1, 2', 'yes']
        self.assertEqual(optional.coding(), ['codex', 'agy'])
        self.assertNotIn('just -g service paseo restart', self.output.getvalue())
        self.assertEqual(self.prompt.call_count, 2)
        config = json.loads(self.config.read_bytes())
        self.assertNotIn('auth', config['daemon'])
        self.assertIn('runtime-only', self.active.read_text())
        providers = config['agents']['providers']
        self.assertIn('dsh', providers)
        for name, key, args in [('agy', 'antigravity', ['acp']), ('codex', 'codex', [])]:
            target = self.home / '.local/bin' / name
            self.assertEqual(target.read_bytes(), b'\x7fELF' + name.encode())
            self.assertTrue(os.access(target, os.X_OK))
            self.assertEqual(providers[key], {'enabled': True, 'command': [str(target), *args]})
        self.agy_archive(b'\x7fELFnew')
        optional.install('agy')
        self.assertEqual(optional._target('agy').read_bytes(), b'\x7fELFnew')
        optional.status()
        self.assertIn('agy：已安装', self.output.getvalue())

    def test_bundled_menus_and_license_before_confirmation(self):
        for choice in ('2', '1', '3'):
            with self.subTest(choice=choice), patch.object(optional.subprocess, 'run') as run:
                self.output.seek(0)
                self.output.truncate()
                def answer(prompt):
                    if '确认安装' in prompt:
                        self.assertEqual('fixture terms' in self.output.getvalue(), choice != '2')
                        self.assertIn({'1': 'AGY', '2': 'Codex', '3': 'AGY、Codex'}[choice], prompt)
                        return 'y'
                    self.assertEqual(prompt.splitlines(), ['安装/升级：', '  1  Google Antigravity CLI（AGY）',
                                                         '  2  Codex', '  3  全部', '  0  跳过', '请选择 [回车跳过]：'])
                    return choice
                self.prompt.side_effect = answer
                self.prompt.reset_mock()
                self.assertEqual(optional.coding(), {'1': ['agy'], '2': ['codex'], '3': ['codex', 'agy']}[choice])
                self.assertEqual(self.prompt.call_count, 2)
                run.assert_not_called()

    def test_partial_success_still_reports_restart(self):
        self.agy.unlink()
        self.prompt.side_effect = ['3', 'y']
        with self.assertRaisesRegex(ValueError, '恢复内置附件'):
            optional.coding()
        self.assertTrue(optional._target('codex').exists())
        self.assertIn('已安装 codex，请在本机终端登录。\n保存工作后重启 Paseo：just -g service paseo restart',
                      self.output.getvalue())

    def test_missing_attachment_never_prompts_or_downloads(self):
        for key, filename in [('agy', self.agy.name), ('codex', 'codex'), ('mihomo', 'zashboard.zip')]:
            with self.subTest(key=key), patch.object(optional.subprocess, 'run') as run:
                (self.files / filename).unlink()
                with self.assertRaisesRegex(ValueError, filename + '.*恢复内置附件'):
                    optional.install(key)
                run.assert_not_called()
                self.assertFalse(optional._target(key).exists())
                self.assertFalse(list(self.home.rglob('.optional-*')))

    def test_agy_checks_both_digests(self):
        with patch.object(optional.subprocess, 'run') as run:
            self.agy.write_bytes(b'bad')
            with self.assertRaisesRegex(ValueError, '归档 SHA-256'):
                optional.install('agy')
            self.agy_archive()
            self.packages['agy']['sha256'] = '0' * 64
            self.write_lock()
            with self.assertRaisesRegex(ValueError, 'agy SHA-256'):
                optional.install('agy')
            run.assert_not_called()
        self.assertFalse(optional._target('agy').exists())

    def test_legacy_skip_and_missing_root(self):
        optional.BUNDLED = self.root / 'absent'
        self.prompt.side_effect = ['1', 'y', '0']
        self.assertEqual(optional.coding(), [])
        with self.assertRaisesRegex(ValueError, '恢复内置附件'):
            optional.install('codex')
        self.assertEqual(self.prompt.call_count, 3)

    def test_agy_explicit_download_only(self):
        optional.BUNDLED = self.root / 'absent'
        proxy = load('proxy')
        self.enterContext(patch.dict(sys.modules, proxy=proxy))
        self.enterContext(patch.dict(os.environ, {'NO_PROXY': 'local'}, clear=True))
        self.enterContext(patch.object(proxy, '_endpoint', return_value='http://127.0.0.1:7890'))
        self.prompt.side_effect = ['1', '1']

        def download(argv, *, env, stdout, check):
            self.assertEqual(argv[-1], self.packages['agy']['url'])
            self.assertTrue(check)
            self.assertEqual(env['NO_PROXY'], 'local')
            self.assertEqual(env['HTTPS_PROXY'], os.environ.get('HTTPS_PROXY', 'http://127.0.0.1:7890'))
            stdout.write(self.agy.read_bytes())

        with patch.object(optional.subprocess, 'run', side_effect=download) as run:
            optional.install('agy')
            self.assertNotIn('HTTPS_PROXY', os.environ)
            os.environ['HTTPS_PROXY'] = ''
            optional.install('agy')
            self.assertEqual(run.call_count, 2)

    def test_skip_cancel_and_retry(self):
        self.prompt.side_effect = ['', '0', '3', 'n', '4', '3', 'y']
        with patch.object(optional, 'install') as install:
            for _ in range(3):
                self.assertEqual(optional.coding(), [])
            install.assert_not_called()
            optional.coding()
            self.assertEqual([call.args[0] for call in install.call_args_list], ['codex', 'agy'])

    def test_windows_and_unc(self):
        optional.BUNDLED = self.root / 'absent'
        self.enterContext(patch.dict(sys.modules, proxy=load('proxy')))
        self.prompt.side_effect = ['2', r'\\server\share', '2', r'"D:\agent files\agy.tar.gz"']
        with patch.object(optional.subprocess, 'check_output', return_value=str(self.agy) + '\n') as convert:
            with self.assertRaisesRegex(ValueError, 'UNC'):
                optional.install('agy')
            optional.install('agy')
            self.assertEqual(optional._target('agy').read_bytes(), b'\x7fELFagy')
            convert.assert_called_once_with(['/usr/bin/wslpath', '-u', r'D:\agent files\agy.tar.gz'], text=True)

    def test_mihomo_status_only_checks_installed_entries(self):
        self.assertFalse(optional.mihomo_installed())
        optional.install('mihomo')
        core = optional._target('mihomo')
        ui = optional._target('zashboard')
        entry = ui / 'index.html'
        with patch.object(optional, '_digest', side_effect=AssertionError('不应读取文件内容')):
            self.assertTrue(optional.mihomo_installed())
            core.chmod(0o644)
            self.assertFalse(optional.mihomo_installed())
            core.chmod(0o755)
            for path in (core, ui, entry, core.parent):
                moved = path.rename(path.with_name(path.name + '.saved'))
                self.assertFalse(optional.mihomo_installed())
                path.symlink_to(moved)
                self.assertFalse(optional.mihomo_installed())
                path.unlink()
                moved.rename(path)
            entry.write_bytes(b'')
            self.assertFalse(optional.mihomo_installed())
            entry.write_bytes(b'fixture')
            os.removexattr(core, optional.MARK)
            self.assertFalse(optional.mihomo_installed())

    def test_mihomo_reuses_current_install_and_protects_active_version(self):
        optional.install('mihomo')
        core = optional._target('mihomo')
        ui = optional._target('zashboard')
        before = [path.stat().st_ino for path in (core, ui)]
        with patch.object(optional, '_stage', side_effect=AssertionError('不应重复解包')):
            optional.install('mihomo')
            optional.install('mihomo', preserve_existing=True)
        os.removexattr(ui, optional.ARCHIVE_MARK)
        optional.install('mihomo', preserve_existing=True)
        self.assertEqual([path.stat().st_ino for path in (core, ui)], before)
        self.artifact('mihomo', b'\x7fELFchanged')
        with self.assertRaisesRegex(RuntimeError, '不替换'):
            optional.install('mihomo', preserve_existing=True)
        self.assertEqual(core.read_bytes(), b'\x7fELFmihomo')
        self.assertFalse(list(self.home.rglob('.optional-*')))

    def test_mihomo_and_ui_upgrade(self):
        optional.install('mihomo')
        ui = optional._target('zashboard')
        self.assertTrue((ui / 'js/main.js').is_file())
        self.archive(['index.html', 'new.js'])
        optional.install('mihomo')
        self.assertTrue((ui / 'index.html').is_file())
        self.assertFalse((ui / 'js').exists())
        (ui / 'custom').touch()
        self.artifact('mihomo', b'\x7fELFchanged')
        with self.assertRaises(FileExistsError):
            optional.install('mihomo')
        self.assertTrue((ui / 'custom').exists())
        self.assertEqual(optional._target('mihomo').read_bytes(), b'\x7fELFmihomo')

    def test_clash_offline_layout_and_state_reuse(self):
        core_data = self.home / '.local/share/debian13-agent/mihomo'
        core_data.mkdir(parents=True)
        secret = core_data / 'config.yaml'
        secret.write_bytes(b'keep existing secret')
        with patch.object(optional.subprocess, 'run') as run:
            optional.install('mihomo')
            root = optional.clash_root()
            self.assertEqual(root, self.home / '.local/share/debian13-agent/clash-for-linux')
            runtime = root / 'runtime'
            self.assertFalse((root / 'install.sh').exists())
            self.assertEqual((runtime / 'dashboard').readlink(), optional._target('zashboard'))
            self.assertEqual((runtime / 'bin/mihomo').readlink(), optional._target('mihomo'))
            for name in clash.GEO:
                self.assertEqual((root / 'resources/geo' / name).read_bytes(), name.encode())
                self.assertEqual((core_data / name).read_bytes(), name.encode())
            self.assertFalse(list(self.home.rglob('GeoLite2-ASN.mmdb')))
            self.assertIn('allow-lan: false', (root / 'config/template.yaml').read_text())
            for path in (runtime / 'subconverter').glob('pref.*'):
                self.assertIn('127.0.0.1', path.read_text())
                self.assertNotIn('0.0.0.0', path.read_text())
            env = (root / '.env').read_text()
            self.assertNotIn('SECRET', env)
            self.assertIn('CLASH_OFFLINE="true"', env)
            self.assertIn('EXTERNAL_CONTROLLER="127.0.0.1:9090"', env)
            self.assertIn('RUNTIME_BACKEND="systemd-user"', (runtime / 'install.env').read_text())
            state = runtime / 'subscriptions/current.yaml'
            state.write_bytes(b'preserve')
            before = root.stat().st_ino
            optional.install('mihomo', preserve_existing=True)
            self.assertEqual(root.stat().st_ino, before)
            self.assertEqual(state.read_bytes(), b'preserve')
            self.assertEqual(secret.read_bytes(), b'keep existing secret')
            run.assert_not_called()

    def test_clash_rejects_custom_destinations_and_invalid_references(self):
        root = optional.clash_root()
        root.mkdir(parents=True)
        with self.assertRaises(FileExistsError):
            optional.install('mihomo')
        self.assertFalse(optional._target('mihomo').exists())
        root.rmdir()
        geo = optional._target('Country.mmdb')
        geo.parent.mkdir(exist_ok=True)
        geo.write_bytes(b'custom')
        with self.assertRaises(FileExistsError):
            optional.install('mihomo')
        self.assertEqual(geo.read_bytes(), b'custom')
        geo.unlink()
        optional.install('mihomo')
        dashboard = root / 'runtime/dashboard'
        dashboard.unlink()
        dashboard.symlink_to(self.home)
        self.assertFalse(optional.mihomo_installed())
        with self.assertRaises(FileExistsError):
            optional.install('mihomo')
        dashboard.unlink()
        dashboard.symlink_to(optional._target('zashboard'))
        (root / 'scripts/core/config.sh').write_bytes(b'custom')
        with self.assertRaises(FileExistsError):
            optional.install('mihomo')
        self.assertEqual((root / 'scripts/core/config.sh').read_bytes(), b'custom')

    def test_clash_missing_tampered_or_unsafe_asset_never_publishes(self):
        geo = self.files / 'GeoSite.dat'
        geo.unlink()
        with self.assertRaisesRegex(ValueError, 'GeoSite.dat.*恢复'):
            optional.install('mihomo')
        geo.write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            optional.install('mihomo')
        geo.write_bytes(geo.name.encode())
        for path, data in (('../escape', b'bad'), ('/escape', b'bad'), ('subconverter/link', None)):
            self.tar(clash.CONVERTER, {path: data})
            with self.assertRaisesRegex(ValueError, '不安全'):
                optional.install('mihomo')
        for key in ('mihomo', 'zashboard', clash.NAME, *clash.GEO):
            self.assertFalse(optional._target(key).exists())
        self.assertFalse(list(self.home.rglob('.optional-*')))

    def test_failure_publishing_last_geo_rolls_back_all_components(self):
        publish = optional._publish
        def fail(src, dest, exists):
            if dest.name == clash.GEO[-1]:
                raise OSError('fixture')
            publish(src, dest, exists)
        with patch.object(optional, '_publish', side_effect=fail):
            with self.assertRaisesRegex(OSError, 'fixture'):
                optional.install('mihomo')
        for key in ('mihomo', 'zashboard', clash.NAME, *clash.GEO):
            self.assertFalse(optional._target(key).exists())
        self.assertFalse(list(self.home.rglob('.optional-*')))

    def test_unsafe_archives_never_publish(self):
        link = zipfile.ZipInfo('link')
        link.external_attr = stat.S_IFLNK << 16
        for item in ('../escape', '/escape', 'a/../../b', 'a\\b', 'C:/bad', link):
            with self.subTest(item=item):
                self.archive(['index.html', item])
                with self.assertRaises(ValueError):
                    optional.install('mihomo')
                self.assertFalse(optional._target('mihomo').exists())
                self.assertFalse(optional._target('zashboard').exists())

    def test_hash_elf_and_symlinks(self):
        artifact = self.files / 'codex'
        artifact.write_bytes(b'\x7fELFtampered')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            optional.install('codex')
        self.artifact('codex', b'not ELF')
        with self.assertRaisesRegex(ValueError, 'ELF'):
            optional.install('codex')
        artifact.unlink()
        artifact.mkdir()
        with self.assertRaisesRegex(ValueError, '普通文件.*恢复内置附件'):
            optional.install('codex')
        artifact.rmdir()
        artifact.symlink_to(self.files / 'mihomo')
        with self.assertRaisesRegex(ValueError, '恢复内置附件'):
            optional.install('codex')
        target = optional._target('codex')
        target.symlink_to(self.files / 'mihomo')
        with self.assertRaises(FileExistsError):
            optional.install('codex')
        target.unlink()
        target.write_bytes(b'custom')
        with self.assertRaises(FileExistsError):
            optional.install('codex')
        self.assertEqual(target.read_bytes(), b'custom')

    def test_failed_config_rolls_back(self):
        optional.install('codex')
        self.artifact('codex', b'\x7fELFnew')
        with patch.object(managed, 'write_config', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                optional.install('codex')
        self.assertEqual(optional._target('codex').read_bytes(), b'\x7fELFcodex')
        self.assertFalse(list(self.home.rglob('.optional-*')))
