"""离线回放菜单和服务摘要，检查模拟流程不会执行安装、写文件或联网。"""

import json
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import termios
import time
import unittest


PREVIEW = Path(__file__).resolve().parents[1] / 'scripts/preview.py'
COMMAND = [sys.executable, '-I', '-B', str(PREVIEW)]


class PreviewTests(unittest.TestCase):
    def preview(self, *args, answers=''):
        result = subprocess.run([*COMMAND, *args], input=answers, capture_output=True, text=True,
                                timeout=8, cwd='/', check=True)
        self.assertEqual(result.stderr, '')
        return result.stdout

    def test_first_setup_panel_and_credential_order(self):
        text = self.preview('--accounts', answers='3\n\n3\ny\n2\n\n\n')
        expected = ['账号 1/2', '账号 2/2', '[1/4]', '订阅链接或本地 YAML 路径', '[2/4]',
                    '安装/升级：\n  1  Google Antigravity CLI（AGY）\n  2  Codex\n  3  全部\n  0  跳过',
                    '[3/4]', '输入法安装中', '万象数据已就绪', '[4/4]', '预装插件',
                    'Magpie 社区插件', 'Better Paseo', '开始开发：输入 opencode',
                    'START 检查本机服务', 'Mihomo（仅面板）', '请勿转发密码、密钥或带密钥的链接',
                    'DEMO-PASEO-PASSWORD', 'DEMO-MAGPIE-KEY', 'just -g passwd paseo show',
                    'just -g passwd magpie show', 'DEMO-ZASHBOARD-KEY', '管理凭据：just -g passwd',
                    '本地 chezmoi：just -g config', 'Clash 订阅：just -g proxy sub',
                    '完整清单：just -g list', 'RESULT']
        positions = [text.index(s) for s in expected]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('127.0.0.1:7890', text)
        self.assertEqual(text.count('DEMO-ZASHBOARD-KEY'), 1)
        self.assertEqual(text.split('开始开发：')[1].count('请勿转发'), 1)

    def test_password_mismatch_retries_only_agent_without_reading_passwords(self):
        text = self.preview('--accounts', '--fail', 'password', answers='\n\n\n\n\n')
        root, agent = text.split('START [账号 2/2]')
        for block, attempts in ((root, 1), (agent, 2)):
            self.assertLess(block.index('不显示字符或星号'), block.index('New password:'))
            self.assertEqual(block.count('New password:'), attempts)
            self.assertEqual(block.count('Retype new password:'), attempts)
        self.assertIn('两次输入的密码不一致', agent)
        self.assertIn('开始开发：输入 opencode', text)
        self.assertIn('just -g service magpie open', text)
        self.assertNotIn('START 发现 OpenCode', text)

    def test_summary_and_skip(self):
        text = self.preview('--summary', '--mode', 'mihomo')
        self.assertIn('Mihomo [运行中] 127.0.0.1:7890', text)
        self.assertNotIn('[1/4]', text)
        self.assertIn('RESULT', text)
        text = self.preview('--summary', '--fail', 'panel')
        self.assertIn('[启动失败]', text)
        self.assertNotIn('DEMO-ZASHBOARD-KEY', text)
        text = self.preview(answers='\n\n\n\n\n')
        self.assertIn('[1/4] 网络代理\n当前代理模式：无代理', text)
        for item in ('0  保留当前代理', '1  无代理（不再自动设置代理，停用面板，保留手动设置）',
                     '2  Windows NAT', '3  离线安装 Clash',
                     '启用前另行确认', '请选择 [回车保留当前代理]：'):
            self.assertIn(item, text)
        self.assertNotIn('允许局域网连接', text)
        self.assertIn(
            '[3/4] 中文输入法（需联网下载）\n'
            '只用于 WSL 图形应用，不影响 Windows 输入法。\n'
            '安装需联网并用 sudo apt，按提示输入 agent 密码。\n'
            '  1  Fcitx5 + Rime 简体拼音\n'
            '  2  Fcitx5 + Rime 万象拼音（含简体拼音）\n'
            '     另从腾讯 cnb.cool 下载约 410 MB 的方案和模型。\n'
            '  0  跳过\n请选择 [回车跳过]：', text)
        self.assertIn('已跳过网络代理设置，保留当前代理。', text)
        self.assertNotIn('确认应用', text)
        for label in ('编程工具安装', '中文输入法安装'):
            self.assertEqual(text.count('已跳过' + label), 1)
        self.assertNotIn('Clash 订阅：', text)
        self.assertNotIn('Zashboard', text.split('START 检查本机服务')[1])
        self.assertIn('可选配置已完成', text)

    def test_explicit_skip_and_default_when_panel_is_present(self):
        text = self.preview('--mode', 'windows', answers='0\n0\n0\n\n\n')
        for label in ('网络代理设置', '编程工具安装', '中文输入法安装'):
            self.assertEqual(text.count('已跳过' + label), 1)
        self.assertNotIn('确认应用', text)
        self.assertNotIn('待重试', text)
        text = self.preview('--mode', 'panel', answers='\n\n\n\n\n')
        self.assertNotIn('确认应用', text)
        self.assertIn('Mihomo（仅面板）', text)
        text = self.preview('--mode', 'panel', answers='1\n\n\n\n\n\n')
        self.assertIn('将切换至：无代理', text)
        self.assertIn('确认应用', text)
        self.assertIn('已跳过网络代理设置', text)
        self.assertIn('Mihomo（仅面板）', text)
        self.assertNotIn('代理已切换', text)

    def test_skip_input_method_before_coding_notes(self):
        text = self.preview(answers='3\n\n2\ny\n\n\n\n')
        self.assertIn('已跳过订阅配置。', text)
        self.assertNotIn('已跳过网络代理设置', text)
        self.assertLess(text.index('已跳过中文输入法安装。'), text.index('[4/4]'))
        self.assertIn('\n\n编程工具请在终端登录。', text.split('[4/4]')[1])
        self.assertNotIn('待重试', text)

    def test_invalid_port_retries_in_place_and_notes_start_after_blank_line(self):
        text = self.preview(answers='2\n999999\n\ny\n2\ny\n9\n2\n\n\n')
        network, rest = text.split('[2/4] 编程工具')
        self.assertEqual(network.count('  2  Windows NAT'), 1)
        self.assertEqual(network.count('Windows 代理端口'), 2)
        self.assertIn('允许局域网连接', network)
        self.assertIn('运行中的 Paseo 和 Magpie 将重启，请先保存工作', network)
        self.assertIn('已运行的共享 OpenCode 不随 Paseo 重启，可能仍用旧代理', network)
        self.assertIn('先协调会话并保存工作，再只重启本实例', network)
        self.assertIn('端口必须是 1–65535', network)
        self.assertIn('Windows NAT（端口 7890）', network)
        self.assertEqual(rest.count('  1  Fcitx5 + Rime 简体拼音'), 2)
        self.assertLess(rest.index('OK 输入法偏好已处理'), rest.index('[4/4]'))
        self.assertIn('\n\n新终端将使用所选代理', rest.split('[4/4]')[1])
        self.assertNotIn('待重试', text)
        self.assertNotIn('操作未完成', text)
        self.assertIn('可选配置已完成', text)

    def test_real_retry_confirmation_and_failure(self):
        text = self.preview('--fail', 'subscription', answers='3\ndemo\ny\n9\n2\nn\n1\n\n\n')
        self.assertIn('Clash for Linux 操作失败', text)
        self.assertIn('请输入有效选项', text)
        self.assertNotIn('START 安装 codex', text)
        self.assertIn('输入法方案：简体拼音（luna）', text)
        self.assertIn('部分可选配置未完成', text)
        self.assertNotIn('DEMO-ZASHBOARD-KEY', text)

    def test_practice_init_and_chezmoi_restore(self):
        text = self.preview('--practice', answers=(
            'config status\njust -g --list\n:scope\njust -g init\n\n2\ny\n\n\n\ninit\nconfig history\n'
            ':edit\nconfig diff\nconfig restore\nn\nconfig-diff\nconfig-restore\nyes\nconfig diff\n'
            'config-history\nq\n'))
        for item in ('请先输入 just -g init', 'service-status +units', 'windows-rebind directory',
                     '31 项', '→ ~/.config/magpie/plugins.json', '→ ~/.config/systemd/user/agentapps.slice', '→ ~/.config/zsh/85.login.sh',
                     'dot_config/just/justfile → ~/.config/just/justfile', '不备份密码',
                     '正在运行 just -g init', '初始化已完成', '已取消，未写入配置', '受管配置与本地来源一致'):
            self.assertIn(item, text)
        self.assertNotIn('→ ~/.config/debian13-agent/memory.json', text)
        self.assertEqual(text.count('账号 1/2'), 1)
        self.assertEqual(text.count('START 准备本地 chezmoi'), 1)
        self.assertEqual(text.count('DEMO-01 '), 2)
        self.assertEqual(text.count('本地 chezmoi 来源 stable'), 2)
        self.assertEqual(text.count('官方模板 latest'), 2)
        self.assertEqual(text.count('OFFICIAL-04\nOFFICIAL-03\nOFFICIAL-02\nOFFICIAL-01'), 2)
        self.assertEqual(text.count('DEMO-02 '), 2)
        self.assertEqual(text.count('已修改：.zshrc'), 4)
        self.assertEqual(text.count('仅覆盖上述受管差异'), 2)
        self.assertNotIn('操作未完成', text)
        self.assertEqual(text.count('已恢复 3 个受管文件'), 1)
        self.assertIn('用 just -g config diff 检查', text)
        text = self.preview('--practice', answers='init\n\n\n\n\n\nconfig-diff\nconfig-history\nq\n')
        self.assertIn('受管配置与本地来源一致', text)
        self.assertIn('DEMO-02', text)

    def test_plugin_first_choices_and_snapshot(self):
        for choices, magpie, better in (('\n\n', True, False), ('0\n\nn\n', False, False),
                                        ('0\n\ny\n', False, True), ('0\na\n\n\n', True, False),
                                        ('1 3\n\ny\n', True, True), ('1\nq\n', False, False),
                                        ('\nq\n', False, False)):
            with self.subTest(choices=choices):
                text = self.preview('--practice', answers=(
                    'init\n\n\n\n' + choices + 'config history\nconfig diff\nq\n'))
                for label in ('[4/4]', '预装插件', 'Magpie', 'DEMO-01', '受管配置与本地来源一致'):
                    self.assertIn(label, text)
                self.assertEqual('DEMO-02' in text, magpie or better)
                self.assertNotRegex(text, r'商汤.*(?:风险|外发|沙箱)')
                self.assertEqual(text.count('【模拟】已重启 magpie-windows-web.service。'), int(magpie))
                self.assertEqual(text.count('【模拟】已重启 paseo.service。'), int(better))
                if choices.startswith('1 3'):
                    self.assertIn('[ ] 1  Qoder', text)
                    self.assertIn('[ ] 3  WorkBuddy', text)
                self.assertNotIn('操作未完成', text)

    def test_plugin_menu_preserves_selection_and_restarts_only_changed_service(self):
        text = self.preview('--practice', answers=(
            'init\n\n\n\n\n\nsetup\n'
            '7\n\n\n\n'          # 两次回车保留首次选择，不应询问重启。
            '7\n0\n\n\ny\n\n'   # 仅关闭 Magpie 插件并确认重启。
            '7\n\ny\ny\n\n'     # 仅启用 Better Paseo 并确认重启。
            '7\na\n\nn\nn\nq\n'  # 两者都有变化，但拒绝重启。
            'config diff\nq\n'))
        menu = text.split('模拟 agent@demo (:help / q) › ')[2]
        self.assertIn('插件配置未变', menu)
        for service in ('magpie-windows-web.service', 'paseo.service'):
            self.assertEqual(menu.count(f'【模拟】已重启 {service}。'), 1)
        self.assertIn('受管配置与本地来源一致', text)
        self.assertNotIn('操作未完成', text)
        self.assertNotIn('未知实例命令', text)

    def test_practice_restore_only_named_files(self):
        text = self.preview('--practice', answers=(
            'init\n\n\n\n\n\n:edit\nconfig restore .zshrc 99.local.sh\nconfig-restore ../.zshrc\n'
            'config restore .p10k.zsh\nconfig restore .zshrc 20.mise.sh\nn\n'
            'config restore 20.mise.sh\nyes\nconfig diff\nconfig-restore zsh\nyes\nconfig diff\nq\n'))
        _, _, _, private, invalid, managed, cancel, single, remaining, group, final, _ = text.split(
            '模拟 agent@demo (:help / q) › ')
        self.assertIn('个人文件', private)
        self.assertIn('无效模块', invalid)
        self.assertIn('不在 Zsh 分组内', managed)
        self.assertEqual(text.count('仅覆盖上述受管差异'), 3)
        self.assertIn('已取消，未写入配置', text)
        self.assertIn('旧版 .zshrc', cancel)
        self.assertIn('已修改：.config/zsh/20.mise.sh', single)
        self.assertNotIn('旧版 .zshrc', single + group)
        self.assertNotIn('重载服务', single + group)
        self.assertEqual(remaining.strip().splitlines(), ['已修改：.zshrc', '已修改：.tmux.conf'])
        self.assertEqual(final.strip(), '已修改：.tmux.conf')
        for step in (single, group):
            self.assertIn('已恢复 1 个受管文件', step)
            self.assertIn('请新开终端验证', step)

    def test_practice_browse_before_init_and_explicit_show(self):
        text = self.preview('--practice', answers=(
            'just -g\njust -g passwd\njust -g passwd magpie\njust -g list\n'
            'init\n\n\n\n\n\npasswd magpie\npasswd magpie change SECRET\npasswd unknown SECRET\n'
            'just -g passwd magpie show\nmagpie-show\nq\n'))
        _, default, passwd, magpie, listing, *rest = text.split('模拟 agent@demo (:help / q) › ')
        self.assertLessEqual(len(default.splitlines()), 23)
        for item in ('init', 'doctor', 'status', 'version', 'network', 'plugins', 'upgrade-check',
                     'services', 'setup', 'config diff', 'help', 'passwd', 'service', 'config',
                     'memory', 'proxy', 'recover', 'list'):
            self.assertIn('just -g ' + item, default)
        self.assertIn('just -g passwd magpie', passwd)
        self.assertNotIn('magpie show', default + passwd)
        self.assertIn('just -g passwd magpie show', magpie)
        self.assertNotIn('passwd paseo', magpie)
        for item in ('passwd magpie change', 'service mcp list', 'config restore', 'proxy sub add', 'recover wslg restart'):
            self.assertIn('just -g ' + item, listing)
        self.assertNotIn('DEMO-', default + passwd + magpie + listing)
        self.assertNotIn('登录钩子', text)
        self.assertNotIn('SECRET', text)
        self.assertIn('参数数量不符', text)
        self.assertIn('未知子命令', text)
        self.assertEqual(text.count('DEMO-MAGPIE-KEY'), 3)
        self.assertNotIn('DEMO-MAGPIE-KEY', ''.join(rest[1:4]))
        self.assertNotIn('已更新', text)

    def test_practice_memory_overrides_are_deferred_and_independent(self):
        text = self.preview('--practice', answers=(
            'just -g memory\ninit\n\n\n\n\n\nmemory status\njust -g memory high 75\nmemory swap 256M\n'
            'memory high 75%\nmemory swap 01G\nmemory limits\n:reload\nmemory top\nmemory pressure\n'
            ':external\nmemory top\nmemory status\nmemory swap 0\nmemory high 1\nmemory auto\n:reload\nq\n'))
        parts = text.split('模拟 agent@demo (:help / q) › ')
        self.assertIn('memory high', parts[1])
        self.assertNotIn('内存', parts[2].split('START 检查本机服务')[1])
        self.assertIn('当前软限：3686.40 MiB', parts[3])
        self.assertIn('当前 Swap 上限：512 MiB', parts[3])
        self.assertNotIn('不匹配', parts[3])
        self.assertIn('下次应用：软阈值 75%，交换上限 512 MiB', parts[4])
        self.assertIn('未重启或重载', parts[5])
        self.assertNotIn('已保存', parts[6] + parts[7])
        self.assertIn('high 不带 %', parts[6])
        self.assertIn('swap 不能有前导零', parts[7])
        for field in ('当前软限：3686.40 MiB', '当前 Swap 上限：512 MiB', '软限不匹配', 'Swap 上限不匹配'):
            self.assertIn(field, parts[8])
        self.assertIn('下次应用：软阈值 75%，交换上限 256 MiB', parts[8])
        self.assertIn('当前：软阈值 75%，交换上限 256 MiB', parts[9])
        self.assertIn('共享 OpenCode', parts[10])
        self.assertIn('PSI', parts[11])
        self.assertIn('io.pressure', parts[11])
        self.assertNotIn('共享 OpenCode', parts[13])
        self.assertIn('不接管', parts[14])
        self.assertIn('下次应用：软阈值 1%，交换上限 0 MiB', parts[16])
        self.assertIn('已恢复自动模式', parts[17])
        self.assertNotIn('当前', parts[17])
        self.assertIn('当前：软阈值 60%，交换上限 512 MiB', parts[18])

    def test_practice_memory_counts_only_instance_opencode(self):
        for scene in (':cold', ':fail', ':slow', ':external'):
            with self.subTest(scene=scene):
                text = self.preview('--practice', answers=(
                    f'init\n\n\n\n\n\n{scene}\nmemory top\nmemory status\n'
                    ':cold\nservice opencode ready\nmemory top\nmemory status\nq\n'))
                parts = text.split('模拟 agent@demo (:help / q) › ')
                self.assertNotIn('debian13-agent-opencode.service', parts[3])
                self.assertIn('当前内存：400 MiB', parts[4])
                self.assertEqual('不接管' in parts[4], scene in (':external', ':slow'))
                self.assertIn('debian13-agent-opencode.service', parts[7])
                self.assertIn('当前内存：820 MiB', parts[8])

    def test_practice_memory_auto_tiers_and_reset(self):
        text = self.preview('--practice', answers=(
            'init\n\n\n\n\n\n:boot8\nmemory limits\nmemory high 75\n:boot6\nmemory swap 256M\n'
            ':boot8\njust -g memory reset\n:reload\n:boot6\nq\n'))
        parts = text.split('模拟 agent@demo (:help / q) › ')
        self.assertIn('MemTotal 7680 MiB；当前：软阈值 80%，交换上限 1024 MiB', parts[2])
        self.assertIn('不会创建 Swap', parts[3])
        self.assertIn('当前：软阈值 75%，交换上限 512 MiB', parts[5])
        self.assertIn('当前：软阈值 75%，交换上限 256 MiB', parts[7])
        self.assertNotIn('当前', parts[8])
        self.assertIn('下次应用：软阈值 80%，交换上限 1024 MiB', parts[8])
        self.assertIn('当前：软阈值 80%，交换上限 1024 MiB', parts[9])
        self.assertIn('当前：软阈值 60%，交换上限 512 MiB', parts[10])

    def test_practice_windows_proxy_reload_applies_pending_memory(self):
        text = self.preview('--practice', answers=(
            'init\n\n\n\n\n\nmemory high 75\nproxy setup\n2\n\nn\nmemory status\n'
            'proxy setup\n2\n\ny\nmemory status\nmemory swap 0\nproxy setup\n2\n\ny\nmemory status\n'
            'memory high 50\nproxy setup\n1\ny\nmemory status\nq\n'))
        steps = text.split('模拟 agent@demo (:help / q) › ')
        self.assertIn('软限不匹配', steps[4])
        self.assertIn('当前软限：4608 MiB', steps[6])
        self.assertIn('当前 Swap 上限：0 MiB', steps[9])
        self.assertIn('当前软限：3072 MiB', steps[12])
        self.assertNotIn('不匹配', steps[6] + steps[9] + steps[12])

    def test_practice_keep_proxy_across_all_entries(self):
        for mode, label in (('windows', 'Windows NAT'), ('mihomo', 'Mihomo')):
            with self.subTest(mode=mode):
                text = self.preview('--practice', '--mode', mode, answers=(
                    'init\n\n\n\n0\n\n\nsetup\n1\n0\nq\nproxy setup\n\nproxy-setup\n0\nconfig status\nconfig history\nq\n'))
                self.assertEqual(text.count('当前代理模式：' + label), 4)
                self.assertEqual(text.count('已跳过网络代理设置，保留当前代理。'), 4)
                self.assertIn('› 代理模式：' + label, text)
                self.assertNotIn('可能仍用旧代理', text)
                self.assertNotIn('运行中的 Paseo 和 Magpie 将重启', text)
                self.assertNotIn('确认应用', text)
                self.assertNotIn('DEMO-02', text)

    def test_practice_shared_selection_waiting_and_recovery(self):
        text = self.preview('--practice', '--fail', 'opencode', answers=(
            'init\n\n\n\n\n\nopencode-status\nservice opencode ready\n:recover\nopencode-ready\nservices\npaseo-restart\n'
            ':external\npaseo-restart\nservice opencode status\nservice-status debian13-agent-opencode\n'
            ':slow\npaseo-restart\nservice opencode ready\nmcp-list\n:mcp\nq\n'))
        self.assertEqual(text.count('START 请求启动 debian13-agent-opencode.service'), 2)
        self.assertIn('未能启动共享服务', text)
        self.assertIn('OpenCode：实例用户单元；Paseo 缓存选择：自管进程', text)
        self.assertIn('OpenCode：实例用户单元；Paseo 缓存选择：共享服务', text)
        self.assertIn('共享服务归属：其他终端（只借用）', text)
        self.assertIn('debian13-agent-opencode.service inactive', text)
        self.assertIn('等待已有端点就绪，不另启服务', text)
        self.assertIn('等待共享服务就绪超时', text)
        self.assertEqual(text.count('无法确认 MCP 连接'), 2)
        self.assertNotIn('magpie：已连接', text)

    def test_practice_preserves_inactive_subscription(self):
        text = self.preview('--practice', '--mode', 'mihomo', answers=(
            'init\n1\ny\n\n\n\n\nclash-on\nclash-off\nproxy-setup\n3\n\nsub-list\nclash-on\nservices\nq\n'))
        self.assertNotIn('未找到订阅', text)
        self.assertIn('检测到已有配置，未自动启动或覆盖', text)
        self.assertNotIn('已启动，仅供本机访问', text)
        self.assertIn('* default', text)
        self.assertEqual(text.count('当前订阅：default'), 2)
        self.assertIn('Mihomo [运行中] 127.0.0.1:7890', text)

    def test_login_only_prompts_for_explicit_credential_commands(self):
        text = self.preview('--practice', answers='init\n\n\n\n\n\n:login\n:login\nq\n')
        self.assertEqual(text.count('DEMO-PASEO-PASSWORD'), 1)
        self.assertEqual(text.count('DEMO-MAGPIE-KEY'), 1)
        self.assertEqual(text.count('查看凭据：just -g passwd paseo show  或  just -g passwd magpie show'), 3)

    def test_practice_mcp_and_management(self):
        text = self.preview('--practice', answers=(
            ':external\ninit\n3\ndemo\ny\n\n\n\n\nmagpie-library\nmcp-list\n:mcp\n1\n2\n4\n3\n4\n2\n1\n3\n4\n0\n'
            'mcp-list\nsub-list\nsub-add 工作\ndemo\nsub-list\nsub-use default\nzashboard-show\n'
            'paseo-hide\nmagpie-key\n:login\nmagpie-show\nq\n'))
        self.assertNotIn('START 请求启动 debian13-agent-opencode.service', text)
        self.assertIn('context7、exa、github', text)
        self.assertEqual(text.count('不执行断开'), 2)
        self.assertEqual(text.count('已断开本次新建'), 1)
        self.assertIn('外部连接（只借用）', text)
        self.assertIn('* default', text)
        self.assertIn('* DEMO-2', text)
        self.assertIn('Zashboard 密钥：DEMO-ZASHBOARD-KEY-3', text)
        self.assertEqual(text.count('DEMO-PASEO-PASSWORD'), 1)
        self.assertEqual(text.count('DEMO-MAGPIE-KEY-1'), 1)
        self.assertNotIn('停止登录时显示', text)
        self.assertIn('服务详情：just -g services', text)

    def test_switch_notice_not_background_logs_or_subscription_content(self):
        text = self.preview('--practice', answers=(
            'init\n3\n\n\n\n\n\nproxy sub add 工作\nDEMO-NOT-FOR-OUTPUT\nproxy sub list\n'
            'proxy setup\n2\n7890\ny\nproxy setup\n2\n7891\ny\nproxy setup\n2\n7891\ny\nq\n'))
        self.assertNotIn('DEMO-NOT-FOR-OUTPUT', text)
        self.assertNotIn('未知实例命令', text)
        self.assertNotIn('START 发现 OpenCode', text)
        self.assertEqual(text.count('已运行的共享 OpenCode 不随 Paseo 重启，可能仍用旧代理'), 3)

    def test_read_only_practice_across_profiles(self):
        for profile in ('core', 'agent', 'full'):
            with self.subTest(profile=profile):
                result = subprocess.run([*COMMAND[:-1], '-c', self.GUARD, str(PREVIEW),
                                         '--practice', '--profile', profile], input=(
                    'just -g doctor --json\ndoctor\nstatus\nversion\nnetwork\nplugins\nupgrade-check\n'
                    'doctor SECRET\ndoctor --json SECRET\nnetwork SECRET\nservices\nq\n'),
                    text=True, capture_output=True, cwd='/', timeout=8)
                self.assertEqual(result.returncode, 0, result.stderr)
                text = result.stdout
                parts = text.split('模拟 agent@demo (:help / q) › ')
                data = json.loads(parts[1])
                self.assertIs(data['simulation'], True)
                self.assertEqual((data['schema_version'], data['distro'], data['profile']), (1, 'debian-13', profile))
                self.assertFalse(data['upgrade']['checks']['initialized'])
                self.assertEqual(data['health'], 'warning')
                self.assertTrue(data['suggestions'])
                self.assertEqual(data['proxy']['mode'], 'none')
                self.assertFalse(data['proxy']['environment'])
                self.assertTrue(data['system']['wsl'])
                self.assertTrue(data['ports']['53'])
                self.assertIn('node', data['reference_versions'])
                self.assertEqual(len(data['plugins']), 5 if profile == 'full' else 0)
                self.assertEqual('OpenCode' in data['applications'], profile != 'core')
                for name in ('doctor', 'status', 'version', 'network', 'plugins', 'upgrade-check'):
                    self.assertIn(f'【模拟】{name} · {profile}', text)
                self.assertIn('用法：just -g doctor [--json]', parts[8])
                self.assertIn('用法：just -g doctor [--json]', parts[9])
                self.assertIn('用法：just -g', parts[10])
                self.assertNotIn('SECRET', text)
                self.assertNotIn('DEMO-', text)
                self.assertNotIn('未知实例命令', text)
                if profile != 'full':
                    self.assertIn(f'【模拟】services · {profile}', text)
                    self.assertIn('本档未预装应用用户服务', parts[11])
                    self.assertNotIn('localhost:', text)

    def test_full_diagnostics_follow_demo_state(self):
        text = self.preview('--practice', '--mode', 'windows', answers=(
            'init\n\n\n\n\n\ndoctor --json\nplugins\nnetwork\nservices\nq\n'))
        _, _, report, plugins, network, services, _ = text.split('模拟 agent@demo (:help / q) › ')
        data = json.loads(report)
        self.assertTrue(data['upgrade']['checks']['initialized'])
        self.assertEqual(data['health'], 'ok', data['suggestions'])
        self.assertEqual(data['proxy']['mode'], 'windows')
        self.assertEqual(plugins.count('已启用： 是'), 4)
        self.assertIn('代理模式： windows', network)
        self.assertIn('Paseo [运行中]', services)
        self.assertNotIn('DEMO-', report + plugins + network + services)

    def test_every_public_recipe_has_a_practice_handler(self):
        from preview_recipes import RECIPES
        # 先准备选装项，再走完所有声明；新增必填参数或交互时须显式补齐样例。
        inputs = {
            'init': '\n3\n\n\n1\n\n', 'setup': '\n0', 'service-status': ' paseo.service',
            'memory-high': ' 75', 'memory-swap': ' 256M',
            'proxy-setup': '\n0', 'coding-install': '\n0', 'input-install': '\n0',
            'fcitx-run': ' demo', 'sub-add': '\ndemo', 'sub-file': " '/never-read/demo file' demo", 'sub-use': ' demo',
            'windows-bind': r" 'C:\Windows'", 'windows-rebind': r" 'D:\Windows'",
        }
        order = ['init', 'sub-add', 'sub-file', 'sub-use', 'sub-update', 'sub-list', 'clash-on']
        order.extend(sorted(set(RECIPES) - set(order)))
        self.assertEqual(set(order), set(RECIPES))
        lines = ['just -g ' + name + inputs.get(name, '') for name in order]
        text = self.preview('--practice', answers='\n'.join([*lines, 'q', '']))
        self.assertIn('已退出实例演练', text)
        self.assertEqual(text.count('模拟 agent@demo'), len(RECIPES) + 1)
        for unexpected in ('尚无演练处理程序', '未知实例命令', '参数数量不符', '预览未适配',
                           '操作未完成', '/never-read/'):
            self.assertNotIn(unexpected, text)

    GUARD = r'''
import os, runpy, sys
def audit(event, args):
    if event == 'subprocess.Popen' and args[0] == '/bin/bash':
        assert args[1][1:4] == ['--noprofile', '--norc', '-c']
        return
    if event == 'open':
        path, mode, flags = args
        if path == os.devnull:
            return
        if not flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR | os.O_TRUNC):
            if not isinstance(path, str) or not path.startswith(('/home/agent/', '/never-read/', '/proc/', '/sys/')):
                return
    elif not event.startswith(('socket.', 'subprocess.', 'os.system', 'os.exec', 'os.remove',
                               'os.rename', 'os.mkdir', 'os.rmdir', 'os.chmod', 'os.chown')):
        return
    raise SystemExit('禁止的预览副作用：' + event)
sys.argv = sys.argv[1:]
sys.addaudithook(audit)
runpy.run_path(sys.argv[0], run_name='__main__')
'''

    def test_only_fixed_shell_can_run_and_no_host_side_effects(self):
        guard = self.GUARD
        answers = '1\n3\n/never-read/nodes.yaml\ny\n\n2\n3\ny\n\n6\n2\n\n7\na\n\ny\ny\n\n4\n\n5\n\n3\nq\n'
        result = subprocess.run([*COMMAND[:-1], '-c', guard, str(PREVIEW), '--menu'],
                                input=answers, text=True, capture_output=True, cwd='/', timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('代理模式：Mihomo', result.stdout)
        self.assertIn('受管配置与本地来源一致', result.stdout)
        self.assertIn('agy：已安装', result.stdout)
        self.assertIn('【模拟】已重启 paseo.service。', result.stdout)
        self.assertIn('【模拟】已重启 magpie-windows-web.service。', result.stdout)
        self.assertNotIn('操作未完成', result.stdout)
        self.assertNotIn('/never-read/', result.stdout)
        result = subprocess.run([*COMMAND[:-1], '-c', guard, str(PREVIEW), '--practice'],
                                input=('just -g\njust -g passwd magpie\njust -g init\n\n\n\n\n\n:edit\nconfig restore\nyes\nconfig history\n'
                                       'passwd magpie show SECRET\npasswd magpie show\nproxy sub file https://example.invalid/SECRET\n'
                                       'config run sh -c "touch /never-read/SECRET"\n'
                                       'doctor --json\nstatus\nversion\nnetwork\nplugins\nupgrade-check\n'
                                       'memory high 75\nmemory swap 1G\n:reload\nmemory status\n'
                                       'memory limits\nmemory pressure\nmemory top\nmemory auto\n'
                                       'fcitx-run sh -c "touch /never-read/SECRET"\n'
                                       'just -g setup ; echo SECRET\nunknown SECRET\n'
                                       'service-status "$(echo SECRET)"\nhelp\n:fail\npaseo-restart\n'
                                       'service opencode ready\n:recover\nopencode-ready\n:mcp\n1\n4\n0\nq\n'),
                                text=True, capture_output=True, cwd='/', timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('SECRET', result.stdout)
        self.assertIn('未能启动共享服务', result.stdout)
        self.assertIn('已退出实例演练', result.stdout)

    def test_subscription_prompts_do_not_echo_on_terminal(self):
        master, slave = pty.openpty()
        transcript = bytearray()
        deadline = time.monotonic() + 8
        def wait_for(prompt):
            start = len(transcript)
            while prompt.encode() not in transcript[start:]:
                self.assertTrue(select.select([master], [], [], max(0, deadline - time.monotonic()))[0],
                                f"未收到预期提示：{prompt}")
                transcript.extend(os.read(master, 4096))
        try:
            original = termios.tcgetattr(slave)
            with subprocess.Popen([*COMMAND, '--practice'], stdin=slave, stdout=slave, stderr=slave,
                                  cwd='/') as child:
                try:
                    os.write(master, b'init\n3\n')
                    for following in (b'y\n\n\n\n\nproxy setup\n3\n', b'y\nproxy sub add demo\n', b'q\n'):
                        wait_for('勿用真实凭据（回车跳过）：')
                        self.assertFalse(termios.tcgetattr(slave)[3] & termios.ECHO)
                        os.write(master, b'DEMO-PRIVATE-INPUT\n' + following)
                    wait_for('已退出实例演练')
                    self.assertEqual(child.wait(timeout=2), 0)
                finally:
                    if child.poll() is None:
                        child.kill()
            self.assertEqual(termios.tcgetattr(slave), original)
            self.assertNotIn(b'DEMO-PRIVATE-INPUT', transcript)
            self.assertNotIn('未知实例命令'.encode(), transcript)
        finally:
            os.close(master)
            os.close(slave)

    def test_terminal_replay_and_menu_share_then_reset_state(self):
        master, slave = pty.openpty()
        try:
            os.write(master, b'3\n\n\n\n\n\nm\n3\nq\n\n\n\n\n\n\nq\n')
            result = subprocess.run(COMMAND, stdin=slave, capture_output=True, text=True,
                                    timeout=8, cwd='/', check=True)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(result.stdout.count('START 准备本地 chezmoi 配置快照'), 2)
        self.assertEqual(result.stdout.count('DEMO-ZASHBOARD-KEY'), 1)
        self.assertIn('mihomo：已安装', result.stdout)
        self.assertEqual(result.stdout.count('RESULT'), 2)

    def test_terminal_can_continue_into_practice(self):
        master, slave = pty.openpty()
        try:
            os.write(master, b'3\ndemo\ny\n\n\n\n\nj\ninit\nsub-list\nconfig-history\nq\n')
            result = subprocess.run(COMMAND, stdin=slave, capture_output=True, text=True,
                                    timeout=8, cwd='/', check=True)
        finally:
            os.close(master)
            os.close(slave)
        self.assertIn('初始化已完成', result.stdout)
        self.assertIn('* default', result.stdout)
        self.assertIn('DEMO-02', result.stdout)
        self.assertEqual(result.stdout.count('START 准备本地 chezmoi'), 1)
