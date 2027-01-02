#requires -Version 5.1
# 点源只加载函数；所有宿主探测及 wsl.exe 调用都使用内存替身。
$ErrorActionPreference = 'Stop'
$source = Join-Path (Split-Path $PSScriptRoot) 'scripts/measure-wsl.ps1'
. $source

foreach ($encoding in [Text.Encoding]::Unicode, [Text.Encoding]::UTF8) {
    $bytes = $encoding.GetBytes("示例`r`ndebian13-agent`r`n")
    if ((ConvertFrom-MeasureBytes $bytes) -cne "示例`r`ndebian13-agent") { throw '列表解码错误' }
}
if ((ConvertFrom-MeasureBytes ([byte[]]@())) -cne '') { throw '空列表解码错误' }

# 用未完成的内存任务分别模拟管道未关闭，不创建进程或调用 WSL。
foreach ($mode in 'ok','exitTimeout','stdoutTimeout','stderrTimeout','diagnostic','failed') {
    $fake = [pscustomobject]@{ WaitMs = 0; Exited = $mode -ne 'exitTimeout'; ExitCode = [int]($mode -eq 'failed') }
    $fake | Add-Member ScriptMethod WaitForExit {
        if ($args.Count -ne 1) { throw '必须有界等待' }
        $this.WaitMs = $args[0]
        return $this.Exited
    }
    $stdout = [Threading.Tasks.TaskCompletionSource[string]]::new()
    $stderr = [Threading.Tasks.TaskCompletionSource[string]]::new()
    if ($mode -ne 'stdoutTimeout') { $stdout.SetResult('') }
    if ($mode -ne 'stderrTimeout') {
        $message = if ($mode -eq 'diagnostic') { '模拟诊断' } else { '' }
        $stderr.SetResult($message)
    }
    $failure = $null
    try { Wait-MeasureCommand $fake ([Diagnostics.Stopwatch]::StartNew()) $stdout.Task $stderr.Task 720000 5 }
    catch { $failure = $_ }
    $expected = switch ($mode) {
        'ok' { '' }
        'exitTimeout' { '等待超时' }
        'stdoutTimeout' { '输出读取超时' }
        'stderrTimeout' { '输出读取超时' }
        default { '错误或诊断' }
    }
    if ($fake.WaitMs -ne 720000 -or (!$expected -and $failure) -or ($expected -and "$failure" -notmatch $expected)) {
        throw "等待或诊断处理错误：$mode $failure"
    }
}

function Get-MeasureWslPath { return 'C:\Windows\System32\wsl.exe' }
function Get-MeasureVhdBytes([string]$Name) {
    if ($Name -cne 'debian13-agent') { throw '磁盘查询目标错误' }
    if ($case -eq 'disk') { throw '模拟磁盘缺失' }
    return 6GB
}
function Get-MeasureVmProcess {
    if ($case -eq 'warmVm' -or ($state.Started -and $case -ne 'noVmCounter')) {
        return [pscustomobject]@{ ProcessName = 'VmmemWSL'; WorkingSet64 = 3GB }
    }
}
function Invoke-MeasureCommand([string]$Path, [string]$Arguments, [int]$IdleWait = 0) {
    if ($Path -cne 'C:\Windows\System32\wsl.exe') { throw '启动器路径错误' }
    $calls.Add($Arguments)
    $text = ''
    $prefix = '-d debian13-agent -u agent --cd / --exec'
    $id = '01234567-89ab-cdef-0123-456789abcdef'
    $stat = '1 (systemd (init)) S ' + ('0 ' * 18) + '42 4096'
    switch -CaseSensitive ($Arguments) {
        '--list --quiet' {
            $text = "other`ndebian13-agent-old"
            if ($case -ne 'missing') { $text += "`ndebian13-agent" }
        }
        '--list --running --quiet' {
            if ($case -eq 'unknown') { throw '模拟查询失败' }
            if ($case -eq 'other') { $text = 'other' }
            if ($case -eq 'running' -or $state.Started) { $text = 'debian13-agent' }
            if ($state.Sampled -and $case -eq 'race') { $text += "`nother" }
        }
        "$prefix /bin/true" {
            if ($case -eq 'failed') { throw '模拟启动失败' }
            $state.Started = $true
        }
        "$prefix /bin/cat /proc/uptime /proc/sys/kernel/random/boot_id /proc/1/stat" {
            $text = "0.00 0.00`n$id`n$stat"
            if ($case -eq 'warmKernel') { $text = "3600.00 0.00`n$id`n$stat" }
        }
        "$prefix /bin/sleep $($options.IdleSeconds)" {
            if ($IdleWait -ne $options.IdleSeconds) { throw '未为实例内等待预留时间' }
            $state.Waited = $true
        }
        "$prefix /bin/cat /proc/meminfo /proc/sys/kernel/random/boot_id" {
            if (!$state.Waited) { throw '未等待即采样' }
            if ($case -eq 'restart') { $id = '1' * 36 }
            $text = "MemTotal: 8388608 kB`nMemFree:  2097152 kB`nMemAvailable: 5242880 kB`n$id"
            if ($case -eq 'invalidMem') { $text = $text.Replace('MemAvailable','Other') }
        }
        "$prefix /usr/bin/df -B1 --output=used /" {
            $state.Sampled = $true
            $text = "已用`n  4294967296"
            if ($case -eq 'invalidDf') { $text = "已用`n 42 K" }
        }
        "$prefix /bin/cat /proc/sys/kernel/random/boot_id /proc/1/stat" {
            if (!$state.Sampled) { throw '未在 df 之后复核' }
            if ($case -eq 'lateRestart') { $id = $id.Replace('0123','1123') }
            if ($case -eq 'initRestart') { $stat = $stat.Replace('42 4096','43 4096') }
            if ($case -eq 'missingStat') { $stat = '' }
            $text = "$id`n$stat"
        }
        default { throw "意外操作：$Arguments" }
    }
    $elapsed = if ($Arguments.EndsWith('/bin/true')) { 234.567 } else { 999.0 }
    return @{ Text = $text; Milliseconds = $elapsed }
}

$calls = [Collections.Generic.List[string]]::new()
foreach ($case in 'ok','noVmCounter','invalidName','noConsent','invalidDelay','missing','disk','unknown','other',
    'running','warmVm','failed','warmKernel','restart','lateRestart','initRestart','missingStat','race','invalidMem','invalidDf') {
    $state = @{}
    $calls.Clear()
    $options = @{ Distro = 'debian13-agent'; IdleSeconds = 7; StartTrustedInitialized = $true }
    if ($case -eq 'noVmCounter') { $options.IdleSeconds = 600 }
    if ($case -eq 'invalidName') { $options.Distro = 'other --exec test' }
    if ($case -eq 'noConsent') { $options.StartTrustedInitialized = $false }
    if ($case -eq 'invalidDelay') { $options.IdleSeconds = 0 }
    $failure = $null
    try { $result = Measure-Wsl @options -Json:($case -eq 'ok') }
    catch { $failure = $_ }
    if ($case -in 'ok','noVmCounter') {
        if ($failure) { throw $failure }
        if ($case -eq 'ok') {
            if ($result -isnot [string]) { throw 'JSON 输出混入其他对象' }
            $result = ConvertFrom-Json $result
            if ($result.VmmemWSLWorkingSetBytes -ne 3GB) { throw '工作集采样错误' }
        } elseif ($null -ne $result.VmmemWSLWorkingSetBytes) { throw '缺失工作集不应伪报为零' }
        if ($result.Distro -cne 'debian13-agent' -or $result.ColdStartToTrueMs -ne 234.567 -or
            $result.VhdxFileLengthBytesBeforeStart -ne 6GB -or $result.LinuxRootDfUsedBytes -ne 4GB -or
            $result.IdleSeconds -ne $options.IdleSeconds -or $result.MemTotalBytes -ne 8GB -or $result.MemFreeBytes -ne 2GB -or
            $result.MemAvailableBytes -ne 5GB -or $result.IdleUsedBytes -ne 3GB -or
            $calls.Count -ne 10 -or $calls[1] -cne '--list --running --quiet' -or !$calls[2].EndsWith('/bin/true')) {
            throw "采集口径或顺序错误：$case"
        }
    } elseif (!$failure) { throw "未拒绝：$case" }
    if ($case -in 'lateRestart','initRestart' -and "$failure" -notmatch '磁盘采样后检测到') {
        throw "未识别采样后的重启：$case $failure"
    }
    if ($case -eq 'missingStat' -and "$failure" -notmatch '无法复核内核') { throw '未拒绝 PID 1 信息缺失' }
    if ($case -in 'invalidName','noConsent','invalidDelay' -and $calls.Count) { throw '无效参数触发了查询' }
    if ($case -in 'missing','disk','unknown','other','running','warmVm' -and @($calls -like '-d *').Count) {
        throw "预检失败却启动了实例：$case"
    }
    if ($case -in 'failed','warmKernel' -and $state.Waited) { throw '不满足冷启动条件仍继续采样' }
}
Write-Output 'OK WSL 性能采集离线测试通过'
