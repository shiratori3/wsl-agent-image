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
