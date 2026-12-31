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
