"""仅供 scripts/preview.py 使用。用内存文件、模拟时钟和固定服务替身演练实例管理。"""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import importlib.util
import json
from pathlib import Path
import runpy
import subprocess
import sys
from types import SimpleNamespace


ASSETS = Path(__file__).resolve().parents[1] / 'assets'
APPS = ASSETS / 'apps'
_spec = importlib.util.spec_from_file_location('memory_report', ASSETS / 'setup/memory_report.py')
memory_report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(memory_report)


class MemoryConfig:
    """保留正式白名单、比较、确认与恢复流程；文件、Git、chezmoi 渲染不落盘。"""

    def __init__(self, managed):
        self.module = managed
        self.files = {}
        self.history = []
        self.latest = []
        self.initial = None
        managed._session = managed._directory = nullcontext
        managed._read = self.files.get
        managed._render = lambda name, data: data
        managed._apply = self.apply
        managed.snapshot = self.snapshot
        managed.snapshot_selected = self.snapshot_selected
        managed._git = self.git
        # 首次选择沿用正式出厂格式与筛选逻辑，其余文件只需可区分的虚拟内容。
        for name, source in managed.TARGETS.items():
            data = b'DEMO\n'
            if name == managed.PASEO:
                data = (APPS / 'paseo.json').read_bytes()
            elif name == managed.MAGPIE_PLUGINS:
                data = runpy.run_path(str(APPS / 'provision.py'))['magpie_defaults']()
            elif name == managed.PROXY:
                data = b'{"mode":"none"}\n'
            self.files[managed.SOURCE / source] = managed._desired(name, data, None)
            self.files[managed.HOME / name] = managed._desired(name, data, None)

    def apply(self, plan):
        for path, before, after in plan:
            if path not in self.files or self.files[path] != before:
                raise RuntimeError('模拟目标不在清单中或已经变化。')
        self.files.update({path: after for path, _, after in plan})

    def snapshot(self):
        if not self.history:
            self.history.append('DEMO-01')
            self.latest = [f'OFFICIAL-{i:02}' for i in range(1, 5)]
            m = self.module
            self.initial = {name: m._source(name)[0] for name in (m.PASEO, m.PROXY, m.MAGPIE_PLUGINS)}

    def snapshot_selected(self):
        if self.initial:
            m = self.module
            if any(m._selected(name, old, m._source(name)[0]) for name, old in self.initial.items()):
                self.history.append('DEMO-02')
            self.initial = None

    def git(self, root, *args):
        if root != self.module.SOURCE:
            raise RuntimeError('不支持该模拟 Git 目录。')
        if 'for-each-ref' in args:
            return b'refs/heads/stable\nrefs/heads/latest\n' if self.latest else b''
        if 'log' in args and 'refs/heads/latest' in args and self.latest:
            return ''.join(f'{row}\n' for row in reversed(self.latest)).encode()
        if 'log' not in args or ('refs/heads/stable' if self.latest else 'refs/heads/main') not in args:
            raise RuntimeError('不支持该模拟 Git 操作。')
        # 正式 history 只展示提交号和时间，不提供任意提交或回退。
        return ''.join(f'{row}  2000-01-01 00:00:0{i} +0000\n'
                       for i, row in reversed(list(enumerate(self.history)))).encode()

    def edit(self):
        for name in ('.zshrc', '.config/zsh/20.mise.sh', '.tmux.conf'):
            path = self.module.HOME / name
            self.files[path] = (b'DEMO changed\n', self.files[path][1])
        print('【模拟】已改动 .zshrc、20.mise.sh 和 .tmux.conf。用 just -g config diff 检查。')

    def scope(self):
        from preview_recipes import commands
        m = self.module
        print(f'本地 chezmoi：{m.SOURCE}，{len(m.TARGETS)} 项（来源 → 目标）')
        for name, source in m.TARGETS.items():
            line = f'  {source} → ~/{name}'
            print(line if commands.columns(line) <= 78 else f'  {source}\n    → ~/{name}')
        print('Paseo 仅保留非认证设置。不备份密码、密钥、订阅或登录态。')
        print('单项：just -g config restore 20.mise.sh；整组：just -g config restore zsh')
        print('全量恢复包括 .p10k.zsh。个人 99.local.sh 不受管，路径和代理提示见 just -g config。')
        print('OpenCode 配置、Magpie Library 和个人内存设置不在清单内。')
        print('只自动备份出厂配置和受管的首次选择。恢复用当前来源，不回退历史。')


class DemoMemory:
    """将本轮保存的意图与模拟用户管理器已应用的值分开。"""

    BOOT_MIB = {'boot6': 6144, 'boot8': 7680}

    def __init__(self, policy):
        self.policy = policy
        self.overrides = {}
        self.total_mib = self.BOOT_MIB['boot6']
        self.active = self.target()

    def target(self):
        return self.policy.resolve(self.overrides, self.total_mib * 1024)

    def run(self, action, args, *, owner):
        in_group = owner == DemoServices.INSTANCE
        if action == 'top':
            print('【模拟】组内服务 memory.current（从高到低）：')
            if in_group:
                print('  debian13-agent-opencode.service（共享 OpenCode）：420 MiB')
            print('  paseo.service：260 MiB\n  magpie-windows-web.service：140 MiB')
            return
        if action == 'pressure':
            print('【模拟】内存压力 PSI（最近 10 秒）：some 0.10%，full 0.00%。')
            print('【模拟】io.pressure（最近 10 秒）：some 0.05%，full 0.00%。')
            print('memory.events：high 0，oom 0。')
            return
        writing = action in ('high', 'swap', 'reset', 'auto')
        if action in self.BOOT_MIB or action == 'reload':
            self.total_mib = self.BOOT_MIB.get(action, self.total_mib)
            self.active = self.target()
            print('【模拟】用户管理器已重载。' if action == 'reload' else '【模拟】用户管理器已按新内存档启动，仅模拟内存设置。')
            high, swap = self.active
            print(f'【模拟】MemTotal {self.total_mib} MiB；当前：软阈值 {high}%，交换上限 {swap} MiB')
        elif writing:
            self.overrides = self.policy.update(self.overrides, action, args)
            print('START 【模拟】仅在本轮内存保存偏好。输入 :reload 模拟用户管理器重载。')
        elif action in ('status', 'limits'):
            print('【模拟】应用组内存快照。' if action == 'status' else '【模拟】仅显示本组限制，省略祖先委派树。')
            high, swap = self.active
            mib = memory_report.MIB
            memory_report.show_current(action, *self.target(), self.total_mib * 1024,
                                       soft=self.total_mib * mib * high // 100, swap=swap * mib,
                                       used=(820 if in_group else 400) * mib, swap_used=0, hard='max')
        else:
            raise ValueError('不支持该内存操作。')
        if owner == DemoServices.EXTERNAL:
            print('外部共享 OpenCode 不在组内，不接管。')
        if writing:
            self.policy.show_saved(self.overrides, self.total_mib * 1024, 0, simulated=True)
        else:
            self.policy.show_target(self.overrides, self.total_mib * 1024, 0)


class DemoServices:
    """直接调用共享助手；用模拟发现结果和启动请求替换 Node、服务管理器和等待。"""

    INSTANCE = '实例用户单元'
    EXTERNAL = '其他终端（只借用）'

    def __init__(self, shared, fail=False):
        self.shared = shared
        self.owner = None
        self.fault = 'fail' if fail else None
        self.provider = None
        self.clock = 0
        self.connection = None
        self.peer = False
        self.extra = False
        shared.os = SimpleNamespace(getuid=lambda: 1000, geteuid=lambda: 1000, environ={})
        shared.Path = SimpleNamespace(home=lambda: shared.HOME)
        shared.INITIALIZED = SimpleNamespace(is_file=lambda: True)
        shared.time = SimpleNamespace(monotonic=lambda: self.clock, sleep=self.advance)
        # 整体替换启动路径，模拟时不打开真实用户锁、不探测端口、不生成配置。
        shared.start_missing = self.start_missing
        shared.subprocess = SimpleNamespace(run=self.run, TimeoutExpired=subprocess.TimeoutExpired,
                                            DEVNULL=subprocess.DEVNULL)

    def start_missing(self):
        print(f'START 请求启动 {self.shared.UNIT} 并等待就绪')
        if self.fault == 'fail':
            return 'failed'
        self.owner = self.INSTANCE
        return 'started'

    def advance(self, seconds):
        self.clock += seconds

    def run(self, args, **kwargs):
        s = self.shared
        if args == [s.NODE, '--input-type=module', '--eval', s.DISCOVER]:
            code = 4 if self.fault == 'slow' else 0 if self.owner else 3
        else:
            raise RuntimeError('已阻止未适配的服务操作。')
        return subprocess.CompletedProcess(args, code)

    def discover(self, mode):
        with redirect_stderr(sys.stdout):
            result = self.shared.main([mode])
        if not result:
            print(f'【模拟】共享服务归属：{self.owner}。')
        return result == 0

    def restart(self):
        # 预检在服务后台运行；只有显式查询才展示发现过程。
        with redirect_stdout(None), redirect_stderr(None):
            ready = self.shared.main(['ready']) == 0
        self.provider = '共享服务' if ready else '自管进程（预检失败）'

    def status(self):
        state = {'slow': '端点超时', 'fail': '启动失败'}.get(self.fault, self.owner or '未发现')
        print(f'【模拟】OpenCode：{state}；Paseo 缓存选择：{self.provider or "尚未选择"}。')

    def scene(self, name):
        if name == ':recover':
            self.fault = None
            print('【模拟】已解除故障。用 just -g service opencode ready 检查。')
        else:
            self.owner = self.EXTERNAL if name in (':external', ':slow') else None
            self.fault = {':fail': 'fail', ':slow': 'slow'}.get(name)
            self.connection, self.peer, self.extra = None, False, False
            print('【模拟】已替换共享端点场景，未停止进程。')
        print('用 just -g service paseo restart 演练重新选择。')
        self.status()

    def unit_status(self, units, panel):
        states = {'paseo.service': True, 'magpie-windows-web.service': True,
                  'debian13-agent-proxy.service': True, 'mihomo.service': panel,
                  self.shared.UNIT: self.owner == self.INSTANCE}
        for unit in units:
            key = unit if unit.endswith('.service') else unit + '.service'
            if key not in states:
                print('【模拟】仅提供以下用户单元：', '、'.join(states))
                continue
            print(key, 'active' if states[key] else 'inactive')
        self.status()

    def mcp_list(self):
        if self.fault or not self.owner:
            print('【模拟】无法确认 MCP 连接。请用 just -g service opencode status 检查。')
            return
        print('【模拟项目 ~/demo】magpie：已连接（不代表上游授权或网络可用）')
        if self.extra:
            print('demo-local：' + (self.connection or '已关闭') + ('，同目录另有会话使用' if self.peer else ''))

    def mcp_menu(self):
        if self.fault or not self.owner:
            self.mcp_list()
            return
        print('【场景】OpenCode /mcps。假设已另装并授权 demo-local，镜像不自带。')
        self.extra = True
        while True:
            self.mcp_list()
            choice = input('1 按需连接/借用  2 模拟其他会话接入  3 模拟其他会话离开  4 尝试断开  0 返回：').strip()
            if choice.lower() in ('', '0', 'q'):
                return
            if choice == '1':
                if self.connection:
                    print('复用现有连接，归属不变。')
                else:
                    self.connection = '本次新建'
            elif choice == '2':
                self.connection = self.connection or '外部连接（只借用）'
                self.peer = True
            elif choice == '3':
                self.peer = False
            elif choice == '4':
                if self.peer or self.connection != '本次新建':
                    print('不执行断开：并非本次独占，或没有本次创建的连接。')
                else:
                    self.connection = None
                    print('已断开本次新建的连接，保留 Magpie 和共享服务。')
            else:
                print('请输入 0 到 4。')
