import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from contextlib import redirect_stdout


PROJECT = Path(__file__).resolve().parents[1]
REFERENCE = PROJECT / 'assets/setup/fcitx5'
RELEASE = 'https://cnb.cool/amzxyz/rime-wanxiang/-/releases/download'


def load(name):
    spec = importlib.util.spec_from_file_location(name, PROJECT / 'assets/setup' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


proxy = load('proxy')
with patch.dict(sys.modules, proxy=proxy):
    im = load('input_method')


class InputMethodTests(unittest.TestCase):
    def setUp(self):
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        tmp = PROJECT / '.tmp'
        tmp.mkdir(exist_ok=True)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='debian13-input-', dir=tmp)))
        self.config = self.home / '配置/fcitx5'
        self.rime = self.home / '数据/fcitx5/rime'
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.config.parent),
                                     XDG_DATA_HOME=str(self.rime.parent.parent), clear=True))
        self.enterContext(patch.object(im, 'ASSETS', REFERENCE))
        self.enterContext(patch.object(im, 'ETC', self.home))
        self.release = self.enterContext(patch.object(im.platform, 'freedesktop_os_release'))
        self.release.return_value = dict(ID='debian', VERSION_ID='13', VERSION_CODENAME='trixie')
        (self.home / 'debian13-agent-image').write_bytes(b'debian13-agent-v1\n')
        self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.enterContext(patch.object(os, 'getegid', return_value=1000))
        self.account = self.enterContext(patch.object(im.pwd, 'getpwuid')).return_value
        self.account.pw_name = 'agent'
        self.sudo = self.enterContext(patch.object(im.grp, 'getgrnam')).return_value
        self.sudo.gr_gid = 27
        self.sudo.gr_mem = ['agent']
        self.enterContext(patch.object(os, 'getgroups', return_value=[27]))
        self.env = dict(os.environ, PATH='/usr/bin:/bin', HTTP_PROXY='', no_proxy='example.org',
                        https_proxy='http://test:secret@localhost:7890')
        self.enterContext(patch.object(proxy, 'download_environment', return_value=self.env))
        self.run = self.enterContext(patch.object(subprocess, 'run'))

    def test_ubuntu_checks_exact_install_before_seeding(self):
        self.release.return_value = dict(ID='ubuntu', VERSION_ID='24.04', VERSION_CODENAME='noble')
        (self.home / 'ubuntu2404-agent-image').write_bytes(b'ubuntu2404-agent-v1\n')
        with patch.dict(os.environ, AGENT_DISTRO='debian-13'):
            im.install('luna')
        update, simulate, install = [call.args[0] for call in self.run.call_args_list]
        self.assertEqual(update[-1], 'update')
        self.assertEqual(simulate, install[:8] + ['-s'] + install[8:])
        self.assertEqual(install[8:], ['install', '--no-install-recommends', *im.PACKAGES])
        self.assertTrue((self.rime / 'default.custom.yaml').is_file())

    def test_ubuntu_unresolved_plugins_stop_before_install(self):
        self.release.return_value = dict(ID='ubuntu', VERSION_ID='24.04', VERSION_CODENAME='noble')
        (self.home / 'ubuntu2404-agent-image').write_bytes(b'ubuntu2404-agent-v1\n')
        self.run.side_effect = [None, subprocess.CalledProcessError(100, 'apt-get')]
        with patch.object(os, 'getgroups', return_value=[]), self.assertRaisesRegex(
                RuntimeError, '模拟安装失败.*librime-plugin-lua.*librime-plugin-octagram'):
            im.install('wanxiang')
        self.assertEqual(self.run.call_count, 2)
        self.assertIn('-s install --no-install-recommends', self.run.call_args.args[0][-1])
        self.assertFalse(self.rime.exists())
        self.assertFalse(self.config.exists())

    def test_invalid_release_or_marker_stops_before_update(self):
        self.release.return_value = dict(ID='ubuntu', VERSION_ID='24.04', VERSION_CODENAME='noble')
        with self.assertRaisesRegex(ValueError, '镜像标记'):
            im.install('luna')
        marker = self.home / 'ubuntu2404-agent-image'
        marker.write_bytes(b'debian13-agent-v1\n')
        with self.assertRaisesRegex(ValueError, '镜像标记'):
            im.install('luna')
        marker.write_bytes(b'ubuntu2404-agent-v1\n')
        self.release.return_value['VERSION_CODENAME'] = 'jammy'
        with self.assertRaisesRegex(ValueError, '发行版'):
            im.install('luna')
        self.run.assert_not_called()

    def test_luna_packages_and_seed_only(self):
        self.config.mkdir(parents=True)
        (self.config / 'config').symlink_to('missing')
        progress = []
        self.run.side_effect = lambda *args, **kwargs: progress.append(self.output.getvalue())
        im.install('luna')
        update, install = self.run.call_args_list
        self.assertIn('START 正在更新软件包索引', progress[0])
        self.assertNotIn('输入法安装中', progress[0])
        self.assertIn('输入法安装中，请稍候', progress[1])
        self.assertNotIn('OK 输入法软件包已安装', progress[1])
        self.assertIn('OK 输入法软件包已安装', self.output.getvalue())
        for call, action in ((update, 'update'), (install, 'install')):
            command = call.args[0]
            self.assertEqual(command[0], '/usr/bin/sudo')
            self.assertEqual(command[2:9], ['DEBIAN_FRONTEND=noninteractive', '/usr/bin/apt-get',
                                            '-qq', '-y', '-o', 'Dpkg::Use-Pty=0', action])
            self.assertIn('https_proxy', command[1])
            self.assertIn('no_proxy', command[1])
            self.assertNotIn('secret', str(command))
            self.assertEqual(call.kwargs, dict(check=True, umask=0o022, env=self.env, stdout=subprocess.DEVNULL))
        self.assertIn('--no-install-recommends', install.args[0])
        self.assertIn('rime-data-luna-pinyin', install.args[0])
        self.assertNotIn('librime-plugin-lua', install.args[0])
        self.assertTrue((self.config / 'config').is_symlink())
        self.assertIn('DefaultIM=rime', (self.config / 'profile').read_text())
        self.assertTrue((self.config / 'conf/classicui.conf').is_file())
        default = self.rime / 'default.custom.yaml'
        self.assertIn('luna_pinyin_simp', default.read_text())
        default.write_text('custom')
        im.install('luna')
        self.assertEqual(default.read_text(), 'custom')
        self.run.reset_mock()
        with self.assertRaises(FileExistsError):
            im.install('wanxiang')
        self.run.assert_not_called()

    def test_invalid_session_or_scheme(self):
        with self.assertRaises(ValueError):
            im.install('skip')
        with patch.object(os, 'geteuid', return_value=0), self.assertRaises(PermissionError):
            im.install('luna')
        with patch.object(os, 'getgroups', return_value=[]):
            for user, members in [('agent', []), ('other', ['agent'])]:
                self.account.pw_name, self.sudo.gr_mem = user, members
                with self.assertRaisesRegex(PermissionError, 'Windows PowerShell.*wsl.exe -d.*just -g config input'):
                    im.install('luna')
            with patch.object(im.grp, 'getgrnam', side_effect=KeyError), self.assertRaisesRegex(PermissionError, 'just -g config input'):
                im.install('luna')
        self.run.assert_not_called()

    def test_sudo_primary_group_needs_no_refresh(self):
        with patch.object(os, 'getgroups', return_value=[]), patch.object(os, 'getegid', return_value=27):
            im.install('luna')
        self.assertEqual([c.args[0][0] for c in self.run.call_args_list], ['/usr/bin/sudo'] * 2)

    def test_stale_groups_refresh_only_apt(self):
        self.env['no_proxy'] = '$(unexpected); example.org'
        self.run.side_effect = [None, None, subprocess.CalledProcessError(22, 'curl')]
        with patch.object(os, 'getgroups', return_value=[1000]), self.assertRaises(subprocess.CalledProcessError):
            im.install('wanxiang')
        update, install, download = self.run.call_args_list
        for call, action in ((update, 'update'), (install, 'install')):
            sg, group, flag, script = call.args[0]
            self.assertEqual((sg, group, flag), ('/usr/bin/sg', 'sudo', '-c'))
            self.assertNotIn('secret', script)
            self.assertNotIn('unexpected', script)
            words = shlex.split(script)
            self.assertEqual(words[:5], ['umask', '022', '&&', 'exec', '/usr/bin/sudo'])
            self.assertEqual(words[5], '--preserve-env=' + ','.join(proxy.PROXIES + proxy.BYPASS))
            self.assertEqual(words[6:13], ['DEBIAN_FRONTEND=noninteractive', '/usr/bin/apt-get',
                                           '-qq', '-y', '-o', 'Dpkg::Use-Pty=0', action])
            self.assertEqual(call.kwargs, dict(check=True, umask=0o022, env=self.env, stdout=subprocess.DEVNULL))
        self.assertIn('librime-plugin-lua', install.args[0][-1])
        self.assertEqual(download.args[0][0], '/usr/bin/curl')
        self.assertEqual(download.kwargs, dict(check=True, env=self.env))

    def test_sg_failure_stops_with_recovery(self):
        with patch.object(os, 'getgroups', return_value=[]):
            for failure in (FileNotFoundError(), subprocess.CalledProcessError(1, 'sg')):
                self.run.reset_mock()
                self.run.side_effect = failure
                with self.assertRaisesRegex(RuntimeError, 'Windows PowerShell.*wsl.exe -d.*just -g config input') as error:
                    im.install('wanxiang')
                if isinstance(failure, subprocess.CalledProcessError):
                    self.assertIn('退出码 1', str(error.exception))
                self.assertNotIn('secret', str(error.exception))
                self.run.assert_called_once()
                self.assertFalse(self.config.exists())
                self.assertFalse(self.rime.exists())

    def test_default_paths_preserve_linked_data(self):
        data = self.home / '.local/share/fcitx5/rime'
        data.parent.mkdir(parents=True)
        data.symlink_to(self.home)
        with patch.dict(os.environ, XDG_DATA_HOME='', XDG_CONFIG_HOME=''):
            with self.assertRaises(FileExistsError):
                im.install('wanxiang')
            self.run.assert_not_called()
            data.unlink()
            im.install('luna')
        self.assertTrue((data / 'default.custom.yaml').is_file())
        self.assertTrue((self.home / '.config/fcitx5/profile').is_file())

    def test_apt_failure_stops_before_download(self):
        self.run.side_effect = subprocess.CalledProcessError(100, 'apt-get')
        with self.assertRaises(subprocess.CalledProcessError) as error:
            im.install('wanxiang')
        self.assertEqual(error.exception.returncode, 100)
        self.assertNotIn('OK 输入法软件包已安装', self.output.getvalue())
        self.assertEqual(self.run.call_count, 1)
        self.assertFalse(self.config.exists())
        self.assertFalse(self.rime.exists())

    def test_cnb_failure_no_fallback(self):
        self.run.side_effect = [None, None, subprocess.CalledProcessError(22, 'curl')]
        with self.assertRaises(subprocess.CalledProcessError):
            im.install('wanxiang')
        self.assertEqual(self.run.call_count, 3)
        self.assertEqual(self.run.call_args.args[0][-1], RELEASE + '/v18.4.1/rime-wanxiang-base.zip')
        self.assertEqual(list(self.rime.parent.iterdir()), [])

    def _fixture(self, corrupt=None, extra=None):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('wanxiang.schema.yaml', 'schema')
            z.writestr('lua/module.lua', 'module')
            z.writestr('weasel.yaml', 'unused')
            z.writestr('custom/wanxiang.custom.yaml', 'unused')
            if extra is not None:
                z.writestr(extra, 'bad')
        base = archive.getvalue()
        model = b'test model'
        self.enterContext(patch.object(im, 'BASE_SHA256', hashlib.sha256(base).hexdigest()))
        self.enterContext(patch.object(im, 'MODEL_SHA256', hashlib.sha256(model).hexdigest()))

        def run(cmd, **kwargs):
            self.assertEqual(kwargs['env'], self.env)
            self.assertTrue(kwargs['check'])
            if cmd[0] == '/usr/bin/sudo':
                self.assertIn('/usr/bin/apt-get', cmd)
            elif cmd[0] == '/usr/bin/curl':
                output = cmd[cmd.index('-o') + 1]
                data = {im.BASE: base, im.MODEL: model}[cmd[-1]]
                output.write_bytes(b'bad' if corrupt == cmd[-1] else data)
            else:
                self.fail(f'意外命令：{cmd}')

        self.run.side_effect = run

    def test_verified_wanxiang_and_rerun(self):
        self._fixture()
        im.install('wanxiang')
        packages = self.run.call_args_list[1].args[0]
        self.assertTrue({'librime-plugin-lua', 'librime-plugin-octagram', 'curl'} <= set(packages))
        self.assertEqual([call.args[0][-1] for call in self.run.call_args_list[2:4]], [
            RELEASE + '/v18.4.1/rime-wanxiang-base.zip', RELEASE + '/model/wanxiang-lts-zh-hans.gram'])
        default = (self.rime / 'default.custom.yaml').read_text()
        self.assertLess(default.index('schema: wanxiang'), default.index('schema: luna_pinyin_simp'))
        self.assertEqual((self.rime / 'wanxiang-lts-zh-hans.gram').read_bytes(), b'test model')
        self.assertEqual((self.rime / 'lua/module.lua').read_text(), 'module')
        self.assertFalse((self.rime / 'wanxiang.custom.yaml').exists())
        self.assertFalse((self.rime / 'custom').exists())
        self.assertFalse((self.rime / 'weasel.yaml').exists())
        (self.rime / 'wanxiang.custom.yaml').write_text('custom')
        self.run.reset_mock()
        im.install('wanxiang')
        self.assertEqual(self.run.call_count, 2)
        self.assertEqual((self.rime / 'wanxiang.custom.yaml').read_text(), 'custom')
        self.assertEqual(list(self.rime.parent.iterdir()), [self.rime])

    def test_wrong_digest_never_unpacked(self):
        for url in (im.BASE, im.MODEL):
            with self.subTest(url=url):
                self._fixture(corrupt=url)
                with patch.object(zipfile, 'ZipFile') as unpack, self.assertRaisesRegex(ValueError, 'SHA-256'):
                    im.install('wanxiang')
                unpack.assert_not_called()
                self.assertEqual(list(self.rime.parent.iterdir()), [])
                self.assertFalse(self.config.exists())

    def test_unsafe_zip_not_published(self):
        link = zipfile.ZipInfo('link')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for item in ('../../../escape', '/absolute', 'dir\\file', link):
            with self.subTest(item=item):
                self._fixture(extra=item)
                with self.assertRaisesRegex(ValueError, '不安全'):
                    im.install('wanxiang')
                self.assertEqual(list(self.rime.parent.iterdir()), [])
                self.assertFalse(self.config.exists())
