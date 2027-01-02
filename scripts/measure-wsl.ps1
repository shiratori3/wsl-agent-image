#requires -Version 5.1
<#
.SYNOPSIS
在 Windows 上启动已初始化的可信 WSL 2 实例，采集一次冷启动、磁盘和空闲期内存快照。
.DESCRIPTION
先自行确认无人使用 WSL，所有实例及共享 VM 均已停止。脚本不停止实例、不提权、不改配置。
启动会触发实例自身的服务、日志和其他正常写入。请勿用于未初始化的母版或不可信实例。
冷启动只计从启动 wsl.exe 到 /bin/true 返回，不代表服务就绪。空闲期不检测实际负载。
.EXAMPLE
.\scripts\measure-wsl.ps1 -Distro debian13-agent -StartTrustedInitialized -IdleSeconds 30 -Json
#>
[CmdletBinding()]
param(
    [string]$Distro,
    [switch]$StartTrustedInitialized,
    [int]$IdleSeconds = 30,
    [switch]$Json
)

function Get-MeasureWslPath {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT -or ![Environment]::Is64BitProcess) {
        throw '请在 Windows 的 64 位 PowerShell 中运行。'
    }
    $path = [IO.Path]::Combine([Environment]::SystemDirectory, 'wsl.exe')
    if (![IO.File]::Exists($path) -or !(Get-Service -Name WslService -ErrorAction SilentlyContinue)) {
        throw '未确认已安装现代 WSL，未请求启动。'
    }
    return $path
}

function Get-MeasureVhdBytes([string]$Name) {
    $keys = Get-ChildItem -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' -ErrorAction Stop
    $target = @($keys | Where-Object { $_.GetValue('DistributionName') -ceq $Name })
    if ($target.Count -ne 1 -or $target[0].GetValue('Version') -ne 2) {
        throw '未找到唯一同名的 WSL 2 注册项，请核对当前 Windows 用户和实例名大小写。'
    }
    $base = [string]$target[0].GetValue('BasePath')
    $leaf = [string]$target[0].GetValue('VhdFileName', 'ext4.vhdx')
    if ($base -notmatch '\A(?:\\\\\?\\)?[A-Za-z]:\\' -or $leaf -notmatch '\A[^\\/:*?"<>|\p{Cc}]+\.vhdx\z') {
        throw '只支持注册在本机盘符路径中的 VHDX。'
    }
    $disk = [IO.FileInfo]::new([IO.Path]::Combine($base, $leaf))
    if (!$disk.Exists -or ($disk.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $disk.Length -le 0) {
        throw '未找到普通 VHDX 文件，无法采集启动前文件长度。'
    }
    return $disk.Length
}

function Get-MeasureVmProcess {
    # 发行版退出后，WSL 2 共享虚拟机仍可能存活。旧版 Vmmem 也保守视为占用。
    Get-Process -ErrorAction Stop | Where-Object { $_.ProcessName -in 'VmmemWSL','Vmmem' }
}

function ConvertFrom-MeasureBytes([byte[]]$Bytes) {
    # wsl.exe 列表可能为无 BOM 的 UTF-16LE；Linux 命令输出为 UTF-8。
    $encoding = [Text.UTF8Encoding]::new($false, $true)
    if ([array]::IndexOf($Bytes, [byte]0) -ge 0 -or ($Bytes.Length -ge 2 -and $Bytes[0] -eq 255 -and $Bytes[1] -eq 254)) {
        $encoding = [Text.UnicodeEncoding]::new($false, $false, $true)
    }
    return $encoding.GetString($Bytes).TrimStart([char]0xfeff).TrimEnd("`r", "`n")
}

function Wait-MeasureCommand($Process, $Clock, $OutputTask, $ErrorTask, [int]$TimeoutMs, [int]$DrainMs = 5000) {
    if (!$Process.WaitForExit($TimeoutMs)) {
        throw 'wsl.exe 等待超时，拒绝本次测量。未终止实例或命令，请手动核对运行状态。'
    }
    $Clock.Stop()
    # 即使启动器已经退出，后代也可能仍持有管道。两路共用一个收尾时限，计时不含收尾。
    if (![Threading.Tasks.Task]::WaitAll([Threading.Tasks.Task[]]@($OutputTask, $ErrorTask), $DrainMs)) {
        throw 'wsl.exe 输出读取超时，拒绝本次测量。未停止实例。'
    }
    if ($Process.ExitCode -ne 0 -or $ErrorTask.Result.Length) {
        throw "wsl.exe 返回错误或诊断（退出码 $($Process.ExitCode)），本次不报告测量值。"
    }
}

function Invoke-MeasureCommand([string]$Path, [string]$Arguments, [int]$IdleWait = 0) {
    $process = [Diagnostics.Process]::new()
    $buffer = [IO.MemoryStream]::new()
    try {
        $info = $process.StartInfo
        $info.FileName = $Path
        $info.Arguments = $Arguments
        $info.UseShellExecute = $false
        $info.RedirectStandardInput = $true
        $info.RedirectStandardOutput = $true
        $info.RedirectStandardError = $true
        $clock = [Diagnostics.Stopwatch]::StartNew()
        [void]$process.Start()
        $process.StandardInput.Close()
        $outputTask = $process.StandardOutput.BaseStream.CopyToAsync($buffer)
        $errorTask = $process.StandardError.ReadToEndAsync()
        Wait-MeasureCommand $process $clock $outputTask $errorTask ((120 + $IdleWait) * 1000)
        return @{ Text = ConvertFrom-MeasureBytes $buffer.ToArray(); Milliseconds = $clock.Elapsed.TotalMilliseconds }
    } finally {
        $buffer.Dispose()
        $process.Dispose()
    }
}

function Get-MeasureBoot([string]$Text) {
    # /proc/1/stat 第 2 字段可含空格和括号。取第 22 字段 starttime，区分同一内核内重启的实例。
    $pattern = '\A([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\r?\n1 \([^\r\n]+\) \S (?:-?[0-9]+ ){18}([0-9]+)(?: [^\r\n]*)?\z'
    if ($Text -cnotmatch $pattern) { throw '无法复核内核 boot_id 和实例 PID 1 启动时间。' }
    return @{ BootId = $Matches[1]; StartTicks = $Matches[2] }
}

function Measure-Wsl {
    [CmdletBinding()]
    param(
        [ValidatePattern('\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\z')][string]$Distro,
        [switch]$StartTrustedInitialized,
        [ValidateRange(1,600)][int]$IdleSeconds = 30,
        [switch]$Json
    )
    $ErrorActionPreference = 'Stop'
    if (!$Distro -or !$StartTrustedInitialized) {
        throw '须指定 -Distro 实例名，并用 -StartTrustedInitialized 确认允许启动已初始化的可信实例。'
    }
    $path = Get-MeasureWslPath
    $prefix = "-d $Distro -u agent --cd / --exec"
    [Console]::Error.WriteLine("将核对停机状态后启动 $Distro；实例服务可能写入日志等数据。采集后不自动停止。")
    $registered = (Invoke-MeasureCommand $path '--list --quiet').Text -split '[\r\n]+'
    if ($registered -cnotcontains $Distro) { throw '实例未注册或名称不完全匹配。' }
    $vhdBytes = Get-MeasureVhdBytes $Distro
    $running = '--list --running --quiet'
    if ((Invoke-MeasureCommand $path $running).Text -cne '' -or @(Get-MeasureVmProcess).Count) {
        throw '仍有运行中的发行版或共享虚拟机，或无法确认全部停止。未启动测量。'
    }
    $window = [Diagnostics.Stopwatch]::StartNew()
    $cold = Invoke-MeasureCommand $path "$prefix /bin/true"
    if ($cold.Text -cne '' -or (Invoke-MeasureCommand $path $running).Text -cne $Distro) {
        throw '冷启动返回异常，或运行中的实例不止指定目标。'
    }
    # 进程枚举并非原子检查；内核运行时间若早于计时窗口，不能把这次启动记作冷启动。
    $identity = '/proc/sys/kernel/random/boot_id /proc/1/stat'
    $boot = (Invoke-MeasureCommand $path "$prefix /bin/cat /proc/uptime $identity").Text
    $window.Stop()
    if ($boot -cnotmatch '(?s)\A([0-9]+\.[0-9]+) [0-9]+\.[0-9]+\r?\n(.+)\z' -or
        [double]::Parse($Matches[1], [Globalization.CultureInfo]::InvariantCulture) -gt $window.Elapsed.TotalSeconds) {
        throw '无法确认内核在本次计时窗口内启动，拒绝记录为冷启动。'
    }
    $initial = Get-MeasureBoot $Matches[2]
    # 在实例内等待，避免短命令退出后空闲回收导致下一次采样实际是另一次启动。
    $null = Invoke-MeasureCommand $path "$prefix /bin/sleep $IdleSeconds" -IdleWait $IdleSeconds
    $memory = (Invoke-MeasureCommand $path "$prefix /bin/cat /proc/meminfo /proc/sys/kernel/random/boot_id").Text
    if (!$memory.EndsWith("`n$($initial.BootId)")) { throw '采样期间内核已重启或无法复核。' }
    $workingSet = $null
    $vm = @(Get-MeasureVmProcess | Where-Object { $_.ProcessName -eq 'VmmemWSL' })
    if ($vm.Count -eq 1) { $workingSet = $vm[0].WorkingSet64 }
    $disk = (Invoke-MeasureCommand $path "$prefix /usr/bin/df -B1 --output=used /").Text
    $final = Get-MeasureBoot (Invoke-MeasureCommand $path "$prefix /bin/cat $identity").Text
    if ($final.BootId -cne $initial.BootId -or $final.StartTicks -cne $initial.StartTicks) {
        throw '磁盘采样后检测到内核或实例重启，本次结果无效。'
    }
    if ((Invoke-MeasureCommand $path $running).Text -cne $Distro) { throw '采样期间运行实例发生变化。' }
    if ($disk -cnotmatch '\A[^\r\n]+\r?\n[ \t]*([0-9]+)[ \t]*\z') { throw '无法解析根分区 df 输出。' }
    $used = [long]$Matches[1]
    $mem = @{}
    foreach ($key in 'MemTotal','MemFree','MemAvailable') {
        $rows = [regex]::Matches($memory, "(?m)^${key}:[ `t]+([0-9]+)[ `t]+kB`r?$")
        if ($rows.Count -ne 1) { throw "无法解析 /proc/meminfo 中的 $key。" }
        $mem[$key] = [long]$rows[0].Groups[1].Value * 1024
    }
    if ($mem.MemTotal -le 0 -or $mem.MemFree -gt $mem.MemTotal -or $mem.MemAvailable -gt $mem.MemTotal) {
        throw '内存采样值不一致。'
    }
    # VHDX 为启动前文件逻辑长度，非宿主实际分配空间；内存为共享 VM 快照，不是进程私有值。
    $result = [pscustomobject][ordered]@{
        Distro = $Distro
        VhdxFileLengthBytesBeforeStart = $vhdBytes
        LinuxRootDfUsedBytes = $used
        ColdStartToTrueMs = [math]::Round($cold.Milliseconds, 3)
        IdleSeconds = $IdleSeconds
        MemTotalBytes = $mem.MemTotal
        MemFreeBytes = $mem.MemFree
        MemAvailableBytes = $mem.MemAvailable
        IdleUsedBytes = $mem.MemTotal - $mem.MemAvailable
        VmmemWSLWorkingSetBytes = $workingSet
    }
    if ($Json) { return ($result | ConvertTo-Json -Compress) }
    return $result
}

if ($MyInvocation.InvocationName -ne '.') {
    Measure-Wsl @PSBoundParameters
}
