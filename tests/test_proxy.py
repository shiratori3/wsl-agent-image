import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch


PROJECT = Path(__file__).resolve().parents[1]
SETUP = PROJECT / 'assets/setup'
spec = importlib.util.spec_from_file_location('agent_proxy', SETUP / 'proxy.py')
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
owned_connection = proxy._owned_connection


class ProxyTest(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / '.tmp'
        tmp.mkdir(exist_ok=True)
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=tmp)))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home),
                                                 'XDG_RUNTIME_DIR': str(self.home)}, clear=True))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.connect = self.enterContext(patch.object(proxy.socket, 'create_connection'))
        self.sock = self.enterContext(patch.object(proxy.socket, 'socket'))
        self.http = self.enterContext(patch.object(proxy.http.client, 'HTTPConnection'))
        self.http.return_value.getresponse.return_value.status = 200
        self.owned = self.enterContext(patch.object(proxy, '_owned_connection', return_value=True))
        self.service = self.enterContext(patch.object(proxy, '_service_state', return_value=(True, True)))
        self.run = self.enterContext(patch.object(subprocess, 'run'))
        self.run.return_value.stdout = b'42\n'
        self.managed, self.optional = MagicMock(), MagicMock()
        self.enterContext(patch.dict(sys.modules, managed=self.managed, optional=self.optional))
        self.managed.write_config.side_effect = lambda name, data: (self.home / name).write_bytes(data)
        self.cfg = self.home / proxy.CONFIG
        self.cfg.parent.mkdir(parents=True)
        self.pending = self.home / proxy.PENDING_OFF
        self.pending.parent.mkdir(parents=True)
        self.env = self.home / 'debian13-agent-proxy.env'
        self.data = self.home / proxy.DATA
        self.source = self.home / 'local.yaml'
        self.source.write_text('proxies: []\nsecret: private')
        spec = importlib.util.spec_from_file_location('clash_runtime', SETUP / 'clash_runtime.py')
        self.clash = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, proxy=proxy, clash_runtime=self.clash))
        spec.loader.exec_module(self.clash)
        self.managed.HOME = self.home
        root = self.optional.clash_root.return_value = self.home / 'clash-for-linux'
        (root / 'runtime').mkdir(parents=True)
        self.clash.bridge = MagicMock(return_value=b'{"proxies":[{"name":"test","type":"direct"}]}')
        self.compiled = self.clash.runtime_config(json.loads(self.clash.bridge.return_value), 'A' * 43)

    def menu(self, *values):
        with patch('builtins.input', side_effect=values):
            return proxy.configure()

    def test_bad_port_retries_in_place_before_any_change(self):
        with patch.object(proxy, '_apply') as apply:
            for value in ('999999', '0', '-1', '1.5', 'abc', '9' * 5000):
                self.assertIsNone(self.menu('2', value, 'Q'))
            with self.assertRaises(EOFError):
                self.menu('2', '0', EOFError)
            self.assertIsNone(self.menu('2', 'q'))
            apply.assert_not_called()
            self.optional.install.assert_not_called()
            self.assertTrue(self.menu('9', '2', '65536', '65535', 'y'))
            apply.assert_called_once_with({'mode': 'windows', 'port': 65535}, None)
            self.assertTrue(self.menu('2', '0', '', 'y'))
            apply.assert_called_with({'mode': 'windows', 'port': 7890}, None)
            self.assertIn('允许局域网连接', self.out.getvalue())

    def test_enter_and_zero_keep_current_proxy(self):
        for mode, label in (('none', '无代理'), ('windows', 'Windows NAT'), ('mihomo', 'Mihomo')):
            raw = json.dumps({'mode': mode})
            self.cfg.write_text(raw)
            for choice in ('', '0', 'Q'):
                with self.subTest(mode=mode, choice=choice):
                    self.assertIsNone(self.menu(choice))
                    self.assertEqual(self.out.getvalue().splitlines()[-1], '当前代理模式：' + label)
                    self.assertEqual(self.cfg.read_text(), raw)
        self.optional.install.assert_not_called()
        self.managed.write_config.assert_not_called()
        self.run.assert_not_called()

    def test_disable_proxy_requires_confirmation_only_for_changes(self):
        self.assertIs(self.menu('1'), False)
        self.assertIn('已选择无代理。', self.out.getvalue())
        for mode in ('windows', 'mihomo'):
            self.cfg.write_text(json.dumps({'mode': mode}))
            self.assertIsNone(self.menu('1', 'n'))
            self.assertEqual(proxy._config()[1]['mode'], mode)
        self.managed.write_config.assert_not_called()
        self.run.assert_not_called()
        self.assertIn('如已配置 Mihomo，将停用它和面板。', self.out.getvalue())
        self.assertIn('不设置全局代理。运行中的 Paseo 和 Magpie 将重启，请先保存工作。', self.out.getvalue())
        self.assertNotIn(proxy.switch_notice(), self.out.getvalue())
        self.cfg.write_text('{"mode":"windows","port":8080}')
        self.assertIs(self.menu('1', 'y'), True)
        self.assertEqual(proxy._config()[1], {'mode': 'none'})

    def test_windows_off_retries_only_unfinished_restarts_without_mihomo(self):
        self.cfg.write_text('{"mode":"windows","port":8080}')
        failure = subprocess.CalledProcessError(1, 'systemctl')
        commands = [call('daemon-reload'), call('restart', proxy.REFRESH),
                    call('try-restart', *proxy.APPS)]
        for error in (failure, KeyboardInterrupt()):
            with patch.object(proxy, '_ctl', side_effect=[None, None, error]) as ctl:
                with self.assertRaisesRegex(proxy.AppliedWithWarning, '代理已保存.*just -g proxy setup → 1'):
                    self.menu('1', 'y')
                self.assertEqual(ctl.call_args_list, commands)
            self.assertEqual(self.cfg.read_bytes(), b'{"mode":"none"}\n')
            self.assertEqual(self.pending.read_bytes(), b'')
            self.assertFalse(self.data.exists())
            self.assertIsNone(self.menu('1', 'n'))
            self.assertTrue(self.pending.exists())
            self.run.assert_not_called()
        with patch.object(proxy, '_ctl') as ctl:
            self.assertIs(self.menu('1', 'y'), True)
            self.assertFalse(self.pending.exists())
            self.assertIs(self.menu('1'), False)
            self.assertEqual(ctl.call_args_list, commands)
        self.assertEqual(self.out.getvalue().count(proxy.switch_notice()), 1)
        self.optional.install.assert_not_called()

    def test_windows_off_rollback_preserves_only_preexisting_retry(self):
        failure = subprocess.CalledProcessError(1, 'systemctl')
        for retry in (False, True):
            old = b'{"mode":"none"}\n' if retry else b'{"mode":"windows"}\n'
            self.cfg.write_bytes(old)
            if retry:
                self.pending.touch()
            with patch.object(proxy, '_ctl', side_effect=[None, failure, None, None]):
                with self.assertRaises(subprocess.CalledProcessError):
                    self.menu('1', 'y')
            self.assertEqual(self.cfg.read_bytes(), old)
            self.assertEqual(self.pending.exists(), retry)
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        self.assertTrue(self.menu('2', '', 'y'))
        self.assertFalse(self.pending.exists())

    def test_windows_off_marker_errors_respect_commit_boundary(self):
        self.cfg.write_text('{"mode":"windows"}')
        with patch.object(Path, 'touch', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.menu('1', 'y')
        self.managed.write_config.assert_not_called()
        self.run.assert_not_called()
        with patch.object(Path, 'unlink', side_effect=PermissionError):
            with self.assertRaisesRegex(proxy.AppliedWithWarning, '清理代理重试标记'):
                self.menu('1', 'y')
        self.assertEqual(self.cfg.read_bytes(), b'{"mode":"none"}\n')
        self.assertTrue(self.pending.exists())

    def test_no_proxy_and_cancel(self):
        self.assertEqual(proxy.main('shell'), 0)
        self.assertEqual(self.out.getvalue(), '')
        proxy.refresh()
        self.assertEqual(self.env.read_bytes(), b'')
        self.assertIsNone(self.menu('2', '', ''))
        self.optional.install.assert_not_called()
        self.assertEqual(self.menu('3', str(self.source), 'n'), 'installed')
        self.optional.install.assert_called_once_with('mihomo', preserve_existing=False)
        self.assertIn('仅启动本机面板，保留当前代理', self.out.getvalue())
        self.assertNotIn('just -g proxy sub add', self.out.getvalue())
        self.assertEqual(proxy._summary(), 'panel')
        self.assertFalse((self.data / 'subscription.yaml').exists())
        self.managed.write_config.assert_not_called()
        self.assertEqual(self.commands(), [['enable', '--now', proxy.CORE],
                                           ['show', '-p', 'MainPID', '--value', proxy.CORE]])
        self.connect.assert_not_called()

    def commands(self):
        return [item.args[0][2:] for item in self.run.call_args_list]

    def test_mihomo_cancel_is_brief_and_preserves_existing_proxy(self):
        self.cfg.write_text('{"mode":"mihomo"}')
        self.data.mkdir(parents=True)
        (self.data / 'config.yaml').write_bytes(b'private')
        (self.data / 'subscription.yaml').write_bytes(b'old')
        self.assertEqual(self.menu('3', ''), 'installed')
        text = self.out.getvalue()
        self.assertIn('保留现有节点。代理设置未更改', text)
        for hint in ('just -g proxy sub add', 'just -g proxy sub update', 'just -g proxy setup → 3'):
            self.assertNotIn(hint, text)
        self.assertNotIn('/ui/', text)
        self.assertNotIn('待配置节点', text)
        self.assertNotIn('private', text)
        self.assertEqual((self.data / 'config.yaml').read_bytes(), b'private')
        self.assertEqual((self.data / 'subscription.yaml').read_bytes(), b'old')
        self.run.assert_not_called()
        self.connect.assert_not_called()
        self.optional.install.assert_called_once_with('mihomo', preserve_existing=True)
        self.managed.write_config.assert_not_called()
        proxy.status()
        self.assertIn('/ui/', self.out.getvalue())

    def test_panel_before_prompt_keeps_windows_proxy_and_only_opens_controller(self):
        self.cfg.write_text('{"mode":"windows","port":8000}')
        def answer(prompt):
            if '离线安装' in prompt:
                self.assertEqual(prompt.splitlines(), [
                    '  0  保留当前代理（不确定时选此项）',
                    '  1  无代理（不再自动设置代理，停用面板，保留手动设置）',
                    '  2  Windows NAT（使用 Windows 上的代理）',
                    '  3  离线安装 Clash for Linux（Mihomo + Zashboard）',
                    '     在本实例管理订阅，启用前另行确认。',
                    '请选择 [回车保留当前代理]：'])
                self.optional.install.assert_not_called()
                return '3'
            self.assertIn('回车跳过配置', prompt)
            self.optional.install.assert_called_once_with('mihomo', preserve_existing=False)
            self.assertEqual(proxy._summary(), 'panel')
            self.http.return_value.request.assert_called_once_with('GET', '/ui/')
            return ''
        with patch('builtins.input', side_effect=answer):
            self.assertEqual(proxy.configure(), 'installed')
        self.assertIn('仅启动本机面板，保留当前代理', self.out.getvalue())
        self.assertNotIn('待配置节点', self.out.getvalue())
        self.assertEqual(self.cfg.read_text(), '{"mode":"windows","port":8000}')
        config = self.data / 'config.yaml'
        data = json.loads(config.read_bytes())
        self.assertEqual(data['external-controller'], '127.0.0.1:9090')
        self.assertFalse(data['tun']['enable'])
        self.assertTrue(data['secret'])
        self.assertNotIn(data['secret'], self.out.getvalue())
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        for key in ('port', 'mixed-port', 'socks-port', 'proxy-providers', 'proxies', 'proxy-groups'):
            self.assertNotIn(key, data)
        self.assertFalse((self.data / 'subscription.yaml').exists())
        self.sock.return_value.__enter__.return_value.bind.assert_called_once_with(('127.0.0.1', 9090))
        self.assertEqual(self.commands(), [['enable', '--now', proxy.CORE],
                                           ['show', '-p', 'MainPID', '--value', proxy.CORE]])
        self.assertEqual(self.menu('3', ''), 'installed')
        self.assertEqual(json.loads(config.read_bytes()), data)
        self.connect.assert_not_called()
        self.managed.write_config.assert_not_called()

    def test_bad_subscription_keeps_install_and_explains_retry(self):
        with self.assertRaisesRegex(ValueError, '本地订阅文件'):
            self.menu('3', str(self.home / 'missing'))
        self.optional.install.assert_called_once_with('mihomo', preserve_existing=False)
        self.assertIn('just -g proxy setup → 3', self.out.getvalue())
        for hint in ('just -g proxy sub add', 'just -g proxy sub update', 'just -g proxy sub list',
                     'just -g proxy sub use', 'Windows 代理'):
            self.assertIn(hint, self.out.getvalue())
        self.assertEqual(proxy._summary(), 'panel')
        self.assertFalse((self.data / 'subscription.yaml').exists())
        self.managed.write_config.assert_not_called()

    def test_summary_distinguishes_installed_from_selected(self):
        self.optional.mihomo_installed.return_value = False
        self.assertEqual(proxy._summary(), 'none')
        self.optional.mihomo_installed.return_value = True
        self.assertEqual(proxy.main('summary'), 0)
        self.assertEqual(self.out.getvalue(), 'pending\n')
        self.cfg.write_text('{"mode":"windows","port":8000}')
        self.assertEqual(proxy._summary(), 'pending')
        self.data.mkdir(parents=True)
        (self.data / 'config.yaml').touch()
        (self.data / 'subscription.yaml').touch()
        self.assertEqual(proxy._summary(), 'standby')
        self.cfg.write_text('{"mode":"mihomo"}')
        self.assertEqual(proxy._summary(), 'mihomo')
        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_panel_does_not_start_or_replace_unselected_config(self):
        self.optional.mihomo_installed.return_value = False
        self.assertEqual(proxy._ensure_panel(), 'not-installed')
        self.assertFalse(self.data.exists())
        self.optional.mihomo_installed.return_value = True
        self.data.mkdir(parents=True)
        subscription = self.data / 'subscription.yaml'
        subscription.write_bytes(b'private')
        self.assertEqual(proxy._ensure_panel(), 'standby')
        config = self.data / 'config.yaml'
        for old in (b'custom', json.dumps(dict(proxy._panel_config(self.data, 'private'), port=7891)).encode()):
            config.write_bytes(old)
            self.assertEqual(self.menu('3', ''), 'installed')
            self.assertEqual(proxy._summary(), 'standby')
            self.assertIn('保留已有配置和当前代理', self.out.getvalue())
            self.assertNotIn('仅启动本机面板', self.out.getvalue())
            self.assertEqual(config.read_bytes(), old)
            self.assertEqual(subscription.read_bytes(), b'private')
        self.run.assert_not_called()
        self.sock.assert_not_called()
        self.http.assert_not_called()
        self.assertNotIn('private', self.out.getvalue())

    def test_ui_check_requires_mainpid_owned_socket_and_http_200(self):
        self.run.return_value.stdout = b'0'
        self.assertEqual(proxy.main('ui-check'), 1)
        self.http.assert_not_called()
        self.run.return_value.stdout = b'42'
        self.owned.return_value = False
        self.assertEqual(proxy.main('ui-check'), 1)
        self.http.return_value.request.assert_not_called()
        self.owned.assert_called_once_with(self.http.return_value.sock, 42)
        self.owned.return_value = True
        self.http.return_value.getresponse.return_value.status = 404
        self.assertEqual(proxy.main('ui-check'), 1)
        self.http.return_value.getresponse.return_value.status = 200
        self.assertEqual(proxy.main('ui-check'), 0)
        self.assertEqual(self.http.return_value.request.call_args_list, [call('GET', '/ui/')] * 2)
        self.assertEqual(self.commands(), [['show', '-p', 'MainPID', '--value', proxy.CORE]] * 4)
        self.assertEqual(self.out.getvalue(), '')
        self.assertFalse(self.data.exists())

    def test_ready_panel_needs_owned_ui_only(self):
        self.assertEqual(proxy._ensure_panel(), 'panel')
        self.http.reset_mock()
        os.environ['MAINPID'] = '42'
        self.assertEqual(proxy.main('ready'), 0)
        self.http.return_value.request.assert_called_once_with('GET', '/ui/')
        self.connect.assert_not_called()
        self.http.return_value.getresponse.return_value.status = 503
        with patch.object(proxy.time, 'monotonic', side_effect=[0, 10]):
            self.assertEqual(proxy.main('ready'), 1)

    def test_status_shows_only_a_reachable_panel(self):
        self.assertEqual(proxy._ensure_panel(), 'panel')
        self.http.return_value.getresponse.return_value.status = 503
        proxy.status()
        self.assertIn('Zashboard 未就绪', self.out.getvalue())
        self.assertNotIn('9090/ui/', self.out.getvalue())
        self.http.return_value.getresponse.return_value.status = 200
        proxy.status()
        self.assertIn('9090/ui/', self.out.getvalue())
        self.assertNotIn('7890', self.out.getvalue())
        self.assertIn('just -g passwd zashboard show', self.out.getvalue())
        self.assertNotIn('config.yaml', self.out.getvalue())
        self.assertNotIn(json.loads((self.data / 'config.yaml').read_bytes())['secret'], self.out.getvalue())

    def secret_fixture(self):
        spec = importlib.util.spec_from_file_location('agent_managed', SETUP / 'managed.py')
        managed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(managed)
        self.managed.HOME = self.home
        self.managed._directory = managed._directory
        self.managed._replace = managed._replace
        self.managed._read = managed._read
        self.secret = 'A' * 43
        self.data.mkdir(parents=True)
        self.config = self.data / 'config.yaml'
        self.config.write_text(json.dumps(proxy._panel_config(self.data, self.secret)))
        self.config.chmod(0o600)
        self.devices = [123, 123, 123]
        self.owner = 1000
        fstat = os.fstat

        def descriptor(fd):
            if fd in range(3):
                return SimpleNamespace(st_rdev=self.devices[fd])
            info = fstat(fd)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=self.owner,
                                   st_nlink=info.st_nlink, st_size=info.st_size)

        self.enterContext(patch.object(os, 'fstat', side_effect=descriptor))
        self.uid = self.enterContext(patch.object(os, 'getuid', return_value=1000))
        self.euid = self.enterContext(patch.object(os, 'geteuid', return_value=1000))
        self.tty = self.enterContext(patch.object(os, 'isatty', return_value=True))
        self.foreground = self.enterContext(patch.object(os, 'tcgetpgrp', return_value=os.getpgrp()))

    def assert_secret_denied(self):
        self.assertNotEqual(proxy.main('secret'), 0)
        self.assertEqual(self.out.getvalue(), '')
        self.assertNotIn(self.secret, self.err.getvalue())
        self.assertTrue(self.err.getvalue().strip())
        self.err.seek(0)
        self.err.truncate()

    def test_secret_only_reads_fixed_config_for_both_modes(self):
        self.secret_fixture()
        (self.data / 'subscription.yaml').mkdir()
        os.environ['HOME'] = str(self.home / 'other')
        for with_nodes in (False, True):
            data = json.dumps(self.compiled if with_nodes else proxy._panel_config(self.data, self.secret))
            self.config.write_text(data)
            self.assertEqual(proxy.main('secret'), 0)
            self.assertEqual(self.config.read_text(), data)
        self.assertEqual(self.out.getvalue(), ('Zashboard 密钥：' + self.secret + '\n') * 2)
        self.assertEqual(self.err.getvalue(), '')
        self.run.assert_not_called()
        self.connect.assert_not_called()
        self.http.assert_not_called()

    def test_secret_refuses_other_users_pipes_background_and_mixed_terminals_before_read(self):
        self.secret_fixture()
        with patch.object(proxy, '_read_secret') as read:
            for identity in (self.uid, self.euid):
                identity.return_value = 0
                self.assert_secret_denied()
                identity.return_value = 1000
            for redirected in range(3):
                self.tty.side_effect = lambda fd: fd != redirected
                self.assert_secret_denied()
            self.tty.side_effect = None
            self.foreground.return_value = os.getpgrp() + 1
            self.assert_secret_denied()
            self.foreground.return_value = os.getpgrp()
            self.devices[2] += 1
            self.assert_secret_denied()
            read.assert_not_called()

    def test_secret_rechecks_foreground_before_printing(self):
        self.secret_fixture()
        self.foreground.side_effect = [os.getpgrp()] * 3 + [os.getpgrp() + 1]
        self.assert_secret_denied()

    def test_secret_refuses_links_other_owners_and_special_files(self):
        self.secret_fixture()
        self.owner = 1001
        self.assert_secret_denied()
        self.owner = 1000
        self.config.chmod(0o640)
        self.assert_secret_denied()
        self.config.chmod(0o600)
        alias = self.data / 'alias'
        alias.hardlink_to(self.config)
        self.assert_secret_denied()
        alias.unlink()
        for path in (self.config, self.data, self.data.parent):
            saved = path.rename(path.with_name(path.name + '.saved'))
            path.symlink_to(saved)
            self.assert_secret_denied()
            path.unlink()
            saved.rename(path)
        self.config.unlink()
        self.assert_secret_denied()
        os.mkfifo(self.config, 0o600)
        self.assert_secret_denied()
        self.config.unlink()
        self.config.mkdir()
        self.assert_secret_denied()

    def test_secret_refuses_invalid_config_and_control_characters(self):
        self.secret_fixture()
        for data in (b'', b'\xff', b'x' * 16385, self.secret.encode(), b'[]', b'{}',
                     json.dumps({'secret': self.secret}).encode()):
            self.config.write_bytes(data)
            self.assert_secret_denied()
        for value in (None, '', self.secret + '\n', 'A' * 42 + 'B', '\x1b' + self.secret[1:]):
            self.config.write_text(json.dumps(proxy._panel_config(self.data, value)))
            self.assert_secret_denied()

    def reset_fixture(self, *, panel=True):
        self.secret_fixture()
        self.enterContext(patch.object(os, 'umask'))
        self.new_secret = 'B' * 42 + 'A'
        self.enterContext(patch.object(self.clash.secrets, 'token_urlsafe', return_value=self.new_secret))
        self.snapshot = self.optional.clash_root() / 'runtime/config.yaml'
        if not panel:
            self.cfg.write_text('{"mode":"mihomo"}')
            self.config.write_text(json.dumps(self.compiled))
            self.snapshot.write_text(json.dumps({**self.compiled, 'secret': ''}))
        self.initial = self.config.read_bytes()
        self.live = {'mode': 'global', 'mixed-port': 0 if panel else 7890}
        self.selected = {'type': 'Selector', 'now': 'test'}
        self.requests = []

        def respond():
            method, path, *args = self.http.return_value.request.call_args.args
            if path == '/ui/':
                return SimpleNamespace(status=200)
            body, headers = args
            self.requests.append((method, path, headers['Authorization']))
            if headers['Authorization'] != 'Bearer ' + json.loads(self.config.read_bytes())['secret']:
                return SimpleNamespace(status=401)
            if method == 'PATCH':
                self.live.update(json.loads(body))
                return SimpleNamespace(status=204)
            if method == 'PUT':
                self.selected['now'] = json.loads(body)['name']
                return SimpleNamespace(status=204)
            data = self.live if path == '/configs' else {'proxies': {'A/B': self.selected}}
            return SimpleNamespace(status=200, read=lambda: json.dumps(data).encode())

        self.http.return_value.getresponse.side_effect = respond

    def test_reset_panel_rotates_under_lock_without_enabling_or_recompiling(self):
        self.reset_fixture()
        self.service.return_value = (True, False)
        self.config.chmod(0o400)
        with patch.object(self.clash.fcntl, 'flock') as lock:
            self.assertEqual(self.clash.main(['secret', '--reset']), 0)
            lock.assert_called_once()
        self.assertEqual(self.config.read_bytes(), self.initial.replace(self.secret.encode(), self.new_secret.encode()))
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o400)
        self.assertEqual(self.out.getvalue(), 'Zashboard 密钥：' + self.new_secret + '\n')
        self.assertEqual(self.err.getvalue(), '')
        self.assertFalse(self.cfg.exists())
        self.assertFalse(self.snapshot.exists())
        self.assertEqual([cmd for cmd in self.commands() if cmd[0] != 'show'], [['restart', proxy.CORE]])
        self.assertEqual(self.requests[-1][-1], 'Bearer ' + self.new_secret)
        self.clash.bridge.assert_not_called()
        self.managed.write_config.assert_not_called()

    def test_reset_proxy_preserves_mode_selected_node_and_nonsecret_copy(self):
        self.reset_fixture(panel=False)
        saved = self.snapshot.read_bytes()
        def restart(argv, **kwargs):
            if 'restart' in argv:
                self.live['mode'] = 'rule'
                self.selected['now'] = 'other'
            return SimpleNamespace(stdout=b'42')
        self.run.side_effect = restart
        self.assertEqual(self.clash.main(['secret', '--reset']), 0)
        self.assertEqual(self.live['mode'], 'global')
        self.assertEqual(self.selected['now'], 'test')
        self.assertIn(('PUT', '/proxies/A%2FB', 'Bearer ' + self.new_secret), self.requests)
        self.assertEqual(self.snapshot.read_bytes(), saved)
        self.assertEqual(json.loads(self.config.read_bytes()), {**self.compiled, 'secret': self.new_secret})
        self.assertEqual(self.cfg.read_text(), '{"mode":"mihomo"}')
        self.clash.bridge.assert_not_called()

    def test_reset_refuses_redirect_inactive_foreign_or_changed_config(self):
        self.reset_fixture(panel=False)
        self.tty.return_value = False
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.tty.return_value = True
        self.service.return_value = (False, True)
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.service.return_value = (True, True)
        self.owned.side_effect = [True, True, False]
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.config.write_text(json.dumps({**self.compiled, 'listeners': [{}]}))
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.config.unlink()
        self.config.symlink_to(self.snapshot)
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.assertTrue(self.config.is_symlink())
        self.assertFalse(any('restart' in cmd for cmd in self.commands()))
        self.assertEqual(self.out.getvalue(), '')
        for secret in (self.secret, self.new_secret):
            self.assertNotIn(secret, self.err.getvalue())

    def test_reset_bad_new_auth_restores_original_file_and_running_service(self):
        self.reset_fixture()
        respond = self.http.return_value.getresponse.side_effect
        def reject_new():
            if self.http.return_value.request.call_args.args[1] == '/configs' and self.config.read_bytes() != self.initial:
                return SimpleNamespace(status=401)
            return respond()
        self.http.return_value.getresponse.side_effect = reject_new
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.assertEqual(self.commands().count(['restart', proxy.CORE]), 2)
        self.assertEqual(self.requests[-1][-1], 'Bearer ' + self.secret)
        self.assertEqual(self.out.getvalue(), '')
        self.assertIn('已恢复原密钥和服务', self.err.getvalue())
        self.assertNotIn(self.secret, self.err.getvalue())
        self.assertNotIn(self.new_secret, self.err.getvalue())

    def test_reset_identifies_failed_rollback_without_disclosing_secrets(self):
        self.reset_fixture()
        with patch.object(proxy, '_restart_with_settings', side_effect=RuntimeError(self.new_secret)):
            self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.assertIn('回滚未完成', self.err.getvalue())
        self.assertNotIn(self.new_secret, self.err.getvalue())
        self.assertEqual(self.out.getvalue(), '')

    def test_reset_restart_error_or_lost_foreground_rolls_back(self):
        self.reset_fixture()
        def restart(argv, **kwargs):
            if 'restart' in argv and self.config.read_bytes() != self.initial:
                raise subprocess.CalledProcessError(1, argv)
            return SimpleNamespace(stdout=b'42')
        self.run.side_effect = restart
        self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.run.side_effect = None
        with patch.object(proxy, '_agent_terminal', side_effect=[True, True, False]):
            self.assertEqual(self.clash.main(['secret', '--reset']), 1)
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.assertEqual(self.commands().count(['restart', proxy.CORE]), 4)
        self.assertEqual(self.out.getvalue(), '')
        self.assertEqual(self.err.getvalue().count('已恢复原密钥和服务'), 2)

    def test_failed_switch_restores_panel_key_service_and_windows_mode(self):
        self.cfg.write_text('{"mode":"windows","port":8000}')
        self.assertEqual(proxy._ensure_panel(), 'panel')
        original = (self.data / 'config.yaml').read_bytes()
        failure = subprocess.CalledProcessError(1, 'systemctl')
        with patch.object(proxy, '_ctl', side_effect=[None, None, None, failure] + [None] * 6) as ctl:
            with self.assertRaises(subprocess.CalledProcessError):
                proxy._apply({'mode': 'mihomo'}, self.compiled)
        self.assertEqual(ctl.call_args_list, [
            call('stop', proxy.CORE), call('enable', '--now', proxy.CORE),
            call('daemon-reload'), call('restart', proxy.REFRESH),
            call('stop', proxy.CORE), call('disable', proxy.CORE),
            call('enable', proxy.CORE), call('restart', proxy.CORE),
            call('daemon-reload'), call('restart', proxy.REFRESH)])
        self.assertEqual((self.data / 'config.yaml').read_bytes(), original)
        self.assertFalse((self.data / 'subscription.yaml').exists())
        self.assertEqual(proxy._summary(), 'panel')
        self.assertEqual(self.cfg.read_text(), '{"mode":"windows","port":8000}')

    def test_mixed_conflict_restarts_only_panel_and_retains_secret(self):
        self.assertEqual(proxy._ensure_panel(), 'panel')
        original = (self.data / 'config.yaml').read_bytes()
        self.sock.return_value.__enter__.return_value.bind.side_effect = OSError('busy')
        with patch.object(proxy, '_ctl') as ctl:
            with self.assertRaisesRegex(OSError, 'busy'):
                proxy._apply({'mode': 'mihomo'}, self.compiled)
        self.assertEqual(ctl.call_args_list, [call('stop', proxy.CORE), call('restart', proxy.CORE)])
        self.assertEqual((self.data / 'config.yaml').read_bytes(), original)
        self.assertFalse((self.data / 'subscription.yaml').exists())
        self.managed.write_config.assert_not_called()

    def test_explicit_other_modes_close_panel(self):
        self.assertEqual(proxy._ensure_panel(), 'panel')
        for choice in (('1', 'y'), ('2', '', 'y')):
            self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
            self.assertIs(self.menu(*choice), True)
            self.assertEqual(self.commands()[-2:], [['stop', proxy.CORE], ['disable', proxy.CORE]])

    def test_disabled_panel_stays_off_and_online_cache_rolls_back(self):
        self.assertEqual(proxy._ensure_panel(), 'panel')
        self.menu('1', 'y')
        self.service.return_value = (False, False)
        runtime = self.optional.clash_root() / 'runtime'
        cache = runtime / 'cache/assets'
        cache.mkdir(parents=True)
        (cache / 'old.bin').write_bytes(b'previous')
        def compile_subscription(*args):
            (cache / 'old.bin').write_bytes(b'new')
            (cache / 'new.meta').write_bytes(b'private-url')
            (runtime / 'subscriptions.yaml').write_bytes(b'private-url')
            return self.clash.bridge.return_value
        self.clash.bridge.side_effect = compile_subscription
        self.sock.return_value.__enter__.return_value.bind.side_effect = OSError('busy')
        with patch.object(proxy, '_ctl') as ctl, self.assertRaises(OSError):
            self.clash.change('add', 'A', 'https://example.invalid/private-url')
        ctl.assert_not_called()
        self.assertEqual((cache / 'old.bin').read_bytes(), b'previous')
        self.assertFalse((cache / 'new.meta').exists())
        self.assertFalse((runtime / 'subscriptions.yaml').exists())
        self.assertNotIn('private-url', self.out.getvalue() + self.err.getvalue())

    def test_check_provider_only_rejects_builtin_nodes(self):
        response = self.http.return_value.getresponse.return_value
        response.read.return_value = b'{"proxies":{"DIRECT":{}},"providers":{"other":{"proxies":[{}]}}}'
        with self.assertRaises(ConnectionError):
            proxy._check_controller(42, 'secret', set(), {'remote': {}})
        response.read.return_value = b'{"providers":{"remote":{"proxies":[{"name":"A"}]}}}'
        proxy._check_controller(42, 'secret', set(), {'remote': {}})

    def test_controller_checks_each_socket_before_auth(self):
        self.secret_fixture()
        base = 'http://127.0.0.1:9090'
        get = ['--connect-timeout', '1', '--max-time', '2', '-fsSL', '-X', 'GET', base + '/version']
        self.owned.return_value = False
        self.assertEqual(proxy._controller_request(get), 1)
        self.http.return_value.request.assert_not_called()
        self.owned.return_value = True
        self.http.return_value.getresponse.return_value.read.return_value = b'{}'
        self.assertEqual(proxy._controller_request(get), 0)
        self.assertEqual(self.http.return_value.request.call_args.args[-1]['Authorization'], 'Bearer ' + self.secret)
        self.assertEqual(proxy._controller_request(['-fsSL', '-X', 'PATCH', '--data',
                                                   '{"mode":"rule"}', base + '/configs']), 0)
        self.assertEqual(proxy._controller_request(['-sS', '-o', 'unused', '-w', '%{http_code}', '-X', 'PUT',
                                                   '--data', '{"name":"A"}', base + '/proxies/A%20B']), 0)
        self.assertEqual(self.out.getvalue(), '{}{}200\n')
        self.assertNotIn(self.secret, self.out.getvalue())

    def test_named_subscription_cli_does_not_echo_link(self):
        url = 'https://example.invalid/private-url'
        with patch.object(os, 'getuid', return_value=1000), patch.object(os, 'geteuid', return_value=1000), \
                patch.object(os, 'umask'), patch.object(self.clash.fcntl, 'flock'), \
                patch('builtins.input', return_value=url), patch.object(self.clash, 'change') as change:
            for args in (['add', '--name', '工作'], ['use', '工作'], ['sub', 'update'], ['on']):
                self.assertEqual(self.clash.command(args), 0)
            self.assertEqual(change.call_args_list, [call('add', '工作', url), call('use', '工作'),
                                                     call('update'), call('build')])
            self.assertNotIn(url, self.out.getvalue() + self.err.getvalue())

    def test_windows_subscription_path_and_tilde(self):
        with patch.object(proxy, '_apply') as apply, patch.object(
                subprocess, 'check_output', return_value=str(self.source) + '\n') as convert:
            self.menu('3', r'"D:\agent files\local.yaml"', 'y')
            convert.assert_called_once_with(['/usr/bin/wslpath', '-u', r'D:\agent files\local.yaml'], text=True)
            self.menu('3', '~/local.yaml', 'y')
            self.assertEqual(apply.call_count, 2)
            self.assertEqual([c.args[:3] for c in self.clash.bridge.call_args_list],
                             [('add', ('default',), 'file://' + str(self.source))] * 2)

    def test_gateway_changes_and_shell_output(self):
        self.cfg.write_text('{"mode":"windows"}')
        self.run.return_value.stdout = b'[{"gateway":"172.20.1.1","metric":2},{"gateway":"172.20.1.2"}]'
        self.assertEqual(proxy.main('shell'), 0)
        self.assertIn('export https_proxy=http://172.20.1.2:7890\n', self.out.getvalue())
        self.assertTrue(all(line.startswith('export ') for line in self.out.getvalue().splitlines()))
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.2"}]'
        proxy.refresh()
        self.assertIn('HTTP_PROXY=http://172.18.0.2:7890\n', self.env.read_text())
        self.assertEqual(self.env.stat().st_mode & 0o777, 0o600)

    def test_mode_and_wrong_shell_do_not_probe(self):
        for mode in ('none', 'windows', 'mihomo'):
            if mode != 'none':
                self.cfg.write_text(json.dumps({'mode': mode}))
            with contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(proxy.main('mode'), 0)
                for expected in {'windows', 'mihomo'} - {mode}:
                    self.assertEqual(proxy.main('shell', expected), 0)
                if mode != 'windows':
                    self.assertEqual(proxy.main('generator'), 0)
                self.assertEqual(output.getvalue(), mode + '\n')
        self.run.assert_not_called()
        self.connect.assert_not_called()

    def test_generator_windows_only_and_respects_existing_environment(self):
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        self.cfg.write_text('{"mode":"windows","port":8123}')
        with patch.dict(os.environ, {'http_proxy': ''}):
            self.assertEqual(proxy.main('generator'), 0)
            self.assertEqual(self.out.getvalue(), '')
            self.run.assert_not_called()
        with patch.dict(os.environ, {'NO_PROXY': ''}):
            self.assertEqual(proxy.main('generator'), 0)
            self.assertEqual(self.out.getvalue().splitlines(),
                             [f'{key}=http://172.18.0.1:8123' for key in proxy.PROXIES])
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(proxy.main('shell', 'windows'), 0)
            self.assertIn('export HTTP_PROXY=http://172.18.0.1:8123\n', output.getvalue())

    def test_mihomo_personal_bypass_and_independent_service_environment(self):
        self.cfg.write_text('{"mode":"mihomo"}')
        loopback = 'localhost,127.0.0.1,::1'
        for personal in ({}, {'NO_PROXY': 'corp.internal'}, {'no_proxy': ''},
                         {'NO_PROXY': loopback, 'no_proxy': 'other'}, {'https_proxy': ''}):
            with self.subTest(personal=personal), patch.dict(os.environ, personal):
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(proxy.main('shell', 'mihomo'), 0)
                exports = output.getvalue().splitlines()
                if 'https_proxy' in personal:
                    self.assertEqual(exports, [])
                else:
                    self.assertIn('export HTTP_PROXY=http://127.0.0.1:7890', exports)
                    for key in proxy.BYPASS:
                        self.assertEqual([s for s in exports if s.startswith(f'export {key}=')],
                                         [] if personal else [f'export {key}={loopback}'])
                for key, value in personal.items():
                    self.assertEqual(os.environ[key], value)
            # 这里只模拟管理器没有继承终端个人变量的情形，不启动真实服务。
            proxy.refresh()
            for key in proxy.BYPASS:
                self.assertIn(f'{key}={loopback}', self.env.read_text().splitlines())

    def test_mihomo_shell_rejects_foreign_endpoint(self):
        self.cfg.write_text('{"mode":"mihomo"}')
        self.run.return_value.stdout = b'42\n'
        self.owned.return_value = False
        self.assertEqual(proxy.main('shell', 'mihomo'), 1)
        self.assertEqual(self.out.getvalue(), '')
        self.owned.return_value = True
        self.assertEqual(proxy.main('shell', 'mihomo'), 0)
        self.assertIn('export HTTP_PROXY=http://127.0.0.1:7890\n', self.out.getvalue())

    def test_download_replaces_only_managed_shell_values(self):
        self.cfg.write_text('{"mode":"mihomo"}')
        self.run.return_value.stdout = b'42\n'
        self.assertEqual(proxy.main('shell', 'mihomo'), 0)
        for line in self.out.getvalue().splitlines():
            key, value = line.removeprefix('export ').split('=', 1)
            os.environ[key] = value
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        self.menu('2', '8123', 'y')
        env = proxy.download_environment()
        self.assertNotIn(proxy.SHELL_PROXY, env)
        for key in proxy.PROXIES:
            self.assertEqual(env[key], 'http://172.18.0.1:8123')
            self.assertEqual(os.environ[key], 'http://127.0.0.1:7890')
        os.environ.update(HTTPS_PROXY='', no_proxy='internal', ALL_PROXY='custom')
        env = proxy.download_environment()
        self.assertEqual(env['HTTPS_PROXY'], '')
        self.assertEqual(env['ALL_PROXY'], 'custom')
        self.assertEqual(env['no_proxy'], 'internal')
        self.assertNotIn('http_proxy', env)

    def test_first_terminal_systemctl_and_show_have_user_bus(self):
        del os.environ['XDG_RUNTIME_DIR']
        self.run.return_value.stdout = b'42\n'
        self.cfg.write_text('{"mode":"mihomo"}')
        proxy.status()
        self.menu('1', 'y')
        commands = []
        for invocation in self.run.call_args_list:
            commands.append(invocation.args[0][2])
            env = invocation.kwargs['env']
            self.assertEqual(env['HOME'], '/home/agent')
            self.assertEqual(env['XDG_RUNTIME_DIR'], '/run/user/1000')
            self.assertEqual(env['DBUS_SESSION_BUS_ADDRESS'], 'unix:path=/run/user/1000/bus')
        # 分别核实 mixed 连接和面板 HTTP 连接的服务归属。
        self.assertEqual(commands, ['show', 'show', 'restart', 'try-restart', 'stop', 'disable'])
        self.assertNotIn('DBUS_SESSION_BUS_ADDRESS', os.environ)

    def test_explicit_empty_and_bypass(self):
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        self.cfg.write_text('{"mode":"windows"}')
        for key in proxy.PROXIES:
            with patch.dict(os.environ, {key: ''}):
                proxy.refresh()
                self.assertEqual(self.env.read_bytes(), b'')
        self.run.assert_not_called()
        for key in proxy.BYPASS:
            with patch.dict(os.environ, {key: 'private'}):
                proxy.refresh()
                self.assertNotIn('no_proxy', self.env.read_text().lower())
                self.assertNotIn('private', self.env.read_text())

    def test_invalid_input_never_reaches_eval_and_removes_stale_file(self):
        self.cfg.write_text('{"mode":"windows", "port":"$(false)"}')
        self.env.write_text('stale')
        self.assertEqual(proxy.main('shell'), 1)
        self.assertEqual(proxy.main('refresh'), 1)
        self.assertFalse(self.env.exists())
        self.assertEqual(self.out.getvalue(), '')
        self.run.assert_not_called()

    def test_unreachable_gateway_not_committed(self):
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        self.connect.side_effect = ConnectionRefusedError
        with self.assertRaises(ConnectionRefusedError):
            self.menu('2', '8181', 'y')
        self.connect.assert_called_once_with(('172.18.0.1', 8181), timeout=1)
        self.managed.write_config.assert_not_called()

    def test_port_conflict_does_not_disable_an_existing_listener(self):
        self.sock.return_value.__enter__.return_value.bind.side_effect = OSError('busy')
        with self.assertRaises(OSError):
            self.menu('3', str(self.source), 'y')
        self.optional.install.assert_called_once_with('mihomo', preserve_existing=False)
        self.assertIn('just -g proxy setup → 3', self.out.getvalue())
        self.assertIn('已保留', self.out.getvalue())
        self.run.assert_not_called()
        self.managed.write_config.assert_not_called()

    def test_switch_refreshes_manager_before_running_services(self):
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        self.menu('2', '8181', 'y')
        self.assertEqual(json.loads(self.cfg.read_text()), {'mode': 'windows', 'port': 8181})
        text = self.out.getvalue()
        self.assertIn('也影响随后启动的用户服务。运行中的 Paseo 和 Magpie 将重启，请先保存工作。', text)
        self.assertIn(proxy.switch_notice(), text)
        self.assertIn('已运行的共享 OpenCode 不随 Paseo 重启，可能仍用旧代理', text)
        self.assertIn('如需刷新：\n先协调会话并保存工作，再只重启本实例。复查：just -g service opencode status', text)
        self.assertEqual(len(proxy.switch_notice().splitlines()), 2)
        for line in text.splitlines():
            self.assertLessEqual(sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in line), 78)
        self.assertNotIn('debian13-agent-opencode.service', proxy.APPS)
        commands = [x.args[0][2:] for x in self.run.call_args_list if x.args[0][0].endswith('systemctl')]
        self.assertEqual(commands, [['daemon-reload'], ['restart', proxy.REFRESH],
                                    ['try-restart', *proxy.APPS]])
        self.run.reset_mock()
        self.menu('1', 'y')
        self.assertIn(['/usr/bin/systemctl', '--user', 'daemon-reload'],
                      [item.args[0] for item in self.run.call_args_list])
        self.assertEqual(self.cfg.read_bytes(), b'{"mode":"none"}\n')

    def test_rollback_reloads_generator_without_importing_shell(self):
        self.run.return_value.stdout = b'[{"gateway":"172.18.0.1"}]'
        failure = subprocess.CalledProcessError(1, 'systemctl')
        with patch.object(proxy, '_ctl', side_effect=[None, failure, None, None]) as ctl:
            with self.assertRaises(subprocess.CalledProcessError):
                self.menu('2', '', 'y')
        self.assertEqual(self.cfg.read_bytes(), b'{"mode":"none"}\n')
        self.assertEqual(ctl.call_args_list, [call('daemon-reload'), call('restart', proxy.REFRESH)] * 2)

    def test_compiled_subscription_and_private_secret(self):
        self.assertIs(self.menu('3', str(self.source), 'y'), True)
        self.assertNotIn('/ui/', self.out.getvalue())
        self.optional.install.assert_called_once_with('mihomo', preserve_existing=False)
        config = self.data / 'config.yaml'
        settings = json.loads(config.read_bytes())
        self.assertEqual(settings['external-controller'], '127.0.0.1:9090')
        unit = (SETUP / 'mihomo.service').read_text().replace('%h', str(self.home))
        self.assertIn(f"Environment=SAFE_PATHS={settings['external-ui']}\n", unit)
        self.assertEqual(settings['external-controller-cors']['allow-origins'],
                         ['http://127.0.0.1:9090'])
        self.assertFalse(settings['allow-lan'])
        self.assertFalse(settings['tun']['enable'])
        self.assertEqual(settings['proxies'][0]['name'], 'test')
        self.assertEqual(settings['rules'], ['MATCH,Agent'])
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.data / 'subscription.yaml').exists())
        self.assertNotIn(settings['secret'], self.out.getvalue() + self.cfg.read_text())
        self.assertNotIn('private', self.out.getvalue() + self.cfg.read_text())
        response = self.http.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"proxies":[]}'
        os.environ['MAINPID'] = '42'
        with patch.object(proxy.time, 'monotonic', side_effect=[0, 10]):
            self.assertEqual(proxy.main('ready'), 1)
        response.read.return_value = b'{"proxies":{"test":{"name":"test"}}}'
        self.assertEqual(proxy.main('ready'), 0)
        response.status = 404
        with patch.object(proxy.time, 'monotonic', side_effect=[0, 10]):
            self.assertEqual(proxy.main('ready'), 1)
        self.menu('3', str(self.source), 'y')
        self.assertNotEqual(settings['secret'], json.loads(config.read_bytes())['secret'])

    def test_foreign_controller_never_receives_secret(self):
        self.menu('3', str(self.source), 'y')
        self.http.reset_mock()
        os.environ['MAINPID'] = '42'
        self.owned.side_effect = [True, True, False]
        with patch.object(proxy.time, 'monotonic', side_effect=[0, 10]):
            self.assertEqual(proxy.main('ready'), 1)
        self.http.return_value.request.assert_called_once_with('GET', '/ui/')
        self.assertEqual(self.http.return_value.close.call_count, 2)

    def test_connection_matches_server_socket_not_client_or_listener(self):
        process = self.home / '42'
        (process / 'net').mkdir(parents=True)
        (process / 'fd').mkdir()
        (process / 'net/tcp').write_text(
            '0: 0100007F:2382 00000000:0000 0A 0 0 0 1000 0 101\n'
            '1: 0100007F:C000 0100007F:2382 01 0 0 0 1000 0 102\n'
            '2: 0100007F:2382 0100007F:C000 01 0 0 0 1000 0 103\n')
        sock = MagicMock()
        sock.getsockname.return_value = ('127.0.0.1', 49152)
        sock.getpeername.return_value = ('127.0.0.1', 9090)
        with patch.object(proxy, 'Path', return_value=self.home):
            for inode in (101, 102, 103):
                (process / 'fd' / str(inode)).symlink_to(f'socket:[{inode}]')
                self.assertEqual(owned_connection(sock, 42), inode == 103)

    def test_failed_refresh_restores_previous_configuration(self):
        self.menu('3', str(self.source), 'y')
        old = (self.data / 'config.yaml').read_bytes()
        self.source.write_text('replacement')
        failure = subprocess.CalledProcessError(1, 'systemctl')
        with patch.object(proxy, '_ctl', side_effect=[None, None, failure] + [None] * 5) as ctl:
            with self.assertRaises(subprocess.CalledProcessError):
                proxy._apply({'mode': 'mihomo'}, self.compiled)
        self.assertEqual((self.data / 'config.yaml').read_bytes(), old)
        self.assertNotIn('private', (self.data / 'config.yaml').read_text())
        self.assertEqual(ctl.call_args_list[-2:], [call('restart', proxy.CORE),
                                                  call('restart', proxy.REFRESH)])
        self.assertNotIn(call('try-restart', *proxy.APPS), ctl.call_args_list)

    def test_failed_disable_does_not_skip_restoring_files_or_service(self):
        self.menu('3', str(self.source), 'y')
        old = {p: p.read_bytes() for p in self.data.iterdir()}
        self.source.write_text('replacement')
        failure = subprocess.CalledProcessError(1, 'systemctl')
        results = [None, None, failure, None, failure, failure, None, None]
        with patch.object(proxy, '_ctl', side_effect=results) as ctl:
            with self.assertRaisesRegex(RuntimeError, '禁用 Mihomo、恢复 Mihomo 自启') as error:
                proxy._apply({'mode': 'mihomo'}, self.compiled)
        self.assertIs(error.exception.__cause__, failure)
        self.assertEqual({p: p.read_bytes() for p in self.data.iterdir()}, old)
        self.assertEqual(ctl.call_args_list[-2:], [call('restart', proxy.CORE),
                                                  call('restart', proxy.REFRESH)])

    def test_failed_app_restart_still_stops_core_and_disable_can_retry(self):
        self.menu('3', str(self.source), 'y')
        failure = subprocess.CalledProcessError(1, 'systemctl')
        with patch.object(proxy, '_ctl', side_effect=[None, failure, None, failure]) as ctl:
            with self.assertRaisesRegex(RuntimeError, '代理已保存.*禁用 Mihomo'):
                proxy._apply({'mode': 'none'}, None)
        self.assertEqual(self.cfg.read_bytes(), b'{"mode":"none"}\n')
        cleanup = [call('stop', proxy.CORE), call('disable', proxy.CORE)]
        self.assertEqual(ctl.call_args_list[-2:], cleanup)
        with patch.object(proxy, '_ctl') as retry:
            self.menu('1', 'y')
        self.assertEqual(retry.call_args_list[-2:], cleanup)
