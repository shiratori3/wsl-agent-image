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
选项 3 先确认 WSL 和 debian13-agent，再列出 PowerShell、Windows Terminal 和便携 Zed
的启动方式。选择后复核实例，首次绑定或复查五个 Windows 互操作入口，再打开 /home/agent。
旧版项目镜像没有绑定工具时保留原入口。请按此固定名称导入，不覆盖已有实例。
找不到时不会启动其他发行版。菜单只显示附件状态，启动时才校验便携包。
选项 4 单独部署 WSL Dashboard 或 Zed 到脚本旁，不检查 WSL、不启动程序。
选项 5 离线升级已有实例的受管命令与官方配置。从列表按编号选择一个实例。
只读检查可能启动所选实例；确认前不写入，回车默认取消，不请求 UAC。
使用隔离的离线 Git Bundle 核对模板版本，对指定 chezmoi 来源和活动文件分层三方合并。
范围含 .zshenv、.zshrc 和 11 个官方 Zsh 片段，不含独立的 .p10k.zsh 或个人 99.local.sh。
仅清单中的 13 个项目专属系统组件直接覆盖。实例内 chezmoi 使用 latest 保存官方快照，
以 stable 为默认工作分支，保留已有 main、用户历史、工作修改和暂存区。
无仓库或确认是安全空仓时，按可信旧版官方模板离线建立本地配置历史，不提交个人内容。
选项 2、3 也使用同一份便携程序，复用时校验程序文件并保留 Zed 的 data。
选 3 → 3 时，有离线附件则以 agent 身份补齐匹配的 Linux 服务端，不覆盖冲突文件。
缺少服务端附件时仍可启动 Zed，由客户端自行联网下载。
向导不自动安装 Windows Terminal 或 Zed；可按提示手动安装校验通过的附件。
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

function Format-WslDetail([string]$Text) {
    return $Text -replace '[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]', ' '
}

function Test-WslConsole {
    try {
        if ($Host.Name -ne 'ConsoleHost' -or ![Environment]::UserInteractive -or
            [Console]::IsInputRedirected -or [Console]::IsOutputRedirected -or [Console]::IsErrorRedirected) {
            return $false
        }
        # 包括 -NonI 等缩写，即使宿主仍有控制台句柄也不读取。
        if ([Environment]::GetCommandLineArgs() -match '^[-/\u2013\u2014\u2015]{1,2}noni') { return $false }
        # 只验证控制台输入句柄，不取走按键。
        $null = [Console]::KeyAvailable
        return $true
    } catch { return $false }
}

function Read-WslConsoleInput {
    return [Console]::ReadLine()
}

function Read-WslLine([string]$Prompt, [string]$Notice = '准备步骤结束，请返回向导继续输入。', [switch]$TerminalOnly) {
    if ($wizardActivity -and $wizardActivity.Elapsed.TotalSeconds -ge 30) {
        Write-Host "提醒：$Notice"
        if (!$TerminalOnly) { Send-WslAttention $Notice }
    }
    Write-Host -NoNewline "$Prompt："
    try { $line = Read-WslConsoleInput }
    catch { throw [IO.EndOfStreamException]::new($_.Exception.Message) }
    if ($null -eq $line) { throw [IO.EndOfStreamException]::new('输入已断开。') }
    if ($wizardActivity) { $wizardActivity.Restart() }
    return $line
}

function ConvertTo-WslNumber([string]$Text, [switch]$AllowZero) {
    if ($AllowZero -and $Text -match '\A0\z') { return 0 }
    $value = 0
    if ($Text -match '\A[0-9]+\z' -and [int]::TryParse($Text, [ref]$value) -and $value -gt 0) {
        return $value
    }
}

function Read-WslNumber([string]$Label, [int]$Limit, [int]$Suggested, [int]$Minimum = 1, [switch]$AllowZero) {
    $range = if ($AllowZero) { '0 禁用，或填正整数' } else { "$Minimum 到 $Limit" }
    while ($true) {
        $line = Read-WslLine "$Label [$range，回车用 $Suggested，Q 退出]"
        if ($line -eq 'q') { return }
        if ($line.Length -eq 0) { return $Suggested }
        $number = ConvertTo-WslNumber $line -AllowZero:$AllowZero
        if ($null -ne $number -and ($number -eq 0 -or $number -ge $Minimum) -and $number -le $Limit) { return $number }
        if ($AllowZero) { Write-Host "请输入 0 禁用，或填有效的正整数，例如 $Suggested。" }
        else { Write-Host "请输入 $Minimum 到 $Limit 之间的正整数，例如 $Suggested。" }
    }
}

function Test-WslAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $principal = [Security.Principal.WindowsPrincipal]::new($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } finally {
        $identity.Dispose()
    }
}

function Get-WslSystemPath {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        throw '请在 x64 Windows 上运行。'
    }
    $directory = [Environment]::SystemDirectory
    if (-not [Environment]::Is64BitProcess -and [Environment]::Is64BitOperatingSystem) {
        $directory = [IO.Path]::Combine([IO.Path]::GetDirectoryName($directory), 'Sysnative')
    }
    [IO.Path]::Combine($directory, 'wsl.exe')
}

function Get-WslFilesDirectory {
    return [IO.Path]::Combine($PSScriptRoot, 'files')
}

function Get-WslPackages {
    $expectedPackagesHash = 'fca3d3a6185f17e10cc3f74e90602fa374f5aba68684950c6d0c11de5edd2193'
    $bytes = [IO.File]::ReadAllBytes([IO.Path]::Combine((Get-WslFilesDirectory), 'packages.json'))
    ConvertFrom-WslPackages $bytes $expectedPackagesHash
}

function ConvertFrom-WslPackages([byte[]]$Bytes, [string]$ExpectedHash) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($Bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($hash -ne $ExpectedHash) { throw 'packages.json SHA-256 校验失败。' }
    $json = [Text.UTF8Encoding]::new($false, $true).GetString($Bytes)
    if ($json -notmatch '\A\s*\{') { throw 'packages.json 必须是对象。' }
    $data = ConvertFrom-Json -InputObject $json -ErrorAction Stop
    $version = '\A[0-9]+\.[0-9]+\.[0-9]+\z'
    $digest = '\A[0-9a-fA-F]{64}\z'
    $dashboard = $data.dashboard
    if ($data.wsl -isnot [array] -or !$data.wsl.Length -or
        $dashboard -isnot [pscustomobject] -or
        $dashboard.version -isnot [string] -or $dashboard.version -cnotmatch $version -or
        $dashboard.zipSha256 -isnot [string] -or $dashboard.zipSha256 -cnotmatch $digest -or
        $dashboard.exeSha256 -isnot [string] -or $dashboard.exeSha256 -cnotmatch $digest) {
        throw 'packages.json 的 WSL 列表或 Dashboard 定义无效。'
    }
    $seen = @{}
    $default = $null
    $others = [Collections.Generic.List[object]]::new()
    foreach ($entry in $data.wsl) {
        if ($entry -isnot [pscustomobject] -or
            $entry.version -isnot [string] -or $entry.version -cnotmatch $version -or
            $entry.sha256 -isnot [string] -or $entry.sha256 -cnotmatch $digest -or
            $entry.default -isnot [bool] -or $entry.prerelease -isnot [bool] -or
            $seen.ContainsKey($entry.version) -or ($entry.default -and $default)) {
            throw 'packages.json 的 WSL 版本、摘要或默认项无效。'
        }
        $seen[$entry.version] = $true
        $label = "离线安装 WSL $($entry.version)"
        if ($entry.prerelease) { $label += '（预览版）' }
        $spec = @{ Name = "wsl.$($entry.version).0.x64.msi"; Label = $label; Hash = $entry.sha256 }
        if ($entry.default) { $default = $spec } else { $others.Add($spec) }
    }
    if (!$default) { throw 'packages.json 缺少默认 WSL 版本。' }
    # 可选附件只在选中对应启动方式时校验，不影响 WSL 安装与 Dashboard。
    return @{ Wsl = @($default) + $others.ToArray(); Dashboard = $dashboard; Zed = $data.zed; Terminal = $data.terminal }
}

function Get-WslMsiDefinition([string]$Source) {
    $packages = Get-WslPackages
    if ($Source -cnotmatch '\A[1-9][0-9]*\z' -or [int]$Source -gt $packages.Wsl.Length) {
        throw '未知的离线安装来源。'
    }
    return $packages.Wsl[([int]$Source - 1)]
}

function Get-WslMsiProblem([string]$Path, [string]$Hash) {
    if (![IO.File]::Exists($Path)) { return '文件缺失' }
    try {
        if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash -ne $Hash) {
            return 'SHA-256 不符'
        }
    } catch { return '无法读取' }
}

function Read-WslInstallSource([hashtable]$Options) {
    $unavailable = @{}
    Write-Host '选择 WSL 安装来源（不会自动切换或联网）'
    $entries = @()
    try { $entries = (Get-WslPackages).Wsl }
    catch { Write-Host "离线安装不可用：请检查 files/packages.json。$(Format-WslDetail $_.Exception.Message)" }
    for ($i = 0; $i -lt $entries.Length; $i++) {
        $key = [string]($i + 1)
        $spec = $entries[$i]
        $path = [IO.Path]::Combine((Get-WslFilesDirectory), $spec.Name)
        $problem = Get-WslMsiProblem $path $spec.Hash
        $status = if ($problem) { $unavailable[$key] = $true; "不可用：$problem" } else { '校验通过' }
        $default = if ($key -eq '1') { '（默认）' } else { '' }
        Write-Host "  $key  $($spec.Label)$default [$status]"
        Write-Host "     files/$($spec.Name)"
    }
    $online = [string]($entries.Length + 1)
    Write-Host "  $online  联网安装（微软官方命令）"
    if ($Options.Preview) { Write-Host '  0  退出预览' } else { Write-Host '  0  返回主菜单' }
    $prompt = if ($entries.Length) { '请选择 [回车默认 1，Q 退出]' } else { '请明确输入编号 [无默认项，Q 退出]' }
    while ($true) {
        $choice = Read-WslLine $prompt '安装来源检查结束，请返回向导选择安装方式。'
        if ($choice.Length -eq 0 -and $entries.Length) { $choice = '1' }
        if ($choice -eq '0') { $Options.Back = $true; return }
        if ($choice -eq 'q') { return }
        $index = 0
        if ($choice -cnotmatch '\A[1-9][0-9]*\z' -or ![int]::TryParse($choice, [ref]$index) -or $index -gt [int]$online) {
            Write-Host "请输入 0 到 $online 之间的编号。"; continue
        }
        if ($unavailable[$choice]) { Write-Host '该安装包不可用，请在 files 目录补齐正确文件后重新进入，或手动选择其他来源。'; continue }
        if ($choice -eq $online) { Write-Host '已选择：微软联网安装。' }
        else {
            $Options.Offline = $choice
            $spec = $entries[$index - 1]
            Write-Host "已选择：$($spec.Label)。"
        }
        return $choice
    }
}

# 原窗口和管理员窗口共用同一段固定代码。WinRT 只在限时子进程中调用，正文不拼入命令。
function New-WslToastHelper {
    {
        param([string]$Message)
        $exe = [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\powershell.exe')
        & $guard $exe
        $command = {
            $ErrorActionPreference = 'Stop'
            $PSModuleAutoLoadingPreference = 'None'
            $manager = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime]
            $toast = [Windows.UI.Notifications.ToastNotification, Windows.UI.Notifications, ContentType=WindowsRuntime]
            $notifier = $manager::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe')
            if ([string]$notifier.Setting -ne 'Enabled') { throw '通知不可用' }
            $xml = $manager::GetTemplateContent('ToastText02')
            $lines = $xml.GetElementsByTagName('text')
            $lines.Item(0).InnerText = 'Debian 13 Agent 部署向导'
            $lines.Item(1).InnerText = $env:WSL_WIZARD_NOTICE
            $notifier.Show($toast::new($xml))
        }
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command.ToString()))
        $info = [Diagnostics.ProcessStartInfo]::new($exe, "-NoLogo -NoProfile -NonInteractive -STA -EncodedCommand $encoded")
        $info.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
        $info.UseShellExecute = $false
        $info.CreateNoWindow = $true
        $info.RedirectStandardError = $true
        $info.RedirectStandardOutput = $true
        $info.EnvironmentVariables['WSL_WIZARD_NOTICE'] = $Message
        $child = [Diagnostics.Process]::Start($info)
        try {
            if (!$child.WaitForExit(3000)) { $child.Kill(); throw '通知超时' }
            if ($child.ExitCode -ne 0) { throw '通知发送失败' }
        } finally { $child.Dispose() }
    }
}

# 提升命令不传递脚本路径、配置或用户输入。
function New-WslSystemLaunch([switch]$Install, [string]$Offline, [switch]$StartCompute) {
    if ($StartCompute -and ($Install -or $Offline)) { throw '启动 vmcompute 不能与安装合并。' }
    $guard = {
        param([string]$File, [switch]$Directory)
        if ($File -notmatch '^[a-z]:\\') { throw '未取得本机系统组件绝对路径。' }
        # 仅信任 SYSTEM、Administrators 和 TrustedInstaller。
        $trusted = @('S-1-5-18', 'S-1-5-32-544',
            'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
        $sid = [Security.Principal.SecurityIdentifier]
        $leaf = if ($Directory) { [IO.DirectoryInfo]::new($File) } else { [IO.FileInfo]::new($File) }
        $chain = @($leaf)
        $dir = if ($Directory) { $leaf.Parent } else { $leaf.Directory }
        while ($dir) { $chain = @($dir) + $chain; $dir = $dir.Parent }
        # 自根向下逐级确认不可由普通用户替换，再用同一绝对路径启动。
        foreach ($item in $chain) {
            if (!$item.Exists -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw '系统组件路径缺失或含重解析点。'
            }
            $acl = if ($PSVersionTable.PSEdition -eq 'Core') {
                [IO.FileSystemAclExtensions]::GetAccessControl($item)
            } else { $item.GetAccessControl() }
            if ($acl.GetOwner($sid).Value -notin $trusted) { throw '系统组件所有者不可信。' }
            # 根目录可允许新建子目录，但不允许删除已有子项或改写权限。
            $unsafe = [Security.AccessControl.FileSystemRights]'Delete, DeleteSubdirectoriesAndFiles, ChangePermissions, TakeOwnership, WriteAttributes, WriteExtendedAttributes'
            if ($item -eq $leaf -or (!$Directory -and $item.FullName -eq $leaf.DirectoryName)) {
                $unsafe = $unsafe -bor [Security.AccessControl.FileSystemRights]::Write
            }
            $rules = $acl.GetAccessRules($true, $true, $sid)
            if (!$rules.Count) { throw '无法确认系统组件访问权限。' }
            foreach ($rule in $rules) {
                if ($rule.AccessControlType -ne 'Allow' -or
                    ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
                if (($rule.FileSystemRights -band $unsafe) -and $rule.IdentityReference.Value -notin $trusted) {
                    throw '系统组件路径可由非系统主体修改。'
                }
            }
        }
    }
    # 关闭自动加载后，Dism.psm1 创建别名所需的 Set-Alias 必须先由系统 Utility 模块提供。
    $loadDism = {
        foreach ($module in 'Microsoft.PowerShell.Utility', 'Dism') {
            $manifest = [IO.Path]::Combine($PSHOME, 'Modules', $module, "$module.psd1")
            & $guard $manifest
            Microsoft.PowerShell.Core\Import-Module -Name $manifest -ErrorAction Stop
        }
    }
    # 只有直接以管理员运行时才传入文件路径。跨窗口只共享不可信字节。
    $definition = $null
    $action = if ($StartCompute) {
        {
            $controller = $null
            try {
                if ($PSVersionTable.PSEdition -eq 'Desktop') {
                    $null = [Reflection.Assembly]::Load('System.ServiceProcess, Version=4.0.0.0, Culture=neutral, PublicKeyToken=b03f5f7f11d50a3a')
                }
                $controller = [System.ServiceProcess.ServiceController]::new('vmcompute')
                # 构造函数也接受显示名称，务必核对解析后的实际服务名。
                if ($controller.ServiceName -ne 'vmcompute') { return 1060 }
                if ($controller.StartType -eq 'Disabled') { return 1058 }
                # 提权期间服务可能已由其他程序启动；不停止、重启或修改服务。
                if ($controller.Status -eq 'Stopped') {
                    try { $controller.Start() }
                    catch {
                        $cause = $_.Exception.GetBaseException()
                        if ($cause -isnot [ComponentModel.Win32Exception] -or $cause.NativeErrorCode -ne 1056) { throw }
                    }
                } elseif ($controller.Status -notin 'Running','StartPending') { return 1061 }
                $controller.WaitForStatus('Running', [TimeSpan]::FromSeconds(20))
                return 0
            } catch {
                $cause = $_.Exception.GetBaseException()
                if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode) { return $cause.NativeErrorCode }
                if ($cause -is [UnauthorizedAccessException]) { return 5 }
                if ($cause.GetType().FullName -in 'System.ServiceProcess.TimeoutException','System.TimeoutException') { return 1460 }
                return 1
            } finally { if ($controller) { $controller.Dispose() } }
        }
    } elseif ($Offline) {
        $definition = Get-WslMsiDefinition $Offline
        {
            param([string]$SourceFile)
            $spec = $definition
            if (!$SourceFile) {
                if ($mapId -cnotmatch '\A[0-9a-f]{32}\z' -or $size -isnot [long] -or $size -le 0) { return 40 }
                [Console]::WriteLine($spec.Label + '（' + $spec.Name + '）')
                [Console]::WriteLine('仅使用本地组件源启用虚拟机平台，不自动重启。')
                [Console]::Write('确认离线安装？[y/N]：')
                $answer = [Console]::ReadLine()
                $timer.Restart()
                if ($answer -notmatch '\Ay\z') { return 30 }
            } elseif ([IO.Path]::GetFileName($SourceFile) -cne $spec.Name) { return 34 }
            $exe = [IO.Path]::Combine($system, 'msiexec.exe')
            & $guard $exe
            $root = [Environment]::GetFolderPath('ProgramFiles')
            & $guard $root -Directory
            $stage = [IO.Path]::Combine($root, 'WSL-' + [guid]::NewGuid().ToString('N') + '.msi')
            $out = [IO.File]::Open($stage, 'CreateNew', 'Write', 'None')
            try {
                try {
                    if ($SourceFile) {
                        $source = [IO.File]::OpenRead($SourceFile)
                        try { $source.CopyTo($out) } finally { $source.Dispose() }
                    } else {
                        try {
                            $map = [IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting('Local\' + $mapId, 'Read')
                            try {
                                # 映射可能按页对齐，只复制原文件的精确长度。
                                $view = $map.CreateViewStream(0, $size, 'Read')
                                try { $view.CopyTo($out) } finally { $view.Dispose() }
                            } finally { $map.Dispose() }
                        } catch { return 40 }
                    }
                } finally { $out.Dispose() }
                $locked = [IO.File]::Open($stage, 'Open', 'Read', 'Read')
                try {
                    $sha = [Security.Cryptography.SHA256]::Create()
                    try { $hash = [BitConverter]::ToString($sha.ComputeHash($locked)).Replace('-', '') }
                    finally { $sha.Dispose() }
                    if ($hash -ne $spec.Hash) { return 34 }
                    # 提权期间状态可能已变化，不能把首次安装变成升级或降级。
                    $serviceKey = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\CurrentControlSet\Services\WslService')
                    if ($serviceKey) { $serviceKey.Dispose(); return 35 }
                    if ($loadDism) { . $loadDism }
                    $state = [string](Dism\Get-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform).State
                    $restart = $false
                    if ($state -in 'Disabled','DisabledWithPayloadRemoved') {
                        try {
                            $change = Dism\Enable-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform -All -LimitAccess -NoRestart -ErrorAction Stop
                            $restart = $change.RestartNeeded
                        } catch { return 33 }
                    } elseif ($state -ne 'Enabled') { return 36 }
                    [Console]::WriteLine('正在' + $spec.Label)
                    $start = [Diagnostics.ProcessStartInfo]::new($exe, '/i "' + $stage + '" /passive /norestart')
                    $start.UseShellExecute = $false
                    $start.WorkingDirectory = $system
                    $process = [Diagnostics.Process]::Start($start)
                    try { $process.WaitForExit(); $native = $process.ExitCode }
                    finally { $process.Dispose() }
                    [Console]::WriteLine('Windows Installer 退出码：' + $native)
                    if ($native -eq 1602) {
                        if ($restart) { return 38 }
                        return 30
                    }
                    if ($native -notin 0,3010) {
                        if ($restart) { return 39 }
                        return 37
                    }
                    if ($native -eq 3010 -or $restart) { return 31 }
                    return 0
                } finally { $locked.Dispose() }
            } finally {
                [IO.File]::Delete($stage)
                [Console]::WriteLine('已清理离线安装临时副本。')
            }
        }
    } elseif ($Install) {
        {
            $exe = [IO.Path]::Combine($system, 'wsl.exe')
            & $guard $exe
            [Console]::WriteLine('将联网安装 WSL、启用所需组件，不安装发行版，不自动重启。')
            [Console]::Write('确认安装？[y/N]：')
            $answer = [Console]::ReadLine()
            $timer.Restart()
            if ($answer -notmatch '\Ay\z') {
                [Console]::WriteLine('已取消安装。')
                return 30
            }
            $start = [Diagnostics.ProcessStartInfo]::new($exe, '--install --no-distribution')
            $start.WorkingDirectory = $system
            $start.UseShellExecute = $false
            $start.RedirectStandardInput = $true
            $process = [Diagnostics.Process]::Start($start)
            try {
                $process.StandardInput.Close()
                $process.WaitForExit()
                $native = $process.ExitCode
            } finally { $process.Dispose() }
            [Console]::WriteLine('WSL 安装退出码：' + $native)
            if ($native -eq 3010) { return 31 }
            if ($native -ne 0) { return 1 }
            return Get-PlatformState
        }
    } else {
        { return Get-PlatformState }
    }
    $worker = {
        $ErrorActionPreference = 'Stop'
        $PSModuleAutoLoadingPreference = 'None'
        $code = 1
        $timer = [Diagnostics.Stopwatch]::StartNew()
        function Get-PlatformState {
            . $loadDism
            $state = [string](Dism\Get-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform).State
            $states = @('Enabled','Disabled','DisabledWithPayloadRemoved','EnablePending','DisablePending')
            $index = [array]::IndexOf($states, $state)
            if ($index -lt 0) { throw '无法识别虚拟机平台状态。' }
            $labels = @('已启用','未启用','未启用，组件文件已移除','待重启启用','待重启禁用')
            [Console]::WriteLine('虚拟机平台：' + $labels[$index])
            return 20 + $index
        }
        try {
            if ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) { throw '子窗口没有可用控制台。' }
            $system = [Environment]::SystemDirectory
            $expected = [IO.Path]::Combine($system, 'WindowsPowerShell\v1.0\powershell.exe')
            $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
            if (![Environment]::Is64BitProcess -or $PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1 -or
                [Diagnostics.Process]::GetCurrentProcess().MainModule.FileName -ne $expected -or
                !$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
                throw '未进入系统管理员 Windows PowerShell。'
            }
            & $guard $expected
            $env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
            $code = & $action
            if ($computeOnly) {
                if ($code -eq 0) { [Console]::WriteLine('vmcompute 已运行，返回原窗口后复查。') }
                else { [Console]::WriteLine('vmcompute 启动失败，代码：' + $code + '。请返回原窗口查看说明。') }
            } else {
                if ($code -eq 0) { $code = Get-PlatformState }
                if ($code -eq 30) { [Console]::WriteLine('安装已取消。') }
                if ($code -eq 31) { [Console]::WriteLine('安装后需要手动重启。') }
                if ($code -ge 33) { [Console]::WriteLine('离线安装中止，状态码：' + $code + '。请返回原窗口查看说明。') }
            }
        } catch {
            $code = 1
            [Console]::WriteLine('系统操作失败：' + ($_.Exception.Message -replace '[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]', ' '))
        } finally {
            if (![Console]::IsInputRedirected -and ![Console]::IsOutputRedirected) {
                if ($timer.Elapsed.TotalSeconds -ge 30 -and $code -ne 30) {
                    $notice = '系统操作结束，请查看管理员窗口结果并按回车返回向导。'
                    [Console]::WriteLine('提醒：' + $notice)
                    try { & $toastAction $notice }
                    catch { try { [System.Media.SystemSounds]::Exclamation.Play() } catch {} }
                }
                try {
                    do {
                        [Console]::Write('按回车关闭管理员窗口，返回原向导：')
                        $line = [Console]::ReadLine()
                        if ($null -eq $line) { throw '输入已断开。' }
                    } until ($line.Length -eq 0)
                } catch {
                    [Console]::WriteLine('未能确认关闭，系统操作可能已生效。')
                    if (($computeOnly -and $code -eq 0) -or (!$computeOnly -and $code -in 20,21,22)) { $code = 32 }
                }
            }
        }
        exit $code
    }
    # 编码用于保留中文和引号，不承担认证。
    $command = '$guard = {' + $guard.ToString() + '}; $loadDism = {' + $loadDism.ToString() + '}; '
    $command += if ($StartCompute) { '$computeOnly=$true; ' } else { '$computeOnly=$false; ' }
    if ($definition) {
        # 仅注入从绑定清单的数字版本、布尔标记及十六进制摘要构造的字面量。
        $command += "`$definition = @{Name='$($definition.Name)';Label='$($definition.Label)';Hash='$($definition.Hash)'}; "
    }
    $command += '$toastAction = {' + (New-WslToastHelper).ToString() + '}; '
    # 操作块不含多行字符串，省去行首缩进以留足 Windows 命令行预算。
    $command += '$action = {' + ($action.ToString() -replace '(?m)^ +','') + '}; ' + $worker.ToString()
    return @{ Guard = $guard; LoadDism = $loadDism; Command = $command; Action = $action; Definition = $definition }
}

function New-WslMsiMap([IO.FileStream]$Stream, [string]$Name) {
    # .NET Framework 的重载在访问模式后多一个 MemoryMappedFileSecurity 参数。
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        return [IO.MemoryMappedFiles.MemoryMappedFile]::CreateFromFile($Stream, $Name, 0, 'Read', $null, 'None', $true)
    }
    return [IO.MemoryMappedFiles.MemoryMappedFile]::CreateFromFile($Stream, $Name, 0, 'Read', 'None', $true)
}

function Start-WslSystemProcess([switch]$Install, [string]$Offline, [switch]$StartCompute) {
    $system = [IO.Path]::GetDirectoryName((Get-WslSystemPath))
    $exe = [IO.Path]::Combine($system, 'WindowsPowerShell\v1.0\powershell.exe')
    $launch = New-WslSystemLaunch -Install:$Install -Offline $Offline -StartCompute:$StartCompute
    & $launch.Guard $exe
    if (!$Offline) { return Start-WslAdminWindow $exe $launch.Command }

    $mapId = [guid]::NewGuid().ToString('N')
    $stream = $map = $null
    try {
        try {
            $stream = [IO.File]::OpenRead([IO.Path]::Combine((Get-WslFilesDirectory), $launch.Definition.Name))
            $size = $stream.Length
            if ($size -le 0) { return 40 }
            $map = New-WslMsiMap $stream ('Local\' + $mapId)
        } catch { return 40 }
        # 只拼入本进程生成的 GUID 和文件长度；同步等待期间保持文件及映射打开。
        $command = "`$mapId='$mapId';`$size=[long]$size; " + $launch.Command
        return Start-WslAdminWindow $exe $command
    } finally {
        try { if ($map) { $map.Dispose() } } finally { if ($stream) { $stream.Dispose() } }
    }
}

function Start-WslAdminWindow([string]$Exe, [string]$Command) {
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Command))
    $info = [Diagnostics.ProcessStartInfo]::new($exe, "-NoLogo -NoProfile -STA -EncodedCommand $encoded")
    $info.UseShellExecute = $true
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
    $info.Verb = 'runas'
    if ($exe.Length + $info.Arguments.Length + 4 -ge 32767) { throw '系统操作命令过长。' }
    $child = [Diagnostics.Process]::Start($info)
    try {
        $child.WaitForExit()
        return $child.ExitCode
    } finally { $child.Dispose() }
}

function Send-WslToast([string]$Message) {
    $guard = (New-WslSystemLaunch).Guard
    & (New-WslToastHelper) $Message
}

function Play-WslAttentionSound { [System.Media.SystemSounds]::Exclamation.Play() }

function Send-WslAttention([string]$Message) {
    try { Send-WslToast $Message }
    catch {
        try { Play-WslAttentionSound } catch { <# 保留终端提示，不反复催促。 #> }
    }
}

function Wait-WslWindowNotice([string[]]$Guidance, [string]$Next, [string]$Completed, [switch]$Dashboard, [switch]$Client) {
    # 中文按每秒约 8 字估算，路径等半角字符按半字计。极长路径仍保留在终端中。
    $text = ($Guidance -join '') + $Next
    $units = $text.Length + [regex]::Matches($text, '[^\x00-\x7f]').Count
    # Dashboard 导入步骤可切回终端对照，切窗前仅留出浏览要点的时间。
    $delaySeconds = if ($Dashboard) { [int][Math]::Max(2.0, [Math]::Min(4.0, [Math]::Ceiling($units / 80.0))) }
                    elseif ($Client) { [int][Math]::Max(1.0, [Math]::Min(3.0, [Math]::Ceiling($units / 36.0))) }
                    else { [int][Math]::Max(4.0, [Math]::Min(20.0, [Math]::Ceiling($units / 16.0))) }
    $notify = $wizardActivity -and $wizardActivity.Elapsed.TotalSeconds -ge 30
    if ($notify) {
        Write-Host "提醒：${Completed}，请返回向导查看下一步。"
        $delaySeconds += 5
    }
    foreach ($line in $Guidance) { Write-Host "  $line" }
    Write-Host "  $delaySeconds 秒后$Next"
    if ($notify) {
        Send-WslAttention "${Completed}。$Next"
    }
    Start-Sleep -Seconds $delaySeconds
    # 不把阅读时间计入后续工作；等待子进程的时间从这里开始计算。
    if ($wizardActivity) { $wizardActivity.Restart() }
}

function Invoke-WslSystemOperation([switch]$Install, [string]$Offline) {
    $guide = if ($Offline) { '向导会自动使用已选的离线包。请在管理员窗口核对版本。' }
    elseif ($Install) { '联网安装 WSL 需要管理员权限。' }
    else { '查询虚拟机平台需要管理员权限。只查看，不改设置。' }
    $guide = @($guide)
    if ($Install) { $guide += '在管理员窗口再输入 Y 确认安装，直接回车则取消。' }
    $guide += '看完结果，按回车关闭管理员窗口，回到这里。'
    $completed = if ($Install) { '安装准备完成' } else { '普通权限检查完成' }
    Wait-WslWindowNotice $guide '将弹出 UAC 提示，选择「是」继续。' $completed
    try {
        $code = Start-WslSystemProcess -Install:$Install -Offline $Offline
        # 管理员窗口已负责本次结果提醒和回车确认，不把用户阅读和输入的时间再次计入。
        if ($wizardActivity) { $wizardActivity.Restart() }
    } catch {
        $cause = $_.Exception.GetBaseException()
        if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -eq 1223) {
            if ($wizardActivity) { $wizardActivity.Restart() }
            return @{ Cancelled = $true }
        }
        throw "无法执行管理员操作，请核对系统权限或使用管理员 PowerShell。$($cause.Message)"
    }
    ConvertFrom-WslSystemResult $code -Install:$Install
}

function ConvertFrom-WslSystemResult([int]$Code, [switch]$Install) {
    if ($Install -and $code -eq 30) { return @{ Cancelled = $true } }
    if ($Install -and $code -eq 31) { return @{ Code = 3010 } }
    if ($code -eq 32) { throw '管理员窗口输入中断，未确认关闭。请重新检测系统状态。' }
    if ($code -eq 33) { throw '无法离线启用虚拟机平台。请检查本地 Windows 组件源是否齐全；未尝试联网。' }
    if ($code -eq 34) { throw '离线安装包文件名或 SHA-256 校验失败，未执行安装。' }
    if ($code -eq 35) { throw '已发现 WSL 服务，停止安装，不升级或降级。请重新检测。' }
    if ($code -eq 36) { throw '虚拟机平台状态已改变，未执行安装。请检查是否需要重启。' }
    if ($code -eq 37) { throw 'Windows Installer 安装失败，未创建配置。请核对安装退出码及虚拟机平台状态。' }
    if ($code -eq 38) { return @{ Cancelled = $true; RestartNeeded = $true } }
    if ($code -eq 39) { throw 'MSI 安装失败，未创建配置。虚拟机平台已更改，请手动重启 Windows 后重试。' }
    if ($code -eq 40) { throw '无法共享或复制所选离线包，未安装。请检查文件、磁盘空间和账号权限，或将交付目录复制到本机后直接用管理员 PowerShell 运行向导。' }
    if ($code -eq 1) { throw '管理员窗口执行失败，请检查上方系统操作结果后重新检测。' }
    $states = @('Enabled','Disabled','DisabledWithPayloadRemoved','EnablePending','DisablePending')
    if ($code -lt 20 -or $code -ge 20 + $states.Count) {
        throw "管理员窗口未返回有效结果（退出码 $code）。请检查系统状态后重新检测。"
    }
    return @{ Code = 0; State = $states[$code - 20] }
}

function Invoke-WslLocalMsi([string]$Offline) {
    $launch = New-WslSystemLaunch -Install -Offline $Offline
    $guard = $launch.Guard
    $definition = $launch.Definition
    $spec = $definition
    $system = [IO.Path]::GetDirectoryName((Get-WslSystemPath))
    # 管理员原窗口在首次平台检查时已加载 Dism，无需再开窗口。
    $loadDism = $null
    $code = & $launch.Action ([IO.Path]::Combine((Get-WslFilesDirectory), $spec.Name))
    if ($code -eq 0) { return @{ Code = 0 } }
    ConvertFrom-WslSystemResult $code -Install
}

function Get-WslVirtualization([switch]$Report, [hashtable]$Options) {
    $processors = @(Get-CimInstance Win32_Processor)
    if (-not [Environment]::Is64BitOperatingSystem -or !$processors.Count -or
        @($processors | Where-Object { $_.Architecture -ne 9 }).Count) {
        throw '此镜像需要 x64 Windows。'
    }
    $system = Get-CimInstance Win32_ComputerSystem
    if ($Report) {
        $models = foreach ($processor in $processors) {
            if ($processor.Name) { (Format-WslDetail $processor.Name).Trim() } else { '未知型号' }
        }
        $cores = 0
        foreach ($processor in $processors) {
            if ($processor.NumberOfCores -lt 1) { $cores = '未知'; break }
            $cores += [int]$processor.NumberOfCores
        }
        Write-Host "  CPU 型号：$($models -join '、')"
        $counts = "物理核心总数：$cores；逻辑处理器：$($system.NumberOfLogicalProcessors)"
        try {
            $resources = Get-WslResources $system -Interactive:$Options.Interactive
            $Options.Resources = $resources
            Write-Host "  $counts；物理内存：$($resources.TotalGB) GiB"
            if ($resources.Problem) { Write-Host "  $($resources.Problem)" }
            else { Write-Host "  WSL 建议分配：$($resources.Processors) 个逻辑处理器，内存上限 $($resources.MemoryGB) GiB。" }
        } catch {
            Write-Host "  $counts"
            Write-Host '无法确认主机资源，暂不能给出分配建议。'
        }
    } elseif ($Options.Interactive) {
        # 即使保留已有配置也要提示低内存；探测失败只在确需新建配置时阻止继续。
        try { $Options.Resources = Get-WslResources $system -Interactive }
        catch { Write-Host '无法确认主机资源，暂不能给出分配建议。' }
    }
    # 虚拟机监控程序运行时，固件标记可能显示为假。
    if ($system.HypervisorPresent -eq $true) {
        return '监控程序已运行'
    }
    if (@($processors | Where-Object { $_.VirtualizationFirmwareEnabled -eq $false }).Count) {
        return '固件虚拟化未启用'
    }
    if (@($processors | Where-Object { $_.VirtualizationFirmwareEnabled -ne $true }).Count) {
        return '未知'
    }
    return '固件虚拟化已启用'
}

function Get-WslRuntime([string]$Path, [switch]$AllowOffline) {
    $service = Get-CimInstance Win32_Service -Filter "Name='WslService'"
    # 启动器本身不能证明已安装。先核对服务和随附内核，再决定能否查询版本。
    $runtime = '未检测到现代 WSL'
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) {
        if ($AllowOffline -and !$service) { Write-Host '  缺少系统启动器，仅可选择离线安装。' }
        else { $runtime = '缺少系统启动器' }
    } elseif ($service) {
        $runtime = '服务或内核无法确认'
        if ($service.StartMode -and $service.StartMode -ne 'Disabled' -and
            $service.PathName -match '^\s*"?([^"]+\\wslservice\.exe)"?(?:\s|$)') {
            $binary = $Matches[1]
            $kernel = Join-Path (Split-Path -LiteralPath $binary) 'tools\kernel'
            if ((Test-Path -LiteralPath $binary -PathType Leaf) -and
                (Test-Path -LiteralPath $kernel -PathType Leaf)) {
                $runtime = '服务和内核已安装'
            }
        }
    }
    if ($service) {
        $serviceState = switch ([string]$service.State) {
            'Running' { '运行中' }
            'Stopped' { '已停止' }
            default { '未知' }
        }
        Write-Host "  WslService 服务状态：$serviceState"
    }
    if ($runtime -ne '服务和内核已安装') { Write-Host "  WSL：$runtime" }
    return $runtime
}

function Start-WslComputeService {
    if (Test-WslAdministrator) {
        $launch = New-WslSystemLaunch -StartCompute
        return & $launch.Action
    }
    Wait-WslWindowNotice @(
        '启动 vmcompute 需要管理员权限。授权后自动尝试一次。'
        '看完结果，按回车关闭管理员窗口，回到这里。'
    ) '将弹出 UAC 提示，选择「是」继续。' '部署条件检查完成'
    try { return Start-WslSystemProcess -StartCompute }
    catch {
        $cause = $_.Exception.GetBaseException()
        if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode) { return $cause.NativeErrorCode }
        throw
    } finally { if ($wizardActivity) { $wizardActivity.Restart() } }
}

function Get-WslComputeService {
    try {
        $service = Get-CimInstance Win32_Service -Filter "Name='vmcompute'" -ErrorAction Stop
    } catch { return 'Unknown' }
    if ($null -eq $service) { return 'Missing' }
    if ($service.StartMode -eq 'Disabled') { return 'Disabled' }
    if ($service.StartMode -notin 'Manual', 'Auto') { return 'Unknown' }
    if ($service.State -eq 'Running') { return 'Running' }
    if ($service.State -eq 'Stopped') { return 'Stopped' }
    return 'Unknown'
}

function Get-WslPlatform([string]$FeatureState) {
    if (!$FeatureState) {
        $FeatureState = [string](Get-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform).State
    }
    $label = switch ($FeatureState) {
        'Enabled' { '已启用' }
        'Disabled' { '未启用' }
        'DisabledWithPayloadRemoved' { '未启用，组件文件已移除' }
        'EnablePending' { '待重启启用' }
        'DisablePending' { '待重启禁用' }
        default { '状态未知' }
    }
    return @{ State = $FeatureState; Label = $label }
}

function ConvertFrom-WslOutput([byte[]]$Bytes, [Text.Encoding]$Fallback) {
    # wsl.exe 重定向常输出无 BOM 的 UTF-16LE，不能先用控制台代码页解码再删零字节。
    if (!$Bytes.Length) { return '' }
    # 中文帮助可能以“用法”开头。检查换行或选项等 ASCII 字符的高字节，而不只检查首字符。
    if ($Bytes.Length % 2 -eq 0 -and (($Bytes[0] -eq 255 -and $Bytes[1] -eq 254) -or
        [array]::IndexOf($Bytes, [byte]0) -ge 0)) {
        return [Text.Encoding]::Unicode.GetString($Bytes).TrimStart([char]0xfeff)
    }
    try { return [Text.UTF8Encoding]::new($false, $true).GetString($Bytes).TrimStart([char]0xfeff) }
    catch { return $Fallback.GetString($Bytes) }
}

function Show-WslVersions([string]$Path, [string]$Runtime) {
    if ($Runtime -ne '服务和内核已安装') {
        Write-Host '  WSL 程序和内核版本：未查询'
        return
    }
    try {
        $result = Invoke-WslCommand $Path '--version'
        if ($result.Code -ne 0) {
            Write-Host "WSL 程序和内核版本：无法获取（--version 退出码 $($result.Code)）。"
            return
        }
        $program = $kernel = '无法识别'
        foreach ($line in $result.Text -split '\r?\n') {
            if ($line -match '^\s*WSL\s*(?:version|版本)\s*[:：]\s*(\d+(?:\.\d+)+(?:[-+][\w.-]+)?)\s*$') {
                $program = $Matches[1]
            } elseif ($line -match '^\s*(?:Kernel\s+version|内核\s*版本)\s*[:：]\s*(\d+(?:\.\d+)+(?:[-+][\w.-]+)?)\s*$') {
                $kernel = $Matches[1]
            }
        }
        Write-Host "  WSL 程序版本：$program；内核版本：$kernel"
    } catch {
        Write-Host 'WSL 程序和内核版本：查询失败，仍按本机服务和内核文件判断运行条件。'
    }
}

function Invoke-WslCommand([string]$Path, [string]$Arguments, [switch]$CaptureOutput) {
    $process = [Diagnostics.Process]::new()
    try {
        $process.StartInfo.FileName = $Path
        $process.StartInfo.UseShellExecute = $false
        $process.StartInfo.Arguments = $Arguments
        $process.StartInfo.RedirectStandardInput = $true
        # 安装已确认，后续不再询问。让系统安装器直接显示进度，不缓冲整段输出。
        $process.StartInfo.RedirectStandardOutput = $CaptureOutput -or ($Arguments -in '--help', '--version', '--list --quiet')
        $process.StartInfo.RedirectStandardError = ($Arguments -in '--version', '--list --quiet')
        [void]$process.Start()
        $process.StandardInput.Close()
        if ($process.StartInfo.RedirectStandardError) { $stderr = $process.StandardError.ReadToEndAsync() }
        $text = ''
        if ($process.StartInfo.RedirectStandardOutput) {
            $buffer = [IO.MemoryStream]::new()
            try {
                $process.StandardOutput.BaseStream.CopyTo($buffer)
                $text = ConvertFrom-WslOutput $buffer.ToArray() $process.StandardOutput.CurrentEncoding
            } finally { $buffer.Dispose() }
        }
        $process.WaitForExit()
        if ($process.StartInfo.RedirectStandardError) { $null = $stderr.GetAwaiter().GetResult() }
        return @{ Code = $process.ExitCode; Text = $text }
    } finally {
        $process.Dispose()
    }
}

function Test-WslConfigEntry([string]$Path) {
    # 枚举目录项而不打开目标，断开的链接也视为已有配置。
    return [IO.Directory]::GetFileSystemEntries([IO.Path]::GetDirectoryName($Path), '.wslconfig').Length -gt 0
}

function Get-WslResources($System, [switch]$Interactive) {
    $cpuCount = [int]$system.NumberOfLogicalProcessors
    $bytes = 0L
    try {
        foreach ($module in (Get-CimInstance Win32_PhysicalMemory -ErrorAction Stop)) {
            if ([long]$module.Capacity -le 0) { throw '内存模块容量未知' }
            $bytes += [long]$module.Capacity
        }
    } catch {
        $bytes = 0L
    }
    if (!$bytes) { $bytes = [long]$system.TotalPhysicalMemory }
    $totalGB = [math]::Floor($bytes / 1GB)
    if ($cpuCount -lt 1 -or $totalGB -lt 1) { throw '无法确认主机逻辑处理器数或物理内存。' }
    # 优先使用内存条容量；回退值可能扣除了硬件保留内存。用原始字节判档，整 GiB 作为输入上限。
    if ($Interactive -and $bytes -le 8GB) {
        Write-Host '提示：物理内存不超过 8 GiB，不建议启用 WSL，以免 Windows 内存不足。'
    }
    $resources = @{ Logical = $cpuCount; TotalGB = $totalGB; Bytes = $bytes }
    if ($cpuCount -lt 4 -or $totalGB -lt 4) {
        $resources.Problem = '新建配置至少需 4 个逻辑处理器和 4 GiB 内存，无合规分配建议。'
        return $resources
    }
    $resources.Processors = [math]::Max(4.0, [math]::Floor($cpuCount / 2))
    $resources.MemoryGB = [math]::Max(4.0, [math]::Floor($totalGB / 2))
    if ($Interactive -and $bytes -le 16GB) { $resources.MemoryGB = [math]::Min(6.0, $resources.MemoryGB) }
    return $resources
}

function Get-WslConfigContext([hashtable]$Options, [switch]$Interactive) {
    # 预览只需要配置文本，不解析实际目标，也不检查已有文件。
    $target = $null
    if (!$Options.Preview) {
        if ([string]::IsNullOrWhiteSpace($env:USERPROFILE)) { throw '未设置 USERPROFILE。' }
        $target = [IO.Path]::Combine($env:USERPROFILE, '.wslconfig')
        Write-Host "START 检查配置 $(Format-WslDetail $target)"
        if (Test-WslConfigEntry $target) {
            Write-Host 'OK 已有 .wslconfig 目录项，保持不变，忽略资源选项。'
            return @{ Path = $target; Keep = $true }
        }
    }
    $resources = $Options.Resources
    if (!$resources) { $resources = Get-WslResources (Get-CimInstance Win32_ComputerSystem) -Interactive:$Interactive }
    if ($resources.Problem) {
        if ($Interactive) { Write-Host "  主机：$($resources.Logical) 个逻辑处理器，$($resources.TotalGB) GiB 内存。" }
        throw $resources.Problem
    }
    if ($target -and $Interactive) { Write-Host 'OK 可以新建 .wslconfig。' }
    return @{ Path = $target; Resources = $resources }
}

function Get-WslConfigPlan([hashtable]$Options, [switch]$Interactive, [hashtable]$Context) {
    if (!$Context) { $Context = Get-WslConfigContext $Options -Interactive:$Interactive }
    elseif (!$Context.Keep -and (Test-WslConfigEntry $Context.Path)) {
        # 选择来源期间出现的新目录项也必须保留；原有项消失时仍不补建。
        Write-Host '已有 .wslconfig 目录项，保持不变，跳过资源设置。'
        return @{ Path = $Context.Path; Keep = $true }
    }
    if ($Context.Keep) { return $Context }
    $target = $Context.Path
    $resources = $Context.Resources
    $cpuCount = $resources.Logical
    $totalGB = $resources.TotalGB
    $cpu = $resources.Processors
    $memory = $resources.MemoryGB
    if ($Interactive) {
        Write-Host "  WSL 建议分配：$cpu 个逻辑处理器，内存上限 $memory GiB。"
        $cpu = Read-WslNumber '逻辑处理器数量' $cpuCount $cpu -Minimum 4
        if (!$cpu) { return }
        if ($resources.Bytes -le 8GB) { Write-Host '内存紧张，建议按 Q 退出，避免 Windows 卡顿。' }
        elseif ($resources.Bytes -le 16GB) { Write-Host "建议用 $memory GiB，给 Windows 和浏览器留些内存。" }
        else { Write-Host '建议用主机内存的一半，向下取整。' }
        Write-Host '这是上限，WSL 按需使用，不会一次占满。'
        $memory = Read-WslNumber '内存上限（GiB）' $totalGB $memory -Minimum 4
        if (!$memory) { return }
    }
    if ($Options.Processors) { $cpu = $Options.Processors }
    if ($Options.MemoryGB) { $memory = $Options.MemoryGB }
    if ($cpu -lt 4) { throw '-Processors 至少为 4。' }
    if ($memory -lt 4) { throw '-MemoryGB 至少为 4 GiB。' }
    if ($cpu -gt $cpuCount) { throw "-Processors 不能超过主机逻辑处理器数 $cpuCount。" }
    if ($memory -gt $totalGB) { throw "-MemoryGB 不能超过主机物理内存 $totalGB GiB。" }
    $suggestedSwap = [int][math]::Min(4.0, [math]::Max(1.0, [math]::Ceiling($memory / 8)))
    $swap = $suggestedSwap
    if ($Interactive) {
        Write-Host 'Swap 是虚拟机交换文件，内存紧张时会用到磁盘。'
        Write-Host '当前 Windows 用户的所有 WSL 2 发行版共用这个文件。'
        $swap = Read-WslNumber 'Swap 大小（GiB）' ([int]::MaxValue) $swap -AllowZero
        if ($null -eq $swap) { return }
    } elseif ($Options.ContainsKey('SwapGB')) { $swap = $Options.SwapGB }
    if ($swap -gt 2 * $suggestedSwap) {
        Write-Host '提示：Swap 超过建议值的两倍，会占用更多磁盘空间。'
        Write-Host '频繁交换可能拖慢系统，不能替代物理内存。'
    }
    $swapLabel = if ($swap -eq 0) { '禁用（0 GiB）' } else { "$swap GiB" }
    Write-Host "OK 主机：$cpuCount 个逻辑处理器，$totalGB GiB 内存。"
    Write-Host "  WSL 分配：$cpu 个逻辑处理器，内存上限 $memory GiB，Swap：$swapLabel。"
    $lines = @(
        '[wsl2]', 'networkingMode=nat', 'localhostForwarding=true', 'autoProxy=false',
        "processors=$cpu", "memory=${memory}GB", "swap=${swap}GB", '', '[experimental]', 'autoMemoryReclaim=gradual', ''
    )
    return @{ Path = $target; Text = $lines -join "`r`n"; Processors = $cpu; MemoryGB = $memory; SwapLabel = $swapLabel }
}

function Read-WslWizard {
    Write-Host "`nDebian 13 Agent 部署向导"
    Write-Host '  1  查看本机环境与 WSL 状态'
    Write-Host '  2  首次部署：按需安装 WSL，在 Dashboard 手动导入'
    Write-Host '  3  导入后首次启动或日常使用：打开 debian13-agent'
    Write-Host '  4  部署 WSL 工具（可选）'
    Write-Host '  5  离线升级已有实例的受管命令与官方配置'
    Write-Host '  0  退出'
    do {
        $choice = Read-WslLine '请选择 [回车默认 1，Q 退出]'
        if ($choice -in '0', 'q') { return }
        if ($choice.Length -eq 0 -or $choice -eq '1') { return @{ Check = $true } }
        if ($choice -eq '2') { return @{ Install = $true } }
        if ($choice -eq '3') { return @{ Launch = $true } }
        if ($choice -eq '4') { return @{ Tool = $true } }
        if ($choice -eq '5') { return @{ Upgrade = $true } }
        Write-Host '请输入 0、1、2、3、4 或 5。'
    } while ($true)
}

function Get-WslUpgradePayload {
    $expectedUpgradeHash = 'fcd8f35c708ccbe8daf476098b5a6572f764a4f01d57be56630a759dcef8aa02'
    $path = [IO.Path]::Combine((Get-WslFilesDirectory), 'upgrade-commands.py')
    if (![IO.File]::Exists($path) -or ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
        throw '升级附件不是普通文件。'
    }
    $bytes = [IO.File]::ReadAllBytes($path)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($hash -ne $expectedUpgradeHash) { throw '升级附件 SHA-256 校验失败。' }
    return @{ Bytes = $bytes; Hash = $expectedUpgradeHash }
}

function Get-WslUpgradeNames([string]$Path) {
    $list = Invoke-WslCommand $Path '--list --quiet'
    if ($list.Code -ne 0) { throw '查询发行版失败。' }
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($name in ($list.Text -split '\r?\n')) {
        if (!$name.Length) { continue }
        # 参数始终加双引号；排除引号、路径分隔符、选项及无法明确显示的名称。
        if ($name -match '\A[-\s]|\s\z|["\\/\p{Cc}\p{Cf}\p{Zl}\p{Zp}\uFFFD]' -or
            !$seen.Add($name.Normalize())) { throw '实例名称无效或重复。' }
        $name
    }
}

function Get-WslUpgradeIdentity([string]$Name) {
    # 有注册信息时，额外防止用户确认期间注销并同名重建。
    $root = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Lxss')
    if (!$root) { return '' }
    try {
        $identity = ''
        foreach ($key in $root.GetSubKeyNames()) {
            $guid = [guid]::Empty
            if (![guid]::TryParse($key, [ref]$guid)) { continue }
            $entry = $root.OpenSubKey($key)
            try { $registered = $entry.GetValue('DistributionName') }
            finally { if ($entry) { $entry.Dispose() } }
            if ([string]::Equals($registered, $Name, [StringComparison]::OrdinalIgnoreCase)) {
                if ($identity -or ![string]::Equals($registered, $Name, [StringComparison]::Ordinal)) {
                    throw '实例注册信息不明确。'
                }
                $identity = $guid.ToString()
            }
        }
        return $identity
    } finally { $root.Dispose() }
}

function Invoke-WslUpgradeProcess([string]$Path, [string]$Name, $Payload, [string]$Token) {
    $mode = if ($Token) { "apply $Token" } else { 'probe' }
    # 不把脚本路径传给 Linux；先验证完整的二进制输入，避免截断后执行部分脚本。
    # .NET Framework 创建重定向输入的 StreamWriter 时会启用 AutoFlush，可能先写入编码前导码。
    # 只识别与控制台输入编码和附件长度都吻合的一份前导码，仍按原始附件摘要验完整字节。
    $preamble = [BitConverter]::ToString([Console]::InputEncoding.GetPreamble()).Replace('-', '')
    $bootstrap = "import hashlib,sys;b=sys.stdin.buffer.read();p=bytes.fromhex('$preamble');" +
        "b=b[len(p):] if p and len(b)==$($Payload.Bytes.Length)+len(p) and b.startswith(p) else b;" +
        "hashlib.sha256(b).hexdigest()=='$($Payload.Hash)' or sys.exit(1);exec(compile(b,'upgrade-commands.py','exec'))"
    $command = "-d `"$Name`" -u root --cd / --exec /usr/bin/python3 -I -S -B -c `"$bootstrap`" $mode"
    $info = [Diagnostics.ProcessStartInfo]::new($Path, $command)
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($Path)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $process = Start-WslClientProcess $info
    try {
        $stdout = $process.StandardOutput.BaseStream
        $stderr = $process.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
        $pipe = $process.StandardInput.BaseStream
        # 单行协议最多缓存 4 KiB，额外一字节用于识别超限。并行写入，避免双向管道互等。
        $buffer = [byte[]]::new(4097)
        $size = 0
        $overflow = $null
        $send = $pipe.WriteAsync($Payload.Bytes, 0, $Payload.Bytes.Length)
        $pending = $true
        try {
            while ($size -lt $buffer.Length) {
                $read = $stdout.ReadAsync($buffer, $size, $buffer.Length - $size)
                if ($pending -and [Threading.Tasks.Task]::WaitAny($send, $read) -eq 0) {
                    $pipe.Close()
                    $pending = $false
                }
                $count = $read.GetAwaiter().GetResult()
                if (!$count) { break }
                $size += $count
            }
            if ($size -eq $buffer.Length) { $overflow = $stdout.CopyToAsync([IO.Stream]::Null) }
            if ($pending) { [void][Threading.Tasks.Task]::WaitAny($send) }
        } finally { $pipe.Close() }
        $process.WaitForExit()
        if ($overflow) { $null = $overflow.GetAwaiter().GetResult() }
        $null = $stderr.GetAwaiter().GetResult()
        $null = $send.GetAwaiter().GetResult()
        if ($overflow) { throw '升级回复过长。' }
        return @{ Code = $process.ExitCode; Text = [Text.Encoding]::ASCII.GetString($buffer, 0, $size) }
    } finally { $process.Dispose() }
}

function Write-WslUpgradeField([string]$Label, [string]$Value) {
    # 非 ASCII 按每个 UTF-16 码元两列估算。续行带固定标识，不截断或拆开代理对。
    $line = $Label
    $width = ($Label -replace '[^\x00-\x7f]', 'xx').Length
    for ($i = 0; $i -lt $Value.Length; $i += $length) {
        $length = if ([char]::IsSurrogatePair($Value, $i)) { 2 } else { 1 }
        $columns = if ([int]$Value[$i] -lt 128) { 1 } else { 2 * $length }
        if ($width + $columns -gt 78) {
            Write-Host $line
            $line = '    | '
            $width = $line.Length
        }
        $line += $Value.Substring($i, $length)
        $width += $columns
    }
    Write-Host $line
}

function Show-WslUpgradeZshGuide {
    Write-Host '  个人扩展默认路径为 ~/.config/zsh/99.local.sh，自动加载，不要再手动加载。'
    Write-Host '  自定义 XDG_CONFIG_HOME 时，使用该目录下的 zsh/99.local.sh。'
}

function ConvertFrom-WslUpgradeResult($Reply, [switch]$Apply, [switch]$CleanupOnly) {
    $line = $Reply.Text -creplace '\r?\n\z', ''
    if ($Reply.Code -eq 0) {
        # 18 项各有两层，另有 13 个系统组件和 6 份元数据；全新建库还会创建 config 和 index。
        $probe = '\AUPGRADE:(?:PLAN:(?<token>[0-9a-f]{64}):(?<files>[1-9]?[0-9])|CURRENT)' +
            ':(?<from>[0-9a-f]{40}):(?<to>[0-9a-f]{40}):(?<merged>[1-9]?[0-9]):(?<kept>[1-9]?[0-9]):(?<resume>[01])(?<init>:INIT)?\z'
        if (!$Apply -and $line -cmatch $probe) {
            $limit = if ($Matches.init) { 57 } else { 55 }
            if ([int]$Matches.files -gt $limit -or ([int]$Matches.merged + [int]$Matches.kept) -gt 36 -or
                (!$Matches.token -and ($Matches.init -or $Matches.resume -ne '0' -or $Matches.from -cne $Matches.to))) {
                throw '无效升级统计或版本状态。'
            }
            if ($Matches.token -and $Matches.files -eq '0' -and $Matches.resume -ne '1') {
                throw '无效升级计划：仅中断续升允许零变更。'
            }
            return @{
                Code = 0; Token = $Matches.token; Count = [int]$Matches.files
                From = $Matches.from; To = $Matches.to; Merged = [int]$Matches.merged
                Kept = [int]$Matches.kept; Resume = $Matches.resume -eq '1'; Init = [bool]$Matches.init
            }
        }
        if ($Apply -and $line -cmatch '\AUPGRADE:UPDATED\z') {
            if ($CleanupOnly) {
                return @{ Code = 0; Message = '已核验并清理待决事务，未重新升级。旧备份仍需单独核对。' }
            }
            return @{ Code = 0; Message = '离线升级完成。Zsh 配置在新终端生效。请用 just -g 查看命令。' }
        }
    } elseif ($Reply.Code -eq 2) {
        if ($line -cmatch '\AUPGRADE:UNSUPPORTED\z') {
            return @{ Code = 2; Message = '所选实例不支持此升级。请核对镜像版本。' }
        }
        if ($line -cmatch '\AUPGRADE:CHANGED\z') {
            return @{ Code = 2; Protect = $true; Message = "实例状态已变化，不能据此判断哪些文件已写入。`n请维护者先核对原进程、实例身份和配置变化，再决定能否重新检查。" }
        }
        if ($line -cmatch '\AUPGRADE:BASELINE\z') {
            return @{ Code = 2; Message = "无法识别原版或已安装的官方历史。请维护者核对基线。`n不要盲目建库或借用其他实例的模板历史。" }
        }
        if ($line -cmatch '\AUPGRADE:SOURCE\z') {
            return @{ Code = 2; Message = "chezmoi 来源目录缺失或不安全。`n请保留活动配置和备份，请维护者核对来源目录、属主和权限，不要自行重建。" }
        }
        if ($line -cmatch '\AUPGRADE:REPOSITORY\z') {
            return @{ Code = 2; Message = "无法确认是安全空仓，或仓库异常、缺少索引，不适合自动建库。`n请保留 .git、索引、来源、活动配置和备份，交维护者核对。`n不要手动 git init、重置索引或删除锁文件。" }
        }
        if ($line -cmatch '\AUPGRADE:BRANCH\z') {
            return @{ Code = 2; Message = "分支冲突或仓库状态不兼容。`n请保留并核对 main、stable、latest 和暂存区及未提交修改。`n先查未完成的 Git 操作，不要强制切换、重置或删除分支与锁。" }
        }
        if ($line -cmatch '\AUPGRADE:PENDING\z') {
            return @{ Code = 2; Protect = $true; Message = "遗留升级事务不符或尚待核对，不能自动续升。`n请保留 /etc/.debian13-upgrade-pending.json 和相关锁。" }
        }
        if ($line -cmatch '\AUPGRADE:(CONFLICT|DEPENDENCY|MERGE|MISSING)(?::([A-Za-z0-9._@+/-]+))?\z') {
            $kind = $Matches[1]
            $file = $Matches[2]
            if (!$file -and $kind -ne 'CONFLICT') { throw '缺少升级路径。' }
            if ($file) {
                if ($file -match '(?:\A|/)\.{0,2}(?:/|\z)') { throw '无效升级路径。' }
                if ($kind -eq 'DEPENDENCY') {
                    Write-WslUpgradeField '  所需路径：/' $file
                    return @{ Code = 2; Message = '缺少升级所需的能力。请核对上述路径及依赖版本。' }
                }
                if ($kind -eq 'MISSING') {
                    Write-WslUpgradeField '  缺失路径：/' $file
                    return @{ Code = 2; Message = "旧配置缺失，无法判断是否有意删除，不自动补写。`n请保留现场和备份，交维护者比对来源与活动配置，不要盲目恢复。" }
                }
                Write-WslUpgradeField '  冲突文件：/' $file
                if ($kind -eq 'MERGE') {
                    Write-Host '  请分别备份来源和活动文件，对照上次与新版模板。不要用配置恢复代替合并。'
                    if ($file -cin 'home/agent/.zshrc','home/agent/.local/share/chezmoi/dot_zshrc') {
                        Write-Host '  请检查文件是否缺失，先备份并比对旧 .zshrc 和对应的 chezmoi 来源。'
                        Show-WslUpgradeZshGuide
                        return @{ Code = 2; Message = '.zshrc 或其来源无法安全合并，未覆盖现有文件。' }
                    }
                    if ($file -cin 'home/agent/.config/zsh/50.aliases.sh','home/agent/.local/share/chezmoi/dot_config/zsh/50.aliases.sh') {
                        Write-Host '  请检查新增片段 50.aliases.sh 是否与个人文件同名，不要直接删除。'
                        Show-WslUpgradeZshGuide
                    }
                    return @{ Code = 2; Message = '来源或活动文件无法安全合并，已保留原件。请先核对差异。' }
                }
            }
            return @{ Code = 2; Message = "文件或路径状态冲突，未覆盖冲突项。`n请保留原件，核对类型、属主和权限，不要强制覆盖。" }
        }
    } elseif ($Reply.Code -eq 1) {
        if ($Apply -and $line -cmatch '\AUPGRADE:CLEANUP_FAILED\z') {
            $message = if ($CleanupOnly) { '核验通过，但待决事务未完全清理。不要重复清理。' }
                       else { '已更新且验证通过，新版已生效，但未完全清理。不要重复升级。' }
            return @{ Code = 1; Protect = $true; Message = $message }
        }
        if ($Apply -and $line -cmatch '\AUPGRADE:ROLLBACK_FAILED\z') {
            return @{ Code = 1; Protect = $true; Message = '操作失败，回滚不完整。现场可能只恢复了一部分，请停止写入。' }
        }
        if ($line -cmatch '\AUPGRADE:FAILED\z') {
            if (!$Apply) { return @{ Code = 1; Message = '只读检查失败，请核对实例和升级附件。' } }
            $message = if ($CleanupOnly) { '清理失败，待决事务状态需核对。' } else { '升级执行失败，需核对文件和事务状态。' }
            return @{ Code = 1; Protect = $true; Message = $message }
        }
    }
    throw '升级结果无效。'
}

function Show-WslUpgradeSummary([string]$Name, $Plan) {
    # 把本次决定所需的信息放在提示前；答错重显，避免长说明把目标和风险推出屏幕。
    Write-WslUpgradeField '  目标实例：' $Name
    $from = $Plan.From.Substring(0, 12)
    $to = $Plan.To.Substring(0, 12)
    if ($from -ceq $to -and $Plan.From -cne $Plan.To) {
        Write-Host "  原模板版本：  $($Plan.From)"
        Write-Host "  目标模板版本：$($Plan.To)"
    } else { Write-Host "  模板版本：$from → $to" }
    $resume = if ($Plan.Resume) { '是' } else { '否' }
    Write-Host "  中断续升：$resume。实际待写 $($Plan.Count) 个文件（含变更的版本元数据）。"
    Write-Host "  三方合并 $($Plan.Merged) 个文件，仅用户修改的文件保留 $($Plan.Kept) 个。"
    if (!$Plan.Token) { return }
    if ($Plan.Count -eq 0) {
        Write-Host '  只核验并清理上次的待决事务，不重写组件、配置或分支。'
    } else {
        if ($Plan.Init) {
            if ($Plan.Resume) { Write-Host '  本次将离线建立本地配置历史；续升时若已建立，则只复核。' }
            else { Write-Host '  本次将离线建立本地配置历史。' }
            Write-Host '  stable 基于可信旧版官方模板，latest 对照官方新版。不提交个人内容。'
        }
        Write-Host '  警告：13 个专属系统组件中有差异的直接覆盖，自改内容会丢失。'
    }
    Write-Host '  请先关闭配置中心、停止改动文件并备份实例。'
    if ($Plan.Resume) {
        Write-Host '  旧备份可能含私人配置，续升后仍需维护者核对，不要批量删除。'
    }
}

function Invoke-WslUpgradeMenu {
    Write-Host "`nSTART 离线升级已有实例的受管命令与官方配置"
    $failure = '无法核对实例列表。请检查 WSL 和实例名称是否有效、唯一。'
    $applying = $false
    try {
        $path = Get-WslSystemPath
        if ((Get-WslRuntime $path 6>$null) -ne '服务和内核已安装') {
            return @{ Code = 2; Message = '现代 WSL 尚未就绪，请返回主菜单选 1 排查。' }
        }
        $names = @(Get-WslUpgradeNames $path)
        if (!$names.Count) { return @{ Code = 2; Message = '未找到 WSL 实例，请先导入。' } }
        Write-Host 'OK 已列出 WSL 实例。请只选择由本镜像导入且可信的实例。'
        Write-Host '  将以实例内的 root 身份进行只读检查，可能启动所选实例和自启服务。'
        for ($i = 0; $i -lt $names.Count; $i++) { Write-WslUpgradeField "  $($i + 1)  " $names[$i] }
        do {
            $choice = Read-WslLine '输入一个实例编号 [无默认，0 返回，Q 退出]'
            if ($choice -eq '0') { return @{ Back = $true } }
            if ($choice -eq 'q') { return @{ Cancelled = $true; Code = 0; Message = '已取消升级。' } }
            $index = ConvertTo-WslNumber $choice
            if ($index -and $index -le $names.Count) { break }
            Write-Host "请输入 1 到 $($names.Count) 之间的一个编号，或输入 0 返回、Q 退出。"
        } while ($true)
        $name = $names[$index - 1]
        $identity = Get-WslUpgradeIdentity $name
        Write-Host 'START 校验 files/upgrade-commands.py'
        $failure = '升级附件缺失或 SHA-256 校验失败。请核对交付包。'
        $payload = Get-WslUpgradePayload
        Write-Host 'OK 校验通过。'
        Write-WslUpgradeField 'START 只读检查：' $name
        $failure = '无法确认检查结果。请核对实例和升级附件。'
        $plan = ConvertFrom-WslUpgradeResult (Invoke-WslUpgradeProcess $path $name $payload)
        if ($plan.Code -ne 0) { return $plan }
        Write-Host 'OK 只读检查完成。'
        if (!$plan.Token) {
            Show-WslUpgradeSummary $name $plan
            return @{ Code = 0; Message = '已匹配交付包的模板版本，保留本地自定义，无需升级。' }
        }
        $cleanup = $plan.Count -eq 0
        $action = if ($cleanup) { '清理待决事务' } else { '升级' }
        if (!$cleanup) {
            Write-Host '  更新受管命令、Zsh 和用户单元。chezmoi 来源和活动配置分别三方合并。'
            if (!$plan.Init) {
                Write-Host '  stable 为工作分支，保留 main。latest 仅供对照 18 项官方模板。'
                Write-Host '  保留历史和工作修改，不自动提交或重置暂存区。'
            }
            Write-Host '  不动凭据、项目、个人设置、.p10k.zsh 和 99.local.sh。'
            Write-Host '  不重装系统，不升级 Debian 软件包或应用本体，不重跑初始化。'
            Write-Host '  不重启服务。内存与共享服务变更在用户管理器重载、服务下次启动后生效。'
        }
        Write-Host '  组件清单见 files/快速开始.md，排障见 files/常见问题与排障.md。'
        $prompt = if ($cleanup) { '确认仅清理待决事务？' } else { '确认升级此实例？' }
        do {
            Show-WslUpgradeSummary $name $plan
            $answer = Read-WslLine "$prompt [y/N，回车取消，Q 退出]" '检查已结束，请核对计划再确认。'
            if ($answer -match '\A[ynq]?\z') { break }
            Write-Host '请输入 Y、N 或 Q。回车默认取消。'
        } while ($true)
        if ($answer -ne 'y') {
            return @{ Cancelled = $true; Back = ($answer -ne 'q'); Code = 0; Message = "已取消$action，本次未写入。" }
        }
        Write-WslUpgradeField "START 复核并${action}：" $name
        $failure = "无法复核实例，未执行$action。"
        if ([array]::IndexOf(@(Get-WslUpgradeNames $path), $name) -lt 0 -or
            (Get-WslUpgradeIdentity $name) -cne $identity) {
            return @{ Code = 2; Message = '所选实例已消失或身份变化，请重新选择。' }
        }
        $applying = $true
        $failure = "${action}结果未知。无法确认执行或回滚状态，请停止写入。"
        $result = ConvertFrom-WslUpgradeResult (Invoke-WslUpgradeProcess $path $name $payload $plan.Token) -Apply -CleanupOnly:$cleanup
        if ($result.Code -eq 0) { Write-Host "OK ${action}核验通过。" }
        return $result
    } catch [IO.EndOfStreamException] { throw }
    catch { return @{ Code = 1; Message = $failure; Protect = $applying } }
}

function Read-WslTool {
    Write-Host "`n部署 WSL 工具"
    Write-Host '选择后将校验便携包，解压到脚本旁或校验复用已有程序。不覆盖、不启动。'
    Write-Host '  1  WSL Dashboard'
    Write-Host '  2  Zed'
    Write-Host '  0  返回主菜单'
    do {
        $tool = Read-WslLine '请选择 [0 或回车返回主菜单，Q 取消并退出]' -TerminalOnly
        if ($tool -in '0','') { return '0' }
        if ($tool -in '1','2','q') { return $tool }
        Write-Host '请输入 1 或 2，或按回车返回主菜单。'
    } while ($true)
}

function Invoke-WslTool([hashtable]$Workspace) {
    $tool = Read-WslTool
    if ($tool -eq '0') { return @{ Back = $true } }
    if ($tool -eq 'q') { return @{ Cancelled = $true; Code = 0; Message = '已取消部署工具。' } }
    $locks = [Collections.Generic.List[IO.FileStream]]::new()
    try {
        if ($tool -eq '1') {
            $package = Get-WslDashboardPackage -PrepareOnly
            $entry = Open-WslDashboard $package -PrepareOnly -Workspace $Workspace
            $guide = 'WSL Dashboard 已就绪，可双击打开'
        } else {
            Write-Host 'START 校验并准备便携 Zed'
            $root = Get-WslPortableZed $locks $Workspace -PrepareOnly
            $entry = [IO.Path]::Combine($root, 'Start-Zed.cmd')
            $guide = 'Zed 已就绪，可双击连接已导入的 debian13-agent 实例'
        }
        Write-Host 'OK 便携工具校验通过，未启动。'
        return @{ Code = 0; Message = "${guide}：$(Format-WslDetail $entry)" }
    } catch {
        return @{ Code = 1; Message = "工具部署失败，未启动：$(Format-WslDetail $_.Exception.Message)" }
    } finally { foreach ($stream in $locks) { $stream.Dispose() } }
}

function Get-WslToolDirectory([string]$Name) {
    $parent = [IO.Directory]::GetParent((Get-WslFilesDirectory))
    if (!$parent -or !$parent.Exists) { throw '脚本所在目录不存在。' }
    $path = [IO.Path]::Combine($parent.FullName, $Name)
    $attributes = [IO.DirectoryInfo]::new($path).Attributes
    if ([int]$attributes -ne -1 -and (($attributes -band [IO.FileAttributes]::ReparsePoint) -or
        !($attributes -band [IO.FileAttributes]::Directory))) {
        throw '便携程序目标不是普通目录，拒绝写入或复用。'
    }
    return $path
}

function Get-WslClientRoot {
    $root = [Environment]::GetFolderPath('LocalApplicationData')
    if (![IO.Path]::IsPathRooted($root)) { throw '找不到当前用户的本地应用目录。' }
    return $root
}

function Get-WslTerminalPath {
    # 只使用当前用户的应用执行别名，不从 PATH 或当前工作目录查找 wt.exe。
    $apps = [IO.Path]::Combine((Get-WslClientRoot), 'Microsoft', 'WindowsApps')
    foreach ($name in 'Microsoft.WindowsTerminal_8wekyb3d8bbwe\wt.exe','wt.exe') {
        $path = [IO.Path]::Combine($apps, $name)
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if ($item -and !$item.PSIsContainer -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
            $item.LinkType -notin 'SymbolicLink','Junction') { return $path }
    }
}

function Get-WslClientPackage($Spec, [string]$Pattern) {
    if ($Spec -isnot [pscustomobject] -or $Spec.fileName -isnot [string] -or $Spec.fileName -cnotmatch $Pattern -or
        $Spec.sha256 -isnot [string] -or $Spec.sha256 -cnotmatch '\A[0-9a-fA-F]{64}\z') { throw '附件定义缺失或无效。' }
    $path = [IO.Path]::Combine((Get-WslFilesDirectory), $Spec.fileName)
    if (![IO.File]::Exists($path) -or ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
        throw '缺少普通附件文件。'
    }
    return $path
}

function Show-WslManualInstaller([string]$Client) {
    try {
        if ($Client -eq '2') {
            $spec = (Get-WslPackages).Terminal
            $pattern = '\AMicrosoft\.WindowsTerminal_[0-9]+(?:\.[0-9]+){3}_8wekyb3d8bbwe\.msixbundle\z'
        } else {
            $spec = (Get-WslPackages).Zed
            $pattern = '\Azed#[0-9]+\.[0-9]+\.[0-9]+#[0-9a-fA-F]+\.exe\z'
        }
        $path = Get-WslClientPackage $spec $pattern
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'SHA-256 不符。' }
        Write-Host "  可选安装包 SHA-256 校验通过：$(Format-WslDetail $path)"
        if ($Client -eq '2') { Write-Host '  可手动双击安装 Windows Terminal，再回到启动菜单选 2。' }
        else { Write-Host '  若希望使用安装版，可手动双击安装 Zed；已有安装版则跳过。' }
    } catch { Write-Host "  未提供可核验的安装包，请勿运行未核验附件。$(Format-WslDetail $_.Exception.Message)" }
    if ($Client -eq '3') {
        Write-Host '  安装版请手动选择 Remote Projects → Add WSL Distro → debian13-agent → /home/agent，再打开内置终端。'
    }
}

function Assert-WslZedPath([string]$Relative) {
    foreach ($part in $Relative.Split('/')) {
        if (!$part -or $part -match '[\\:*?"<>|\p{Cc}]|[. ]$|^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            throw '便携 Zed 包含非法相对路径。'
        }
    }
}

function Assert-WslZedTree([string]$Root, [hashtable]$Files, $Locks) {
    # 不跟随重解析点，也不遍历或修改用户的 data 内容。不可变区域不接受额外文件。
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($Root)
    $count = 0
    while ($pending.Count) {
        $dir = [IO.DirectoryInfo]::new($pending.Pop())
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Zed 目录含重解析点。' }
        foreach ($entry in $dir.GetFileSystemInfos()) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Zed 文件含重解析点。' }
            $relative = $entry.FullName.Substring($Root.Length + 1).Replace('\','/')
            if ($entry -is [IO.DirectoryInfo]) {
                if ($relative -ne 'data') { $pending.Push($entry.FullName) }
                continue
            }
            if (!$Files.ContainsKey($relative)) { throw "Zed 含清单外文件：$relative" }
            $stream = [IO.File]::OpenRead($entry.FullName)
            try {
                if ((Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ne $Files[$relative]) {
                    throw "Zed 程序文件不符：$relative"
                }
                # 已发布目录中的不可变程序一直以只读方式锁定到启动，不能在阅读提示时被换包。
                if ($null -ne $Locks) { $Locks.Add($stream); $stream = $null }
            } finally { if ($stream) { $stream.Dispose() } }
            $count++
        }
    }
    if ($count -ne $Files.Count) { throw 'Zed 程序文件缺失。' }
}

function Expand-WslZed($Archive, [string]$Root, [hashtable]$Files, [hashtable]$Workspace) {
    $stage = $Root + '.tmp-' + [guid]::NewGuid().ToString('N')
    [void][IO.Directory]::CreateDirectory($stage)
    $Workspace.Status = "待清理：$(Format-WslDetail $stage)"
    try {
        foreach ($entry in $Archive.Entries) {
            $relative = $entry.FullName -replace '/$', ''
            Assert-WslZedPath $relative
            $path = [IO.Path]::Combine($stage, $relative.Replace('/', [IO.Path]::DirectorySeparatorChar))
            if ($entry.FullName.EndsWith('/')) { [void][IO.Directory]::CreateDirectory($path); continue }
            if ($relative -notlike 'data/*' -and !$Files.ContainsKey($relative)) { throw 'Zed ZIP 含清单外文件。' }
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
            $stream = [IO.File]::Open($path, 'CreateNew', 'Write', 'None')
            try {
                $reader = $entry.Open()
                try { $reader.CopyTo($stream) } finally { $reader.Dispose() }
            } finally { $stream.Dispose() }
        }
        Assert-WslZedTree $stage $Files
        [IO.Directory]::Move($stage, $Root)
        $stage = $null
    } finally {
        if ($stage) { [IO.Directory]::Delete($stage, $true) }
        $Workspace.Status = '已清理'
    }
}

function Get-WslZedLocation {
    $spec = (Get-WslPackages).Zed.portable
    if ($null -eq $spec) { throw '本发行版尚无已核验的便携 Zed 启动器，请使用 PowerShell 或 Windows Terminal。' }
    $zip = Get-WslClientPackage $spec '\AZed-[0-9]+\.[0-9]+\.[0-9]+-Portable-x64\.zip\z'
    $root = Get-WslToolDirectory ([IO.Path]::GetFileNameWithoutExtension($zip))
    return @{ Spec = $spec; Zip = $zip; Root = $root }
}

function Get-WslPortableZed($Locks, [hashtable]$Workspace, [switch]$PrepareOnly) {
    $location = Get-WslZedLocation
    $spec = $location.Spec
    $zip = $location.Zip
    $root = $location.Root
    if ($spec.files -isnot [pscustomobject]) { throw '缺少便携 Zed 文件清单。' }
    $files = @{}
    foreach ($prop in $spec.files.PSObject.Properties) {
        Assert-WslZedPath $prop.Name
        if ($prop.Name -like 'data/*' -or $prop.Value -isnot [string] -or $prop.Value -cnotmatch '\A[0-9a-fA-F]{64}\z') {
            throw '便携 Zed 文件清单无效。'
        }
        $files.Add($prop.Name, $prop.Value)
    }
    if (!$files['Zed.exe'] -or !$files['bin/zed.exe']) { throw '便携 Zed 清单缺少程序入口。' }
    if ($PrepareOnly -and !$files['Start-Zed.cmd']) { throw '便携 Zed 清单缺少 Start-Zed.cmd。' }
    $file = [IO.File]::OpenRead($zip)
    try {
        if ((Get-FileHash -InputStream $file -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'Zed ZIP SHA-256 不符。' }
        if (![IO.Directory]::Exists($root)) {
            Add-Type -AssemblyName System.IO.Compression
            $file.Position = 0
            $archive = [IO.Compression.ZipArchive]::new($file, [IO.Compression.ZipArchiveMode]::Read)
            try { Expand-WslZed $archive $root $files $Workspace } finally { $archive.Dispose() }
        }
        Assert-WslZedTree $root $files $Locks
    } finally { $file.Dispose() }
    return $root
}

function Start-WslClientProcess($Info) {
    return [Diagnostics.Process]::Start($Info)
}

function Get-WslZedServerScript {
    # 不经过登录脚本或 shell。所有文件操作都相对已打开的目录，拒绝跟随链接。
    return @'
import gzip, hashlib, os, pwd, secrets, shutil, stat, sys

mode, version, digest = sys.argv[1:]
if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != "agent":
    sys.exit("expected agent")
target = "zed-remote-server-stable-" + version
directory = os.O_DIRECTORY | os.O_NOFOLLOW

def verify(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as binary:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            sys.exit("not a regular file: " + name)
        header = binary.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[16:18] not in (b"\x02\x00", b"\x03\x00") or header[18:20] != b"\x3e\x00":
            sys.exit("not an x86_64 ELF executable: " + name)
        binary.seek(0)
        if hashlib.file_digest(binary, "sha256").hexdigest() != digest:
            sys.exit("SHA-256 mismatch: " + name)
        if not os.access(name, os.X_OK, dir_fd=folder, follow_symlinks=False):
            sys.exit("not executable: " + name)

def prepare():
    home = os.open("/home/agent", directory)
    if mode == "install":
        try:
            os.mkdir(".zed_server", 0o700, dir_fd=home)
        except FileExistsError:
            pass
    try:
        folder = os.open(".zed_server", directory, dir_fd=home)
    except FileNotFoundError:
        return "Absent"
    try:
        verify(folder, target)
        return "Ready"
    except FileNotFoundError:
        if mode == "check":
            return "Absent"
    temp = ".server-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        # Windows PowerShell 5.1 创建标准输入流时可能先写入 UTF-8 前导字节。
        stream = sys.stdin.buffer
        if stream.peek(3).startswith(b"\xef\xbb\xbf"):
            stream.read(3)
        with os.fdopen(fd, "wb") as out, gzip.GzipFile(fileobj=stream, mode="rb") as archive:
            shutil.copyfileobj(archive, out, 1024 * 1024)
            out.flush()
            os.fchmod(fd, 0o700)
        verify(folder, temp)
        # 硬链接发布不替换任何已有目录项；并发发布时也要核实最终文件。
        try:
            os.link(temp, target, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            result = "Installed"
        except FileExistsError:
            result = "Ready"
        verify(folder, target)
        return result
    finally:
        os.unlink(temp, dir_fd=folder)

print("ZED_SERVER:" + prepare())
'@
}

function Invoke-WslZedServer($Spec, [IO.Stream]$Archive) {
    $mode = if ($Archive) { 'install' } else { 'check' }
    $script = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((Get-WslZedServerScript)))
    $command = '-d debian13-agent -u agent --cd /home/agent --exec /usr/bin/python3 -I -S -B -c "import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))"'
    $wsl = Get-WslSystemPath
    $info = [Diagnostics.ProcessStartInfo]::new($wsl, "$command $script $mode $($Spec.version) $($Spec.binarySha256)")
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($wsl)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = Start-WslClientProcess $info
    try {
        # 同时排空两路输出。直接写底层管道，避免文本编码或换行破坏 gzip。
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $pipe = $process.StandardInput.BaseStream
        $writeError = $null
        try { if ($Archive) { $Archive.CopyTo($pipe) } }
        catch { $writeError = $_.Exception.Message }
        finally { $pipe.Close() }
        $process.WaitForExit()
        $text = $stdout.GetAwaiter().GetResult().Trim()
        $errorText = $stderr.GetAwaiter().GetResult().Trim()
        if ($process.ExitCode -ne 0 -or $text -cnotmatch '\AZED_SERVER:(Ready|Installed|Absent)\z') {
            $detail = Format-WslDetail "$errorText $text $writeError"
            throw "Zed 服务端 $mode 失败（退出码=$($process.ExitCode)）：$detail"
        }
        # 并发安装已完成时，接收端可能在写完前关闭管道；只接受已复核的 Ready。
        if ($writeError -and $Matches[1] -ne 'Ready') { throw "Zed 服务端传输失败：$writeError" }
        return $Matches[1]
    } finally { $process.Dispose() }
}

function Install-WslZedServer {
    $zed = (Get-WslPackages).Zed
    $spec = $zed.server
    if ($null -eq $spec) { return 'Missing' }
    if ($spec -isnot [pscustomobject] -or $spec.fileName -cne 'zed-remote-server-linux-x86_64.gz' -or
        $spec.version -isnot [string] -or $spec.version -cnotmatch '\A([0-9]+\.[0-9]+\.[0-9]+)\+stable\.[0-9]+\.[0-9a-f]{40}\z' -or
        $zed.portable.fileName -cne "Zed-$($Matches[1])-Portable-x64.zip" -or
        $spec.binarySha256 -isnot [string] -or $spec.binarySha256 -cnotmatch '\A[0-9a-f]{64}\z' -or
        $spec.sha256 -isnot [string] -or $spec.sha256 -cnotmatch '\A[0-9a-f]{64}\z') {
        throw 'Zed 服务端附件定义无效或与便携版版本不符。'
    }
    if (![IO.Directory]::GetFileSystemEntries((Get-WslFilesDirectory), $spec.fileName).Length) { return 'Missing' }
    $path = Get-WslClientPackage $spec '\Azed-remote-server-linux-x86_64\.gz\z'
    $archive = [IO.File]::OpenRead($path)
    try {
        if ((Get-FileHash -InputStream $archive -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'Zed 服务端附件 SHA-256 不符。' }
        $state = Invoke-WslZedServer $spec
        if ($state -eq 'Ready') { return $state }
        if ($state -ne 'Absent') { throw '无法确认 Zed 服务端状态。' }
        $archive.Position = 0
        $state = Invoke-WslZedServer $spec $archive
        if ($state -notin 'Ready','Installed') { throw '未能补齐 Zed 服务端。' }
        return $state
    } finally { $archive.Dispose() }
}

function Get-WslNativeClientPath([string]$Path) {
    # Sysnative 仅对 32 位宿主有效，64 位 Terminal 和 Zed 需要原生系统目录。
    return $Path -replace '\\Sysnative\\wsl\.exe$', '\System32\wsl.exe'
}

function Get-WslClientTarget([string]$Path) {
    try {
        if (!$Path) { $Path = Get-WslSystemPath }
        $runtime = Get-WslRuntime $Path 6>$null
        if ($runtime -eq '未检测到现代 WSL') {
            return @{ Code = 2; Message = '未安装现代 WSL，请返回主菜单选 2 安装。' }
        }
        if ($runtime -ne '服务和内核已安装') {
            return @{ Code = 2; Message = "无法确认 WSL 状态（$runtime），请返回主菜单选 1 排查。" }
        }
    } catch {
        return @{ Code = 1; Message = "无法确认 WSL 状态，请返回主菜单选 1 排查。$(Format-WslDetail $_.Exception.Message)" }
    }
    try {
        $list = Invoke-WslCommand $Path '--list --quiet'
        if ($list.Code -ne 0) { throw "退出码=$($list.Code)。" }
    } catch {
        return @{ Code = 1; Message = "查询发行版列表失败，无法确认实例状态。请返回主菜单选 1 排查。$(Format-WslDetail $_.Exception.Message)" }
    }
    if ([array]::IndexOf(($list.Text -split '[\r\n]+'), 'debian13-agent') -lt 0) {
        return @{ Code = 2; Message = '未找到 debian13-agent，未启动其他实例。请返回主菜单选 2，在 Dashboard 中按此名称手动导入。' }
    }
    return @{ Code = 0; Path = $Path }
}

function Get-WslWindowsRoot {
    return [IO.Path]::GetDirectoryName([Environment]::SystemDirectory)
}

function Invoke-WslWindowsBinding([string]$Path) {
    Write-Host 'START 检查 debian13-agent 的 Windows 互操作入口'
    $prefix = '-d debian13-agent -u root --cd / --exec'
    # 新旧镜像共用 v1 标记。缺少工具时排除新版的预置链接、绑定和配置，
    # 即使链接目标尚未挂载也要识别。grep 只有返回 1 才表示确实未匹配。
    $probe = 'test ! -L /etc/debian13-agent-image && test -f /etc/debian13-agent-image && ' +
        'printf ''debian13-agent-v1\n'' | /usr/bin/cmp -s - /etc/debian13-agent-image || exit 1; ' +
        'cd /usr/local/sbin || exit 1; if test -L debian13-agent-bind-windows; then exit 1; ' +
        'elif test ! -e debian13-agent-bind-windows; then ' +
        'test ! -L /etc/debian13-agent-windows-root && test ! -e /etc/debian13-agent-windows-root || exit 1; ' +
        'if test -L /usr/local/bin/wsl.exe; then ' +
        'case $(/usr/bin/readlink /usr/local/bin/wsl.exe) in /etc/debian13-agent-windows-root/System32/wsl.exe | '''') exit 1;; esac; fi; ' +
        'test -f /etc/wsl.conf || exit 1; ' +
        '/usr/bin/grep -Ei ''^[[:space:]]*appendWindowsPath[[:space:]]*=[[:space:]]*false'' /etc/wsl.conf >/dev/null; ' +
        'test $? -eq 1 || exit 1; printf agent-legacy; ' +
        'elif test -f debian13-agent-bind-windows && test -x debian13-agent-bind-windows; then printf agent-bind; else exit 1; fi'
    try {
        $check = Invoke-WslCommand $Path "$prefix /bin/sh -c `"$probe`"" -CaptureOutput
        if ($check.Code -ne 0) {
            return @{ Code = $check.Code; Message = "无法确认 Windows 互操作入口（探测退出码=$($check.Code)），请检查 WSL 和项目镜像。" }
        }
        if ($check.Text -ceq 'agent-legacy') {
            Write-Host 'OK 旧版镜像没有绑定工具，保留原有入口。'
            return
        }
        if ($check.Text -cne 'agent-bind') { throw '无法识别探测结果。' }
        # Windows 目录名不能含双引号；系统根目录作为单个参数直接传给入口，不经过 shell。
        $windowsRoot = Get-WslWindowsRoot
        if (!$windowsRoot) { throw '无法确定 Windows 系统根目录。' }
        Write-Host "  Windows 系统根目录：$(Format-WslDetail $windowsRoot)"
        $result = Invoke-WslCommand $Path "$prefix /usr/local/sbin/debian13-agent-bind-windows `"$windowsRoot`""
        if ($result.Code -ne 0) {
            return @{ Code = $result.Code; Message = "Windows 互操作绑定失败（退出码=$($result.Code)）。请排查上方错误，仅在确认需要更换目标时手动使用 --rebind。" }
        }
        Write-Host 'OK Windows 互操作入口已就绪。'
    } catch {
        return @{ Code = 1; Message = "无法确认 Windows 互操作入口，请检查 WSL 和项目镜像。$(Format-WslDetail $_.Exception.Message)" }
    }
}

function Invoke-WslClientMenu([hashtable]$Workspace) {
    Write-Host "`nSTART 检查 debian13-agent"
    $target = Get-WslClientTarget
    if ($target.Code) { return $target }
    # 只查看入口和附件是否存在，不校验或解压 ZIP，也不阻塞其他启动方式。
    try { $terminal = Get-WslTerminalPath } catch { $terminal = $null }
    $wtStatus = if ($terminal) { '可用' } else { '未找到' }
    $zedStatus = try { $null = Get-WslZedLocation; '便携版' } catch { '缺包' }
    Write-Host 'OK 请选择打开方式（/home/agent）'
    Write-Host '  启动前用实例内 root 首次绑定或复查 Windows 命令，不自动改绑。'
    Write-Host '  1  PowerShell（当前窗口）  推荐首次使用，直接进入 Debian'
    Write-Host "  2  Windows Terminal（$wtStatus）  在新窗口打开终端"
    Write-Host "  3  Zed（$zedStatus）  打开编辑器，在内置终端继续设置"
    Write-Host '  0  返回主菜单'
    if (!$terminal -or $zedStatus -eq '缺包') { Write-Host '  选择缺少的应用可查看安装指引。' }
    while ($true) {
        $client = Read-WslLine '请选择 [0 或回车返回主菜单，Q 取消并退出]' '启动条件检查完成，请返回向导选择打开方式。'
        if ($client -eq 'q') { return @{ Cancelled = $true; Code = 0; Message = '已取消启动。' } }
        if ($client -in '0','') { return @{ Back = $true } }
        if ($client -in '1','2','3') { break }
        Write-Host '请输入 0、1、2 或 3。'
    }
    $label = @{'1'='PowerShell'; '2'='Windows Terminal'; '3'='Zed'}[$client]
    $confirmed = Get-WslClientTarget $target.Path
    if ($confirmed.Code) { return $confirmed }
    $wsl = $confirmed.Path
    $info = $null
    $root = $null
    $locks = [Collections.Generic.List[IO.FileStream]]::new()
    try {
        $nativeWsl = Get-WslNativeClientPath $wsl
        $arguments = '-d debian13-agent --cd /home/agent'
        $exe = $wsl
        $guide = '首次登录按提示设置 root 和 agent 密码。'
        if ($client -eq '2') {
            $exe = Get-WslTerminalPath
            if (!$exe) {
                Show-WslManualInstaller $client
                return @{ Code = 2; Message = '未找到 Windows Terminal 启动别名。也可在启动菜单选 1。' }
            }
            $arguments = "-w new new-tab `"$nativeWsl`" $arguments"
        } elseif ($client -eq '3') {
            Write-Host 'START 准备便携 Zed，按需补齐 ~/.zed_server'
            $root = Get-WslPortableZed $locks $Workspace
        }
        $failure = Invoke-WslWindowsBinding $wsl
        if ($failure) { return $failure }
        if ($client -eq '3') {
            $server = Install-WslZedServer
            if ($server -eq 'Missing') { Write-Host 'OK 便携 Zed 已就绪。缺少服务端附件，Zed 可能联网下载。' }
            elseif ($server -eq 'Installed') { Write-Host 'OK 已补齐 Zed 服务端。' }
            else { Write-Host 'OK Zed 已就绪。' }
            $exe = [IO.Path]::Combine($root, 'bin', 'zed.exe')
            $data = [IO.Path]::Combine($root, 'data')
            $arguments = "--user-data-dir `"$data`" --wsl debian13-agent /home/agent"
            $guide = "请打开 Zed 内置终端。$guide"
        }
        $info = [Diagnostics.ProcessStartInfo]::new($exe, $arguments)
        $info.UseShellExecute = $false
        $info.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
        $info.EnvironmentVariables['PATH'] = [IO.Path]::GetDirectoryName($nativeWsl) + ';' + $env:PATH
        if ($client -eq '1') {
            Write-Host "  $guide"
            if ($wizardActivity -and $wizardActivity.Elapsed.TotalSeconds -ge 30) {
                Send-WslAttention '启动准备完成，请返回当前窗口登录。'
            }
        } else {
            Wait-WslWindowNotice -Client $guide "将打开 $label。" '启动准备完成'
        }
        $process = Start-WslClientProcess $info
        try {
            if ($client -eq '1') {
                $process.WaitForExit()
                $code = $process.ExitCode
                if ($wizardActivity) { $wizardActivity.Restart() }
                $message = if ($code -eq 0) { '已退出 Debian 终端（退出码=0）。' }
                           else { "当前窗口的 wsl.exe 已退出，退出码=$code。" }
                return @{ Code = $code; Message = $message }
            }
            if ($process.WaitForExit(750) -and $process.ExitCode -ne 0) { throw "启动进程退出码=$($process.ExitCode)。" }
            return @{ Code = 0; Message = "已请求 $label 打开 debian13-agent。" }
        } finally { $process.Dispose() }
    } catch {
        $detail = Format-WslDetail $_.Exception.Message
        if ($client -ne '1') {
            if ($client -eq '2' -or !$root) { Show-WslManualInstaller $client }
            $detail += ' 也可在启动菜单选 1 使用 PowerShell。'
        }
        return @{ Code = 1; Message = "$label 启动失败：$detail" }
    } finally { foreach ($stream in $locks) { $stream.Dispose() } }
}

function Read-WslInstallPlan([hashtable]$Options, [hashtable]$Context) {
    $plan = Get-WslConfigPlan $Options -Interactive -Context $Context
    if (!$plan) { return }
    if ($Options.Preview) {
        Write-Host '以下仅模拟首次配置，确认后只显示 .wslconfig 内容，不写入文件。'
        $prompt = '确认预览？[y/N，Q 取消]'
    } else {
        if ($Options.Offline) {
            $spec = Get-WslMsiDefinition $Options.Offline
            Write-Host "将$($spec.Label)，可能需要手动重启。"
            Write-Host '仅使用本地组件源启用虚拟机平台。'
            Write-Host "安装包：files/$($spec.Name)"
        } else { Write-Host '将联网安装 WSL 并启用 Windows 组件，不安装发行版。可能需要手动重启。' }
        Write-Host '安装后若运行条件已满足，将按需启动 vmcompute，不修改服务启动类型。'
        Write-Host "当前用户配置：$(Format-WslDetail $plan.Path)"
        if ($plan.Keep) { Write-Host '保留已有配置，不写入文件。' }
        else {
            Write-Host "仅新建：$($plan.Processors) 个逻辑处理器，内存上限 $($plan.MemoryGB) GiB，Swap：$($plan.SwapLabel)。"
            Write-Host '使用 NAT，启用本机端口转发，关闭自动代理，逐步回收内存。'
            Write-Host '此配置影响当前 Windows 用户的所有 WSL 2 发行版。'
        }
        $prompt = '确认执行？[Y 安装，回车或 N 取消并返回菜单，Q 退出向导]'
    }
    do {
        $answer = Read-WslLine $prompt '安装方案准备完成，请返回向导核对并确认。'
        if ($answer -eq 'q') { return }
        if ($answer -in '', 'n') {
            if (!$Options.Preview) { $Options.CancelToMenu = $true }
            return
        }
        if ($answer -eq 'y') { break }
        if ($Options.Preview) { Write-Host '请输入 Y 确认预览；回车、N 或 Q 取消预览。' }
        else { Write-Host '请输入 Y 确认安装；回车或 N 返回菜单，Q 退出向导。' }
    } while ($true)
    return $plan
}

function New-WslConfig([hashtable]$Plan) {
    if (!$Plan) { return }
    if ($Plan.Keep) {
        if (!(Test-WslConfigEntry $Plan.Path)) { Write-Host '原配置已移除，按保留计划不补建。' }
        return
    }
    Write-Host "START 创建 $(Format-WslDetail $Plan.Path)"
    $temp = "$($Plan.Path).$([guid]::NewGuid().ToString('N')).tmp"
    $stream = [IO.File]::Open($temp, 'CreateNew', 'Write', 'None')
    try {
        try {
            $data = [Text.Encoding]::UTF8.GetBytes($Plan.Text)
            $stream.Write($data, 0, $data.Length)
        } finally {
            $stream.Dispose()
        }
        # 两参数 Move 不替换检查之后由其他进程创建的文件。
        try {
            [IO.File]::Move($temp, $Plan.Path)
            $temp = $null
        } catch [IO.IOException] {
            if (!(Test-WslConfigEntry $Plan.Path)) { throw }
            Write-Host 'OK .wslconfig 已由其他进程创建，保持不变。'
            return
        }
    } finally {
        if ($temp) { [IO.File]::Delete($temp) }
    }
    Write-Host 'OK 已创建 .wslconfig。'
}

function Invoke-WslPreparation([switch]$Install, [switch]$Configure, [hashtable]$Options) {
    $ErrorActionPreference = 'Stop'
    $inspect = !$Install -and !$Configure
    $view = $Options.Interactive -and $inspect
    $mode = if ($view) { '查看本机环境' } elseif ($Options.Interactive) { '部署前检查' }
            elseif ($Install) { '安装（不含发行版）并配置' } elseif ($Configure) { '仅配置' } else { '仅检测' }
    Write-Host "`nSTART [1/2] 硬件与虚拟化（$mode）"
    $path = Get-WslSystemPath
    $needsUac = !(Test-WslAdministrator)
    if ($needsUac -and !$Options.Interactive -and ($Install -or $Configure)) { throw '自动化模式请在管理员 PowerShell 中运行。' }
    $virtualization = Get-WslVirtualization -Report:$inspect -Options $Options
    Write-Host "OK 硬件检查完成：x64 Windows；虚拟化：$virtualization"
    if ($virtualization -in '未知', '固件虚拟化未启用') {
        if ($inspect -and !$view) { Write-Host 'WSL 程序和内核版本：未查询，虚拟化条件尚未满足。' }
        Write-Host '请在任务管理器 → 性能 → CPU 查看“虚拟化”；在 BIOS/UEFI 启用 Intel VT-x 或 AMD SVM（AMD-V），虚拟机请确认嵌套虚拟化。'
        if (!$view) {
            Write-Host "诊断：虚拟化=$virtualization；虚拟机平台=未检查`n      WSL=未检查；vmcompute=未检查"
            return 2
        }
    }
    $attempted = $false
    $plan = $null
    $featureState = $null
    while ($true) {
        if ($attempted) { Write-Host "`nSTART 安装后复查 WSL 组件" }
        else { Write-Host "`nSTART [2/2] WSL 运行环境" }
        # 先显示普通权限能取得的结果，取消提权只影响可选组件检查。
        $runtime = Get-WslRuntime $path -AllowOffline:($Options.Interactive -and $Install -and !$attempted)
        $compute = Get-WslComputeService
        $computeLabel = switch ($compute) {
            'Running' { '运行中' }
            'Stopped' { '已停止，未禁用（未测试启动）' }
            'Missing' { '未找到服务' }
            'Disabled' { '已禁用' }
            default { '查询失败或状态无法确认' }
        }
        Write-Host "  主机计算服务 vmcompute：$computeLabel"
        $computeReady = $compute -in 'Running', 'Stopped'
        if ($inspect -and !$attempted) { Show-WslVersions $path $runtime }
        if ($needsUac -and !$attempted) {
            $query = if ($Options.Interactive) { Invoke-WslSystemOperation }
            if (!$Options.Interactive -or $query.Cancelled) {
                $reason = if ($Options.Interactive) { '已取消 UAC 授权' } else { '完整检测需管理员权限' }
                $status = if ($runtime -eq '服务和内核已安装') { 'WSL 已安装' } else { $runtime }
                $Options.PartialResult = "$virtualization，$status。虚拟机平台状态未确认，暂不能判断 WSL 2 是否就绪。"
            } else { $featureState = $query.State }
        }
        $platform = if ($Options.PartialResult) { @{ State = $null; Label = "未检查（$reason）" } }
                    else { Get-WslPlatform $featureState }
        Write-Host "  虚拟机平台：$($platform.Label)"
        $pending = $platform.State -in 'EnablePending', 'DisablePending'
        $installed = $runtime -eq '服务和内核已安装'
        # 仅汇总固定状态，不带路径或原始异常。首次安装前尚未注册服务不代表安装失败。
        $installCandidate = $Install -and !$attempted -and $runtime -eq '未检测到现代 WSL' -and
            $platform.State -in 'Enabled', 'Disabled', 'DisabledWithPayloadRemoved'
        $ready = $installed -and $platform.State -eq 'Enabled' -and $computeReady -and $virtualization -eq '监控程序已运行'
        if ($view -or (!$installCandidate -and !$ready)) {
            Write-Host "诊断：虚拟化=$virtualization；虚拟机平台=$($platform.Label)`n      WSL=$runtime；vmcompute=$computeLabel"
        }
        if ($Options.PartialResult) { return 2 }
        $platformDisabled = $platform.State -in 'Disabled', 'DisabledWithPayloadRemoved'
        $advice = if ($pending) {
            '请保存工作，重启 Windows 后复查。'
        } elseif ($installed -and $platformDisabled) {
            '虚拟机平台未确认启用，请管理员在 Windows 可选功能中启用「虚拟机平台」，按提示重启后复查。'
        } elseif ($installed -and $platform.State -eq 'Enabled' -and !$computeReady) {
            Write-Host '  vmcompute 是 WSL 2 依赖的 Windows 系统组件，目前无法确认能否运行 WSL 2。'
            switch ($compute) {
                'Missing' { '请保存工作，重启 Windows 后复查。若仍异常，请管理员检查并修复虚拟机平台及 vmcompute 服务，无需重装 Debian。' }
                'Disabled' { '请联系管理员核对 vmcompute 服务的启动设置和设备策略。' }
                default { "请稍后重查。若仍失败，请管理员检查：`n  系统查询权限和 Windows 管理服务（WMI/CIM）状态。" }
            }
        }
        if ($view) {
            $Options.NextStep = if ($advice) { $advice }
                elseif ($virtualization -in '未知','固件虚拟化未启用') { '请先核对上方的虚拟化设置。' }
                elseif (!$Options.Resources) { '请先确认主机逻辑处理器数和内存，再重新检查。' }
                elseif ($Options.Resources.Problem) { '主机资源不足以新建配置，请先核对硬件条件。' }
                elseif ($Options.Resources.Bytes -le 8GB) { '物理内存较少，建议暂缓部署。' }
            Write-Host 'OK 环境查看完成'
            return 0
        }
        Write-Host "OK 组件检查完成（$(Format-WslDetail $path)）"
        if ($Options.Interactive -and !$attempted -and $installed) {
            $Options.AlreadyInstalled = $true
        }
        if ($pending) {
            if ($attempted -and $platform.State -eq 'EnablePending') { New-WslConfig $plan }
            return 3010
        }
        # 显式管理员 -Install 可先启用平台；服务尚未注册时不提前拦截。
        $canEnable = $Install -and !$Options.Interactive -and !$attempted
        if ($installed -and (($platformDisabled -and !$canEnable) -or ($platform.State -eq 'Enabled' -and !$computeReady))) {
            if ($attempted) { Write-Host '安装命令已返回，但前置条件仍未满足。' }
            Write-Host "  $advice"
            return 2
        }
        if ($ready) {
            if ($Options.Interactive -and $Install -and $compute -eq 'Stopped') {
                Write-Host 'START 启动主机计算服务 vmcompute'
                $startCode = Start-WslComputeService
                if ($startCode -ne 0) {
                    $reason = switch ($startCode) {
                        1223 { '已取消启动 vmcompute 的 UAC 授权。' }
                        5 { '访问被拒绝，请管理员核对服务权限和设备策略。' }
                        32 { '未确认关闭管理员窗口，请重新检查服务状态。' }
                        1058 { '服务已禁用，请联系管理员核对启动设置和设备策略。' }
                        1060 { '未找到服务，请重启 Windows 后复查虚拟机平台。' }
                        1061 { '服务当前无法接受启动请求，请稍后复查。' }
                        { $_ -in 1053,1460 } { '启动超时，请稍后复查服务状态。' }
                        default { '启动失败，请管理员检查服务状态及 Windows 系统事件日志。' }
                    }
                    $Options.PartialResult = "vmcompute 启动未确认（代码 $startCode）：$reason"
                    return 2
                }
                $afterStart = Get-WslComputeService
                if ($afterStart -ne 'Running') {
                    $reason = switch ($afterStart) {
                        'Stopped' { '服务已停止，请管理员检查 Windows 系统事件日志。' }
                        'Disabled' { '服务已禁用，请联系管理员核对设备策略。' }
                        'Missing' { '未找到服务，请重启 Windows 后复查虚拟机平台。' }
                        default { '查询失败或状态无法确认，请稍后重查并核对 CIM 查询权限。' }
                    }
                    $Options.PartialResult = "vmcompute 启动后复查未通过：$reason"
                    return 2
                }
                Write-Host 'OK 已复查 vmcompute 正在运行'
            }
            if (!$Options.Interactive -and !$plan -and ($Install -or $Configure)) { $plan = Get-WslConfigPlan $Options }
            if ($plan) { New-WslConfig $plan }
            return 0
        }
        if ($installed -and $platform.State -eq 'Enabled') {
            Write-Host '未确认虚拟机监控程序正在运行，请检查 Windows 虚拟化启动设置。可请管理员用 bcdedit /enum "{current}" 查看 hypervisorlaunchtype 是否为 Off。'
            return 2
        }
        if ($platform.State -notin 'Enabled', 'Disabled', 'DisabledWithPayloadRemoved' -or
            $runtime -notin '未检测到现代 WSL', '服务和内核已安装') {
            Write-Host '请检查 Windows 更新及官方 WSL 安装状态。'
            return 2
        }
        if ($attempted) {
            Write-Host '安装命令已返回，但前置条件仍未满足，请核对安装输出。'
            return 2
        }
        if (!$Install) {
            Write-Host '如需安装，请在管理员 PowerShell 中运行 .\Prepare-WSL.ps1 -Install。'
            return 2
        }
        if ($Options.Interactive) {
            # 只在平台检查完成且确需首次安装时核实配置；已有项不依赖资源探测。
            $context = Get-WslConfigContext $Options -Interactive
            $source = Read-WslInstallSource $Options
            if (!$source) { return }
        } else {
            # 自动化保留原联网路径，先校验资源上限。
            $plan = Get-WslConfigPlan $Options
        }
        if (!$Options.Offline) {
            if (!(Test-Path -LiteralPath $path -PathType Leaf)) { Write-Host '缺少系统启动器，无法联网安装。'; return 2 }
            Write-Host 'START 核对 wsl.exe --help 中的无发行版安装选项'
            $help = Invoke-WslCommand $path '--help'
            if ($help.Code -ne 0 -or $help.Text -cnotmatch '(?m)^\s*--install(?=\s|$)' -or
                $help.Text -cnotmatch '(?m)^\s*--no-distribution(?=\s|$)') {
                Write-Host "无法确认支持 --install --no-distribution（帮助退出码 $($help.Code)），未安装。请更新 Windows。"
                return 2
            }
            Write-Host 'OK 已确认安装选项'
        }
        if ($Options.Interactive) {
            $plan = Read-WslInstallPlan $Options -Context $context
            if (!$plan) { return }
        }
        if ($Options.Offline) { Write-Host 'START 校验并离线安装 WSL' }
        else { Write-Host "START $(Format-WslDetail $path) --install --no-distribution" }
        if ($needsUac) {
            $result = Invoke-WslSystemOperation -Install -Offline $Options.Offline
            $featureState = $result.State
        } elseif ($Options.Offline) {
            $result = Invoke-WslLocalMsi $Options.Offline
        } else {
            $result = Invoke-WslCommand $path '--install --no-distribution'
        }
        if ($result.Cancelled) {
            $Options.PartialResult = if ($result.RestartNeeded) {
                '已取消安装，未写入配置。虚拟机平台已更改，请手动重启 Windows 后重新选 2。'
            } else { '已取消安装，未写入配置。若组件已启用，请重新检测。' }
            return 2
        }
        if ($result.Code -notin 0, 3010) { throw "wsl.exe 安装失败，退出码 $($result.Code)。" }
        $restartHint = if ($Options.Interactive -and $result.Code -eq 3010) { '，需手动重启 Windows。' } else { '' }
        Write-Host "OK 安装命令退出码=$($result.Code)$restartHint"
        if ($result.Code -eq 3010) {
            if ($Options.Offline) {
                Write-Host 'START 复查离线安装后的 WSL 服务及内核'
                $runtime = Get-WslRuntime $path
                Write-Host "OK 当前状态：$runtime。重启后将重新核对运行条件。"
            }
            Write-Host '请重启后确认更改生效。'
            New-WslConfig $plan
            return 3010
        }
        $attempted = $true
    }
}

function Invoke-WslRound([switch]$Install, [switch]$Configure, [string]$Processors, [string]$MemoryGB, [switch]$Check, [switch]$Interactive, [hashtable]$Workspace, [string]$SwapGB) {
    try {
        if ($Install -and $Configure) { throw '-Install 和 -Configure 不能同时使用。' }
        if ($Check -and ($Install -or $Configure)) { throw '-Check 不能与 -Install 或 -Configure 同时使用。' }
        $options = @{ Interactive = $Interactive }
        foreach ($name in 'Processors', 'MemoryGB', 'SwapGB') {
            if (!$PSBoundParameters.ContainsKey($name)) { continue }
            if (!$Install -and !$Configure) { throw "-$name 必须与 -Configure 或 -Install 一起使用。" }
            $value = ConvertTo-WslNumber $PSBoundParameters[$name] -AllowZero:($name -eq 'SwapGB')
            if ($null -eq $value) {
                if ($name -eq 'SwapGB') { throw '-SwapGB 必须是 0 或有效的正整数，例如 2。' }
                throw "-$name 必须是正整数。"
            }
            $options[$name] = $value
        }
        $code = Invoke-WslPreparation -Install:$Install -Configure:$Configure -Options $options
        if ($options.Back) { return @{ Back = $true } }
        if ($null -eq $code) {
            return @{ Cancelled = $true; Back = $options.CancelToMenu; Code = 0; Message = '已取消安装，未更改配置。' }
        }
        if ($Interactive -and $Install -and $code -eq 0) {
            try {
                $package = Get-WslDashboardPackage
                if (!$package) {
                    return @{ Code = 2; Message = 'WSL 运行条件已满足，但部署文件不齐，尚未导入。请将清单指定的 Dashboard ZIP 和 debian13-agent.tar.gz 放在脚本旁的 files 目录，再选 2。' }
                }
                $pending = Open-WslDashboard $package -Workspace $Workspace
                if ($pending) { return @{ Code = 2; Message = "WSL 运行条件已满足。${pending}尚未导入。" } }
            } catch {
                return @{ Code = 1; Message = "WSL 运行条件已满足，但 Dashboard 打开失败，尚未导入。请检查部署文件和任务栏后重试：$(Format-WslDetail $_.Exception.Message)" }
            }
        }
        $message = switch ($code) {
            0 {
                if ($Interactive -and $Check) { '已查看本机环境与 WSL 状态，未修改系统。' }
                elseif ($Interactive -and $options.AlreadyInstalled) { '已有 WSL，未修改配置。已确认 Dashboard 在前台。' }
                elseif ($Interactive) { 'WSL 安装完成。已确认 Dashboard 在前台。' }
                elseif ($Install -or $Configure) { '前置条件检查通过，可继续导入。未启动发行版。' }
                else { '前置条件检查通过，未启动发行版。可继续导入，或运行 .\Prepare-WSL.ps1 -Configure 配置 WSL。' }
            }
            2 {
                if ($options.PartialResult) { $options.PartialResult }
                else { '尚未满足 WSL 2 运行条件，请按上方提示处理后复查。' }
            }
            3010 {
                if ($Interactive) { '尚未导入。请保存工作，手动重启 Windows 后重新选 2 继续部署。' }
                else { '请保存工作，手动重启 Windows 后重新检测。' }
            }
        }
    } catch [IO.EndOfStreamException] {
        return @{ Cancelled = $true; Code = 1; Message = "错误：$(Format-WslDetail $_.Exception.Message)" }
    } catch {
        $code = 1
        $message = "错误：$(Format-WslDetail $_.Exception.Message)"
    }
    return @{ Code = $code; Message = $message; NextStep = $options.NextStep }
}

function Get-WslDashboardPackage([switch]$PrepareOnly) {
    $dashboard = (Get-WslPackages).Dashboard
    $files = Get-WslFilesDirectory
    $zip = [IO.Path]::Combine($files, "WSLDashboard.$($dashboard.version).Portable.x64.zip")
    if ($PrepareOnly) {
        if (![IO.File]::Exists($zip)) { throw "缺少 Dashboard 便携包：$zip" }
        return @{ Zip = $zip }
    }
    $image = [IO.Path]::Combine($files, 'debian13-agent.tar.gz')
    if ([IO.File]::Exists($zip) -and [IO.File]::Exists($image)) {
        return @{ Zip = $zip; Image = $image }
    } else { Write-Host "需要部署文件：$(Format-WslDetail $zip) 和 $(Format-WslDetail $image)" }
}

function Start-WslDashboardProcess([string]$Exe) {
    $info = [Diagnostics.ProcessStartInfo]::new($Exe)
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($Exe)
    $info.UseShellExecute = $false
    return [Diagnostics.Process]::Start($info)
}

function Get-WslWindowApi {
    # Windows PowerShell 5.1 的 Add-Type 源码编译会落盘；仅在内存中声明所需的系统接口。
    if ($script:WslWindowApi -and $script:WslWindowApi.GetMethod('QueryFullProcessImageNameW')) { return $script:WslWindowApi }
    $name = [Reflection.AssemblyName]::new('WslDashboardWindows')
    $assembly = if ($PSVersionTable.PSEdition -eq 'Desktop') {
        [AppDomain]::CurrentDomain.DefineDynamicAssembly($name, 'Run')
    } else { [Reflection.Emit.AssemblyBuilder]::DefineDynamicAssembly($name, 'Run') }
    $type = $assembly.DefineDynamicModule($name.Name).DefineType('DashboardWindows', 'Public')
    $signatures = @{
        OpenProcess = @([IntPtr], [uint32], [bool], [uint32])
        QueryFullProcessImageNameW = @([bool], [IntPtr], [uint32], [Text.StringBuilder], [uint32].MakeByRefType())
        OpenProcessToken = @([bool], [IntPtr], [uint32], [IntPtr].MakeByRefType())
        GetTokenInformation = @([bool], [IntPtr], [int], [uint32].MakeByRefType(), [uint32], [uint32].MakeByRefType())
        CloseHandle = @([bool], [IntPtr])
        GetForegroundWindow = @([IntPtr])
        FindWindowExW = @([IntPtr], [IntPtr], [IntPtr], [IntPtr], [IntPtr])
        GetWindowThreadProcessId = @([uint32], [IntPtr], [uint32].MakeByRefType())
        GetWindowTextW = @([int], [IntPtr], [Text.StringBuilder], [int])
        GetClassNameW = @([int], [IntPtr], [Text.StringBuilder], [int])
        IsWindowVisible = @([bool], [IntPtr])
        IsIconic = @([bool], [IntPtr])
        MonitorFromWindow = @([IntPtr], [IntPtr], [uint32])
        ShowWindowAsync = @([bool], [IntPtr], [int])
        SetForegroundWindow = @([bool], [IntPtr])
    }
    foreach ($key in $signatures.Keys) {
        $signature = $signatures[$key]
        [type[]]$parameters = @()
        if ($signature.Length -gt 1) { $parameters = $signature[1..($signature.Length - 1)] }
        $library = if ($key -in 'OpenProcess','QueryFullProcessImageNameW','CloseHandle') { 'kernel32.dll' }
                   elseif ($key -in 'OpenProcessToken','GetTokenInformation') { 'advapi32.dll' }
                   else { 'user32.dll' }
        $method = $type.DefinePInvokeMethod($key, $library, 'Public, Static, PinvokeImpl',
            'Standard', $signature[0], $parameters, 'Winapi', 'Unicode')
        $method.SetImplementationFlags('PreserveSig')
    }
    $script:WslWindowApi = $type.CreateType()
    return $script:WslWindowApi
}

function Get-WslDashboardProcessInfo($Api, [int]$ProcessId) {
    # 普通进程可能读不到提升进程的 MainModule。仅请求 PROCESS_QUERY_LIMITED_INFORMATION 和 TOKEN_QUERY。
    $result = @{ Path = $null; Elevated = $null }
    $handle = $Api::OpenProcess(0x1000, $false, $ProcessId)
    if ($handle -eq [IntPtr]::Zero) { return $result }
    try {
        [uint32]$length = 32768
        $path = [Text.StringBuilder]::new([int]$length)
        if ($Api::QueryFullProcessImageNameW($handle, 0, $path, [ref]$length)) { $result.Path = $path.ToString() }
        $token = [IntPtr]::Zero
        if ($Api::OpenProcessToken($handle, 8, [ref]$token)) {
            try {
                [uint32]$elevated = 0
                [uint32]$size = 0
                if ($Api::GetTokenInformation($token, 20, [ref]$elevated, 4, [ref]$size) -and $size -eq 4) {
                    $result.Elevated = [bool]$elevated
                }
            } finally { [void]$Api::CloseHandle($token) }
        }
    } finally { [void]$Api::CloseHandle($handle) }
    return $result
}

function Get-WslDashboardVersion([string]$Path) {
    return [Diagnostics.FileVersionInfo]::GetVersionInfo($Path)
}

function Get-WslDashboardProcesses($Api, [string]$Exe) {
    $currentProcess = [Diagnostics.Process]::GetCurrentProcess()
    try { $session = $currentProcess.SessionId } finally { $currentProcess.Dispose() }
    foreach ($process in Get-Process -Name 'wsl*' -ErrorAction SilentlyContinue) {
        try {
            if ($process.SessionId -ne $session -or
                $process.ProcessName -notmatch '^WSL[ _-]?Dashboard(?:\.\d+\.\d+\.\d+\.Portable\.x64)?$') { continue }
            $info = try { Get-WslDashboardProcessInfo $Api $process.Id }
                    catch { @{ Path = $null; Elevated = $null } }
            $path = $info.Path
            $verified = $false
            if ($path) {
                if (![IO.Path]::IsPathRooted($path) -or [IO.Path]::GetFileName($path) -ne "$($process.ProcessName).exe") { continue }
                if ($path -eq $Exe) { $verified = $true }
                else {
                    $version = try { Get-WslDashboardVersion $path } catch { $null }
                    if ($version) {
                        if ($version.ProductName -ne 'WSL Dashboard' -and $version.OriginalFilename -ne 'wsldashboard.exe') { continue }
                        $verified = $true
                    }
                }
            }
            # 身份未知时，精确主窗只用于提示，不作为可操作或已成功的依据。
            if (!$verified -and !(Get-WslDashboardWindow $Api @($process.Id) -ExactOnly)) { continue }
            [pscustomobject]@{ Id = $process.Id; Path = $path; Elevated = $info.Elevated; Verified = $verified }
        } catch {
            # 单实例启动器可能在枚举期间退出，下一轮重新查找接收窗口的进程。
            continue
        } finally { $process.Dispose() }
    }
}

function Get-WslDashboardWindow($Api, [int[]]$ProcessIds, [switch]$ExactOnly, [switch]$Unique) {
    # 0.14.0 最小化到托盘后，输入法和托盘窗口可能排在隐藏主窗之前，且同属一个进程。
    $handle = [IntPtr]::Zero
    $title = [Text.StringBuilder]::new(256)
    $className = [Text.StringBuilder]::new(256)
    $fallback = $null
    for ($i = 0; $i -lt 1024; $i++) {
        $handle = $Api::FindWindowExW([IntPtr]::Zero, $handle, [IntPtr]::Zero, [IntPtr]::Zero)
        if ($handle -eq [IntPtr]::Zero) { return $fallback }
        [uint32]$owner = 0
        [void]$Api::GetWindowThreadProcessId($handle, [ref]$owner)
        if ($owner -notin $ProcessIds -or
            $Api::GetClassNameW($handle, $className, $className.Capacity) -le 0 -or
            $className.ToString() -match '^(?:#32770|MSCTFIME UI|IME)$|Tray|Message|Dialog|Event Target|ToolTip|Helper' -or
            $Api::GetWindowTextW($handle, $title, $title.Capacity) -le 0) { continue }
        $caption = $title.ToString()
        if ($caption -eq 'WSL Dashboard Main' -and $className.ToString() -eq 'Window Class') {
            if (!$Unique) { return @{ Id = $owner; Handle = $handle } }
            if ($fallback) { throw '存在多个 Dashboard 主窗口。' }
            $fallback = @{ Id = $owner; Handle = $handle }
            continue
        }
        # 其他版本可显示产品名或版本号。保留候选，继续找明确的主窗，不按标题前缀猜测。
        if (!$ExactOnly -and !$fallback -and $caption -match '^WSL[ _-]?Dashboard(?: Main)?(?:[ -]+v?\d+(?:\.\d+){1,3})?$' -and
            ($className.ToString() -eq 'Window Class' -or $Api::IsWindowVisible($handle))) {
            $fallback = @{ Id = $owner; Handle = $handle }
        }
    }
    if ($Unique) { throw '未能完成主窗口枚举。' }
    return $fallback
}

function Test-WslDashboardBuild([string]$Path, [string]$Exe, [string]$ExeHash) {
    # 只读核对已运行文件。启动始终使用外层仍持锁的便携版，不运行探测到的路径。
    try {
        if ($Path -eq $Exe) { return $true }
        return ($Path -and (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash -eq $ExeHash)
    } catch { return $false }
}

function Get-WslDashboardWindowState($Api, $Window) {
    if (!$Window) { return 'Missing' }
    $handle = $Window.Handle
    [uint32]$owner = 0
    [void]$Api::GetWindowThreadProcessId($handle, [ref]$owner)
    if ($owner -ne $Window.Id) { return 'Missing' }
    if ($Api::IsIconic($handle) -or !$Api::IsWindowVisible($handle)) { return 'Hidden' }
    if ($Api::MonitorFromWindow($handle, 0) -eq [IntPtr]::Zero) { return 'Offscreen' }
    if ($Api::GetForegroundWindow() -eq $handle) { return 'Foreground' }
    return 'Background'
}

function New-WslDashboardFocusCommand {
    # 两种宿主都由系统 Windows PowerShell 在 STA 中调用 UIA，复用主窗识别规则。
    $worker = {
        $ErrorActionPreference = 'Stop'
        $PSModuleAutoLoadingPreference = 'None'
        $target = [int]$env:WSL_DASHBOARD_PID
        $handle = [IntPtr]::new([long]$env:WSL_DASHBOARD_HWND)
        $process = [Diagnostics.Process]::GetProcessById($target)
        if ($process.SessionId -ne [Diagnostics.Process]::GetCurrentProcess().SessionId -or
            $process.ProcessName -notmatch '^WSL[ _-]?Dashboard(?:\.\d+\.\d+\.\d+\.Portable\.x64)?$') { exit 1 }
        $api = Get-WslWindowApi
        $access = Get-WslDashboardProcessInfo $api $target
        if (!$access.Path -or ($access.Elevated -ne $false -and (Get-WslDashboardProcessInfo $api $PID).Elevated -ne $true)) { exit 1 }
        $window = Get-WslDashboardWindow $api @($target)
        if (!$window -or $window.Handle -ne $handle -or (Get-WslDashboardWindowState $api $window) -ne 'Background') { exit 1 }
        foreach ($name in 'UIAutomationTypes','UIAutomationClient') {
            [void][Reflection.Assembly]::Load("$name, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
        }
        $app = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
        $current = $app.Current
        # UIA 的 Name 不一定等于窗口标题，HasKeyboardFocus 也不代表应用处于前台。
        if ($current.ProcessId -ne $target -or ($current.NativeWindowHandle -band 4294967295L) -ne $handle.ToInt64() -or
            !$current.IsEnabled -or $current.IsOffscreen -or $process.HasExited -or
            (Get-WslDashboardWindowState $api $window) -ne 'Background') { exit 1 }
        $app.SetFocus()
    }
    return 'function Get-WslWindowApi {' + ${function:Get-WslWindowApi}.ToString() +
        '}; function Get-WslDashboardProcessInfo {' + ${function:Get-WslDashboardProcessInfo}.ToString() +
        '}; function Get-WslDashboardWindow {' + ${function:Get-WslDashboardWindow}.ToString() +
        '}; function Get-WslDashboardWindowState {' + ${function:Get-WslDashboardWindowState}.ToString() +
        '}; ' + $worker.ToString()
}

function Request-WslDashboardFocus($Window, $Timer, [int]$BudgetMs) {
    $exe = [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\powershell.exe')
    $guard = (New-WslSystemLaunch).Guard
    & $guard $exe
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes((New-WslDashboardFocusCommand)))
    $info = [Diagnostics.ProcessStartInfo]::new($exe, "-NoLogo -NoProfile -NonInteractive -STA -EncodedCommand $encoded")
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardError = $true
    $info.RedirectStandardOutput = $true
    $info.EnvironmentVariables['WSL_DASHBOARD_PID'] = [string][int]$Window.Id
    $info.EnvironmentVariables['WSL_DASHBOARD_HWND'] = [string]$Window.Handle.ToInt64()
    if ($Timer.ElapsedMilliseconds -ge ($BudgetMs - 500)) { return }
    $helper = [Diagnostics.Process]::Start($info)
    try {
        $remaining = [Math]::Max(0, $BudgetMs - [int]$Timer.ElapsedMilliseconds)
        if (!$helper.WaitForExit([Math]::Min(3000, $remaining))) { $helper.Kill() }
    } finally { $helper.Dispose() }
}

function Get-WslDashboardAdminTarget($Api, $Expected) {
    # 提升侧独立枚举，不从原窗口接收任何目标标识。复核时拒绝换进程或换窗。
    $current = [Diagnostics.Process]::GetCurrentProcess()
    try { $session = $current.SessionId } finally { $current.Dispose() }
    $found = $null
    foreach ($p in [Diagnostics.Process]::GetProcesses()) {
        try {
            if ($p.ProcessName -notmatch '^WSL[ _-]?Dashboard(?:\.\d+\.\d+\.\d+\.Portable\.x64)?$' -or
                $p.SessionId -ne $session) { continue }
            if ($found) { throw '目标不唯一。' }
            $info = Get-WslDashboardProcessInfo $Api $p.Id
            if (!$info.Elevated -or ![IO.Path]::IsPathRooted($info.Path) -or
                [IO.Path]::GetFileName($info.Path) -ne "$($p.ProcessName).exe") { throw '无法确认管理员进程。' }
            $v = Get-WslDashboardVersion $info.Path
            if ($v.ProductName -ne 'WSL Dashboard' -and $v.OriginalFilename -ne 'wsldashboard.exe') { throw '产品不符。' }
            $found = Get-WslDashboardWindow $Api @($p.Id) -ExactOnly -Unique
            if (!$found) { throw '未找到主窗。' }
            $found.Path = $info.Path
            if ($Expected -and ($found.Id -ne $Expected.Id -or $found.Handle -ne $Expected.Handle -or
                $found.Path -ne $Expected.Path)) { throw '目标已变更。' }
        } finally { $p.Dispose() }
    }
    if (!$found) { throw '目标已退出。' }
    return $found
}

function Get-WslDashboardWindowKey($Window) {
    # 仅用于拒绝在授权期间被替换的目标；不据此选择窗口或授予操作权限。
    $value = ([int]$Window.Id).ToString('X8') + $Window.Handle.ToInt64().ToString('X16')
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::ASCII.GetBytes($value))).Replace('-', '') }
    finally { $sha.Dispose() }
}

function New-WslDashboardAdminCommand($Target) {
    $worker = {
        $ErrorActionPreference = 'Stop'
        $PSModuleAutoLoadingPreference = 'None'
        $env:PSModulePath = [IO.Path]::Combine($PSHOME, 'Modules')
        $ready = $false
        $clock = [Diagnostics.Stopwatch]::StartNew()
        try {
            if ([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) { throw '无控制台。' }
            $hostExe = [IO.Path]::Combine([Environment]::SystemDirectory,'WindowsPowerShell\v1.0\powershell.exe')
            $api = Get-WslWindowApi
            $self = Get-WslDashboardProcessInfo $api $PID
            if (!$self.Elevated -or $self.Path -ne $hostExe -or ![Environment]::Is64BitProcess -or
                $PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw '宿主不符。' }
            [Console]::WriteLine('START 仅恢复当前会话已有的管理员 Dashboard 主窗。')
            $w = Get-WslDashboardAdminTarget $api
            if ((Get-WslDashboardWindowKey $w) -cne '__WINDOW_KEY__') { throw '授权期间目标已变更。' }
            [Console]::WriteLine('OK 已核对管理员 Dashboard 主窗。最终切换结果请看原向导。')
            $ready = $true
        } catch { [Console]::WriteLine('无法安全确认原管理员 Dashboard 主窗，请从系统托盘手动打开。') }
        # 先完成关窗确认，避免 Dashboard 被恢复到前台后遮住管理员窗口。
        $clock.Stop()
        do {
            if ($ready) { [Console]::Write('按回车关闭管理员窗口并切换到 Dashboard：') }
            else { [Console]::Write('按回车关闭管理员窗口，返回原向导：') }
            $line = [Console]::ReadLine()
            if ($null -eq $line) { exit 2 }
        } until (!$line.Length)
        if (!$ready) { exit 1 }
        $clock.Start()
        try {
            $null = Get-WslDashboardAdminTarget $api $w
            $state = Get-WslDashboardWindowState $api $w
            if ($state -eq 'Hidden') {
                [void]$api::ShowWindowAsync($w.Handle,9)
                [Threading.Thread]::Sleep(150)
                $state = Get-WslDashboardWindowState $api $w
            }
            if ($state -in 'Hidden','Offscreen') {
                $null = Get-WslDashboardAdminTarget $api $w
                $pipe = [IO.Pipes.NamedPipeClientStream]::new('.', 'wsldashboard_wakeup_pipe_v0.3',
                    [IO.Pipes.PipeDirection]::Out, [IO.Pipes.PipeOptions]::None,
                    [Security.Principal.TokenImpersonationLevel]::Anonymous)
                try { $pipe.Connect(300) } finally { $pipe.Dispose() }
                while ($clock.ElapsedMilliseconds -lt 1900 -and
                    (Get-WslDashboardWindowState $api $w) -in 'Hidden','Offscreen') { [Threading.Thread]::Sleep(50) }
            }
            $null = Get-WslDashboardAdminTarget $api $w
            if ((Get-WslDashboardWindowState $api $w) -notin 'Background','Foreground') { throw '窗口不可见。' }
            if ($clock.ElapsedMilliseconds -ge 5000) { exit 1 }
            if ((Get-WslDashboardWindowState $api $w) -eq 'Background') {
                [void]$api::SetForegroundWindow($w.Handle)
                [Threading.Thread]::Sleep(100)
            }
            if ((Get-WslDashboardWindowState $api $w) -eq 'Background') {
                # UIA 可能阻塞；只在本助手的后台运行空间等待剩余预算。
                $space = [RunspaceFactory]::CreateRunspace([Management.Automation.Runspaces.InitialSessionState]::CreateDefault2())
                $space.ApartmentState = 'STA'
                $space.Open()
                $job = [PowerShell]::Create()
                $job.Runspace = $space
                [void]$job.AddScript({
                    param($w,$api)
                    $ErrorActionPreference = 'Stop'
                    $PSModuleAutoLoadingPreference = 'None'
                    foreach ($name in 'UIAutomationTypes','UIAutomationClient') {
                        [void][Reflection.Assembly]::Load("$name, Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35")
                    }
                    $app = [System.Windows.Automation.AutomationElement]::FromHandle($w.Handle)
                    $c = $app.Current
                    [uint32]$owner = 0
                    [void]$api::GetWindowThreadProcessId($w.Handle,[ref]$owner)
                    if ($owner -eq $w.Id -and $c.ProcessId -eq $w.Id -and ($c.NativeWindowHandle -band 4294967295L) -eq $w.Handle.ToInt64() -and
                        $c.IsEnabled -and !$c.IsOffscreen -and $api::IsWindowVisible($w.Handle) -and
                        !$api::IsIconic($w.Handle) -and $api::MonitorFromWindow($w.Handle,0) -ne [IntPtr]::Zero -and
                        $api::GetForegroundWindow() -ne $w.Handle) { $app.SetFocus() }
                }.ToString()).AddArgument($w).AddArgument($api)
                $ms = [Math]::Max(0,5000 - [int]$clock.ElapsedMilliseconds)
                if (!$ms) { exit 1 }
                $pending = $job.BeginInvoke()
                if (!$pending.AsyncWaitHandle.WaitOne($ms)) { exit 1 }
                $job.Dispose()
                $space.Dispose()
                $until = [Math]::Min(5000,[int]$clock.ElapsedMilliseconds + 350)
                while ($clock.ElapsedMilliseconds -lt $until -and
                    (Get-WslDashboardWindowState $api $w) -eq 'Background') { [Threading.Thread]::Sleep(25) }
            }
            $null = Get-WslDashboardAdminTarget $api $w
            if ((Get-WslDashboardWindowState $api $w) -eq 'Foreground') { exit 0 }
        } catch {}
        exit 1
    }
    # 只附加固定长度的比较值；去掉缩进和整行注释，给 Windows 命令行留余量。
    $key = Get-WslDashboardWindowKey $Target
    if ($key -cnotmatch '\A[0-9A-F]{64}\z') { throw '窗口标识无效。' }
    $source = 'function Get-WslWindowApi {' + ${function:Get-WslWindowApi}.ToString() +
        '}; function Get-WslDashboardWindowKey {' + ${function:Get-WslDashboardWindowKey}.ToString() +
        '}; function Get-WslDashboardProcessInfo {' + ${function:Get-WslDashboardProcessInfo}.ToString() +
        '}; function Get-WslDashboardVersion {' + ${function:Get-WslDashboardVersion}.ToString() +
        '}; function Get-WslDashboardWindow {' + ${function:Get-WslDashboardWindow}.ToString() +
        '}; function Get-WslDashboardWindowState {' + ${function:Get-WslDashboardWindowState}.ToString() +
        '}; function Get-WslDashboardAdminTarget {' + ${function:Get-WslDashboardAdminTarget}.ToString() +
        '}; ' + $worker.ToString().Replace('__WINDOW_KEY__', $key)
    return $source -replace '(?m)^[ \t]*(?:#[^\r\n]*)?', ''
}

function Start-WslDashboardAdmin($Target) {
    $exe = [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\powershell.exe')
    $guard = (New-WslSystemLaunch).Guard
    & $guard $exe
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes((New-WslDashboardAdminCommand $Target)))
    $info = [Diagnostics.ProcessStartInfo]::new($exe, "-NoLogo -NoProfile -STA -EncodedCommand $encoded")
    $info.UseShellExecute = $true
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
    $info.Verb = 'runas'
    if ($exe.Length + $info.Arguments.Length + 4 -ge 32767) { throw '管理员窗口命令过长。' }
    $child = [Diagnostics.Process]::Start($info)
    try {
        $child.WaitForExit()
        return $child.ExitCode
    } finally { $child.Dispose() }
}

function Invoke-WslDashboardAdmin($Api, $Window, $Candidate) {
    $failed = '未能确认原管理员 Dashboard 主窗在前台，请从托盘手动打开。'
    try {
        $Window.Path = $Candidate.Path
        $target = Get-WslDashboardAdminTarget $Api $Window
        $state = Get-WslDashboardWindowState $Api $target
        if ($state -eq 'Foreground') { return }
        if ($state -eq 'Missing') { return $failed }
        Write-Host '  Dashboard 已在管理员权限下运行。即将申请 UAC，仅唤回已有主窗；同意后请在管理员窗口按回车。'
        try { $code = Start-WslDashboardAdmin $target }
        catch {
            $cause = $_.Exception.GetBaseException()
            if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -eq 1223) {
                return '已取消 Dashboard 唤回授权，保留已有结果，不再重试。请从托盘手动打开。'
            }
            return '管理员唤回助手启动失败，请从托盘手动打开 Dashboard。'
        } finally { if ($wizardActivity) { $wizardActivity.Restart() } }
        $actual = Get-WslDashboardAdminTarget $Api $target
        $state = Get-WslDashboardWindowState $Api $actual
        if ($code -eq 0 -and $state -eq 'Foreground') { return }
    } catch { return $failed }
    return $failed
}

function Show-WslDashboardWindow([string]$Exe, [string]$ExeHash) {
    $budgetMs = 6000
    $pollMs = 250
    $child = $null
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $api = Get-WslWindowApi
    $admin = Test-WslAdministrator
    $existing = @(Get-WslDashboardProcesses $api $Exe)
    $requested = $activated = [IntPtr]::Zero
    $checkedBuild = $focusTried = $false
    $state = 'Missing'
    try {
        if (!$existing.Count) { $child = Start-WslDashboardProcess $Exe }
        else { Write-Host '  发现 Dashboard 候选进程，正在核对主窗口和权限。' }
        Write-Host "  正在确认 Dashboard 前台窗口，最多 $($budgetMs / 1000) 秒。"
        for ($attempt = 0; ; $attempt++) {
            if (!$attempt -and $existing.Count) { $processes = $existing }
            else { $processes = @(Get-WslDashboardProcesses $api $Exe) }
            # 首次启动时优先跟踪启动 PID；启动器退出后再查找单实例接收方。
            $targets = $processes
            if ($child -and !$child.HasExited) {
                if (!$existing.Count) { $targets = @($processes | Where-Object { $_.Id -eq $child.Id }) }
                else { $targets = @($processes | Where-Object { $_.Id -ne $child.Id }) }
            }
            $window = if ($targets.Count) { Get-WslDashboardWindow $api $targets.Id }
            $state = Get-WslDashboardWindowState $api $window
            $candidate = if ($window) { $targets | Where-Object { $_.Id -eq $window.Id } }
                         elseif ($targets.Count -eq 1) { $targets[0] }
            if ($candidate -and !$candidate.Verified) {
                return '发现疑似 Dashboard 主窗口，但无法核实程序身份。请手动检查系统托盘和任务栏。'
            }
            if ($state -eq 'Foreground') { return }
            if ($candidate -and !$admin) {
                if ($candidate.Elevated) {
                    if ($window -and $timer.ElapsedMilliseconds -lt $budgetMs) {
                        return Invoke-WslDashboardAdmin $api $window $candidate
                    }
                    return 'Dashboard 已在管理员权限下运行，但未确认可唤回的主窗，请从托盘手动打开。'
                }
                if ($null -eq $candidate.Elevated) {
                    return '无法确认 Dashboard 进程权限，未操作其窗口。请从系统托盘手动打开。'
                }
            }
            # 到期只做最后一次只读复查，不再发起恢复、唤回或聚焦。
            if ($timer.ElapsedMilliseconds -ge $budgetMs) { break }
            if ($state -eq 'Hidden' -and $requested -ne $window.Handle) {
                [void]$api::ShowWindowAsync($window.Handle, 9) # SW_RESTORE
                $requested = $window.Handle
            } elseif ($state -in 'Hidden','Offscreen' -and !$child -and !$checkedBuild -and
                $window.Id -in $existing.Id -and $attempt -ge 2) {
                $checkedBuild = $true
                if ((Test-WslDashboardBuild $candidate.Path $Exe $ExeHash) -and $timer.ElapsedMilliseconds -lt $budgetMs -and
                    (Get-WslDashboardWindowState $api $window) -in 'Hidden','Offscreen') {
                    Write-Host '  主窗口仍不可见，正在通过已校验的同版 Dashboard 请求唤回。'
                    $child = Start-WslDashboardProcess $Exe
                }
            } elseif ($state -eq 'Background') {
                if ($activated -eq [IntPtr]::Zero) {
                    [void]$api::SetForegroundWindow($window.Handle)
                    $activated = $window.Handle
                } elseif (!$focusTried -and $activated -eq $window.Handle) {
                    $focusTried = $true
                    try { Request-WslDashboardFocus $window $timer $budgetMs }
                    catch { <# 聚焦不可用时仍由原窗口核对前台并提供手动指引。 #> }
                }
                if ((Get-WslDashboardWindowState $api $window) -eq 'Foreground') { return }
            }
            $remaining = $budgetMs - [int]$timer.ElapsedMilliseconds
            if ($remaining -gt 0) { Start-Sleep -Milliseconds ([Math]::Min($pollMs, $remaining)) }
        }
        if (!$processes.Count) {
            if ($child -and $child.HasExited -and $child.ExitCode -eq 0) {
                return 'Dashboard 启动进程已正常退出，但未确认接收请求的窗口。请检查系统托盘及其他权限下运行的 Dashboard。'
            }
            return '等待超时，未发现当前会话的 Dashboard 进程，请检查程序是否启动失败或已退出。'
        }
        if ($state -eq 'Background') { return 'Dashboard 主窗口已显示，但未确认在前台，请用 Alt+Tab 或任务栏切换到该窗口。' }
        $reason = switch ($state) {
            'Hidden' { 'Dashboard 主窗口仍隐藏或最小化' }
            'Offscreen' { 'Dashboard 主窗口仍在屏幕外' }
            default { '已找到 Dashboard 进程，但未识别到主窗口' }
        }
        return "等待超时，$reason。请从系统托盘的 Dashboard 图标手动打开主窗口，或检查是否有错误提示。"
    } finally {
        if ($child) {
            try {
                if ($child.HasExited) { Write-Host "  Dashboard 启动进程 PID=$($child.Id)，退出码=$($child.ExitCode)。" }
            } catch { <# 启动器退出状态仅用于诊断，不能代替主窗验证。 #> }
            finally { $child.Dispose() }
        }
    }
}

function Open-WslDashboard([hashtable]$Package, [switch]$PrepareOnly, [hashtable]$Workspace) {
    $dashboard = (Get-WslPackages).Dashboard
    $zipHash = $dashboard.zipSha256
    $exeHash = $dashboard.exeSha256
    $name = "WSLDashboard.$($dashboard.version).Portable.x64.exe"
    $directory = Get-WslToolDirectory "Dashboard-$($dashboard.version)"
    $exe = [IO.Path]::Combine($directory, $name)
    Write-Host "START 校验 Dashboard 便携包：`n  $(Format-WslDetail $Package.Zip)"
    Add-Type -AssemblyName System.IO.Compression
    $file = [IO.File]::OpenRead($Package.Zip)
    try {
        if ((Get-FileHash -InputStream $file -Algorithm SHA256).Hash -ne $zipHash) { throw 'Dashboard ZIP 校验失败。' }
        $file.Position = 0
        if (![IO.Directory]::Exists($directory)) {
            $archive = [IO.Compression.ZipArchive]::new($file, [IO.Compression.ZipArchiveMode]::Read)
            try {
                $entry = $archive.GetEntry($name)
                if (!$entry -or $archive.Entries.Count -ne 1) { throw 'Dashboard 压缩包内容不符。' }
                # 校验后再整目录发布，不向共享位置已有的目录内补写程序。
                $stage = $directory + '.tmp-' + [guid]::NewGuid().ToString('N')
                [void][IO.Directory]::CreateDirectory($stage)
                if ($Workspace) { $Workspace.Status = "待清理：$(Format-WslDetail $stage)" }
                try {
                    $out = [IO.File]::Open([IO.Path]::Combine($stage, $name), 'CreateNew', 'ReadWrite', 'None')
                    try {
                        $reader = $entry.Open()
                        try { $reader.CopyTo($out) } finally { $reader.Dispose() }
                        $out.Position = 0
                        if ((Get-FileHash -InputStream $out -Algorithm SHA256).Hash -ne $exeHash) { throw 'Dashboard 解压校验失败。' }
                    } finally { $out.Dispose() }
                    [IO.Directory]::Move($stage, $directory)
                    $stage = $null
                } finally {
                    if ($stage) { [IO.Directory]::Delete($stage, $true) }
                    if ($Workspace) { $Workspace.Status = '已清理' }
                }
            } finally { $archive.Dispose() }
        }
    } finally { $file.Dispose() }
    if (![IO.File]::Exists($exe) -or ([IO.File]::GetAttributes($exe) -band [IO.FileAttributes]::ReparsePoint)) {
        throw '已有 Dashboard 程序缺失或为重解析点，未覆盖或启动。'
    }
    $program = [IO.File]::OpenRead($exe)
    try {
        if ((Get-FileHash -InputStream $program -Algorithm SHA256).Hash -ne $exeHash) {
            throw '已有 Dashboard 程序校验失败，未覆盖或启动。'
        }
        Write-Host "OK 校验通过：$(Format-WslDetail $exe)"
        if ($PrepareOnly) { return $exe }
        Write-Host 'START 打开 WSL Dashboard'
        Wait-WslWindowNotice -Dashboard @(
            '首次导入：添加实例 → 本地 RootFS。已有实例不用重复导入。'
            "镜像：$(Format-WslDetail $Package.Image)"
            '实例名：debian13-agent。请选择独立空目录，不覆盖已有实例。'
            '例如 D:\WSL\debian13-agent，不要选安装包所在的 files 目录。'
            '首次不要从 Dashboard 启动。导入后回向导选 3 完成绑定。'
            '如需 UAC 授权，看完结果后按回车关闭管理员窗口。'
        ) '将打开或切换到 Dashboard。' 'WSL 已就绪，Dashboard 校验通过'
        $pending = Show-WslDashboardWindow $exe $exeHash
        if ($pending) { return $pending }
        Write-Host 'OK 已确认 Dashboard 窗口在前台。'
    } finally { $program.Dispose() }
}

function Invoke-WslPreview {
    if (!(Test-WslConsole)) {
        return @{ Code = 1; Message = '-Preview 需要可交互的本地控制台，请取消重定向后重试。' }
    }
    Write-Host 'START 模拟首次配置：只核对离线包并读取硬件信息，不检查或安装 WSL，不提权，不写入文件。'
    try {
        $options = @{ Preview = $true }
        $source = Read-WslInstallSource $options
        if (!$source) { return @{ Code = 0; Message = '已取消预览，未做更改。' } }
        $plan = Read-WslInstallPlan $options
        if (!$plan) { return @{ Code = 0; Message = '已取消预览，未做更改。' } }
        Write-Host 'OK 模拟生成的 .wslconfig 全文：'
        Write-Host $plan.Text
        $result = @{ Code = 0; Message = '预览完成，未做更改。' }
    } catch [IO.EndOfStreamException] {
        return @{ Code = 1; Message = "预览中断：$(Format-WslDetail $_.Exception.Message)" }
    } catch {
        $result = @{ Code = 1; Message = "预览失败：$(Format-WslDetail $_.Exception.Message)" }
    }
    Write-Host $result.Message
    try { $null = Read-WslLine '按回车结束预览' }
    catch {
        $result.Code = 1
        $result.Message += "结束确认失败：$(Format-WslDetail $_.Exception.Message)"
    }
    return $result
}

function Start-WslPreparation([switch]$Install, [switch]$Configure, [string]$Processors, [string]$MemoryGB, [switch]$Check, [switch]$Preview, [string]$SwapGB) {
    $ErrorActionPreference = 'Stop'
    $workspace = @{ Status = '未创建' }
    $wizardActivity = $null
    $upgradeRound = $false
    $round = $null
    if ($Preview) {
        if ($PSBoundParameters.Count -ne 1) {
            $result = @{ Code = 1; Message = '-Preview 必须单独使用，不能与其他操作或资源参数组合。' }
        } else { $result = Invoke-WslPreview }
    } elseif ($PSBoundParameters.Count -or !(Test-WslConsole)) {
        $result = Invoke-WslRound @PSBoundParameters
    } else {
        $result = $null
        $exitMessage = '已取消，未执行操作。'
        $wizardActivity = [Diagnostics.Stopwatch]::StartNew()
        try {
            while ($true) {
                $selection = Read-WslWizard
                if (!$selection) {
                    if (!$result) { $result = @{ Code = 0; Message = $exitMessage } }
                    break
                }
                $upgradeRound = [bool]$selection.Upgrade
                # 每轮独立执行并完成清理，再询问是否继续；不复用上一轮的配置计划。
                # 子菜单输入中断属于新一轮，不等同于完成操作后等待回车时断开。
                try {
                    if ($selection.Launch) { $round = Invoke-WslClientMenu $workspace }
                    elseif ($selection.Tool) { $round = Invoke-WslTool $workspace }
                    elseif ($selection.Upgrade) { $round = Invoke-WslUpgradeMenu }
                    else { $round = Invoke-WslRound @selection -Interactive -Workspace $workspace }
                } catch [IO.EndOfStreamException] {
                    $round = @{ Cancelled = $true; Code = 1; Message = "错误：$(Format-WslDetail $_.Exception.Message)" }
                }
                # 上轮结论已经显示。取消或返回时只标明退出码来源，不把旧结论当作本轮结果。
                if (($round.Back -or $round.Cancelled) -and $result -and $result.Code -ne 0) {
                    $result.Message = if ($result.Code -eq 3010) { '保留上次退出码，请手动重启 Windows。' }
                                      else { '保留上次退出码。' }
                }
                if ($round.Back) {
                    if ($round.Cancelled) { Write-Host $round.Message }
                    if ($result.Code -eq 0) { $result = $null }
                    $exitMessage = '已退出向导。'
                    $round = $null
                    continue
                }
                if ($round.Cancelled) {
                    # 取消和中断都保留已有非零码，但不把上轮成功消息当成本轮结果。
                    if ($result -and $result.Code -ne 0) { Write-Host $round.Message }
                    else { $result = $round }
                    break
                }
                $result = $round
                Write-Host ''
                Write-Host "结论：$($result.Message)"
                if ($upgradeRound -and $result.Code -ne 0) {
                    if ($result.Protect) {
                        Write-Host '请保留现场、备份和 Linux 实例内的 /etc/.debian13-upgrade-*。'
                        Write-Host '不要批量删除、盲目重试或恢复。请维护者核对，勿发送配置或凭据。'
                    }
                    Write-Host '排障：请查阅随包 files/常见问题与排障.md 的升级说明。'
                }
                if ($round.Code -eq 0 -and $selection.Check) {
                    if ($round.NextStep) { Write-Host "下一步：$($round.NextStep)" }
                    else { Write-Host '下一步：按回车返回菜单，选 2 部署 Debian 13 Agent。' }
                } elseif ($round.Code -eq 0 -and $selection.Install) {
                    Write-Host '下一步：首次请手动导入 debian13-agent，不要从 Dashboard 启动。'
                    Write-Host '导入后回到这里，按回车返回菜单，选 3 完成绑定并启动。'
                }
                do {
                    $next = Read-WslLine '按回车返回菜单，或输入 Q 退出' '本轮操作结束，请查看向导结果，返回菜单或退出。' -TerminalOnly:$selection.Tool
                } until ($next.Length -eq 0 -or $next -eq 'q')
                if ($next -eq 'q') { break }
            }
        } catch {
            $detail = Format-WslDetail $_.Exception.Message
            if ($result) {
                Write-Host "向导已结束，保留上次操作结果：$detail"
            } else {
                $result = @{ Code = 1; Message = "错误：$detail" }
            }
        }
    }
    $summary = if ($round -and !$round.Cancelled) { '' } else { $result.Message }
    $scope = if ($upgradeRound) { 'Windows ' } else { '' }
    $note = if ($upgradeRound -and !$summary) { '（不代表 Linux 事务状态）' } else { '' }
    Write-Host "RESULT 退出码=$($result.Code)；${summary}${scope}临时工作区：$($workspace.Status)${note}。"
    return $result.Code
}

if ($MyInvocation.InvocationName -ne '.') {
    exit (Start-WslPreparation @PSBoundParameters)
}
