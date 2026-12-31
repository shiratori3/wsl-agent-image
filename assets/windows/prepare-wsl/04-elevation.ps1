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
