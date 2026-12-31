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
