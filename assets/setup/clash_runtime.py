"""用锁定的 Clash for Linux 编译订阅，实例原有的 systemd 单元独占内核。"""

import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys

import managed
import optional
import proxy


BRIDGE = Path(__file__).with_name('clash-bridge.sh')
HELP = """just -g proxy sub add [名称]         输入订阅链接或本地文件，添加后立即启用
just -g proxy sub file 文件 [名称]   从本地文件添加并使用订阅
just -g proxy sub list              列出订阅
just -g proxy sub use 名称          切换订阅
just -g proxy sub update            更新当前订阅
just -g proxy select                选择节点
just -g proxy mode                  查看路由模式
just -g proxy on                    启用当前订阅
just -g proxy off                   关闭代理和面板
just -g services                    查看服务入口
just -g passwd zashboard show       在本机终端显示密钥
just -g passwd zashboard reset      随机更换面板密钥，重启 Mihomo 并显示新密钥"""


def bridge(action, args=(), source=None):
    env = dict(os.environ, HOME=str(managed.HOME), PATH='/usr/local/bin:/usr/bin:/bin',
               XDG_RUNTIME_DIR='/run/user/1000', DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/1000/bus')
    for key in ('BASH_ENV', 'ENV', 'CLASH_SUBSCRIPTION_URL', 'CLASH_CONTROLLER_SECRET'):
        env.pop(key, None)
    # 上游仅编译中间配置，不向脚本及其子进程提供真实密钥。
    env['CLASH_CONTROLLER_SECRET'] = 'managed-by-agent'
    interactive = action in ('select', 'mode')
    command = ['/bin/bash', str(BRIDGE), action, *args]
    options = {} if interactive else {'capture_output': True}
    if source is not None:
        if any(char in source for char in '\n\r\0'):
            raise ValueError('订阅地址必须为单行。')
        options['input'] = (source + '\n').encode()
    result = subprocess.run(command, cwd=optional.clash_root(), env=env, **options)
    if result.returncode:
        raise RuntimeError('Clash for Linux 操作失败，请检查订阅、名称或网络。')
    return result.stdout


def runtime_config(data, secret):
    # 订阅负责节点和分流，监听地址、端口、面板和 TUN 始终由镜像管理。
    if not isinstance(data, dict):
        raise ValueError('订阅格式无效。')
    nodes = data.get('proxies') or []
    providers = data.get('proxy-providers') or {}
    if (not isinstance(nodes, list) or not isinstance(providers, dict) or not (nodes or providers)
            or any(not isinstance(n, dict) or not isinstance(n.get('name'), str) or not n['name'] for n in nodes)):
        raise ValueError('订阅中没有可用节点或节点提供者。')
    config = proxy._panel_config(managed.HOME / proxy.DATA, secret)
    for key in ('proxy-groups', 'proxy-providers', 'rule-providers', 'rules', 'sub-rules',
                'hosts', 'ipv6', 'profile', 'sniffer', 'geodata-mode', 'geosite-matcher'):
        if data.get(key):
            config[key] = data[key]
    config.update({'mixed-port': 7890, 'mode': 'rule', 'proxies': nodes})
    if isinstance(data.get('dns'), dict):
        dns = dict(data['dns'])
        dns.pop('listen', None)
        config['dns'] = dns
    if not config.get('rules'):
        if not config.get('proxy-groups'):
            group = {'type': 'select', 'name': 'Agent'}
            if nodes:
                group['proxies'] = [n['name'] for n in nodes]
            if providers:
                group['use'] = list(providers)
            config['proxy-groups'] = [group]
        config['rules'] = ['MATCH,' + config['proxy-groups'][0]['name']]
    return config


def change(action, name=None, source=None):
    if name is not None and (not re.fullmatch(r'[\w .-]+', name) or name.strip('. ') == ''):
        raise ValueError('订阅名称请使用文字、数字、空格、点、下划线或短横线。')
    root = optional.clash_root()
    runtime = root / 'runtime'
    cache = runtime / 'cache/assets'
    if cache.resolve() != cache:
        raise ValueError('订阅缓存路径异常。')
    before = {}
    for path in (runtime / 'subscriptions.yaml', runtime / 'config.yaml', runtime / 'config.last.yaml',
                 runtime / 'build.env', runtime / 'runtime-events.env', runtime / 'sub-health.env',
                 root / '.env', *cache.glob('*.bin'), *cache.glob('*.meta')):
        if os.path.lexists(path):
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve() != path:
                raise ValueError('订阅状态文件异常，未覆盖。')
            before[path] = path.read_bytes()
        else:
            before[path] = None
    secret = secrets.token_urlsafe(32)
    try:
        print('START 正在用 Clash for Linux 编译订阅…', flush=True)
        raw = bridge(action, (name,) if name else (), source)
        try:
            config = runtime_config(json.loads(raw), secret)
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError('订阅编译失败，请检查节点、分组和规则。') from exc
        # 唯一真实密钥随内核配置发布，控制台请求时从该配置读取。
        proxy._write(runtime / 'config.yaml', json.dumps({**config, 'secret': ''}).encode())
        proxy._apply({'mode': 'mihomo'}, config)
    except proxy.AppliedWithWarning:
        raise
    except BaseException:
        for path in (*cache.glob('*.bin'), *cache.glob('*.meta')):
            before.setdefault(path, None)
        for path, old in before.items():
            if old is None:
                path.unlink(missing_ok=True)
            elif not path.is_file() or path.read_bytes() != old:
                proxy._write(path, old)
        raise
    print('OK 订阅已应用，代理 127.0.0.1:7890。')


def _reset_secret():
    if not proxy._agent_terminal():
        raise RuntimeError('请在 agent 前台终端直接更换密钥，不要使用管道或重定向。')
    path = managed.HOME / proxy.DATA / 'config.yaml'
    try:
        config, before = proxy._secret_config()
        old = config['secret']
        panel = proxy._is_panel(path.parent, config)
        expected_panel = proxy._config()[1]['mode'] != 'mihomo'
        if panel != expected_panel or json.dumps(config).encode() != before[0]:
            raise ValueError
        if not panel:
            # 只核对已发布的无密钥副本，不重新读取或编译订阅。
            snapshot = managed._read(optional.clash_root() / 'runtime/config.yaml')
            if (not snapshot or snapshot[0] != json.dumps({**config, 'secret': ''}).encode()
                    or runtime_config(config, old) != config):
                raise ValueError
        if not proxy._service_state()[0]:
            raise ValueError
        pid = proxy._main_pid()
        proxy._check_controller(pid)
        previous = proxy._live_settings(pid, old, panel)
        new = secrets.token_urlsafe(32)
        after = (json.dumps({**config, 'secret': new}).encode(), before[1])
        if not proxy._agent_terminal() or proxy._main_pid() != pid or new == old:
            raise ValueError
        managed._replace(path, before, after)
    except Exception:
        raise RuntimeError('无法更换密钥，请确认面板已运行、配置未变动且终端位于前台。') from None
    try:
        proxy._restart_with_settings(new, panel, previous)
        if proxy._secret_config()[1] != after or not proxy._agent_terminal():
            raise RuntimeError
    except (Exception, KeyboardInterrupt):
        try:
            managed._replace(path, after, before)
            proxy._restart_with_settings(old, panel, previous)
        except (Exception, KeyboardInterrupt):
            raise RuntimeError('换钥失败，回滚未完成，请检查 Mihomo 配置和用户服务。') from None
        raise RuntimeError('换钥失败，已恢复原密钥和服务。') from None
    print('Zashboard 密钥：' + new, flush=True)
    return 0


def command(args):
    if not args or args in (['-h'], ['--help'], ['help']):
        print(HELP)
        return 0
    if os.getuid() != 1000 or os.geteuid() != 1000 or Path.home() != managed.HOME:
        raise PermissionError('请以 agent 运行，不要使用 sudo。')
    os.umask(0o077)
    if not optional.mihomo_installed():
        raise RuntimeError('请先运行 just -g proxy setup → 3 离线安装。')
    if args == ['secret']:
        return proxy.main('secret')
    if args in (['ui'], ['status']):
        return subprocess.call(['/usr/local/bin/debian13-agent-help', '--services'])
    with managed._directory(managed.HOME / '.local/state/debian13-agent') as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args == ['secret', '--reset']:
            return _reset_secret()
        if args in (['ls'], ['sub', 'list']):
            print(bridge('list').decode(), end='')
            return 0
        if args[0] in ('select', 'mode'):
            if proxy._config()[1]['mode'] != 'mihomo' or proxy.main('ui-check'):
                raise RuntimeError('请先用 just -g proxy sub add 添加订阅并启动代理。')
            bridge(args[0], args[1:])
            return 0
        if args == ['off']:
            proxy._apply({'mode': 'none'}, None)
            print('已切换为无代理，面板已停用。')
        elif args == ['on']:
            change('build')
        elif args == ['sub', 'update']:
            change('update')
        elif args[0] == 'use' and len(args) == 2:
            change('use', args[1])
        elif args[0] == 'add' and len(args) <= 3:
            if args[1:] == ['--name']:
                raise ValueError(HELP)
            value = proxy.subscription_input() if len(args) == 1 or args[1] == '--name' else args[1]
            if not value:
                return 0
            change('add', args[2] if len(args) == 3 else 'default', proxy.subscription_source(value))
        else:
            raise ValueError(HELP)
        print('新终端使用所选代理。查看面板密钥：just -g passwd zashboard show')
    return 0


def main(args):
    try:
        return command(args)
    except (EOFError, KeyboardInterrupt):
        print('已中断。', file=sys.stderr)
    except BlockingIOError:
        print('另一个配置操作尚未结束。', file=sys.stderr)
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, subprocess.SubprocessError):
        print('操作未完成，请检查文件权限和用户服务。', file=sys.stderr)
    return 1
