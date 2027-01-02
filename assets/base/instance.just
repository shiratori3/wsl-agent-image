[private]
default:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py

# 查看完整分层清单。
[group('命令导航')]
list:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py list

# 密码、密钥和登录回显。
[group('命令导航')]
[no-cd]
[positional-arguments]
passwd *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py passwd "$@"

# 服务、OpenCode 和 MCP。
[group('命令导航')]
[no-cd]
[positional-arguments]
service *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py service "$@"

# 查看内存和交换空间用法。
[group('命令导航')]
[no-cd]
[positional-arguments]
memory *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py memory "$@"

# 本地 chezmoi 配置和选装工具。
[group('命令导航')]
[no-cd]
[positional-arguments]
config *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py config "$@"

# 网络代理和 Clash 订阅。
[group('命令导航')]
[no-cd]
[positional-arguments]
proxy *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py proxy "$@"

# Windows 目录和 WSLg 恢复。
[group('命令导航')]
[no-cd]
[positional-arguments]
recover *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py recover "$@"

# 继续未完成的首次设置。
[group('实例管理')]
init:
    @exec /usr/local/bin/debian13-agent-terminal {{if justfile() == "/usr/local/share/debian13-agent/instance.just" { "" } else { "--manual" } }}

# 查看服务状态、端口和网页地址，不显示密钥。
[group('实例管理')]
services:
    @/usr/local/bin/debian13-agent-help --services

# 只读诊断；可追加 --json。
[group('实例管理')]
[positional-arguments]
doctor *args:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py doctor "$@"

# 查看健康摘要。
[group('实例管理')]
status:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py status

# 查看工具和插件的发行参考版本。
[group('实例管理')]
version:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py version

# 查看网络状态和代理设置入口。
[group('实例管理')]
network:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py network

# 查看预装插件和切换入口。
[group('实例管理')]
plugins:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py plugins

# 本地核对升级前提，不联网、不升级。
[group('实例管理')]
upgrade-check:
    @exec /usr/bin/python3 -I -B /usr/local/lib/debian13-agent/instance_commands.py upgrade-check

# 查看指定用户单元的状态。
[group('服务管理')]
[positional-arguments]
service-status +units:
    @/usr/bin/systemctl --user --no-pager --lines=0 status -- "$@"

# 查看服务组内存概况。
[group('内存管理')]
memory-status:
    @exec /usr/local/bin/debian13-agent-memory status

# 对照当前限制与下次应用的设置。
[group('内存管理')]
memory-limits:
    @exec /usr/local/bin/debian13-agent-memory limits

# 按内存占用查看组内服务。
[group('内存管理')]
memory-top:
    @exec /usr/local/bin/debian13-agent-memory top

# 查看服务组内存压力。
[group('内存管理')]
memory-pressure:
    @exec /usr/local/bin/debian13-agent-memory pressure

# 保存内存软阈值百分比，不带百分号。
[group('内存管理')]
[positional-arguments]
memory-high percent:
    @exec /usr/local/bin/debian13-agent-memory high "$1"

# 保存交换空间上限。
[group('内存管理')]
[positional-arguments]
memory-swap size:
    @exec /usr/local/bin/debian13-agent-memory swap "$1"

# 清除两项覆盖，恢复自动设置。
[group('内存管理')]
memory-reset:
    @exec /usr/local/bin/debian13-agent-memory reset

# 同 memory-reset，恢复自动设置。
[group('内存管理')]
memory-auto:
    @exec /usr/local/bin/debian13-agent-memory auto

# 打开配置中心，管理代理、编程工具和输入法。
[group('实例管理')]
setup:
    @/usr/local/bin/debian13-agent-setup

# 查看当前代理和可选工具配置。
[group('配置与选装')]
config-status:
    @/usr/local/bin/debian13-agent-setup --status

# 查看本地 chezmoi 差异，不显示内容。
[group('配置与选装')]
config-diff:
    @/usr/local/bin/debian13-agent-setup --diff

# 查看本地和官方 Git 提交号，不是模板版本。
[group('配置与选装')]
config-history:
    @/usr/local/bin/debian13-agent-setup --history

# 从本地恢复指定 Zsh 文件或 zsh 整组；无参数为全量。
[group('配置与选装')]
[positional-arguments]
config-restore *modules:
    @/usr/local/bin/debian13-agent-setup --restore "$@"

# 选择代理或离线安装 Clash，回车保留当前代理。
[group('配置与选装')]
proxy-setup:
    @cd {{quote(invocation_directory())}} && /usr/local/bin/debian13-agent-setup --proxy

# 离线选装 Codex 或 AGY。
[group('配置与选装')]
coding-install:
    @/usr/local/bin/debian13-agent-setup --coding

# 联网选装简体拼音或万象拼音，需要 sudo。
[group('配置与选装')]
input-install:
    @/usr/local/bin/debian13-agent-setup --input

# 用中文输入法启动 Linux 图形应用。
[group('配置与选装')]
[positional-arguments]
fcitx-run +command:
    @cd {{quote(invocation_directory())}} && /usr/local/bin/fcitx-run "$@"

# 发现已有 OpenCode 服务，不启动。
[group('服务管理')]
opencode-status:
    @/usr/local/bin/debian13-agent-opencode status

# 确保 OpenCode 服务就绪。
[group('服务管理')]
opencode-ready:
    @/usr/local/bin/debian13-agent-opencode ready

# 在调用目录查看 OpenCode MCP 列表。
[group('服务管理')]
mcp-list:
    @cd {{quote(invocation_directory())}} && /home/agent/.local/bin/opencode mcp list

# 管理 Magpie Library。
[group('服务管理')]
magpie-library:
    @/home/agent/.local/bin/magpie library

# 管理 Magpie Library 指令。
[group('服务管理')]
magpie-instructions:
    @/home/agent/.local/bin/magpie library instructions

# 查看 agent 用户管理器的状态。
[group('服务管理')]
manager-status:
    @/usr/bin/systemctl status user@1000.service --no-pager

# 用 sudo 启动用户管理器。
[group('服务管理')]
manager-start:
    @/usr/bin/sudo /usr/bin/systemctl start user@1000.service

# 重启 Paseo 用户服务，请先保存工作。
[group('服务管理')]
paseo-restart:
    @/usr/bin/systemctl --user restart paseo.service

# 重启 Magpie Web 用户服务。
[group('服务管理')]
magpie-restart:
    @/usr/bin/systemctl --user restart magpie-windows-web.service

# 打开 Magpie 网页，链接含密钥，请勿转发。
[group('实例管理')]
magpie-open:
    @/home/agent/.local/bin/magpie-open

# 查看本实例的使用说明和故障恢复步骤。
[group('实例管理')]
help:
    @/usr/local/bin/debian13-agent-help

# 在本机终端查看尚未更改的 Paseo 初始密码。
[group('查看凭据')]
paseo-show:
    @/home/agent/.local/bin/paseo-password

# 在本机终端查看 Magpie Web Key。
[group('查看凭据')]
magpie-show:
    @/home/agent/.local/bin/magpie-password

# 在本机终端查看 Zashboard 密钥。
[group('查看凭据')]
zashboard-show:
    @/usr/local/bin/clash secret

# 修改 Paseo 初始密码或当前密码。
[group('修改凭据')]
paseo-password:
    @/home/agent/.local/bin/paseo-password --change

# 修改 Magpie Web Key。
[group('修改凭据')]
magpie-key:
    @/home/agent/.local/bin/magpie-password --change

# 重置 Zashboard 密钥，重启 Mihomo 并显示新密钥。
[group('修改凭据')]
zashboard-reset:
    @/usr/local/bin/clash secret --reset

# 修改 agent 的 Linux 登录密码，也是 sudo 验证密码。
[group('修改凭据')]
agent-password:
    @/usr/bin/passwd agent

# 用 sudo 修改 root 密码，验证时输入 agent 密码。
[group('修改凭据')]
root-password:
    @/usr/bin/sudo /usr/bin/passwd root

# 不再在登录时显示 Paseo 初始密码，不改密码。
[group('登录回显')]
paseo-hide:
    @/home/agent/.local/bin/paseo-password --hide

# 不再在登录时显示 Magpie Web Key，不改密钥。
[group('登录回显')]
magpie-hide:
    @/home/agent/.local/bin/magpie-password --hide

# 查看订阅，星号标记当前项。
[group('Clash 订阅')]
sub-list:
    @/usr/local/bin/clash ls

# 按提示输入链接或本地 YAML，同名替换并立即启用。
[group('Clash 订阅')]
[positional-arguments]
sub-add name="default":
    @cd {{quote(invocation_directory())}} && /usr/local/bin/clash add --name "$1"

# 替换并启用本地 YAML；链接请在 proxy sub add 提示后输入。
[group('Clash 订阅')]
[positional-arguments]
sub-file file name="default":
    @cd {{quote(invocation_directory())}} && /usr/local/bin/clash add "$1" "$2"

# 使用缓存切换到指定订阅。
[group('Clash 订阅')]
[positional-arguments]
sub-use name:
    @/usr/local/bin/clash use "$1"

# 刷新当前订阅。
[group('Clash 订阅')]
sub-update:
    @/usr/local/bin/clash sub update

# 选择代理节点。
[group('Clash 订阅')]
[positional-arguments]
node-select *args:
    @/usr/local/bin/clash select "$@"

# 查看或切换 Clash 路由模式。
[group('Clash 订阅')]
[positional-arguments]
clash-mode *args:
    @/usr/local/bin/clash mode "$@"

# 启用当前 Clash 订阅。
[group('Clash 订阅')]
clash-on:
    @/usr/local/bin/clash on

# 关闭代理和面板。
[group('Clash 订阅')]
clash-off:
    @/usr/local/bin/clash off

# 用 sudo 绑定或核对 Windows 系统目录，传入 Windows 绝对路径。
[group('故障恢复')]
[positional-arguments]
windows-bind directory:
    @/usr/bin/sudo /usr/local/sbin/debian13-agent-bind-windows "$1"

# Windows 挂载变化后用 sudo 显式重绑，请先核实系统目录。
[group('故障恢复')]
[positional-arguments]
windows-rebind directory:
    @/usr/bin/sudo /usr/local/sbin/debian13-agent-bind-windows --rebind "$1"

# 只读检查 WSLg 图形进程。
[group('故障恢复')]
wslg-check:
    @/usr/local/bin/wslg-restart

# 重建 WSLg，会断开所有发行版的图形窗口；先检查并保存工作。
[group('故障恢复')]
wslg-restart:
    @/usr/local/bin/wslg-restart --apply
