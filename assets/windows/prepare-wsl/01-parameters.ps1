#requires -Version 5.1

<#
.SYNOPSIS
在本地 PowerShell 中准备 WSL 2，不安装发行版。
.DESCRIPTION
无参数时在本地控制台打开向导；输入不可用时只检测。
选项 1 只查看本机环境与 WSL 状态。普通权限下先显示已有结果，再申请 UAC 查询虚拟机平台。
取消授权保留部分结果并返回 2。-Check 不申请提权。
选项 2 校验运行条件，已有 WSL 跳过安装。仅部署时按需启动 vmcompute，不修改启动类型。
安装方案页输入 Y 确认，回车或 N 取消本次并返回菜单，Q 退出向导。
就绪后校验 Dashboard，显示导入步骤，
预告 2–4 秒后优先切换到当前会话的 WSL Dashboard，否则启动便携版，约 6 秒内核对前台。
若现有 Dashboard 以管理员权限运行且不在前台，向导会申请一次 UAC，仅唤回该主窗口。
授权和管理员窗口等待回车的时间另计。取消后保留已有结果，不再尝试唤回。
若同版主窗仍隐藏或离屏，最多调用一次已校验便携版请求单实例唤回。
窗口已回到屏内却仍在后台时，尝试一次 Windows UI 自动化聚焦，以实际前台窗口为准。
系统操作 UAC 前预留 4–20 秒，选项 3 切换应用前预留 1–3 秒，当前窗口不倒计时。连续等待 30 秒以上后，
需要接手时会在终端保留提示，并尝试发送一条 Windows 通知；通知不可用、发送失败
或通知进程超过 3 秒时改试一次系统提示音。勿扰或静音可能影响提醒。
切换窗口前另留 5 秒，已有输入提示不倒计时。选项 4 仅在当前终端提醒，不启动通知进程。
首次安装可选 files/packages.json 指定的离线包或微软联网安装，不自动切换来源。
请在 Dashboard 中手动导入，不要从那里首次启动。回向导选 3 完成绑定并启动。
选项 3 先确认 WSL 和 debian13-agent，再列出 PowerShell、Windows Terminal 和便携 Winc
的启动方式。选择后复核实例，首次绑定或复查五个 Windows 互操作入口，再打开 /home/agent。
旧版项目镜像没有绑定工具时保留原入口。请按此固定名称导入，不覆盖已有实例。
找不到时不会启动其他发行版。菜单只显示附件状态，启动时才校验便携包。
选项 4 单独部署 WSL Dashboard 或 Winc 到脚本旁，不检查 WSL、不启动程序。
选项 5 离线升级已有实例的受管命令与官方配置。从列表按编号选择一个实例。
只读检查可能启动所选实例；确认前不写入，回车默认取消，不请求 UAC。
使用隔离的离线 Git Bundle 核对模板版本，对指定 chezmoi 来源和活动文件分层三方合并。
范围含 .zshenv、.zshrc 和 11 个官方 Zsh 片段，不含独立的 .p10k.zsh 或个人 99.local.sh。
仅清单中的 13 个项目专属系统组件直接覆盖。实例内 chezmoi 使用 latest 保存官方快照，
以 stable 为默认工作分支，保留已有 main、用户历史、工作修改和暂存区。
无仓库或确认是安全空仓时，按可信旧版官方模板离线建立本地配置历史，不提交个人内容。
选项 2、3 也使用同一份便携程序，复用时校验程序文件并保留 Winc 的 data。
首次准备 Winc 时创建空的 data/config.json，避免自动导入宿主设置。已有配置不覆盖。
向导不自动安装 Windows Terminal；可按提示手动安装校验通过的附件。
每次操作后按回车返回菜单，输入 Q 退出并保留最后一次操作的退出码。
自动化使用 -Check、-Configure 或 -Install。后两者可指定 -Processors、-MemoryGB 和 -SwapGB，
仅在当前用户没有 .wslconfig 时创建配置。新建至少分配 4 个逻辑处理器和 4 GiB 内存，不能超过主机容量。
自动化不请求提权，普通权限下 -Check 返回部分结果。
普通用户向导仅为系统组件检查、安装和上述窗口唤回请求 UAC，配置始终由原窗口创建。不自动重启。
.PARAMETER SwapGB
当前 Windows 用户所有 WSL 2 发行版共用的虚拟机交换文件大小（GiB）。
指定 0 禁用，或填正整数。省略时按最终 WSL 内存的八分之一向上取整，建议值限 1–4 GiB。
#>
[CmdletBinding()]
param(
    [switch]$Install,
    [switch]$Configure,
    [string]$Processors,
    [string]$MemoryGB,
    [switch]$Check,
    [Parameter(DontShow = $true)]
    [switch]$Preview,
    [string]$SwapGB
)
