"""隔离 HOME 下验证桥接协议；指定 CLASH_TEST_ASSETS 可加载锁定的上游与 yq。"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


PROJECT = Path(__file__).resolve().parents[1]
BRIDGE = PROJECT / 'assets/setup/clash-bridge.sh'
ASSETS = os.environ.get('CLASH_TEST_ASSETS')


class BridgeTests(unittest.TestCase):
    def setUp(self):
        tmp = PROJECT / '.tmp'
        tmp.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=tmp)
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.bridge = self.home / BRIDGE.name
        self.bridge.write_bytes(BRIDGE.read_bytes())
        self.root = self.home / '.local/share/debian13-agent/clash-for-linux'
        self.runtime = self.root / 'runtime'
        self.bin = self.runtime / 'bin'
        self.bin.mkdir(parents=True)
        self.core = self.root / 'scripts/core'
        self.core.mkdir(parents=True)
        self.env = dict(HOME=str(self.home), TMPDIR=str(self.home), PATH=f'{self.bin}:/usr/bin:/bin',
                        LANG='C.UTF-8', CLASH_CONTROLLER_SECRET='private-controller-test')
        for name in ['systemctl', 'curl', 'wget', 'mihomo', 'ss', '../subconverter/subconverter']:
            self.stub(name, 'touch "$HOME/forbidden"; exit 99')

    def stub(self, name, body):
        file = self.bin / name
        file.parent.mkdir(exist_ok=True)
        file.write_text('#!/bin/bash\nset -eu\n' + body + '\n')
        file.chmod(0o700)

    def invoke(self, *args, stdin='', success=True):
        result = subprocess.run(['/bin/bash', self.bridge, *args], input=stdin, text=True,
                                env=self.env, cwd=self.home, capture_output=True, timeout=30)
        self.assertNotIn(self.env['CLASH_CONTROLLER_SECRET'], result.stdout + result.stderr)
        self.assertNotIn('private-url', result.stdout + result.stderr)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertFalse((self.home / 'forbidden').exists())
        self.assertFalse((self.home / '.zshrc').exists())
        self.assertFalse(list(self.runtime.glob('.bridge.*')))
        return result.stdout

    def test_dispatch(self):
        (self.core / 'clashctl.sh').write_text('''
[[ "$1" == help && "$#" == 1 ]] || touch "$HOME/forbidden"
init_project_context() { :; }
load_env_if_exists() { :; }
detect_install_scope() { [[ "$1" == user ]]; }
cmd_mode() { echo "mode:$*"; }
cmd_select() { echo "select:$*"; }
proxy_select_interactive_guarded() { echo "group:$1"; }
''')
        self.assertEqual(self.invoke('mode', 'rule'), 'mode:rule\n')
        self.assertEqual(self.invoke('select', '组 名'), 'group:组 名\n')
        self.assertEqual(self.invoke('select', '组', '节点'), 'select:组 节点\n')
        self.invoke('on', success=False)

    def load_upstream(self):
        lock = json.loads((PROJECT / 'components.lock.json').read_text())['clash_assets']
        for name in ['clash-for-linux.tar.gz', 'yq_linux_amd64.tar.gz']:
            file = Path(ASSETS) / name
            self.assertEqual(hashlib.sha256(file.read_bytes()).hexdigest(), lock[name]['sha256'])
            with tarfile.open(file) as archive:
                for member in archive:
                    if not member.isfile():
                        continue
                    rel = member.name.split('/', 1)[-1]
                    if rel == 'yq_linux_amd64':
                        dest = self.bin / 'yq'
                    elif rel.startswith(('scripts/core/', 'scripts/init/', 'config/')) or rel == '.env':
                        dest = self.root / rel
                    else:
                        continue
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(archive.extractfile(member).read())
        (self.bin / 'yq').chmod(0o700)

    @unittest.skipUnless(ASSETS, '未指定离线上游附件目录')
    def test_local(self):
        self.load_upstream()
        env = (self.root / '.env').read_bytes()
        self.assertEqual(self.invoke('list'), '')
        file = self.home / '本地 订阅 private-url.yaml'
        file.write_text('proxies: []\nrules: [MATCH]\nallow-lan: true\ntun: {enable: true}\n')
        config = json.loads(self.invoke('add', '工作 A.1', stdin=f'file://{file}\n'))
        self.assertEqual(config['mixed-port'], 7890)
        self.assertEqual(config['external-controller'], '127.0.0.1:9090')
        self.assertEqual(config['dns']['listen'], '127.0.0.1:1053')
        self.assertFalse(config['allow-lan'] or config['tun']['enable'])
        self.assertNotIn('external-ui-url', config)
        self.assertEqual(self.invoke('list'), '* 工作 A.1\n')
        self.assertEqual(json.loads(self.invoke('build')), config)
        other = self.home / '备用.yaml'
        other.write_text('proxies: [{name: second, type: direct}]\n')
        self.assertEqual(json.loads(self.invoke('add', '备用', stdin=f'file://{other}\n'))['proxies'][0]['name'], 'second')
        self.assertIn('* 备用\n', self.invoke('list'))
        self.assertEqual(json.loads(self.invoke('use', '工作 A.1')), config)
        self.assertIn('* 工作 A.1\n', self.invoke('list'))
        self.assertEqual((self.root / '.env').read_bytes(), env)
        self.invoke('use', 'missing', success=False)
        self.invoke('add', '../bad', stdin=f'file://{file}\n', success=False)
        file.write_text('not a subscription')
        self.invoke('update', success=False)
        file.write_text('proxies: []\n---\nproxies: []\n')
        self.invoke('update', success=False)

    @unittest.skipUnless(ASSETS, '未指定离线上游附件目录')
    def test_online_cache_and_controller(self):
        self.load_upstream()
        self.stub('curl', r'''
[[ "$*" != *private-url* && "$*" == *"--config -" && ! -e /proc/$$/fd/3 ]]
[[ "$*" == *"--location"* && "$*" == *"--proto-redir =http,https"* && "$*" == *"--max-redirs 5"* ]]
[[ "$(cat)" == 'url = "https://example.invalid/private-url?x=\\a\"b"' ]]
echo fetch >> "$HOME/requests"
while [[ "$1" != --output ]]; do shift; done
echo 'proxies: []' > "$2"
''')
        self.invoke('add', stdin='https://example.invalid/private-url\rheader=test\n', success=False)
        self.invoke('add', stdin='https://example.invalid/private-url?x=\\a"b\n')
        self.invoke('use', 'default')
        self.invoke('build')
        self.invoke('update')
        self.assertEqual((self.home / 'requests').read_text(), 'fetch\nfetch\n')
        self.stub('systemctl', '[[ "$*" == "--user is-active --quiet mihomo.service" ]]')
        self.stub('curl', 'touch "$HOME/forbidden"; exit 99')
        (self.home / 'proxy.py').write_text('''
import os, sys
assert sys.flags.isolated and sys.dont_write_bytecode
assert "CLASH_CONTROLLER_SECRET" not in os.environ
assert sys.argv[1] == "controller"
args = sys.argv[2:-1]
url = sys.argv[-1]
assert url.startswith("http://127.0.0.1:9090/")
path = url.split("/", 3)[3]
if path == "version":
    assert args == ["--connect-timeout", "1", "--max-time", "2", "-fsSL", "-X", "GET"]
    print("{}")
elif path == "configs":
    assert args in (["-fsSL", "-X", "GET"], ["-fsSL", "-X", "PATCH", "--data", '{"mode":"direct"}'])
    print('{"mode":"direct"}')
elif path == "proxies":
    assert args == ["-fsSL", "-X", "GET"]
    print('{"proxies":{"My Group":{"type":"Selector","all":["Node"],"now":"Node"}}}')
else:
    assert path == "proxies/My%20Group"
    assert args[:2] == ["-sS", "-o"] and os.path.isfile(args[2])
    assert args[3:] == ["-w", "%{http_code}", "-X", "PUT", "--data", '{"name":"Node"}']
    print(204)
''')
        (self.runtime / 'config.yaml').write_text(
            'external-controller: example.invalid:9090\nsecret: private-controller-test\n')
        self.assertIn('direct', self.invoke('mode', 'direct').lower())
        self.assertIn('Node', self.invoke('select', 'My Group', 'Node'))

    @unittest.skipUnless(ASSETS, '未指定离线上游附件目录')
    def test_converter_uses_downloaded_links_not_subscription_url(self):
        self.load_upstream()
        self.stub('../subconverter/subconverter', '''
[[ ! -e /proc/$$/fd/3 ]] || touch "$HOME/forbidden"
grep -qx 'listen=127.0.0.1' pref.ini
grep -qx 'enabled=false' pref.ini
exec sleep 15
''')
        self.stub('ss', '''
pid=$(cat "$TMPDIR/subconverter.pid")
echo "LISTEN 0 128 127.0.0.1:25500 0.0.0.0:* users:((subconverter,pid=$pid,fd=1))"
''')
        self.stub('curl', '''
[[ "$*" != *private-url* && "$*" != *vmess://sample* && ! -e /proc/$$/fd/3 ]]
if [[ "$*" == *"http://127.0.0.1:25500/sub"* ]]; then
    [[ "$*" == *"--data-urlencode url@-"* && "$*" == *"--no-location"* ]]
    [[ "$(cat; printf '!')" == 'vmess://sample!' ]]
    while [[ "$1" != -o ]]; do shift; done
    echo 'proxies: [{name: converted}]' > "$2"
    printf '200\\nhttp://127.0.0.1:25500/sub'
else
    [[ "$(cat)" == 'url = "https://example.invalid/private-url"' ]]
    while [[ "$1" != --output ]]; do shift; done
    echo 'vmess://sample' > "$2"
fi
''')
        value = self.invoke('add', stdin='https://example.invalid/private-url\n')
        self.assertEqual(json.loads(value)['proxies'], [{'name': 'converted'}])
