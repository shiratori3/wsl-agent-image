"""为交互终端和用户服务独立计算代理，不保存运行时环境。"""

import argparse
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

CONFIG = '.config/debian13-agent/proxy.json'
PENDING_OFF = '.local/state/debian13-agent/proxy-off.pending'
DATA = '.local/share/debian13-agent/mihomo'
PROXIES = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy')
BYPASS = ('NO_PROXY', 'no_proxy')
SHELL_PROXY = 'DEBIAN13_AGENT_SHELL_PROXY'
APPS = ('paseo.service', 'magpie-windows-web.service')
REFRESH = 'debian13-agent-proxy.service'
CORE = 'mihomo.service'
LOCAL = '127.0.0.1'
MODE_LABELS = {'none': '无代理', 'windows': 'Windows NAT', 'mihomo': 'Mihomo'}


def _config():
    try:
        raw = (Path.home() / CONFIG).read_bytes()
    except FileNotFoundError:
        raw = b'{"mode":"none"}\n'
    config = json.loads(raw)
    if (not isinstance(config, dict) or set(config) - {'mode', 'port'}
            or config.get('mode') not in ('none', 'windows', 'mihomo')):
        raise ValueError('代理配置只接受模式和端口')
    port = config.get('port', 7890)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('端口范围为 1–65535')
    return raw, config


def _gateway():
    result = subprocess.run(['ip', '-j', '-4', 'route', 'show', 'default'],
                            capture_output=True, check=True, timeout=3)
    routes = [r for r in json.loads(result.stdout) if r.get('gateway')]
    if not routes:
        raise ValueError('没有 IPv4 默认网关，请检查 WSL NAT 网络')
    route = min(routes, key=lambda r: r.get('metric', 0))
    return str(ipaddress.IPv4Address(route['gateway']))


def _main_pid():
    result = _ctl('show', '-p', 'MainPID', '--value', CORE, capture_output=True, timeout=3)
    pid = int(result.stdout)
    if pid <= 0:
        raise ConnectionError('用户 Mihomo 服务未运行')
    return pid


def _endpoint(config):
    if config['mode'] == 'none':
        return None
    port = config.get('port', 7890) if config['mode'] == 'windows' else 7890
    host = LOCAL if config['mode'] == 'mihomo' else _gateway()
    with socket.create_connection((host, port), timeout=1) as sock:
        if config['mode'] == 'mihomo':
            if not _owned_connection(sock, _main_pid()):
                raise ConnectionError('mixed 端口不属于用户 Mihomo 服务')
    return f'http://{host}:{port}'


def _environment(expected=None, env=None):
    if env is None:
        env = os.environ
    if any(name in env for name in PROXIES):
        return {}
    config = _config()[1]
    if expected is not None and config['mode'] != expected:
        return {}
    url = _endpoint(config)
    if not url:
        return {}
    values = dict.fromkeys(PROXIES, url)
    if not any(name in env for name in BYPASS):
        values.update(dict.fromkeys(BYPASS, 'localhost,127.0.0.1,::1'))
    return values


def download_environment():
    # 向导可能来自切换前的终端。只丢弃镜像曾注入且未被用户修改的值。
    env = os.environ.copy()
    generated = env.pop(SHELL_PROXY, '')
    if generated:
        for name in PROXIES:
            if env.get(name) == generated:
                del env[name]
    env.update(_environment(env=env))
    return env


def _write(path, data):
    file = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(file.name)
    try:
        with file:
            file.write(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def refresh():
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}')
    target = runtime / 'debian13-agent-proxy.env'
    try:
        values = _environment()
        _write(target, ''.join(f'{key}={value}\n' for key, value in values.items()).encode())
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def status():
    config = _config()[1]
    print('代理模式：' + MODE_LABELS[config['mode']])
    if any(key in os.environ for key in PROXIES):
        print('当前终端已有代理变量（含空值），优先保留；服务使用用户管理器环境。')
    try:
        url = _endpoint(config)
    except (OSError, ValueError, subprocess.SubprocessError):
        print('无法确认代理端口可达，请检查默认路由、端口和服务。')
    else:
        if url:
            print('TCP 可达：' + url)
    if config['mode'] == 'mihomo' or _core_state(Path.home() / DATA) == 'panel':
        if main('ui-check') == 0:
            print('Zashboard：http://127.0.0.1:9090/ui/\n查看密钥：just -g passwd zashboard show')
        else:
            print('Zashboard 未就绪，请检查 just -g service status mihomo.service。')


def _ctl(*args, **options):
    # 首次改密前打开的终端没有用户总线环境；与初始化入口使用同一个 agent 管理器。
    env = {'HOME': '/home/agent', 'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C',
           'XDG_RUNTIME_DIR': '/run/user/1000', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/run/user/1000/bus'}
    return subprocess.run(['/usr/bin/systemctl', '--user', *args], check=True, env=env, **options)


def _owned_connection(sock, pid):
    # 只认已连接的服务端套接字，不能仅凭曾经监听过 9090 就把 secret 发给当前对端。
    client = f'0100007F:{sock.getsockname()[1]:04X}'
    server = f'0100007F:{sock.getpeername()[1]:04X}'
    process = Path('/proc') / str(pid)
    # TCP 握手可能早于内核进程 accept，此时服务端 inode 仍为零。
    deadline = time.monotonic() + .3
    while True:
        with (process / 'net/tcp').open() as table:
            inode = next((row[9] for row in map(str.split, table)
                          if row[1:4] == [server, client, '01']), None)
        if inode is None:
            return False
        if inode != '0':
            break
        if time.monotonic() >= deadline:
            return False
        time.sleep(.01)
    for fd in (process / 'fd').iterdir():
        try:
            if os.readlink(fd) == f'socket:[{inode}]':
                return True
        except FileNotFoundError:
            continue
    return False


def _controller_request(args):
    # 仅兼容固定版上游的查询、切换节点和修改模式；不接收外部认证头。
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument('-fsSL', '-sS', action='store_true')
    parser.add_argument('--connect-timeout', '--max-time', type=float)
    parser.add_argument('-X', choices=('GET', 'PUT', 'PATCH'), required=True)
    parser.add_argument('--data')
    parser.add_argument('-o')
    parser.add_argument('-w', choices=('%{http_code}',))
    parser.add_argument('url')
    request = parser.parse_args(args)
    base = 'http://127.0.0.1:9090'
    path = request.url.removeprefix(base)
    if not request.url.startswith(base):
        return 2
    if request.X == 'GET':
        if path not in ('/version', '/configs', '/proxies') and not path.startswith('/proxies/'):
            return 2
        if request.data or request.o or request.w:
            return 2
    elif request.X == 'PATCH':
        if path != '/configs' or request.o or request.w:
            return 2
    elif not path.startswith('/proxies/') or not request.o or not request.w:
        return 2
    conn = http.client.HTTPConnection(LOCAL, 9090, timeout=3)
    try:
        conn.connect()
        if not _owned_connection(conn.sock, _main_pid()):
            return 1
        headers = {'Authorization': 'Bearer ' + _read_secret(), 'Content-Type': 'application/json'}
        conn.request(request.X, path, request.data.encode() if request.data else None, headers)
        response = conn.getresponse()
        if request.w:
            # 上游只需状态码。不要把响应写入命令行指定的文件。
            print(response.status)
        elif 200 <= response.status < 300:
            sys.stdout.write(response.read().decode())
        else:
            return 1
        return 0
    finally:
        conn.close()


def _check_controller(pid, secret=None, names=(), providers=()):
    # 面板探测无须凭据；代理模式另查实际加载的节点。
    conn = http.client.HTTPConnection(LOCAL, 9090, timeout=1)
    try:
        conn.connect()
        if not _owned_connection(conn.sock, pid):
            raise ConnectionError('无法核实控制端口归属')
        if secret is None:
            conn.request('GET', '/ui/')
            if conn.getresponse().status != 200:
                raise ConnectionError('Zashboard 页面未就绪')
            return
        provider_only = not names and providers
        conn.request('GET', '/providers/proxies' if provider_only else '/proxies',
                     headers={'Authorization': 'Bearer ' + secret})
        response = conn.getresponse()
        if response.status != 200:
            raise ConnectionError('Mihomo 控制接口未就绪')
        result = json.load(response)
        if provider_only:
            loaded = result.get('providers') if isinstance(result, dict) else None
            if not isinstance(loaded, dict) or not any(
                    isinstance(loaded.get(key), dict) and loaded[key].get('proxies') for key in providers):
                raise ConnectionError('Mihomo 节点提供者尚未就绪')
            return
        nodes = result.get('proxies') if isinstance(result, dict) else None
        if not isinstance(nodes, dict) or not nodes or (names and not nodes.keys() & names):
            raise ConnectionError('Mihomo 未加载本地节点，请检查订阅 YAML')
    finally:
        conn.close()


def _live_request(pid, secret, path, method='GET', data=None):
    # 换钥前后每个请求都使用独立、已核实归属的连接，不把凭据交给重定向或外部进程。
    conn = http.client.HTTPConnection(LOCAL, 9090, timeout=3)
    try:
        conn.connect()
        if not _owned_connection(conn.sock, pid):
            raise ConnectionError('控制端口归属异常')
        headers = {'Authorization': 'Bearer ' + secret, 'Content-Type': 'application/json'}
        conn.request(method, path, json.dumps(data).encode() if data else None, headers)
        response = conn.getresponse()
        if method == 'GET' and response.status == 200:
            return json.load(response)
        if method == 'GET' or response.status not in (200, 204):
            raise ConnectionError('控制接口验证失败')
    finally:
        conn.close()


def _live_settings(pid, secret, panel):
    if not panel:
        with socket.create_connection((LOCAL, 7890), timeout=1) as mixed:
            if not _owned_connection(mixed, pid):
                raise ConnectionError('代理端口归属异常')
    settings = _live_request(pid, secret, '/configs')
    mode = settings['mode'].lower()
    if mode not in ('rule', 'global', 'direct') or settings['mixed-port'] != (0 if panel else 7890):
        raise ValueError('运行模式与配置不符')
    # 自动测速等策略由内核决定，只恢复用户手动选择的节点。
    nodes = _live_request(pid, secret, '/proxies')['proxies']
    selected = {name: node['now'] for name, node in nodes.items()
                if node.get('type') == 'Selector' and node.get('now')}
    return mode, selected


def _restart_with_settings(secret, panel, previous):
    _ctl('restart', CORE, capture_output=True)
    pid = _main_pid()
    _check_controller(pid)
    mode, selected = _live_settings(pid, secret, panel)
    old_mode, old_selected = previous
    if mode != old_mode:
        _live_request(pid, secret, '/configs', 'PATCH', {'mode': old_mode})
    for name, node in old_selected.items():
        if selected.get(name) != node:
            _live_request(pid, secret, '/proxies/' + quote(name, safe=''), 'PUT', {'name': node})
    if (mode, selected) != previous and _live_settings(pid, secret, panel) != previous:
        raise RuntimeError('无法恢复原路由模式或节点选择')


def _panel_config(directory, secret):
    return {
        'allow-lan': False, 'bind-address': LOCAL,
        'external-controller': '127.0.0.1:9090', 'secret': secret,
        'external-controller-cors': {'allow-origins': ['http://127.0.0.1:9090']},
        'external-ui': str(directory.parent / 'zashboard'), 'tun': {'enable': False},
    }


def _is_panel(directory, config):
    # 只自动启动本工具生成的纯面板，不推测其他配置是否会开启流量入口。
    secret = config.get('secret') if isinstance(config, dict) else None
    return isinstance(secret, str) and bool(secret) and config == _panel_config(directory, secret)


def _core_state(directory):
    path = directory / 'config.yaml'
    subscription = directory / 'subscription.yaml'
    if directory.is_symlink() or path.is_symlink():
        return 'standby'
    if not path.exists():
        return 'standby' if subscription.exists() or subscription.is_symlink() else 'pending'
    if path.is_file():
        try:
            if _is_panel(directory, json.loads(path.read_bytes())):
                return 'panel'
        except ValueError:
            pass
    return 'standby'


def _prepare_core(directory, subscription=None):
    if subscription is None:
        config = _panel_config(directory, secrets.token_urlsafe(32))
    else:
        config = subscription
    for port in ((9090,) if subscription is None else (7890, 9090)):
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((LOCAL, port))
    _write(directory / 'config.yaml', json.dumps(config).encode())


def _ensure_panel():
    import optional
    if _config()[1]['mode'] == 'mihomo':
        return 'mihomo'
    if not optional.mihomo_installed():
        return 'not-installed'
    directory = Path.home() / DATA
    state = _core_state(directory)
    if state == 'standby':
        return state
    if state == 'pending':
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        _prepare_core(directory)
    # enable --now 对已运行的服务不执行重启，冷启动由 ExecStartPost 验证。
    _ctl('enable', '--now', CORE)
    _check_controller(_main_pid())
    return 'panel'


def _ready():
    # 由 ExecStartPost 检查，纯面板不应有 mixed 监听或节点。
    pid = int(os.environ.get('MAINPID', '0'))
    if pid <= 0:
        raise ValueError('缺少 Mihomo 主进程')
    directory = Path.home() / DATA
    config = json.loads((directory / 'config.yaml').read_bytes())
    panel = _is_panel(directory, config)
    if not isinstance(config, dict) or not isinstance(config.get('secret'), str) or not config['secret']:
        raise ValueError('缺少 Mihomo 控制密钥')
    deadline = time.monotonic() + 8
    while True:
        try:
            _check_controller(pid)
            if panel:
                return
            with socket.create_connection((LOCAL, 7890), timeout=1) as mixed:
                if not _owned_connection(mixed, pid):
                    raise ConnectionError('无法核实 mixed 端口归属')
            names = {node['name'] for node in config.get('proxies', [])}
            _check_controller(pid, config['secret'], names, config.get('proxy-providers'))
            return
        except (OSError, http.client.HTTPException):
            if time.monotonic() >= deadline:
                raise RuntimeError('Mihomo 未就绪，请检查面板、端口及已配置的本地订阅') from None
            time.sleep(.2)


def _attempt(errors, label, action, *args, **kwargs):
    try:
        action(*args, **kwargs)
    except (Exception, KeyboardInterrupt):
        errors.append(label)


def _stop_core(errors):
    _attempt(errors, '停止 Mihomo', _ctl, 'stop', CORE)
    _attempt(errors, '禁用 Mihomo', _ctl, 'disable', CORE)


class AppliedWithWarning(RuntimeError):
    """新代理已提交，后续服务刷新失败时不能仅回滚订阅。"""


def _service_state():
    result = _ctl('show', '-p', 'ActiveState', '-p', 'UnitFileState', CORE,
                  capture_output=True, timeout=3)
    values = dict(line.split('=', 1) for line in result.stdout.decode().splitlines() if '=' in line)
    if not {'ActiveState', 'UnitFileState'} <= values.keys():
        raise RuntimeError('无法确认 Mihomo 运行和自启状态。')
    return values['ActiveState'] in ('active', 'activating', 'reloading'), values['UnitFileState'] == 'enabled'


def _has_core_config():
    return (Path.home() / DATA / 'config.yaml').exists()


def switch_notice():
    """正式切换与离线预览共用；仅在代理配置变化后展示。"""
    return ('已运行的共享 OpenCode 不随 Paseo 重启，可能仍用旧代理。如需刷新：\n'
            '先协调会话并保存工作，再只重启本实例。复查：just -g service opencode status')


def _apply(config, source):
    import managed
    old, previous = _config()
    directory = Path.home() / DATA
    backups = {}
    if source:
        restore_core, restore_enabled = _service_state()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / 'config.yaml'
        backups[path] = path.read_bytes() if path.exists() else None
    elif config['mode'] == 'windows':
        _endpoint(config)

    # 两个入口都持有状态目录锁。先记录切换意图，避免提交后中断或磁盘写满时丢失重试入口。
    pending = Path.home() / PENDING_OFF
    retry = pending.exists()
    mark = previous['mode'] == 'windows' and config['mode'] == 'none' and not retry
    if mark:
        pending.touch(mode=0o600, exist_ok=False)
    reload_env = retry or 'windows' in (previous['mode'], config['mode'])
    changed = starting = False
    try:
        if source:
            if restore_core:
                _ctl('stop', CORE)
            _prepare_core(directory, source)
            starting = True
            _ctl('enable', '--now', CORE)
        managed.write_config(CONFIG, (json.dumps(config, separators=(',', ':')) + '\n').encode())
        changed = True
        # 通过管理器运行，不把调用终端的代理值写进服务环境。
        if reload_env:
            _ctl('daemon-reload')
        _ctl('restart', REFRESH)
    except BaseException as failure:
        errors = []
        if changed:
            _attempt(errors, '恢复代理模式', managed.write_config, CONFIG, old)
        if source:
            if starting:
                _stop_core(errors)
            for path, data in backups.items():
                if data is None:
                    _attempt(errors, f'移除 {path.name}', path.unlink, missing_ok=True)
                else:
                    _attempt(errors, f'恢复 {path.name}', _write, path, data)
            if restore_enabled and starting:
                _attempt(errors, '恢复 Mihomo 自启', _ctl, 'enable', CORE)
            if restore_core:
                _attempt(errors, '恢复 Mihomo 运行', _ctl, 'restart', CORE)
        if changed:
            if reload_env:
                _attempt(errors, '恢复管理器环境', _ctl, 'daemon-reload')
            _attempt(errors, '恢复服务环境', _ctl, 'restart', REFRESH)
        if mark and not errors:
            _attempt(errors, '清理代理重试标记', pending.unlink)
        if errors:
            raise RuntimeError('代理切换失败，回滚未完成：' + '、'.join(errors)) from failure
        raise

    errors = []
    _attempt(errors, '重启运行中的 Paseo 和 Magpie', _ctl, 'try-restart', *APPS)
    # 已提交新模式后仍可通过再次应用重试上次未完成的停用。
    if not source and (previous['mode'] == 'mihomo' or _has_core_config()):
        _stop_core(errors)
    if (mark or retry) and not errors:
        _attempt(errors, '清理代理重试标记', pending.unlink)
    if previous != config:
        print(switch_notice())
    if errors:
        hint = '请检查后运行 just -g proxy setup → 1 并确认重试。' if config['mode'] == 'none' else '请检查后重新应用。'
        raise AppliedWithWarning('代理已保存，以下步骤未完成：' + '、'.join(errors) + '。' + hint)


def local_path(value):
    value = value.strip().strip('"')
    if re.match(r'^[A-Za-z]:[\\/]', value):
        value = subprocess.check_output(['/usr/bin/wslpath', '-u', value], text=True).rstrip('\n')
    return Path(value).expanduser()


def _node_help():
    print('添加订阅：just -g proxy sub add')
    print(r'  输入订阅链接或 Clash/Mihomo 文件路径，如 ~/nodes.yaml 或 D:\nodes.yaml。')
    print('更新：just -g proxy sub update\n列表：just -g proxy sub list\n切换：just -g proxy sub use 名称')
    print('向导：just -g proxy setup → 3\n改用 Windows 代理：just -g proxy setup → 2')


def _skip_nodes(state):
    if state == 'mihomo':
        print('已跳过订阅配置，保留现有节点。代理设置未更改。')
    elif state == 'panel':
        print('已跳过订阅配置。仅启动本机面板，保留当前代理。')
    else:
        print('已跳过订阅配置。保留已有配置和当前代理。')
    return 'installed'


def _windows_proxy():
    print('请在 Windows 代理软件中允许局域网连接，填入 HTTP 或 mixed 端口。')
    while True:
        value = input('Windows 代理端口 [7890]，Q 取消：').strip()
        if value.lower() == 'q':
            return
        value = value or '7890'
        try:
            port = int(value) if value.isdecimal() else 0
        except ValueError:
            port = 0
        if 1 <= port <= 65535:
            return {'mode': 'windows', 'port': port}
        print('端口必须是 1–65535 的整数，请重新输入。')


def _choose_proxy():
    while True:
        choice = input('  0  保留当前代理（不确定时选此项）\n'
                       '  1  无代理（不再自动设置代理，停用面板，保留手动设置）\n'
                       '  2  Windows NAT（使用 Windows 上的代理）\n'
                       '  3  离线安装 Clash for Linux（Mihomo + Zashboard）\n'
                       '     在本实例管理订阅，启用前另行确认。\n'
                       '请选择 [回车保留当前代理]：').strip().lower()
        if choice in ('', '0', 'q'):
            return
        if choice == '1':
            return {'mode': 'none'}
        if choice == '2':
            return _windows_proxy()
        if choice == '3':
            return {'mode': 'mihomo'}
        print('请输入 0 到 3，或回车保留当前代理。')


def configure():
    current = _config()[1]['mode']
    print('当前代理模式：' + MODE_LABELS[current])
    config = _choose_proxy()
    if config is None:
        return
    # 即使代理模式为 none，也可能仍需关闭独立面板或重试上次未完成的停用。
    if config['mode'] == current == 'none':
        if (Path.home() / PENDING_OFF).exists():
            print('上次切换至无代理未完成，确认后将重试。')
        elif not _has_core_config():
            print('已选择无代理。')
            return False
    source = None
    if config['mode'] == 'mihomo':
        import optional
        optional.install('mihomo', preserve_existing=current == 'mihomo')
        try:
            state = _ensure_panel()
        except Exception:
            print('Mihomo + Zashboard 已保留。请检查本机 9090 端口及用户服务后重试。')
            _node_help()
            raise
        if state == 'panel':
            print('Zashboard 仅供本机访问。回车只开面板，不切换代理。')
        elif state == 'standby':
            print('检测到已有配置，未自动启动或覆盖。')
        elif state == 'not-installed':
            raise RuntimeError('Mihomo 或 Zashboard 安装不完整，请检查后重试。')
        print('仅使用可信订阅。链接可能含密钥，请勿转发。')
        value = subscription_input()
        if not value:
            return _skip_nodes(state)
        try:
            source = subscription_source(value)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            _skip_nodes(state)
            _node_help()
            raise
        print('确认后使用 default 订阅。仅监听本机，不启用 TUN。')
    mode = {'none': '无代理', 'windows': f"Windows NAT（端口 {config.get('port')}）", 'mihomo': 'Mihomo'}[config['mode']]
    core = '将启动或重启 Mihomo。' if source else '如已配置 Mihomo，将停用它和面板。'
    scope = '也影响随后启动的用户服务。' if config['mode'] == 'windows' else '不设置全局代理。'
    print(f'将切换至：{mode}。{core}')
    print(f'{scope}运行中的 Paseo 和 Magpie 将重启，请先保存工作。')
    if input('确认应用？[y/N]：').strip().lower() != 'y':
        return _skip_nodes(state) if source else None
    try:
        if source:
            import clash_runtime
            clash_runtime.change('add', 'default', source)
        else:
            _apply(config, None)
    except Exception:
        if source:
            print('Mihomo + Zashboard 已保留。请检查代理状态后重试。')
            _node_help()
        raise
    print('代理已切换。')
    return True


def subscription_input():
    return input('订阅链接或本地 YAML 路径（回车跳过配置）：').strip()


def subscription_source(value):
    if re.match(r'^https?://', value, re.I):
        scheme, address = value.split(':', 1)
        return scheme.lower() + ':' + address
    path = local_path(value.removeprefix('file://'))
    if not path.is_file():
        raise ValueError('请指定本地订阅文件或 HTTP(S) 订阅链接')
    return 'file://' + str(path.resolve())


def _summary():
    # 仅供帮助页区分安装与启用。代理环境生成器仍只使用实际配置的模式。
    current = _config()[1]['mode']
    if current == 'mihomo':
        return current
    import optional
    if not optional.mihomo_installed():
        return current
    return _core_state(Path.home() / DATA)


def _agent_terminal():
    if os.getuid() != 1000 or os.geteuid() != 1000:
        return False
    try:
        group = os.getpgrp()
        return (all(os.isatty(fd) and os.tcgetpgrp(fd) == group for fd in range(3))
                and len({os.fstat(fd).st_rdev for fd in range(3)}) == 1)
    except OSError:
        return False


def _secret_config():
    import managed
    directory = managed.HOME / DATA
    with managed._directory(directory) as parent:
        fd = os.open('config.yaml', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY,
                     dir_fd=parent)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 1000 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600) or not info.st_size):
            raise ValueError
        raw = os.read(fd, info.st_size + 1)
        if len(raw) != info.st_size:
            raise ValueError
    finally:
        os.close(fd)
    config = json.loads(raw)
    secret = config.get('secret') if isinstance(config, dict) else None
    # token_urlsafe(32) 的末字符只含四位有效数据，不允许控制符或其他格式。
    if (not isinstance(secret, str) or not re.fullmatch(r'[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]', secret)
            or any(config.get(k) != v for k, v in _panel_config(directory, secret).items())):
        raise ValueError
    return config, (raw, stat.S_IMODE(info.st_mode))


def _read_secret():
    return _secret_config()[0]['secret']


def _show_secret():
    if _agent_terminal():
        try:
            secret = _read_secret()
        except (OSError, ValueError, RecursionError):
            print('未找到有效的 Zashboard 配置，请检查安装和配置文件权限。', file=sys.stderr)
            return 1
        if _agent_terminal():
            print('Zashboard 密钥：' + secret, flush=True)
            return 0
    print('请在 agent 前台终端直接查看密钥，不要使用管道或重定向。', file=sys.stderr)
    return 1


def main(command, expected=None):
    if expected is not None and (command != 'shell' or expected not in ('windows', 'mihomo')):
        return 2
    try:
        if command == 'secret':
            return _show_secret()
        if command == 'mode':
            print(_config()[1]['mode'])
        elif command == 'summary':
            print(_summary())
        elif command == 'ui-check':
            _check_controller(_main_pid())
        elif command == 'generator':
            for key, value in _environment('windows').items():
                print(f'{key}={value}')
        elif command == 'shell':
            values = _environment(expected)
            if values:
                values[SHELL_PROXY] = values['HTTP_PROXY']
            for key, value in values.items():
                print(f'export {key}={shlex.quote(value)}')
        elif command == 'refresh':
            refresh()
        elif command == 'ready':
            _ready()
        else:
            return 2
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, http.client.HTTPException):
        if command == 'ui-check':
            return 1
        print('代理不可用，未注入代理环境。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    if sys.argv[1:2] in (['summary'], ['secret'], ['controller']):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    if sys.argv[1:2] == ['controller']:
        try:
            sys.exit(_controller_request(sys.argv[2:]))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, http.client.HTTPException):
            sys.exit(1)
    sys.exit(main(*sys.argv[1:]) if len(sys.argv) in (2, 3) else 2)
