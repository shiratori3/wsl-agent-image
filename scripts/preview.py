#!/usr/bin/python3 -I
"""直接预览仓库中的 Debian 端交互向导，不导入实例，不运行安装程序。"""

import argparse
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / 'assets/setup'
BASE = ROOT / 'assets/base'
APPS = ROOT / 'assets/apps'
LOCK = ROOT / 'components.lock.json'
HOME = PurePosixPath('/home/agent')


def load(path):
    # 不执行脚本的 __main__，只调用已替换副作用的交互函数。
    loader = SourceFileLoader(path.stem, str(path))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class Marker:
    configured = False

    def exists(self):
        return self.configured

    def touch(self, **kwargs):
        self.configured = True


class EmptyPath(PurePosixPath):
    """为输入法向导模拟全新实例中的空配置目录。"""

    def exists(self):
        return False

    def is_symlink(self):
        return False


def noop(*args, **kwargs):
    pass


class Preview:
    def __init__(self, mode, failures, summary_only=False):
        from preview_recipes import DemoTools
        self.tools = DemoTools(has_subscription=mode == 'mihomo')
        self.mode = mode if mode in ('windows', 'mihomo') else 'none'
        self.panel = mode in ('panel', 'mihomo')
        self.has_core_config = self.panel
        self.installed = set()
        if self.panel:
            self.installed.update(('mihomo', 'zashboard', 'clash-for-linux'))
        self.failures = set(failures)
        self.summary_only = summary_only
        self.marker = Marker()
        self.packages = json.loads(LOCK.read_bytes())['packages']
        self.port = 7890
        self.account_ready = False
        self.practising = False

    def fail_once(self, name, message):
        if name in self.failures:
            self.failures.remove(name)
            raise RuntimeError(message)

    def summary_mode(self):
        if self.panel:
            return 'mihomo' if self.mode == 'mihomo' else 'panel'
        return 'standby' if 'mihomo' in self.installed else self.mode

    def run(self, args, **kwargs):
        # 这里不做真实命令回退，参数也不会拼接进 Shell。
        from preview_services import show
        code = 0
        if args == ['/usr/local/bin/debian13-agent-setup', '--first', '--report-panel']:
            if self.summary_only:
                code = 10 if self.panel else 20
            else:
                code = self.setup.first(self.marker, report_panel=True)
        elif args[0] == self.terminal.HELP:
            sys.stdout.flush()
            code = show(args[1:], self.summary_mode(), failed=self.summary_only and 'panel' in self.failures,
                        panel_key=self.tools.zashboard_key)
        elif args == ['/home/agent/.local/bin/paseo-password', '--first']:
            if 'paseo' not in self.tools.hidden and not self.tools.paseo_changed:
                print('Paseo 初始密码：DEMO-PASEO-PASSWORD')
        elif args == ['/home/agent/.local/bin/magpie-password', '--first']:
            if 'magpie' not in self.tools.hidden:
                print('Magpie Web Key：' + self.tools.magpie_key)
        else:
            raise RuntimeError('预览未适配该命令，已阻止执行。')
        result = subprocess.CompletedProcess(args, code)
        if kwargs.get('check'):
            result.check_returncode()
        return result

    def install(self, name, **kwargs):
        if name == 'mihomo':
            print('START 离线准备 Clash for Linux、Mihomo 和 Zashboard…')
            if name in self.installed:
                print('OK 已复用本机组件。')
                return name
            self.installed.update(('mihomo', 'zashboard', 'clash-for-linux'))
            label = 'Clash for Linux、Mihomo 和 Zashboard'
        else:
            print(f"START 安装 {name} {self.packages[name]['version']} → {HOME}/.local/bin/{name}")
            source = self.optional.BUNDLED
            if name == 'agy':
                source /= 'agy_cli_linux_x64.tar.gz'
            print(f'安装来源：{source}')
            self.fail_once(name, f'内置附件 {name} 安装失败：模拟校验失败。')
            self.managed.write_config(self.managed.PASEO, self.optional._provider(name))
            self.installed.add(name)
            label = name
        print(f'OK 已安装 {label}，临时目录已清理。')
        return name

    def ensure_panel(self):
        if self.mode == 'mihomo':
            return 'mihomo'
        if self.tools.subscriptions:
            return 'standby'
        self.fail_once('panel', '模拟 9090 端口已被占用。')
        self.panel = True
        self.has_core_config = True
        return 'panel'

    def change(self, action, *args):
        print('START 正在用 Clash for Linux 编译订阅…')
        self.fail_once('subscription', 'Clash for Linux 操作失败，请检查订阅、名称或网络。')
        key = args[0] if action in ('add', 'use') else self.tools.active
        self.tools.record_subscription(key)
        self.mode, self.port = 'mihomo', 7890
        self.panel = self.has_core_config = True
        self.save_proxy()
        print('OK 订阅已应用，代理 127.0.0.1:7890。')

    def apply(self, config, source):
        self.mode = config['mode']
        self.port = config.get('port', 7890)
        self.panel = False
        self.save_proxy()

    def save_proxy(self, *, initial=False):
        config = {'mode': self.mode}
        if self.mode == 'windows':
            config['port'] = self.port
        self.managed.write_config(self.managed.PROXY, json.dumps(config).encode())
        if not initial and self.practising and self.account_ready:
            # 正式切入、切出或重新应用 Windows 代理时会重载用户管理器。
            if 'windows' in (self.saved_proxy['mode'], self.mode):
                self.memory.active = self.memory.target()
            self.services.restart()
        if not initial and self.saved_proxy != config:
            print(self.setup.proxy.switch_notice())
        self.saved_proxy = config

    def restart_plugin(self, service):
        if service == 'paseo.service':
            self.services.restart()
        elif service != 'magpie-windows-web.service':
            raise RuntimeError('已阻止未适配的插件服务重启。')
        print(f'【模拟】已重启 {service}。')

    def status(self):
        for name in self.optional.NAMES:
            state = '已安装' if name in self.installed else '未安装'
            print(f'{name}：{state}（{self.optional._target(name)}）')

    def packages_run(self, args, **kwargs):
        if args[0] != '/usr/bin/sudo':
            raise RuntimeError('未识别的模拟软件包操作。')
        if args[-1] == 'update':
            print('[模拟] sudo 密码验证通过，无需输入密码。')
        else:
            self.fail_once('input', '模拟软件包安装失败，请检查网络。')
            self.installed.add('fcitx5')

    def accounts(self, uid):
        init = load(BASE / 'debian13-agent-init')
        completed = set()

        def simulate(user):
            print('[模拟] 自动输入，无需键入密码。\nNew password:\nRetype new password:')
            if user == 'agent' and 'password' in self.failures:
                self.failures.remove('password')
                print('Sorry, passwords do not match.')
                return False
            completed.add(user)
            return True

        init.valid_password = completed.__contains__
        init.change_password = simulate
        init.welcome()
        init.ensure_password('root', 1, '系统管理员')
        init.ensure_password('agent', 2, '日常开发账号')
        print('\nSTART 开通 agent 的 sudo 权限')
        print('OK  以后使用 sudo 时，请输入 agent 的密码，不是 root 的密码。')
        self.account_ready = True
        if self.practising:
            self.services.restart()
        return True

    def bind(self):
        # 只在当前预览进程中注入替身。配置、订阅和凭据都不落盘。
        from preview_instance import DemoServices, MemoryConfig
        from preview_recipes import demo_subscription_input
        self.managed = managed = load(SETUP / 'managed.py')
        self.config = MemoryConfig(managed)
        self.save_proxy(initial=True)
        self.services = DemoServices(load(APPS / 'debian13-agent-opencode'), 'opencode' in self.failures)
        proxy = load(SETUP / 'proxy.py')
        proxy.os = SimpleNamespace(environ={})
        proxy._config = lambda: (b'', {'mode': self.mode, 'port': self.port})
        proxy._ensure_panel = self.ensure_panel
        proxy._has_core_config = lambda: self.has_core_config
        proxy._apply = self.apply
        proxy._core_state = lambda directory: self.summary_mode()
        proxy._endpoint = lambda config: {'windows': f'http://192.0.2.1:{self.port}',
                                          'mihomo': 'http://127.0.0.1:7890'}.get(self.mode)
        proxy.main = lambda command: 0 if self.panel else 1
        proxy.subscription_input = demo_subscription_input
        proxy.subscription_source = lambda value: 'https://preview.invalid/demo'
        sys.modules.update(managed=managed, proxy=proxy, clash_runtime=SimpleNamespace(change=self.change),
                           clash_install=load(SETUP / 'clash_install.py'))
        self.optional = load(SETUP / 'optional.py')
        self.optional.LOCK = LOCK
        self.optional.install = self.install
        self.optional.status = self.status
        ime = load(SETUP / 'input_method.py')
        ime.os = SimpleNamespace(geteuid=lambda: 1000, getenv={'XDG_CONFIG_HOME': HOME / '.config',
                                                             'XDG_DATA_HOME': HOME / '.local/share'}.get)
        ime.Path = EmptyPath
        ime._image_distro = lambda: 'debian'
        ime._needs_sg = lambda: False
        ime._seed = ime._wanxiang = noop
        proxy.download_environment = dict
        sys.modules.update(optional=self.optional, input_method=ime)
        self.setup = load(SETUP / 'debian13-agent-setup')
        self.setup.check_plugin_files = noop
        self.setup.restart_plugin = self.restart_plugin
        self.terminal = load(BASE / 'debian13-agent-terminal')
        self.terminal.CONFIGURED = self.marker
        self.terminal.grp = SimpleNamespace(getgrnam=lambda name: SimpleNamespace(gr_gid=27))
        self.terminal.os = SimpleNamespace(
            getgroups=lambda: [1000], tcgetpgrp=lambda fd: 1, getpgrp=lambda: 1,
            getuid=lambda: 1000, geteuid=lambda: 1000, isatty=lambda fd: True,
            environ={'WSL_DISTRO_NAME': 'debian13-agent-demo'})
        self.terminal.pwd = SimpleNamespace(getpwuid=lambda uid: SimpleNamespace(pw_name='agent'))
        self.terminal.termios = SimpleNamespace(tcflush=noop, TCIFLUSH=0)
        self.terminal.READY = SimpleNamespace(is_file=lambda: self.account_ready)
        self.terminal.MARKER = SimpleNamespace(is_symlink=lambda: False, read_bytes=lambda: b'debian13-agent-v1\n')
        self.terminal.start = self.accounts
        for module in (self.setup, self.terminal, ime, proxy, self.optional, managed):
            module.subprocess = SimpleNamespace(run=self.packages_run if module is ime else self.run,
                                                DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError,
                                                CalledProcessError=subprocess.CalledProcessError)

    def practice(self):
        from preview_instance import DemoMemory
        from preview_recipes import DIAGNOSTICS, commands, demo_diagnostic, list_recipes, parse_recipe
        self.memory = DemoMemory(load(SETUP / 'memory_policy.py'))
        self.practising = True
        if self.account_ready:
            self.services.restart()
        print('\n【实例演练】以下输入只在演练中生效，不是 Shell。请勿输入真实凭据。')
        print('just -g 查看分组，just -g init 开始或继续，:help 查看场景，q 退出。')
        while True:
            line = input('\n模拟 agent@demo (:help / q) › ').strip()
            if line.lower() == 'q':
                print('已退出实例演练，模拟状态不保留。')
                return
            if line == ':help':
                print('以下仅是预览控制，不是实例命令。可省略 just -g 前缀。')
                print(':scope 受管范围  :edit 修改 .zshrc、20.mise.sh 和 .tmux.conf')
                print('试试 config restore 20.mise.sh，再用 config diff 检查其余差异。')
                print(':mcp 连接管理  :login 再次登录')
                print(':cold 无共享端点  :external 已有终端服务  :fail 启动失败')
                print(':slow 端点超时  :recover 解除故障  :reload 模拟用户管理器重载')
                print(':boot6 / :boot8 模拟按 6 / 8 GiB 档启动并应用内存设置')
                print('先选场景，再执行 init 或 service paseo restart；用 services 观察选择变化。')
                print('示例：passwd → passwd magpie → passwd magpie show。')
                print('路径含空格或反斜杠时请用单引号。')
                continue
            if line == ':scope':
                self.config.scope()
                continue
            if line in (':cold', ':external', ':fail', ':slow', ':recover'):
                self.services.scene(line)
                continue
            try:
                if line in (':edit', ':mcp', ':login', ':reload', ':boot6', ':boot8'):
                    name, args = line, []
                else:
                    name, args = parse_recipe(line)
                if name == '--list':
                    list_recipes()
                    continue
                if not name or name == 'list' or name in commands.GROUPS:
                    result = commands.resolve([name, *args] if name else [])
                    if isinstance(result, str):
                        print(result)
                        continue
                    name, args = result
                if name == 'help':
                    # 只显示固定帮助正文，不执行其中的 Shell 展开。
                    text = (BASE / 'debian13-agent-help').read_text().split('cat <<EOF\n', 1)[1].split('\nEOF')[0]
                    print(text.replace('$instance', 'debian13-agent-demo').replace('\\`', '`'))
                elif name == 'init':
                    self.terminal.main(manual=True)
                elif name in DIAGNOSTICS:
                    demo_diagnostic(name, args, 'full', self)
                elif not self.marker.exists():
                    print('请先输入 just -g init 完成模拟首次设置。')
                else:
                    self.manage(name, args)
            except (ValueError, RuntimeError) as exc:
                print('【模拟】', exc)

    def manage(self, name, args):
        actions = {'proxy-setup': '--proxy', 'coding-install': '--coding', 'input-install': '--input',
                   'config-status': '--status', 'config-diff': '--diff', 'config-restore': '--restore'}
        if name == 'setup':
            self.setup.menu()
        elif name in actions:
            self.setup.menu(self.setup.OPTIONS[actions[name]], args)
        elif name == 'config-history':
            self.managed.show_history()
        elif name == ':edit':
            self.config.edit()
        elif name in (':reload', ':boot6', ':boot8') or name.startswith('memory-'):
            action = name.removeprefix(':').removeprefix('memory-')
            self.memory.run(action, args, owner=self.services.owner)
        elif name in ('services', ':login'):
            if name == ':login':
                print(self.terminal.VIEW_CREDENTIALS)
                self.run([self.terminal.HELP, '--login'])
            else:
                self.run([self.terminal.HELP, '--services'])
                self.services.status()
        elif name == 'service-status':
            self.services.unit_status(args, self.panel)
        elif name in ('manager-status', 'manager-start'):
            print('【模拟】user@1000.service 已运行，未重启。')
        elif name == 'paseo-restart':
            self.services.restart()
            self.services.status()
        elif name == 'magpie-restart':
            print('【模拟】Magpie Web 已重启，网关 3426 就绪。')
        elif name in ('opencode-status', 'opencode-ready'):
            self.services.discover(name.split('-')[1])
            self.services.status()
        elif name == 'mcp-list':
            self.services.mcp_list()
        elif name == ':mcp':
            self.services.mcp_menu()
        elif name == 'magpie-library':
            library = json.loads((APPS / 'magpie-library.json').read_bytes())
            print('【模拟】OpenCode → magpie →', '、'.join(row['name'] for row in library['mcp']))
            print('只展示出厂路由，不进行上游登录。用 :mcp 演练额外连接。')
        elif name == 'magpie-instructions':
            print((APPS / 'magpie-instructions.md').read_text())
        else:
            if not self.tools.run(self, name, args):
                raise ValueError('该配方尚无演练处理程序，已拒绝执行。')
            if name == 'clash-off' and 'mihomo' in self.installed:
                self.save_proxy()
            elif name == 'paseo-password':
                self.services.restart()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    entry = parser.add_mutually_exclusive_group()
    entry.add_argument('--menu', action='store_true', help='直接进入配置中心')
    entry.add_argument('--summary', action='store_true', help='只看配置结束画面，默认仅面板')
    entry.add_argument('--accounts', action='store_true', help='从账号步骤开始，自动模拟密码输入')
    entry.add_argument('--practice', action='store_true', help='交互演练 just -g、配置恢复、共享服务与 MCP')
    parser.add_argument('--profile', choices=['core', 'agent', 'full'], default='full',
                        help='Core 和 Agent 仅支持 --practice 的只读查询演练')
    parser.add_argument('--mode', choices=['none', 'windows', 'panel', 'mihomo'], help='设置初始代理状态')
    parser.add_argument('--fail', choices=['password', 'panel', 'subscription', 'agy', 'codex', 'input', 'opencode'],
                        action='append', default=[], help='指定步骤首次执行时模拟失败；opencode 持续到 :recover。可重复指定')
    parser.add_argument('--once', action='store_true', help='向导结束后直接退出')
    args = parser.parse_args()
    if args.profile != 'full' and (not args.practice or args.mode or args.fail):
        parser.error('精简档仅支持 --practice，不支持 --mode 或 --fail')
    if 'opencode' in args.fail and not args.practice:
        parser.error('--fail opencode 请与 --practice 一起使用')
    if 'password' in args.fail and not (args.accounts or args.practice):
        parser.error('--fail password 请与 --accounts 或 --practice 一起使用')
    print('【本机模拟】不安装、不联网、不改系统。订阅填 demo，勿输真实凭据。', flush=True)
    if args.profile != 'full':
        from preview_recipes import practice_lean
        practice_lean(args.profile)
        return
    while True:
        preview = Preview(args.mode or ('panel' if args.summary else 'none'), args.fail, args.summary)
        with patch.dict(sys.modules):
            preview.bind()
            if args.practice:
                preview.practice()
                return
            if args.menu:
                preview.setup.menu()
                return
            if args.accounts:
                preview.terminal.main()
            else:
                preview.account_ready = True
                preview.terminal.setup(just_initialized=True)
            if args.once or args.summary or not sys.stdin.isatty():
                return
            while True:
                choice = input('\n【模拟】\n  回车  重新开始\n  m     继续进入配置中心\n'
                               '  j     进入 just -g 实例演练\n  q     退出\n请选择：').strip().lower()
                if not choice:
                    break
                if choice == 'q':
                    return
                if choice == 'm':
                    preview.setup.menu()
                if choice == 'j':
                    preview.practice()
                    return


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / 'tests'))
    try:
        with patch.dict('os.environ', {'HOME': str(HOME), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, clear=True):
            main()
    except (EOFError, KeyboardInterrupt):
        print('\n已退出模拟。')
