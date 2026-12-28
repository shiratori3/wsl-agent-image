#requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path $PSScriptRoot) 'Prepare-WSL.ps1')

# 真实清单只检查绑定；以下用乱序的独立样本，不固定交付版本和数量。
$realPackages = Get-WslPackages
if (!$realPackages.Wsl.Length -or !$realPackages.Dashboard.version) { throw '真实清单读取失败' }
$expectedFiles = [IO.Path]::Combine((Split-Path $PSScriptRoot), 'files')
if ((Get-WslFilesDirectory) -ne $expectedFiles) { throw '交付文件目录错误' }
$getPackages = ${function:Get-WslPackages}
$localMsi = ${function:Invoke-WslLocalMsi}
$startSystem = ${function:Start-WslSystemProcess}
$newLaunch = ${function:New-WslSystemLaunch}
$newMap = ${function:New-WslMsiMap}
$first = @{ version = '7.8.9'; default = $true; prerelease = $false; sha256 = 'a' * 64 }
$second = @{ version = '8.9.0'; default = $false; prerelease = $true; sha256 = 'b' * 64 }
$third = @{ version = '9.0.1'; default = $false; prerelease = $false; sha256 = 'c' * 64 }
$mockDashboard = @{ version = '1.2.3'; zipSha256 = 'd' * 64; exeSha256 = 'e' * 64 }
function Read-TestPackages($Entries, [switch]$Tamper, $Zed, $Terminal) {
    $data = @{ wsl = $Entries; dashboard = $mockDashboard }
    if ($PSBoundParameters.ContainsKey('Zed')) { $data.zed = $Zed }
    if ($PSBoundParameters.ContainsKey('Terminal')) { $data.terminal = $Terminal }
    $json = ConvertTo-Json -InputObject $data -Depth 5
    $bytes = [Text.Encoding]::UTF8.GetBytes($json)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($Tamper) { $bytes[0] = 0 }
    ConvertFrom-WslPackages $bytes $hash
}
try { Read-TestPackages @($first) -Tamper; throw '未拒绝篡改' }
catch { if ($_.Exception.Message -notmatch 'SHA-256 校验失败') { throw } }
foreach ($bad in @(
    @{ version = "1.2.3';throw 'bad" }, @{ version = "1.2.3`n" }, @{ version = '1.2' },
    @{ sha256 = '0' * 63 }, @{ default = 'false' }, @{ prerelease = 1 },
    @{ version = $first.version }, @{ default = $true }
)) {
    $item = $second.Clone()
    foreach ($key in $bad.Keys) { $item[$key] = $bad[$key] }
    try { Read-TestPackages @($first,$item); throw '接受了无效清单' }
    catch { if ($_.Exception.Message -notmatch 'WSL 版本、摘要或默认项无效') { throw } }
}
try { Read-TestPackages @($second); throw '接受了无默认项清单' }
catch { if ($_.Exception.Message -notmatch '缺少默认') { throw } }
foreach ($field in 'version','zipSha256','exeSha256') {
    $saved = $mockDashboard[$field]
    $mockDashboard[$field] = '../invalid'
    try { Read-TestPackages @($first); throw '接受了无效 Dashboard 定义' }
    catch { if ($_.Exception.Message -notmatch 'Dashboard 定义无效') { throw } }
    finally { $mockDashboard[$field] = $saved }
}
$pair = Read-TestPackages @($second,$first)
$mockPackages = $pair
function Get-WslPackages {
    if (!$mockPackages) { throw 'packages.json SHA-256 校验失败。' }
    return $mockPackages
}
$getDashboard = ${function:Get-WslDashboardPackage}
$openDashboard = ${function:Open-WslDashboard}
$sendToast = ${function:Send-WslToast}
$toastHelper = New-WslToastHelper
# 只替换系统边界；前置条件分类、选项判断、复核和结果输出均运行正式逻辑。
if (([Console]::IsInputRedirected -or [Console]::IsOutputRedirected) -and (Test-WslConsole)) {
    throw '重定向时不应进入向导'
}
function Test-WslConsole { return $ConsoleAvailable }
function Test-WslAdministrator { return !$StandardUser }
function Start-Sleep([int]$Seconds) { $calls.Add("wait:$Seconds") }
function Send-WslToast { $calls.Add('notify') }
function Play-WslAttentionSound { $calls.Add('sound') }
function Start-WslSystemProcess([switch]$Install, [string]$Offline, [switch]$StartCompute) {
    if ($StartCompute) {
        if (!$StandardUser -or $Install -or $Offline) { throw '启动服务提权边界错误' }
        $calls.Add('UAC:compute')
        if ($ComputeCode -eq 1223) { throw [ComponentModel.Win32Exception]::new(1223) }
        return $ComputeCode
    }
    if ($Offline) { $calls.Add("UAC:msi$Offline") }
    elseif ($Install) { $calls.Add('UAC:install') } else { $calls.Add('UAC:check') }
    if (!$StandardUser) { throw '管理员不能重复提权' }
    if ($CancelUac -or ($Install -and $CancelInstallUac)) { throw [ComponentModel.Win32Exception]::new(1223) }
    if ($Install) {
        if ($InstallResult -eq 20) { $script:Service = 'Manual' }
        return $InstallResult
    }
    return $CheckResult
}
$checkMsi = ${function:Get-WslMsiProblem}
function Get-WslMsiProblem($Path, $Hash) {
    if ([IO.Path]::GetDirectoryName($Path) -ne $expectedFiles) { throw '未从 files 校验离线包' }
    if ([IO.Path]::GetFileName($Path) -eq 'wsl.7.8.9.0.x64.msi') { return $StableProblem }
    if ([IO.Path]::GetFileName($Path) -eq 'wsl.8.9.0.0.x64.msi') { return $SecondProblem }
    if ([IO.Path]::GetFileName($Path) -eq 'wsl.9.0.1.0.x64.msi') { return }
    throw '意外的离线包'
}
function Invoke-WslLocalMsi([string]$Offline) {
    $calls.Add("msi$Offline")
    if ($LocalMsiCode -eq 0) {
        if ($Register) { $script:Service = 'Manual' }
        return @{ Code = 0 }
    }
    ConvertFrom-WslSystemResult $LocalMsiCode -Install
}
function Read-WslConsoleInput {
    $reads.Add('read')
    if ([IO.Directory]::GetFiles($fixture, '*.tmp').Length) { throw '不应在临时文件存在时读取输入' }
    if (!$answersQueue.Count) { throw '非预期读取' }
    $answer = $answersQueue.Dequeue()
    if ($answer -eq '<EOF>') { return $null }
    if ($answer -eq '<error>') { throw "输入失败`r`n$([char]27)[31m$([char]0x202e)详情" }
    if ($RemoveBeforeConfirm -and $answer -eq 'y') { [IO.File]::Delete($target) }
    if ($DuringSource -and $reads.Count -eq 2) { [IO.File]::WriteAllText($target, 'other') }
    if ($Race -and $answer -eq 'y') { [IO.File]::WriteAllText($target, 'other') }
    return $answer
}
function Get-WslSystemPath {
    $dispatch.Add('check')
    if ($Denied) { throw '需要管理员' }
    return '/system/wsl.exe'
}
function Get-CimInstance($ClassName, $Filter, $ErrorAction) {
    switch ($ClassName) {
        'Win32_ComputerSystem' {
            $count = $Logical
            if ($ProbeCounts) {
                $count = $ProbeCounts[@($calls -eq 'probe').Count]
                $calls.Add('probe')
            }
            return @{ HypervisorPresent = $Hypervisor; NumberOfLogicalProcessors = $count; TotalPhysicalMemory = $Fallback }
        }
        'Win32_PhysicalMemory' {
            if ($Race -and !$Answers.Count) { [IO.File]::WriteAllText($target, 'other') }
            if ($NoModules) { throw '模块信息不可用' }
            foreach ($capacity in $Modules) { @{ Capacity = $capacity } }
        }
        'Win32_Processor' {
            $index = 0
            foreach ($flag in $Firmware) {
                @{ Architecture = $Arch; VirtualizationFirmwareEnabled = $flag
                   Name = "Test CPU $index"; NumberOfCores = 3 + $index }
                $index++
            }
        }
        'Win32_Service' {
            if ($Filter -ceq "Name='vmcompute'") {
                if ($ErrorAction -ne 'Stop') { throw '服务查询未区分错误和缺失' }
                if ($ComputeError) { throw '模拟私有主机信息' }
                if ($calls -contains 'compute' -or $calls -contains 'UAC:compute') {
                    if ($RecheckError) { throw '模拟私有主机信息' }
                    return @{ StartMode = 'Manual'; State = $RecheckState }
                }
                if ($Service -and $AfterRegistration) { return $AfterRegistration }
                return $ComputeService
            }
            if ($Filter -ne "Name='WslService'") { throw '服务名不符' }
            if ($Service) {
                return @{ StartMode = $Service; State = $MockServiceState; PathName = '"/Program Files/WSL\wslservice.exe" -test' }
            }
        }
        default { throw "非预期查询 $ClassName" }
    }
}
function Test-Path($LiteralPath, $PathType) {
    if ($PathType -ne 'Leaf') { throw '未检查文件类型' }
    switch ($LiteralPath.Replace('\', '/')) {
        '/system/wsl.exe' { return !$Missing }
        '/Program Files/WSL/wslservice.exe' { return $true }
        '/Program Files/WSL/tools/kernel' { return !$NoKernel }
        default { throw "非预期文件 $LiteralPath" }
    }
}
function Get-WindowsOptionalFeature([switch]$Online, $FeatureName) {
    if ($StandardUser) { throw '普通窗口不能直接查询组件' }
    if ($StopBeforeFeatures) { throw '虚拟化未确认时应先提示用户' }
    if (!$Online -or $FeatureName -ne 'VirtualMachinePlatform') { throw '功能名不符' }
    return @{ State = $Feature }
}
function Invoke-WslCommand($Path, $Arguments, [switch]$CaptureOutput) {
    if ($Path -ne '/system/wsl.exe') { throw '非系统路径' }
    if ($Arguments -cmatch '\A-d debian13-agent -u root --cd / --exec /bin/sh -c "([^"]+)"\z') {
        $calls.Add('binding-check')
        if (!$CaptureOutput -or $Matches[1] -cnotmatch 'debian13-agent-v1\\n.*cmp -s - /etc/debian13-agent-image.*! -e debian13-agent-bind-windows.*printf agent-legacy.*printf agent-bind') {
            throw '探测命令不符'
        }
        return @{ Code = $checkCode; Text = $checkText }
    }
    if ($Arguments -ceq '-d debian13-agent -u root --cd / --exec /usr/local/sbin/debian13-agent-bind-windows "D:\系统 & Windows"') {
        $calls.Add('bind')
        return @{ Code = $bindCode }
    }
    $calls.Add($Arguments)
    switch -CaseSensitive ($Arguments) {
        '--list --quiet' {
            if ($TargetRemoved -and $reads.Count -ge 2) { return @{ Code = 0; Text = 'other' } }
            return @{ Code = $listCode; Text = (ConvertFrom-WslOutput $listBytes ([Text.Encoding]::ASCII)) }
        }
        '--version' {
            if ($VersionError) { throw '版本命令不可用' }
            return @{ Code = $VersionCode; Text = (ConvertFrom-WslOutput $VersionBytes ([Text.Encoding]::ASCII)) }
        }
        '--help' { return @{ Code = $HelpCode; Text = (ConvertFrom-WslOutput ([Text.Encoding]::Unicode.GetBytes($HelpText)) ([Text.Encoding]::ASCII)) } }
        '--install --no-distribution' {
            if ($FeatureAfterInstall) { $script:Feature = $FeatureAfterInstall }
            if ($Register) { $script:Service = 'Manual' }
            return @{ Code = $Native }
        }
        default { throw "不允许 $Arguments" }
    }
}
function Start-WslClientProcess { throw '未隔离的启动请求' }
function Get-WslDashboardPackage {
    $calls.Add('package')
    if ($WithDashboard) { return @{ Image = 'debian13-agent.tar.gz' } }
}
function Open-WslDashboard($Package) {
    $calls.Add('dashboard')
    if ($DashboardError) { throw '模拟校验失败' }
    if ($DashboardPending) { return '未确认 Dashboard 在前台，请用 Alt+Tab 切换。' }
}
function Assert-Case(
    [int]$Expected, [string]$Trace = '', [switch]$Apply, [string]$Contains = '',
    [hashtable]$Options = @{}, [string]$Resources = '', [switch]$Existing, [switch]$Race,
    [string[]]$Answers = @(), [switch]$SkipDispatch, [switch]$RemoveBeforeConfirm, [int]$Rounds = 1,
    [switch]$StopBeforeInstall, [switch]$WithDashboard, [switch]$DashboardError,
    [string]$PreviewValues, [switch]$PreviewFailure, [switch]$DashboardPending, [switch]$Staged,
    [bool]$LowMemoryWarning,
    [switch]$NoClientMenu, [switch]$CancelClient, [switch]$TargetRemoved, [string]$Diagnostic,
    [int[]]$ProbeCounts, [switch]$ExistingDirectory, [switch]$DuringSource
) {
    if (!$fixture -or $env:USERPROFILE -cne $fixture) { throw '测试用户目录未隔离' }
    $target = [IO.Path]::Combine($fixture, '.wslconfig')
    if ($Existing) { [IO.File]::WriteAllText($target, 'original') }
    if ($ExistingDirectory) { [void][IO.Directory]::CreateDirectory($target) }
    $calls = [Collections.Generic.List[string]]::new()
    # 管理员入口保留正式分派，但绝不在测试宿主构造真实服务控制器。
    function New-WslSystemLaunch([switch]$StartCompute, [switch]$Install, $Offline) {
        if (!$StartCompute -or $StandardUser -or $Install -or $Offline) { throw '非预期的管理员操作' }
        return @{ Action = { $calls.Add('compute'); return $ComputeCode } }
    }
    $reads = [Collections.Generic.List[string]]::new()
    $dispatch = [Collections.Generic.List[string]]::new()
    $answersQueue = [Collections.Generic.Queue[string]]::new($Answers)
    if ($Apply) { $Options.Install = $true }
    $output = @(Start-WslPreparation @Options 6>&1)
    $log = $output -join "`n"
    if ($PSBoundParameters.ContainsKey('LowMemoryWarning') -and
        [regex]::Matches($log, '不建议启用 WSL').Count -ne [int]$LowMemoryWarning) {
        throw "低内存提示次数错误：$log"
    }
    if ($PSBoundParameters.ContainsKey('Diagnostic')) {
        $lines = @($output | Where-Object { "$_" -match '^诊断：' })
        if (($lines -join "`n") -cne $Diagnostic.Replace('；WSL=', "`n      WSL=")) { throw "诊断汇总错误或重复：$log" }
    }
    if ($log.Contains('模拟私有主机信息')) { throw '泄漏服务查询错误详情' }
    if ($log.Contains('确认执行？') -and $log -notmatch '(?s)安装后若运行条件已满足，将按需启动 vmcompute.*确认执行？') {
        throw '首次安装确认前未说明可能启动服务'
    }
    if ($log.Contains('管理员检查并修复虚拟机平台') -and !$log.Contains("虚拟机平台=已启用`n      WSL=服务和内核已安装；vmcompute=未找到服务")) {
        throw "不应把平台未启用、服务禁用或查询失败当作服务缺失：$log"
    }
    if ($Options.Preview) {
        $SkipDispatch = $true
        $ack = [int]([bool]$PreviewValues -or $PreviewFailure)
        if ($dispatch.Count -or $calls.Count -or
            $log -match '部署向导|检查配置|将联网安装|确认执行|启动器|WslService|vmcompute|打开 Dashboard|UAC 提示' -or
            @($output | Where-Object { "$_" -match '^按回车结束预览' }).Count -ne $ack) {
            throw "预览越过只读边界或等待次数不符：$log"
        }
        if ($PreviewValues) {
            $cpu, $memory, $swap = $PreviewValues.Split(',')
            $text = @('[wsl2]', 'networkingMode=nat', 'localhostForwarding=true', 'autoProxy=false',
                "processors=$cpu", "memory=${memory}GB", "swap=${swap}GB", '', '[experimental]', 'autoMemoryReclaim=gradual', '') -join "`r`n"
            if (!$log.Contains("确认预览？[y/N，Q 取消]") -or !$log.Contains($text) -or
                $log.IndexOf($text) -gt $log.IndexOf('按回车结束预览')) { throw "预览内容或顺序错误：$log" }
        } elseif ($log.Contains('[wsl2]')) { throw "未确认却输出了配置：$log" }
    }
    if (($CancelUac -or $CancelInstallUac) -and $log -match '错误：|WSL 2 已就绪|输入 D 打开 Dashboard') {
        throw "取消授权不应误报故障或允许继续导入：$log"
    }
    if ($Expected -eq 0 -and $Rounds -eq 1 -and $Answers.Count -and !$SkipDispatch -and
        $Answers[0] -in '1','' -and ($log -notmatch '(?s)START \[1/2\].*CPU 型号.*OK 硬件检查完成.*START \[2/2\].*vmcompute：.*虚拟机平台：.*OK 环境查看完成.*结论：已查看.*下一步：[^\r\n]+.*按回车返回菜单' -or
        ($log -split '按回车返回菜单', 2)[0] -match '已就绪|检查通过|检查配置|打开 Dashboard')) {
        throw "检测结果未按硬件、运行环境、结论和下一步显示：$log"
    }
    if ($Answers.Count -and $Answers[0] -eq '2' -and $log -notmatch '查看本机环境）' -and
        ($log -match 'CPU 型号|物理核心总数|WSL 程序版本' -or
        ($log -match 'WSL 建议分配' -and $log -notmatch '逻辑处理器数量 \['))) {
        throw "部署重复显示完整硬件报告或无关建议：$log"
    }
    if (!$Answers.Count -or $SkipDispatch) { $Rounds = 0 }
    $expectedChecks = $Rounds + [int]$StopBeforeInstall.IsPresent + [int]$CancelClient.IsPresent
    if (!$Options.Preview -and $Answers.Count -and $Answers[0] -eq '5') { $expectedChecks = 1 }
    if (!$Options.Preview -and $Answers.Count -and $Answers[0] -eq '4') {
        $expectedChecks = 0
        if ($calls.Count -or $log -notmatch '(?s)4  部署 WSL 工具.*解压到脚本旁.*不覆盖、不启动.*1  WSL Dashboard.*2  Zed.*0  返回主菜单.*请选择 \[0 或回车返回主菜单，Q 取消并退出\]' -or
            $log -match 'UAC 提示|硬件与虚拟化|打开 WSL Dashboard|检查配置|RootFS|\.zed_server') {
            throw "工具部署越过操作边界：$log"
        }
    }
    if ($NoClientMenu -and $log -match '请选择 \[0 或回车返回主菜单|1  PowerShell|2  Windows Terminal|3  Zed|复核 debian13-agent') {
        throw "未就绪却要求选择启动方式：$log"
    }
    if (!$Options.Preview -and $Answers.Count -and $Answers[0] -eq '3' -and
        ((!$NoClientMenu -and $log -notmatch '(?s)OK 请选择打开方式.*1  PowerShell（当前窗口）.*2  Windows Terminal（(?:可用|未找到)）.*3  Zed（(?:便携版|缺包)）.*0  返回主菜单') -or
         ($Expected -eq 0 -and $log -match '复核 debian13-agent|程序：|SHA-256|双击|Remote Projects|已确认连接|已连接|启动时校验|已确认实例|Local App Data') -or
         $log -match 'UAC 提示|检查配置|安装来源|硬件与虚拟化|打开 WSL Dashboard' -or
         ($log.Contains('双击') -ne $log.Contains('可选安装包 SHA-256 校验通过')) -or
         ($Expected -ne 0 -and $log -match '已请求 .*打开 debian13-agent'))) {
        throw "启动菜单顺序或执行边界错误：$log"
    }
    $expectedChecks += @($calls -like 'server:*').Count
    if ($reads.Count -ne $Answers.Count -or ($Answers.Count -and $dispatch.Count -ne $expectedChecks) -or
        @($output | Where-Object { "$_" -match '^结论：' }).Count -ne $Rounds -or
        @($output | Where-Object { "$_" -match '^按回车返回菜单' }).Count -ne $Rounds -or
        $log -match '[\x1b\u202e]|Install=(True|False)|Processors=；|  3  安装|  2  配置已有|输入 D 打开|(?<!双击连接)已导入' -or
        ($Expected -ne 0 -and $Rounds -le 1 -and $log.Contains('已确认 Dashboard 在前台')) -or $log.Contains("输入失败`r`n")) {
        throw "第 $($MyInvocation.ScriptLineNumber) 行：读取 $($reads.Count) 次，执行 $($dispatch.Count) 次`n$log"
    }
    $expectedTrace = $Trace.Replace('UAC:', 'wait,UAC:')
    $workspaceState = if ($Staged) { '已清理' } else { '未创建' }
    $delays = @([regex]::Matches($log, '(\d+) 秒后将(?:弹出 UAC 提示|打开 (?:Windows Terminal|Zed))') | ForEach-Object { "wait:$($_.Groups[1].Value)" })
    if ($output[-1] -ne $Expected -or (($calls -join ',') -replace 'wait:\d+', 'wait') -cne $expectedTrace -or
        ($delays -join ',') -ne (($calls -like 'wait:*') -join ',') -or
        ($delays -notmatch '^wait:(?:[1-9]|1\d|20)$') -or
        $log -match '(?<!\d)(?:[4-9]|\d{2,}) 秒后将打开 (?:Windows Terminal|Zed)|(?<!\d)[1-3] 秒后将弹出 UAC 提示' -or
        @($output | Where-Object { "$_" -match '^RESULT ' }).Count -ne 1 -or
        $log.Contains("RESULT 退出码=$Expected； 临时工作区") -or
        $log -notmatch "RESULT 退出码=$Expected；.*临时工作区：$workspaceState" -or !$log.Contains($Contains)) {
        throw "第 $($MyInvocation.ScriptLineNumber) 行：预期 $Expected [$expectedTrace]，实际 [$calls]`n$log"
    }
    if ($ExistingDirectory) { [IO.Directory]::Delete($target) }
    if (($Existing -and !$RemoveBeforeConfirm) -or $Race -or $DuringSource -or $Resources) {
        $expectedText = if ($Existing) { 'original' } elseif ($Race -or $DuringSource) { 'other' } else {
            $cpu, $memory, $swap = $Resources.Split(',')
            @('[wsl2]', 'networkingMode=nat', 'localhostForwarding=true', 'autoProxy=false',
              "processors=$cpu", "memory=${memory}GB", "swap=${swap}GB", '', '[experimental]', 'autoMemoryReclaim=gradual', '') -join "`r`n"
        }
        if ([IO.File]::ReadAllText($target) -cne $expectedText) { throw "配置内容不符：$log" }
        [IO.File]::Delete($target)
    }
    if ([IO.Directory]::GetFileSystemEntries($fixture).Length) { throw "意外创建配置或遗留临时文件：$log" }
}

$savedProfile = $env:USERPROFILE
# Windows 沿用已批准的 TEMP；Linux 离线测试与其余夹具共用项目临时根。
$fixtureRoot = if ($IsLinux) { Join-Path (Split-Path $PSScriptRoot) '.tmp' } else { [IO.Path]::GetTempPath() }
$fixture = [IO.Path]::Combine($fixtureRoot, "prepare-wsl-$([guid]::NewGuid())")
[void][IO.Directory]::CreateDirectory($fixture)
try {
$env:USERPROFILE = $fixture
if ($IsLinux) {
    # 截取实际交给 sh 的固定片段，在空目录中复现镜像布局，不访问真实实例或挂载。
    & {
        $capture = @{}
        function Invoke-WslCommand($Path, $Arguments, [switch]$CaptureOutput) {
            if (!$CaptureOutput -or $Arguments -cnotmatch '\A-d debian13-agent -u root --cd / --exec /bin/sh -c "([^"]+)"\z') {
                throw '非预期探测调用'
            }
            $capture.Probe = $Matches[1]
            return @{ Code = 0; Text = 'agent-legacy' }
        }
        $null = Invoke-WslWindowsBinding 'stub' 6>$null
        $probe = $capture.Probe.Replace('cd /usr/local/sbin', 'cd .').Replace('/usr/local/bin/', './bin/').Replace('/etc/', './etc/')
        function Assert-Probe([int]$Code, [string]$Text = '') {
            $actual = & /bin/sh -c $probe 2>$null
            if ($LASTEXITCODE -ne $Code -or "$actual" -cne $Text) {
                throw "探测结果不符（第 $($MyInvocation.ScriptLineNumber) 行）：$LASTEXITCODE / $actual"
            }
        }
        $dir = [IO.Directory]::CreateDirectory("$fixture/probe").FullName
        [void][IO.Directory]::CreateDirectory("$dir/etc")
        [void][IO.Directory]::CreateDirectory("$dir/bin")
        $marker = "$dir/etc/debian13-agent-image"
        $config = "$dir/etc/wsl.conf"
        $link = "$dir/bin/wsl.exe"
        $binding = "$dir/etc/debian13-agent-windows-root"
        $helper = "$dir/debian13-agent-bind-windows"
        $legacy = "[boot]`nsystemd=true`n[network]`ngenerateResolvConf=false`n[user]`ndefault=agent`n"
        Push-Location $dir
        try {
            [IO.File]::WriteAllText($config, $legacy)
            Assert-Probe 1
            [IO.File]::WriteAllText($marker, "debian13-agent-v1`n")
            Assert-Probe 0 'agent-legacy'
            [void][IO.File]::CreateSymbolicLink($link, '/mnt/c/Windows/System32/wsl.exe')
            Assert-Probe 0 'agent-legacy'
            [IO.File]::Delete($link)
            [void][IO.File]::CreateSymbolicLink($link, './etc/debian13-agent-windows-root/System32/wsl.exe')
            Assert-Probe 1
            [IO.File]::Delete($link)
            [void][IO.File]::CreateSymbolicLink($binding, 'missing')
            Assert-Probe 1
            [IO.File]::Delete($binding)
            [IO.File]::WriteAllText($binding, '')
            Assert-Probe 1
            [IO.File]::Delete($binding)
            & {
                $probe = $probe.Replace('./etc/wsl.conf >/dev/null', './etc/missing >/dev/null')
                Assert-Probe 1
            }
            [IO.File]::Delete($config)
            Assert-Probe 1
            [IO.File]::WriteAllText($config, "$legacy[interop]`nappendWindowsPath=false`n")
            Assert-Probe 1
            [void][IO.File]::CreateSymbolicLink($helper, 'missing')
            Assert-Probe 1
            [IO.File]::Delete($helper)
            [IO.File]::WriteAllText($helper, '')
            Assert-Probe 1
            [IO.File]::SetUnixFileMode($helper, [IO.UnixFileMode]::UserExecute)
            Assert-Probe 0 'agent-bind'
        } finally {
            Pop-Location
            [IO.Directory]::Delete($dir, $true)
        }
    }
}
# 隔离通知进程和声音。即使测试宿主是 Windows PowerShell，也不调用真实 WinRT。
& {
    function New-WslSystemLaunch { return @{ Guard = { param($File) $events.Add('guard') } } }
    $isolated = $toastHelper.ToString().Replace('[Diagnostics.Process]::Start($info)', 'Start-WslToastHelper $info')
    if ($isolated -match '::Start\(' -or !$isolated.Contains('Start-WslToastHelper $info') -or
        $sendToast.ToString() -match 'PSEdition|WinRT|CreateToastNotifier') { throw '未隔离通知进程或宿主绕过了限时辅助进程' }
    function New-WslToastHelper { return [scriptblock]::Create($isolated) }
    function Start-WslToastHelper($Info) {
        $events.Add('start')
        if ($Info.FileName -ne [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\powershell.exe') -or
            $Info.UseShellExecute -or !$Info.CreateNoWindow -or $Info.Verb -or
            $Info.EnvironmentVariables['WSL_WIZARD_NOTICE'] -ne $message -or
            $Info.Arguments -notmatch '^-NoLogo -NoProfile -NonInteractive -STA -EncodedCommand ([A-Za-z0-9+/=]+)$') {
            throw '通知进程参数错误'
        }
        $source = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($Matches[1]))
        [void][scriptblock]::Create($source)
        if ($source.Contains($message) -or $source -match 'ReadLine|Read-Host|Register-|runas|Import-Module' -or
            !$source.Contains('$env:WSL_WIZARD_NOTICE') -or !$source.Contains('CreateToastNotifier') -or
            !$source.Contains('$notifier.Setting') -or [regex]::Matches($source, '\.Show\(').Count -ne 1) {
            throw '通知命令未隔离文本或包含额外副作用'
        }
        $fake = [pscustomobject]@{ ExitCode = [int]($case -eq 'failed') }
        $fake | Add-Member ScriptMethod WaitForExit {
            param($Timeout)
            $events.Add("wait:$Timeout")
            return $case -ne 'timeout'
        }
        $fake | Add-Member ScriptMethod Kill { $events.Add('kill') }
        $fake | Add-Member ScriptMethod Dispose { $events.Add('dispose') }
        return $fake
    }
    function Send-WslToast($Text) {
        if ($case -eq 'unavailable') { $events.Add('unavailable'); throw '不可用' }
        & $sendToast $Text
    }
    function Play-WslAttentionSound { $events.Add('sound'); throw '模拟静音' }
    $message = '检查结束，请返回向导。'
    foreach ($case in 'ok','failed','timeout','unavailable') {
        $events = [Collections.Generic.List[string]]::new()
        $expected = switch ($case) {
            'ok' { 'guard,start,wait:3000,dispose' }
            'failed' { 'guard,start,wait:3000,dispose,sound' }
            'timeout' { 'guard,start,wait:3000,kill,dispose,sound' }
            'unavailable' { 'unavailable,sound' }
        }
        Send-WslAttention $message
        if (($events -join ',') -ne $expected) { throw "通知优先级或清理错误：$case [$events]" }
    }
}
& {
    $wizardActivity = [pscustomobject]@{ Elapsed = [TimeSpan]::Zero }
    $wizardActivity | Add-Member ScriptMethod Restart { $this.Elapsed = [TimeSpan]::Zero }
    function Write-Host($Message, [switch]$NoNewline) { $events.Add($Message) }
    function Start-Sleep([int]$Seconds) { $events.Add("wait:$Seconds") }
    function Send-WslToast($Text) {
        $events.Add('notify')
        $state.Text = $Text
    }
    $state = @{}
    function Read-WslConsoleInput { return '1' }
    $events = [Collections.Generic.List[string]]::new()
    Wait-WslWindowNotice '短' '切换' '检查完成'
    if (($events -join ',') -notmatch '短.*4 秒后切换,wait:4$') { throw '短提示延时或顺序错误' }
    $events.Clear()
    Wait-WslWindowNotice ('a' * 160) '切换' '检查完成'
    if ($events[-1] -ne 'wait:11') { throw '未按路径长度调整延时' }
    $events.Clear()
    $wizardActivity.Elapsed = [TimeSpan]::FromSeconds(30)
    Wait-WslWindowNotice ('长' * 500) '切换' '检查完成'
    Wait-WslWindowNotice '短' '切换' '检查完成'
    if (($events -join ',') -notmatch '^提醒：检查完成.*25 秒后切换,notify,wait:25,  短,  4 秒后切换,wait:4$') {
        throw '长任务未在弹窗前提醒一次、降级或重置计时'
    }
    $events.Clear()
    $wizardActivity.Elapsed = [TimeSpan]::FromMinutes(2)
    $null = Read-WslLine '请选择'
    if (($events -join ',') -notmatch '^提醒：准备步骤结束.*notify,请选择：$') { throw '交互输入前缺少提醒' }
    $events.Clear()
    Wait-WslWindowNotice '短' '切换' '检查完成'
    if ($events.Contains('notify') -or $events[-1] -ne 'wait:4') { throw '主动输入后仍累计长任务时间' }
    $events.Clear()
    function Start-WslSystemProcess {
        $events.Add('UAC')
        $wizardActivity.Elapsed = [TimeSpan]::FromMinutes(2)
        return 20
    }
    $wizardActivity.Elapsed = [TimeSpan]::FromSeconds(45)
    $null = Invoke-WslSystemOperation
    if (($events -join ',') -notmatch '^提醒：普通权限检查完成.*只查看，不改设置.*按回车关闭管理员窗口.*(\d+) 秒后将弹出 UAC 提示.*notify,wait:\1,UAC$') {
        throw '只读提权前未先显示完整说明、提醒并等待'
    }
    $events.Clear()
    $null = Read-WslLine '按回车返回菜单'
    if ($events.Contains('notify')) { throw '父窗口重复提醒管理员窗口已经确认的结果' }
    $events.Clear()
    $wizardActivity.Elapsed = [TimeSpan]::FromSeconds(31)
    Wait-WslWindowNotice @('镜像：C:\private\sample.tar.gz') '将切换到 Dashboard。' 'WSL 已就绪'
    if ($state.Text -ne 'WSL 已就绪。将切换到 Dashboard。' -or $events[-2] -ne 'notify') {
        throw '通知内容泄露了路径或没有说明下一步'
    }
    $events.Clear()
    Wait-WslWindowNotice -Dashboard '短' '切换' '已就绪'
    Wait-WslWindowNotice -Dashboard ('a' * 160) '切换' '已就绪'
    Wait-WslWindowNotice -Dashboard ('长' * 200) '切换' '已就绪'
    $wizardActivity.Elapsed = [TimeSpan]::FromSeconds(31)
    Wait-WslWindowNotice -Dashboard ('a' * 160) '切换' '已就绪'
    if (($events -join ',') -notmatch 'wait:2,.*wait:3,.*wait:4,提醒：已就绪.*8 秒后切换,notify,wait:8$') {
        throw 'Dashboard 阅读时间或长任务提醒错误'
    }
    $events.Clear()
    Wait-WslWindowNotice -Client '短' '切换' '已就绪'
    Wait-WslWindowNotice -Client ('a' * 40) '切换' '已就绪'
    Wait-WslWindowNotice -Client ('长' * 80) '切换' '已就绪'
    $wizardActivity.Elapsed = [TimeSpan]::FromSeconds(31)
    Wait-WslWindowNotice -Client ('a' * 40) '切换' '已就绪'
    if (($events -join ',') -notmatch 'wait:1,.*wait:2,.*wait:3,提醒：已就绪.*7 秒后切换,notify,wait:7$') {
        throw '应用切换阅读或长任务提醒错误'
    }
    # 原窗口直接完成长安装时，先显示结果，再提醒一次并等待用户选择；不追加读秒。
    $events.Clear()
    $start = [scriptblock]::Create(${function:Start-WslPreparation}.ToString().Replace('[Diagnostics.Stopwatch]::StartNew()', '$clock'))
    $clock = $wizardActivity
    function Test-WslConsole { return $true }
    function Read-WslWizard { return @{ Install = $true } }
    function Read-WslConsoleInput { $events.Add('read'); return 'q' }
    function Invoke-WslRound {
        $wizardActivity.Elapsed = [TimeSpan]::FromMinutes(2)
        return @{ Code = 3010; Message = '安装结束，请重启。' }
    }
    $code = & $start
    if ($code -ne 3010 -or ($events -join ',') -notmatch '结论：安装结束，请重启。,提醒：本轮操作结束.*?,notify,按回车返回菜单，或输入 Q 退出：,read,RESULT 退出码=3010' -or
        $events.Contains('sound') -or ($events -like 'wait:*')) { throw "安装完成提醒或退出码错误：$events" }
    $events.Clear()
    function Read-WslWizard { return @{ Tool = $true } }
    function Invoke-WslTool {
        $wizardActivity.Elapsed = [TimeSpan]::FromMinutes(2)
        return @{ Code = 0; Message = '工具已就绪。' }
    }
    $code = & $start
    if ($code -ne 0 -or ($events -join ',') -notmatch '结论：工具已就绪。,提醒：本轮操作结束.*按回车返回菜单.*read,RESULT' -or
        $events.Contains('notify') -or $events.Contains('sound')) { throw '独立部署工具只应在终端提醒' }
}
# 只生成内存接口，不调用 user32；模拟进程转交、延迟建窗、托盘隐藏和前台限制。
class FakeDashboardWindows {
    static [int]$Restores
    static [int]$Activations
    static [string]$Mode
    static [int[]]$Order
    static [hashtable]$Windows
    static [bool]$Awake
    static [bool]$Focused
    static [string]$Image
    static [int]$Handles
    static [IntPtr] OpenProcess($Access, $Inherit, $ProcessId) {
        if ($Access -ne 0x1000 -or $Inherit) { throw '不应申请进程操作权限' }
        [FakeDashboardWindows]::Handles++
        return [IntPtr]$ProcessId
    }
    static [bool] QueryFullProcessImageNameW($Handle, $Flags, $Path, [ref]$Length) {
        if ($Handle -eq [IntPtr]42 -and [FakeDashboardWindows]::Mode -eq 'unreadable') { return $false }
        $imagePath = if ($Handle -eq [IntPtr]42) { [FakeDashboardWindows]::Image }
                     else { [IO.Path]::Combine([IO.Path]::GetDirectoryName([FakeDashboardWindows]::Image), 'other', 'wsldashboard.exe') }
        [void]$Path.Append($imagePath)
        $Length.Value = $Path.Length
        return $true
    }
    static [bool] OpenProcessToken($Handle, $Access, [ref]$Token) {
        if ($Access -ne 8) { throw '只允许查询令牌' }
        if ([FakeDashboardWindows]::Mode -eq 'unknownToken') { return $false }
        [FakeDashboardWindows]::Handles++
        $Token.Value = $Handle
        return $true
    }
    static [bool] GetTokenInformation($Token, $Kind, [ref]$Value, $Size, [ref]$Length) {
        if ($Kind -ne 20 -or $Size -ne 4) { throw '只允许查询 TokenElevation' }
        $Value.Value = [int]([FakeDashboardWindows]::Mode -like 'admin*' -or [FakeDashboardWindows]::Mode -eq 'elevated')
        $Length.Value = 4
        return $true
    }
    static [void] CloseHandle($Handle) { [FakeDashboardWindows]::Handles-- }
    static [void] GetWindowThreadProcessId([IntPtr]$Handle, [ref]$Owner) {
        $Owner.Value = if ($Handle -eq [IntPtr]456) { 91 } else { 42 }
    }
    static [IntPtr] FindWindowExW($Parent, $After, $ClassName, $Title) {
        $sequence = [FakeDashboardWindows]::Order
        $next = [array]::IndexOf($sequence, $After.ToInt32()) + 1
        if ($next -lt $sequence.Length) { return [IntPtr]$sequence[$next] }
        return [IntPtr]::Zero
    }
    static [int] GetClassNameW($Handle, $Name, $Length) {
        $className = [FakeDashboardWindows]::Windows[$Handle.ToInt32()][0]
        [void]$Name.Clear().Append($className)
        return $Name.Length
    }
    static [int] GetWindowTextW($Handle, $Title, $Length) {
        $caption = [FakeDashboardWindows]::Windows[$Handle.ToInt32()][1]
        [void]$Title.Clear().Append($caption)
        return $Title.Length
    }
    static [bool] IsIconic($Handle) {
        return [FakeDashboardWindows]::Mode -eq 'stayMinimized' -or
            ([FakeDashboardWindows]::Mode -eq 'minimized' -and ![FakeDashboardWindows]::Restores)
    }
    static [bool] IsWindowVisible($Handle) {
        if ($Handle -ne [IntPtr]123) { return $Handle -eq [IntPtr]150 }
        return [FakeDashboardWindows]::Mode -ne 'stayHidden' -and
            ([FakeDashboardWindows]::Mode -notin 'tray','wake','adminHidden' -or [FakeDashboardWindows]::Restores)
    }
    static [IntPtr] MonitorFromWindow($Handle, $Flags) {
        if ($Handle -ne [IntPtr]123 -or $Flags -ne 0) { throw '屏幕检查参数错误' }
        if ([FakeDashboardWindows]::Mode -in 'wake','wakePortable','mismatch','newOffscreen','adminHidden' -and
            ![FakeDashboardWindows]::Awake) { return [IntPtr]::Zero }
        return [IntPtr]1
    }
    static [void] ShowWindowAsync($Handle, $Command) {
        if ($Handle -ne [IntPtr]123) { throw "错误恢复了辅助窗口 $Handle" }
        if ($Command -ne 9) { throw '未还原窗口' }
        [FakeDashboardWindows]::Restores++
    }
    static [void] SetForegroundWindow($Handle) {
        if ($Handle -ne [IntPtr]123) { throw "错误激活了辅助窗口 $Handle" }
        [FakeDashboardWindows]::Activations++
    }
    static [IntPtr] GetForegroundWindow() {
        if ([FakeDashboardWindows]::Mode -in 'dialog','error','foreground','mismatch','newOffscreen','adminFront','unreadable' -or
            [FakeDashboardWindows]::Focused) { return [IntPtr]123 }
        if ([FakeDashboardWindows]::Activations -and [FakeDashboardWindows]::Mode -notin 'blocked','wake','focusTimeout','focusFailed','final','adminFocus') { return [IntPtr]123 }
        return [IntPtr]::Zero
    }
}
class FakeDashboardConsole {
    static [int]$Reads
    static [void] WriteLine($Text) {}
    static [void] Write($Text) {}
    static [string] ReadLine() {
        [FakeDashboardConsole]::Reads++
        return ''
    }
}
class FakeDashboardPipe {
    FakeDashboardPipe($Server,$Name,$Direction,$Options,$Level) {
        if ($Server -ne '.' -or $Name -ne 'wsldashboard_wakeup_pipe_v0.3' -or
            $Direction -ne 'Out' -or $Level -ne 'Anonymous') { throw '管道参数错误' }
    }
    [void] Connect($Timeout) {
        if ($Timeout -ne 300) { throw '管道超时错误' }
        [FakeDashboardWindows]::Awake = $true
    }
    [void] Dispose() {}
}
& {
    $apiType = Get-WslWindowApi
    foreach ($method in 'MonitorFromWindow','QueryFullProcessImageNameW','OpenProcess','OpenProcessToken','GetTokenInformation','CloseHandle') {
        if (!$apiType.GetMethod($method)) { throw "窗口接口定义失败：$method" }
    }
    $StandardUser = $true
    $expectedWindow = @{ Id = 42; Handle = [IntPtr]123 }
    $adminCommand = New-WslDashboardAdminCommand $expectedWindow
    if (!$adminCommand.Contains((Get-WslDashboardWindowKey $expectedWindow)) -or
        $adminCommand.Contains('__WINDOW_KEY__')) { throw '未绑定授权前的原窗口' }
    [void][scriptblock]::Create($adminCommand)
    $adminLength = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes(($adminCommand -replace '\r?\n',"`r`n"))).Length
    if ($adminLength + 260 + 50 -ge 32767 -or
        $adminCommand -match 'WSL_DASHBOARD_|PSCommandPath|USERPROFILE|Start-Process|::Start\(|Invoke-Expression|runas|Get-WslPackages|\.Kill\(' -or
        $adminCommand -notmatch '(?s)Get-WslDashboardAdminTarget \$api.*ReadLine\(\).*Get-WslDashboardAdminTarget \$api \$w.*ShowWindowAsync.*TokenImpersonationLevel\]::Anonymous.*\.Connect\(300\).*\.Dispose\(\).*SetForegroundWindow.*SetFocus\(\).*WaitOne\(\$ms\)') {
        throw "管理员助手目标、确认、权限或长度错误：$adminLength"
    }
    $adminStart = ${function:Start-WslDashboardAdmin}.ToString().Replace('[Diagnostics.Process]::Start($info)', 'Start-FakeDashboardAdmin $info')
    $targetSource = ${function:Get-WslDashboardAdminTarget}.ToString().Replace('[Diagnostics.Process]::GetProcesses()', '(Get-FakeDashboardTargets)')
    if ($adminStart -match '::Start\(' -or $targetSource -match '::GetProcesses\(') { throw '未隔离管理员进程' }
    $adminLaunch = [scriptblock]::Create($adminStart)
    $adminTarget = [scriptblock]::Create($targetSource)
    # 单独运行助手控制流，替换宿主、控制台和管道；不允许真实启动 UIA。
    $worker = $adminCommand.Substring($adminCommand.LastIndexOf('$env:PSModulePath'))
    $worker = $worker.Substring($worker.IndexOf('$ready =')).Replace('[Console]::IsInputRedirected -or [Console]::IsOutputRedirected','$false')
    $worker = $worker.Replace('[Console]', '[FakeDashboardConsole]').Replace('[IO.Pipes.NamedPipeClientStream]', '[FakeDashboardPipe]')
    $worker = $worker -replace '(?s)\$self = Get-WslDashboardProcessInfo.*?throw ''宿主不符。'' \}', ''
    $worker = $worker -replace '(?s)foreach \(\$name in ''UIAutomationTypes''.*?\$app.SetFocus\(\) \}', '$$api::Focused = ($$w.Id -eq 42 -and $$w.Handle -eq [IntPtr]123)'
    $worker = $worker -replace '\bexit ', 'return '
    if (!$worker.Contains('Get-WslDashboardAdminTarget') -or $worker -match 'UIAutomation|\.SetFocus\(|\[Console\]|NamedPipeClientStream|\$PID|\bexit ') { throw '助手模拟隔离失败' }
    $adminWorker = [scriptblock]::Create($worker)
    function Get-FakeDashboardTargets {
        $events.Add('adminProbe')
        foreach ($p in Get-Process -Name 'wsl*') {
            if ($p.Id -eq 42) {
                $p
                if ($mode -eq 'adminAmbiguous') { $p }
            }
        }
    }
    function Get-WslDashboardAdminTarget($Api,$Expected) { & $adminTarget $Api $Expected }
    function New-WslDashboardAdminCommand($Target) {
        if ((Get-WslDashboardWindowKey $Target) -ne (Get-WslDashboardWindowKey $expectedWindow)) { throw '管理员目标错误' }
        return $adminCommand
    }
    function Start-WslDashboardAdmin($Target) { & $adminLaunch $Target }
    function Start-FakeDashboardAdmin($Info) {
        $expected = [IO.Path]::Combine([Environment]::SystemDirectory,'WindowsPowerShell\v1.0\powershell.exe')
        if ($Info.FileName -ne $expected -or $Info.WorkingDirectory -ne [IO.Path]::GetDirectoryName($expected) -or
            !$Info.UseShellExecute -or $Info.Verb -ne 'runas' -or
            $Info.Arguments -notmatch '^-NoLogo -NoProfile -STA -EncodedCommand ([A-Za-z0-9+/=]+)$' -or
            [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($Matches[1])) -cne $adminCommand) { throw '管理员助手参数错误' }
        $events.Add('adminStart')
        if ($mode -eq 'adminCancel') { throw [ComponentModel.Win32Exception]::new(1223) }
        $fake = [pscustomobject]@{ ExitCode = 0 }
        $fake | Add-Member ScriptMethod WaitForExit {
            $events.Add('adminWait')
            if ($mode -eq 'adminNoFocus') { return }
            if ($mode -eq 'adminLost') { [FakeDashboardWindows]::Order = @(101,102) }
            if ($mode -eq 'adminReplaced') {
                [FakeDashboardWindows]::Order = @(150)
                [FakeDashboardWindows]::Windows[150] = @('Window Class','WSL Dashboard Main')
            }
            $this.ExitCode = & $adminWorker
            if ($mode -eq 'adminChanged') {
                [FakeDashboardWindows]::Order = @(150)
                [FakeDashboardWindows]::Windows[150] = @('Window Class','WSL Dashboard Main')
            }
        }
        $fake | Add-Member ScriptMethod Dispose { $events.Add('adminDispose') }
        return $fake
    }
    $buildCheck = ${function:Test-WslDashboardBuild}
    function Test-WslDashboardBuild($Path, $Exe, $ExeHash) {
        $events.Add('build')
        return & $buildCheck $Path $Exe $ExeHash
    }
    function Get-WslDashboardVersion($Path) {
        if ($Path -eq $installedExe) { return @{ ProductName = 'WSL Dashboard' } }
        return @{ ProductName = 'Other' }
    }
    $showWindow = [scriptblock]::Create(${function:Show-WslDashboardWindow}.ToString().Replace('[Diagnostics.Stopwatch]::StartNew()', '$windowClock'))
    function Show-WslDashboardWindow($Exe, $ExeHash) { & $showWindow $Exe $ExeHash }
    $focusCommand = New-WslDashboardFocusCommand
    [void][scriptblock]::Create($focusCommand)
    if ([Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($focusCommand)).Length -gt 32000 -or
        $focusCommand -notmatch '(?s)Get-WslDashboardProcessInfo \$api \$target.*\$access\.Elevated.*Get-WslDashboardWindow \$api.*FromHandle\(\$handle\).*\.ProcessId.*\.NativeWindowHandle.*\.IsEnabled.*\.IsOffscreen.*Get-WslDashboardWindowState.*\.SetFocus\(\)' -or
        $focusCommand -match '\.HasKeyboardFocus|\$current\.Name\b|SendKeys|AppActivate|runas' -or
        !$focusCommand.Contains('UIAutomationClient') -or !$focusCommand.Contains('UIAutomationTypes')) {
        throw 'UIA 目标核对或聚焦方式不符合约定'
    }
    # 保留正式命令、参数和超时逻辑，完全隔离实际子进程与窗口。
    $focusSource = ${function:Request-WslDashboardFocus}.ToString().Replace('[Diagnostics.Process]::Start($info)', 'Start-FakeFocus $info')
    if ($focusSource -match '::Start\(' -or !$focusSource.Contains('Start-FakeFocus $info')) { throw '未隔离聚焦进程' }
    $focusRequest = [scriptblock]::Create($focusSource)
    function New-WslSystemLaunch { return @{ Guard = { param($File) $events.Add('guard') } } }
    function New-WslDashboardFocusCommand { return $focusCommand }
    function Request-WslDashboardFocus($Window, $Timer, $BudgetMs) {
        if ($mode -eq 'focusTimeout') { $Timer.ElapsedMilliseconds = 5250 }
        & $focusRequest $Window $Timer $BudgetMs
    }
    function Start-FakeFocus($Info) {
        if ($Info.FileName -ne [IO.Path]::Combine([Environment]::SystemDirectory, 'WindowsPowerShell\v1.0\powershell.exe') -or
            $Info.UseShellExecute -or !$Info.CreateNoWindow -or $Info.Verb -or
            $Info.EnvironmentVariables['WSL_DASHBOARD_PID'] -ne '42' -or $Info.EnvironmentVariables['WSL_DASHBOARD_HWND'] -ne '123' -or
            $Info.Arguments -notmatch '^-NoLogo -NoProfile -NonInteractive -STA -EncodedCommand ([A-Za-z0-9+/=]+)$' -or
            [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($Matches[1])) -cne $focusCommand) {
            throw '聚焦进程参数错误'
        }
        $events.Add('focus')
        $fake = [pscustomobject]@{ ExitCode = [int]($mode -eq 'focusFailed') }
        $fake | Add-Member ScriptMethod WaitForExit {
            param($Timeout)
            $events.Add("focusWait:$Timeout")
            if ($mode -eq 'wake') { [FakeDashboardWindows]::Focused = $true }
            if ($mode -eq 'focusTimeout') { $windowClock.ElapsedMilliseconds += $Timeout }
            return $mode -ne 'focusTimeout'
        }
        $fake | Add-Member ScriptMethod Kill { $events.Add('focusKill') }
        $fake | Add-Member ScriptMethod Dispose { $events.Add('focusDispose') }
        return $fake
    }
    function Get-WslWindowApi { return [FakeDashboardWindows] }
    function Start-Sleep([int]$Seconds, [int]$Milliseconds) {
        if ($Seconds) { $events.Add("wait:$Seconds"); return }
        if ($Milliseconds -ne 250) { throw '窗口轮询间隔错误' }
        $windowClock.Ticks++
        $windowClock.ElapsedMilliseconds += $Milliseconds
        if ($mode -eq 'final' -and $windowClock.ElapsedMilliseconds -eq 6000) { [FakeDashboardWindows]::Focused = $true }
    }
    function Write-Host($Message) { $events.Add($Message) }
    function Start-WslDashboardProcess($Exe) {
        if ($Exe -ne $portable) { throw '启动了未经校验的程序' }
        $events.Add('launch')
        $standalone = $mode -in 'new','newOffscreen'
        if ($mode -in 'wake','wakePortable') { [FakeDashboardWindows]::Awake = $true }
        $fake = [pscustomobject]@{
            Id = if ($standalone) { 42 } else { 77 }
            HasExited = !$standalone
            ExitCode = [int]($mode -eq 'timeout')
        }
        $fake | Add-Member ScriptMethod Dispose { $events.Add('appDispose') }
        return $fake
    }
    function Get-Process($Name, $ErrorAction, $Id) {
        if ($Id) { throw '不应再通过 MainModule 获取进程路径' }
        $events.Add('probe')
        # 同名但产品不符，或属于其他会话的窗口，均不能阻止便携版启动。
        $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
        foreach ($id in $session, ($session + 1)) {
            $other = [pscustomobject]@{
                Id = 91; SessionId = $id; ProcessName = 'wsldashboard'; Path = 'wsldashboard.exe'
                MainModule = @{ FileVersionInfo = @{ ProductName = if ($id -eq $session) { 'Other' } else { 'WSL Dashboard' } } }
                MainWindowHandle = [IntPtr]456
            }
            $other | Add-Member ScriptMethod Dispose {}
            $other
        }
        if ($mode -in 'timeout','exitZero' -or ($mode -in 'new','handoff','newOffscreen' -and $windowClock.Ticks -lt 2)) { return }
        $installed = $mode -notin 'new','newOffscreen','wakePortable'
        [FakeDashboardWindows]::Image = if ($installed) { $installedExe } else { $portable }
        $process = [pscustomobject]@{
            Id = 42; SessionId = $session
            ProcessName = if ($installed) { 'wsldashboard' } else { [IO.Path]::GetFileNameWithoutExtension($portable) }
            Path = $null; MainModule = $null
            MainWindowHandle = if ($mode -eq 'tray') { [IntPtr]::Zero } else { [IntPtr]123 }
        }
        $process | Add-Member ScriptMethod Dispose {}
        return $process
    }
    $root = [IO.Directory]::CreateDirectory([IO.Path]::Combine($fixture, 'mock-dashboard')).FullName
    function Get-WslFilesDirectory { return [IO.Path]::Combine($root, 'files') }
    $dir = [IO.Directory]::CreateDirectory([IO.Path]::Combine($root, 'Dashboard-1.2.3')).FullName
    $portable = [IO.Path]::Combine($dir, 'WSLDashboard.1.2.3.Portable.x64.exe')
    $installedExe = [IO.Path]::Combine($root, 'wsldashboard.exe')
    $zip = [IO.Path]::Combine($root, 'mock.zip')
    foreach ($path in $portable, $zip) { [IO.File]::WriteAllText($path, 'abc') }
    $hash = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    $mockPackages = @{ Dashboard = @{ version = '1.2.3'; zipSha256 = $hash; exeSha256 = $hash } }
    foreach ($mode in 'minimized','tray','new','handoff','blocked','timeout','dialog','error',
            'auxOnly','message','stayHidden','stayMinimized','normal','version','priority',
            'wake','wakePortable','mismatch','newOffscreen','foreground','focusTimeout','focusFailed',
            'adminHidden','elevated','adminFront','unknownToken','unreadable','exitZero','final',
            'adminCancel','adminNoFocus','adminLost','adminChanged','adminReplaced','adminAmbiguous','adminVersion','adminDuplicate','adminFocus') {
        $events = [Collections.Generic.List[string]]::new()
        $windowClock = @{ Ticks = 0; ElapsedMilliseconds = 0 }
        [FakeDashboardWindows]::Image = $installedExe
        [FakeDashboardWindows]::Mode = $mode
        [FakeDashboardWindows]::Awake = $false
        [FakeDashboardWindows]::Focused = $false
        $installedBytes = if ($mode -eq 'wake') { 'abc' } else { 'other' }
        [IO.File]::WriteAllText($installedExe, $installedBytes)
        [FakeDashboardWindows]::Restores = 0
        [FakeDashboardWindows]::Activations = 0
        [FakeDashboardConsole]::Reads = 0
        # 同一 PID 下按 0.14.0 实测顺序枚举，123 才是允许恢复或激活的主窗。
        $windows = @{
            456 = @('Window Class', 'WSL Dashboard Main')
            101 = @('MSCTFIME UI', 'WSL Dashboard Tray')
            102 = @('IME', 'WSL Dashboard Tray')
            123 = @('Window Class', 'WSL Dashboard Main')
            103 = @('tray_icon_app', 'WSL Dashboard Tray')
            104 = @('Winit Thread Event Target', 'WSL Dashboard Tray')
            150 = @('DashboardWindow', 'WSL Dashboard')
        }
        [FakeDashboardWindows]::Order = @(456,101,102,123,103,104)
        switch ($mode) {
            'dialog' { $windows[123][0] = '#32770' }
            'message' { $windows[123] = @('MessageWindow', 'WSL Dashboard') }
            'error' { $windows[123][1] = 'WSL Dashboard Error' }
            'auxOnly' { [FakeDashboardWindows]::Order = @(456,101,102,103,104) }
            'normal' { $windows[123] = @('DashboardWindow', 'WSL Dashboard') }
            'version' { $windows[123] = @('DashboardWindow', 'WSL Dashboard v0.14.0') }
            'priority' { [FakeDashboardWindows]::Order = @(150,101,102,123,103,104) }
            'adminVersion' { $windows[123][1] = 'WSL Dashboard v0.14.0' }
            'adminDuplicate' {
                $windows[150] = @('Window Class','WSL Dashboard Main')
                [FakeDashboardWindows]::Order = @(123,150)
            }
        }
        [FakeDashboardWindows]::Windows = $windows
        $pending = & $openDashboard @{ Zip = $zip; Image = 'D:\debian13-agent\files\debian13-agent.tar.gz' }
        $trace = $events -join ','
        $noWindow = $mode -in 'timeout','dialog','error','auxOnly','message','exitZero'
        $notRestored = $mode -in 'stayHidden','stayMinimized'
        $offscreen = $mode -in 'mismatch','newOffscreen'
        $blocked = $mode -in 'blocked','focusTimeout','focusFailed'
        $uac = $mode -in 'adminHidden','elevated','adminCancel','adminNoFocus','adminLost','adminChanged','adminReplaced','adminFocus'
        $adminRan = $uac -and $mode -ne 'adminCancel'
        $restricted = $mode -in 'unknownToken','unreadable','adminCancel','adminNoFocus','adminLost','adminChanged','adminReplaced','adminAmbiguous','adminVersion','adminDuplicate'
        $pendingExpected = $noWindow -or $notRestored -or $blocked -or $offscreen -or $restricted
        $launch = $mode -in 'new','handoff','timeout','wake','wakePortable','newOffscreen','exitZero'
        $focus = $blocked -or $mode -in 'wake','final'
        $focusWait = if ($mode -eq 'focusTimeout') { 750 } else { 3000 }
        if (!$trace.Contains("START 校验 Dashboard 便携包：`n  $zip") -or
            $trace -notmatch '添加实例 → 本地 RootFS.*镜像：.*debian13-agent.tar.gz.*独立空目录.*首次不要从 Dashboard 启动.*选 3 完成绑定.*4 秒后将打开或切换到 Dashboard。,wait:4,probe.*正在确认 Dashboard 前台窗口，最多 6 秒' -or
            [FakeDashboardWindows]::Handles -ne 0 -or
            [regex]::Matches($trace, 'launch').Count -ne [int]$launch -or
            [regex]::Matches($trace, 'appDispose').Count -ne [int]$launch -or
            [regex]::Matches($trace, 'build').Count -ne [int]($notRestored -or $mode -in 'wake','wakePortable','mismatch') -or
            [regex]::Matches($trace, "guard,focus,focusWait:$focusWait").Count -ne [int]$focus -or
            [regex]::Matches($trace, 'focusDispose').Count -ne [int]$focus -or
            [regex]::Matches($trace, 'focusKill').Count -ne [int]($mode -eq 'focusTimeout') -or
            [FakeDashboardWindows]::Restores -ne [int]($notRestored -or $mode -in 'minimized','tray','wake','adminHidden') -or
            [FakeDashboardWindows]::Activations -ne [int]((!$restricted -or $mode -eq 'adminChanged') -and !$noWindow -and !$notRestored -and !$offscreen -and $mode -notin 'foreground','adminFront') -or
            ($mode -in 'new','handoff' -and $windowClock.Ticks -ne 2) -or
            ($pendingExpected -and $trace -match '已确认 Dashboard') -or
            ($restricted -and $windowClock.Ticks -ne 0) -or
            [regex]::Matches($trace, 'adminStart').Count -ne [int]$uac -or
            [regex]::Matches($trace, 'adminDispose,adminProbe').Count -ne [int]$adminRan -or
            ($uac -and $trace -notmatch '已在管理员权限下运行.*UAC.*按回车。,guard,adminStart') -or
            [FakeDashboardConsole]::Reads -ne [int]($adminRan -and $mode -ne 'adminNoFocus') -or
            ($mode -eq 'adminCancel' -and $pending -notmatch '已取消.*保留已有结果.*不再重试') -or
            ($mode -eq 'adminHidden' -and ![FakeDashboardWindows]::Awake) -or
            ($mode -eq 'unknownToken' -and $pending -notmatch '无法确认 Dashboard 进程权限') -or
            ($mode -eq 'unreadable' -and $pending -notmatch '无法核实程序身份') -or
            ($pendingExpected -and !$restricted -and $windowClock.ElapsedMilliseconds -ne 6000) -or
            ($mode -in 'handoff','wake','wakePortable' -and $trace -notmatch 'PID=77，退出码=0.*OK 已确认 Dashboard') -or
            ($mode -eq 'timeout' -and ($pending -notmatch '未发现当前会话的 Dashboard 进程' -or $trace -notmatch 'PID=77，退出码=1')) -or
            ($mode -eq 'exitZero' -and $pending -notmatch '正常退出.*未确认接收请求的窗口') -or
            ($noWindow -and $mode -notin 'timeout','exitZero' -and $pending -notmatch '未识别到主窗口.*系统托盘.*手动打开') -or
            ($notRestored -and $pending -notmatch '仍隐藏或最小化.*系统托盘.*手动打开') -or
            ($offscreen -and $pending -notmatch '仍在屏幕外.*系统托盘') -or
            ($blocked -and $pending -notmatch '未确认.*Alt\+Tab') -or
            (!$pendingExpected -and ($pending -or $trace -notmatch 'OK 已确认 Dashboard'))) {
            throw "Dashboard 模拟失败：$mode [$trace] $pending"
        }
    }
    [IO.Directory]::Delete($root, $true)
}
# 根目录中的旧清单和部署文件不能作为 files 缺件时的替代来源。
& {
    $filesDir = [IO.Directory]::CreateDirectory([IO.Path]::Combine($fixture, 'files')).FullName
    function Get-WslFilesDirectory { return $filesDir }
    $oldManifest = [IO.Path]::Combine($fixture, 'packages.json')
    [IO.File]::Copy([IO.Path]::Combine($expectedFiles, 'packages.json'), $oldManifest)
    try { & $getPackages; throw '意外读取根目录清单' }
    catch [IO.FileNotFoundException] {}
    [IO.File]::Delete($oldManifest)
    $zipName = 'WSLDashboard.1.2.3.Portable.x64.zip'
    $imageName = 'debian13-agent.tar.gz'
    foreach ($name in $zipName,$imageName) { [IO.File]::WriteAllText([IO.Path]::Combine($fixture, $name), 'fixture') }
    $zip = [IO.Path]::Combine($filesDir, $zipName)
    $image = [IO.Path]::Combine($filesDir, $imageName)
    if (& $getDashboard 6>$null) { throw '意外读取根目录部署文件' }
    [IO.File]::Move([IO.Path]::Combine($fixture, $zipName), $zip)
    if (& $getDashboard 6>$null) { throw '意外读取根目录镜像' }
    [IO.File]::Move([IO.Path]::Combine($fixture, $imageName), $image)
    $package = & $getDashboard
    if ($package.Zip -ne $zip -or $package.Image -ne $image) { throw 'Dashboard 或镜像路径错误' }
    function New-WslSystemLaunch([switch]$Install, $Offline) {
        return @{ Definition = $pair.Wsl[0]; Action = {
            param($Path)
            if ($Path -ne [IO.Path]::Combine($filesDir, $pair.Wsl[0].Name)) { throw '本地安装包路径错误' }
            return 0
        } }
    }
    function Get-WslSystemPath { return [IO.Path]::Combine($fixture, 'wsl.exe') }
    if ((& $localMsi '1').Code -ne 0) { throw '本地安装路径检查失败' }
    [IO.Directory]::Delete($filesDir, $true)
}
$StableProblem = $SecondProblem = $null
$LocalMsiCode = 0
$sample = [IO.Path]::Combine($fixture, 'sample.dat')
if ((& $checkMsi $sample 'bad') -ne '文件缺失') { throw '未识别缺包' }
[IO.File]::WriteAllText($sample, 'abc')
if ((& $checkMsi $sample 'bad') -ne 'SHA-256 不符') { throw '未拒绝篡改包' }
if (& $checkMsi $sample 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad') { throw '有效摘要未通过' }
[IO.File]::Delete($sample)
& {
# 用真实只读文件映射模拟父进程，Linux 只去掉映射名；不启动任何进程。
function Get-WslFilesDirectory { return $fixture }
function Get-WslSystemPath { return [IO.Path]::Combine($fixture, 'wsl.exe') }
function New-WslSystemLaunch([switch]$Install, $Offline) {
    $launch = & $newLaunch -Install:$Install -Offline $Offline
    $launch.Guard = { param($File) $handoff.Checked = $true }
    return $launch
}
function New-WslMsiMap($Stream, $Name) {
    $handoff.Stream = $Stream
    $handoff.Name = $Name
    $factory = $newMap
    if ($IsLinux) { $factory = [scriptblock]::Create($factory.ToString().Replace('$Stream, $Name, 0', '$Stream, [NullString]::Value, 0')) }
    $handoff.Map = & $factory $Stream $Name
    return $handoff.Map
}
function Start-WslAdminWindow($Exe, $Command) {
    if (!$handoff.Checked -or !$handoff.Stream.CanRead -or $handoff.Stream.CanWrite -or
        $handoff.Stream.Name -cne $path -or $handoff.Map.SafeMemoryMappedFileHandle.IsClosed -or
        $Command -cnotmatch '\A\$mapId=''([0-9a-f]{32})'';\$size=\[long\]([1-9][0-9]*); ' -or
        $handoff.Name -cne ('Local\' + $Matches[1]) -or [long]$Matches[2] -ne $data.Length) {
        throw '离线包交接与已选文件不符'
    }
    $handoff.Command = $Command
    if ($cancel) { throw [ComponentModel.Win32Exception]::new(1223) }
    return 31
}
foreach ($key in '1','2') {
    $offlineLaunch = & $newLaunch -Install -Offline $key
    $spec = $offlineLaunch.Definition
    $expectedHash = if ($key -eq '1') { $first.sha256 } else { $second.sha256 }
    if ($spec.Hash -cne $expectedHash) { throw '离线包固定摘要错误' }
    $path = [IO.Path]::Combine($fixture, $spec.Name)
    $handoff = @{}
    if ((& $startSystem -Install -Offline $key) -ne 40) { throw '缺包时没有停止交接' }
    $data = 'selected' * [int]$key
    [IO.File]::WriteAllText($path, $data)
    foreach ($cancel in $true,$false) {
        $handoff = @{}
        try {
            if ((& $startSystem -Install -Offline $key) -ne 31 -or $cancel) { throw '提升结果不符' }
        } catch [ComponentModel.Win32Exception] {
            if (!$cancel -or $_.Exception.NativeErrorCode -ne 1223) { throw }
        }
        if (!$handoff.Map.SafeMemoryMappedFileHandle.IsClosed -or $handoff.Stream.CanRead) { throw '父窗口未释放映射或文件' }
    }
    [IO.File]::Delete($path)
    $command = $handoff.Command
    [void][scriptblock]::Create($command)
    $crlf = $command -replace '\r?\n', "`r`n"
    $encodedLength = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($crlf)).Length
    if ($encodedLength -gt 32000 -or $encodedLength + 260 + '-NoLogo -NoProfile -STA -EncodedCommand '.Length + 4 -ge 32767 -or
        !$command.Contains($toastHelper.ToString()) -or !$command.Contains('WaitForExit(3000)') -or
        $command.Contains($fixture) -or $command.Contains($PSScriptRoot) -or $command -match 'ServiceController|--install|packages\.json|Prepare-WSL|ConvertFrom-Json' -or
        !$command.Contains($spec.Hash) -or !$command.Contains($spec.Name) -or
        $command.Contains('OpenFileDialog') -or !$command.Contains('-All -LimitAccess -NoRestart') -or
        !$command.Contains('确认离线安装？') -or !$command.Contains("::OpenExisting('Local\' + `$mapId, 'Read')") -or
        !$command.Contains('/passive /norestart') -or !$command.Contains('按回车关闭管理员窗口') -or
        $command.IndexOf('ComputeHash') -gt $command.IndexOf('Enable-WindowsOptionalFeature')) {
        throw '离线子命令不符合安全边界'
    }
}
}
# 只解析固定子命令，不运行提权窗口或系统组件；检查命令行预算和入口边界。
foreach ($installMode in $false, $true) {
    $launch = New-WslSystemLaunch -Install:$installMode
    $source = $launch.Command
    try {
        & $launch.Guard 'relative\powershell.exe'
        throw '未拒绝相对系统路径'
    } catch {
        if ($_.Exception.Message -notmatch '绝对路径') { throw }
    }
    [void][scriptblock]::Create($source)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($source))
    if ($encoded.Length -gt 32000 -or $encoded -notmatch '\A[A-Za-z0-9+/]+=*\z' -or
        $source.Contains($fixture) -or $source -match 'ServiceController|USERPROFILE|\.wslconfig|PSCommandPath|runas|Invoke-Expression' -or
        !$source.Contains('IsInRole') -or !$source.Contains('按回车关闭管理员窗口') -or !$source.Contains($toastHelper.ToString()) -or
        $source -notmatch '(?s)Elapsed.TotalSeconds -ge 30.*提醒：.*& \$toastAction \$notice.*Exclamation.Play\(\).*按回车关闭管理员窗口' -or
        !$source.Contains('. $loadDism') -or !$source.Contains('Dism\Get-WindowsOptionalFeature') -or
        $source.Contains('--install --no-distribution') -ne $installMode -or
        $source.Contains('确认安装？') -ne $installMode) { throw '固定子命令不符合约定' }
}
# 仅解析提升命令。替换服务构造和程序集加载后，验证同一操作块的竞态、错误和清理。
& {
    $launch = New-WslSystemLaunch -StartCompute
    $command = $launch.Command
    [void][scriptblock]::Create($command)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes(($command -replace '\r?\n', "`r`n")))
    if ($encoded.Length -gt 32000 -or !$command.Contains('$computeOnly=$true;') -or
        !$command.Contains("ServiceController]::new('vmcompute')") -or !$command.Contains('按回车关闭管理员窗口') -or
        !$command.Contains('IsInRole') -or !$command.Contains('& $guard $expected') -or
        $command.Contains($fixture) -or $command.Contains($PSScriptRoot) -or
        $command -match '--install|msiexec|Enable-WindowsOptionalFeature|Start-Service|Set-Service|Restart-Service|\.Stop\(|cmd\.exe') {
        throw '启动服务的固定提升命令越界'
    }
    try { New-WslSystemLaunch -Install -StartCompute; throw '接受了复合操作' }
    catch { if ($_.Exception.Message -notmatch '不能与安装合并') { throw } }
    & {
        $events = [Collections.Generic.List[string]]::new()
        function Get-WslSystemPath { return [IO.Path]::Combine($fixture, 'wsl.exe') }
        function New-WslSystemLaunch([switch]$Install, $Offline, [switch]$StartCompute) {
            if ($Install -or $Offline -or !$StartCompute) { throw '未独立分派启动操作' }
            return @{ Guard = { param($File) $events.Add("guard:$File") }; Command = $command }
        }
        function Start-WslAdminWindow($Exe, $Payload) {
            if ($Payload -cne $command -or $events[0] -cne "guard:$Exe") { throw '提权主机或启动命令不符' }
            $events.Add('launch')
            return 1058
        }
        if ((& $startSystem -StartCompute) -ne 1058 -or $events.Count -ne 2) { throw '启动服务退出码未透传' }
    }
    $body = $launch.Action.ToString().Replace("[System.ServiceProcess.ServiceController]::new('vmcompute')", '$fake')
    $body = $body -replace '(?m)^ +\$null = \[Reflection.Assembly\]::Load\(.+$',''
    if ($body -match 'ServiceController|::Load\(') { throw '服务控制器未隔离' }
    $action = [scriptblock]::Create($body)
    $fake = [pscustomobject]@{ ServiceName = 'vmcompute'; StartType = 'Manual'; Status = 'Stopped' }
    $fake | Add-Member ScriptMethod Start {
        $events.Add('start')
        if ($native) { throw [ComponentModel.Win32Exception]::new($native) }
    }
    $fake | Add-Member ScriptMethod WaitForStatus {
        param($state,$limit)
        $events.Add("wait:$state/$($limit.TotalSeconds)")
        if ($timeout) { throw [TimeoutException]::new() }
    }
    $fake | Add-Member ScriptMethod Dispose { $events.Add('dispose') }
    foreach ($case in @(
        @('Running',0,$false,0,'wait:Running/20,dispose'),
        @('StartPending',0,$false,0,'wait:Running/20,dispose'),
        @('StopPending',0,$false,1061,'dispose'),
        @('Stopped',0,$false,0,'start,wait:Running/20,dispose'),
        @('Stopped',1056,$false,0,'start,wait:Running/20,dispose'),
        @('Stopped',5,$false,5,'start,dispose'),
        @('Stopped',1060,$false,1060,'start,dispose'),
        @('Stopped',0,$true,1460,'start,wait:Running/20,dispose')
    )) {
        $fake.Status,$native,$timeout,$expected,$trace = $case
        $events = [Collections.Generic.List[string]]::new()
        $actual = & $action
        if ($actual -ne $expected -or ($events -join ',') -ne $trace) { throw "启动服务分支错误：$actual [$events]，预期 $expected [$trace]" }
    }
    $events.Clear()
    $fake.StartType = 'Disabled'
    if ((& $action) -ne 1058 -or ($events -join ',') -ne 'dispose') { throw '已禁用服务仍尝试启动' }
    $events.Clear()
    $fake.ServiceName = 'other'
    if ((& $action) -ne 1060 -or ($events -join ',') -ne 'dispose') { throw '未核对实际服务名' }
}
# 在隔离目录里实际执行复制、锁定、哈希和清理；注册表、组件与进程边界全替换。
& {
    $system = $fixture
    $guard = { param($File, [switch]$Directory) if ($Directory -and $File -ne $fixture) { throw '测试目录未隔离' } }
    $definition = @{ Name = 'sample.dat'; Label = '模拟 MSI'; Hash = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad' }
    $loadDism = $null
    $source = (New-WslSystemLaunch -Install -Offline 2).Action.ToString().Replace("[Environment]::GetFolderPath('ProgramFiles')", '$fixture')
    $source = $source.Replace("[Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\CurrentControlSet\Services\WslService')", '$existingService')
    $existingService = $null
    $source = $source.Replace('Dism\Get-WindowsOptionalFeature', 'Get-FakePlatform').Replace('Dism\Enable-WindowsOptionalFeature', 'Enable-FakePlatform')
    $source = $source.Replace('[Diagnostics.Process]::Start($start)', 'Start-FakeMsi $start')
    $source = $source.Replace('[Console]::ReadLine()', '$reply').Replace("[IO.MemoryMappedFiles.MemoryMappedFile]::OpenExisting('Local\' + `$mapId, 'Read')", 'Open-FakeMap')
    if ($source -match 'GetFolderPath|OpenSubKey|Dism\\|::Start\(|OpenExisting|ReadLine') { throw '模拟未隔离系统操作' }
    $action = [scriptblock]::Create($source)
    function Get-FakePlatform { @{ State = 'Disabled' } }
    function Enable-FakePlatform([switch]$Online, $FeatureName, [switch]$All, [switch]$LimitAccess, [switch]$NoRestart) {
        if (!$All -or !$LimitAccess -or !$NoRestart -or !$Online -or $FeatureName -ne 'VirtualMachinePlatform') {
            throw '离线组件参数不符'
        }
        $events.Add('enable')
        if ($noSource) { throw '模拟缺少源文件' }
        @{ RestartNeeded = $needRestart }
    }
    function Start-FakeMsi($Info) {
        if ($Info.UseShellExecute -or $Info.Arguments -notmatch '^/i "(.+\.msi)" /passive /norestart$' -or
            [IO.Path]::GetDirectoryName($Matches[1]) -ne $fixture) { throw '安装程序参数不符' }
        $events.Add('msi')
        $fake = [pscustomobject]@{ ExitCode = $nativeCode }
        $fake | Add-Member ScriptMethod WaitForExit {}
        $fake | Add-Member ScriptMethod Dispose {}
        return $fake
    }
    foreach ($case in @(
        @('tampered',0,$false,$false,34,''), @('abc',0,$true,$false,33,'enable'),
        @('abc',1602,$false,$false,30,'enable,msi'), @('abc',1603,$false,$false,37,'enable,msi'),
        @('abc',1602,$false,$true,38,'enable,msi'), @('abc',1603,$false,$true,39,'enable,msi'),
        @('abc',3010,$false,$false,31,'enable,msi'), @('abc',0,$false,$true,31,'enable,msi'),
        @('abc',0,$false,$false,0,'enable,msi')
    )) {
        $data,$nativeCode,$noSource,$needRestart,$expectedCode,$trace = $case
        $events = [Collections.Generic.List[string]]::new()
        [IO.File]::WriteAllText($sample, $data)
        $actual = & $action $sample
        if ($actual -ne $expectedCode -or ($events -join ',') -ne $trace -or [IO.Directory]::GetFiles($fixture,'*.msi').Length) {
            throw "离线安装结果或清理不符：预期 $expectedCode [$trace]，实际 $actual [$events]"
        }
        [IO.File]::Delete($sample)
    }
    # 模拟提升侧打开命名对象；实际映射大于文件，尾部填充不得进入受保护副本。
    function Open-FakeMap {
        $events.Add('open')
        if (!$shared) { throw '模拟跨账号拒绝访问' }
        return $shared
    }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $mapId = [guid]::NewGuid().ToString('N')
    $size = 3L
    $nativeCode = 3010
    foreach ($case in @(@('n','',30,''), @('y','',40,'open'), @('y','bad',34,'open'),
        @('y','abc',35,'open'), @('y','abc',31,'open,enable,msi'))) {
        $reply,$data,$expectedCode,$trace = $case
        $existingService = if ($expectedCode -eq 35) { [IO.MemoryStream]::new() }
        $events = [Collections.Generic.List[string]]::new()
        $shared = $null
        if ($data) {
            $shared = [IO.MemoryMappedFiles.MemoryMappedFile]::CreateNew([NullString]::Value, 4096)
            $writer = $shared.CreateViewStream()
            try { $writer.Write([Text.Encoding]::ASCII.GetBytes($data), 0, 3) } finally { $writer.Dispose() }
        }
        try {
            $actual = & $action
            if ($actual -ne $expectedCode -or ($events -join ',') -ne $trace -or
                ($shared -and !$shared.SafeMemoryMappedFileHandle.IsClosed) -or [IO.Directory]::GetFiles($fixture,'*.msi').Length) {
                throw "管理员读取或清理映射失败：预期 $expectedCode [$trace]，实际 $actual [$events]"
            }
        } finally { if ($shared) { $shared.Dispose() } }
    }
}
# 在不调用系统组件的情况下，验证关闭自动加载时的依赖顺序与路径校验。
& {
    $checked = [Collections.Generic.List[string]]::new()
    $guard = { param($file) $checked.Add($file) }
    $loader = $launch.LoadDism.ToString().Replace('Microsoft.PowerShell.Core\Import-Module', 'Import-Module')
    function Import-Module($Name, $ErrorAction) {
        if ($checked.Count -ne 1 -or $checked[0] -ne $Name) { throw '未校验模块路径' }
        $checked.Clear()
        [IO.Path]::GetFileNameWithoutExtension($Name)
    }
    $loaded = & ([scriptblock]::Create($loader))
    if (($loaded -join ',') -ne 'Microsoft.PowerShell.Utility,Dism') { throw 'Dism 依赖加载顺序错误' }
}
$StandardUser = $CancelUac = $false
$ConsoleAvailable = $false
$Logical = 11
$Modules = @(8GB, 7GB)
$Fallback = 12GB
$NoModules = $false
$VersionBytes = [Text.Encoding]::Unicode.GetBytes("WSL 版本：2.6.3.0`r`n内核版本：6.6.87.2-1`r`nWSLg 版本：1.0.70")
$VersionCode = 0
$VersionError = $false
$previewOptions = @{ Preview = $true }
Assert-Case 1 -Options $previewOptions -Contains '需要可交互的本地控制台'
$ConsoleAvailable = $true
& {
    # 仅用文本构造 ZIP，隔离所有进程和当前用户目录，仍运行实际校验、解压和菜单。
    if ((Get-WslNativeClientPath 'D:\Windows\Sysnative\wsl.exe') -cne 'D:\Windows\System32\wsl.exe') {
        throw '不能把 WOW64 宿主专用路径交给 64 位客户端'
    }
    $sandbox = $fixture
    $parent = [IO.Path]::Combine($sandbox, 'portable tools')
    $clientFiles = [IO.Directory]::CreateDirectory([IO.Path]::Combine($parent, 'files')).FullName
    $localRoot = [IO.Path]::Combine($parent, 'Local App Data')
    $fixture = [IO.Directory]::CreateDirectory([IO.Path]::Combine($sandbox, 'user')).FullName
    $env:USERPROFILE = $fixture
    $StandardUser = $true
    $Service = 'Manual'
    $listBytes = [Text.Encoding]::Unicode.GetBytes("Other`r`ndebian13-agent`r`n")
    $listCode = $exitCode = 0
    $hash = 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    $zed = @{ fileName = 'zed#1.2.3#Abc12345.exe'; sha256 = $hash }
    $terminal = @{ fileName = 'Microsoft.WindowsTerminal_1.2.3.4_8wekyb3d8bbwe.msixbundle'; sha256 = $hash }
    $zedPath = [IO.Path]::Combine($clientFiles, $zed.fileName)
    $bundle = [IO.Path]::Combine($clientFiles, $terminal.fileName)
    $packageName = 'Zed-1.2.3-Portable-x64'
    $zip = [IO.Path]::Combine($clientFiles, "$packageName.zip")
    $root = [IO.Path]::Combine($parent, $packageName)
    $cli = [IO.Path]::Combine($root, 'bin', 'zed.exe')
    $data = [IO.Path]::Combine($root, 'data')
    $wt = [IO.Path]::Combine($localRoot, 'Microsoft', 'WindowsApps', 'wt.exe')
    function Get-WslFilesDirectory { return $clientFiles }
    & {
        # 只在内存中的测试副本绑定样本，不依赖真实交付包或其摘要。
        $file = [IO.Path]::Combine($clientFiles, 'upgrade-commands.py')
        [IO.File]::WriteAllText($file, 'abc')
        $sample = [scriptblock]::Create((${function:Get-WslUpgradePayload}.ToString() -replace '[a-f0-9]{64}', $hash))
        $verified = & $sample
        if ($verified.Hash -cne $hash -or [Text.Encoding]::ASCII.GetString($verified.Bytes) -cne 'abc') {
            throw '升级附件绑定错误'
        }
        [IO.File]::WriteAllText($file, 'tampered')
        try { & $sample; throw '篡改升级附件未拒绝' }
        catch { if ($_.Exception.Message -notmatch 'SHA-256') { throw } }
        [IO.File]::Delete($file)
        function Get-WslUpgradeIdentity($Name) {
            if ($replaced -and $reads.Count -ge 3) { return 'new' }
            return 'original'
        }
        Assert-Case 1 '--list --quiet' -Answers @('5','1','q') -Contains '升级附件缺失'
        function Get-WslUpgradePayload { return $verified }
        $planToken = 'a' * 64
        $versions = "$('b' * 40):$('c' * 40)"
        $listBytes = [Text.Encoding]::Unicode.GetBytes("Other`r`n开发 & 副本`r`n")
        function Start-WslClientProcess($Info) {
            if ($Info.FileName -ne '/system/wsl.exe' -or $Info.UseShellExecute -or $Info.Verb -or !$Info.CreateNoWindow -or
                !$Info.RedirectStandardOutput -or !$Info.RedirectStandardError -or !$Info.RedirectStandardInput -or
                $Info.Arguments -cnotmatch '\A-d "开发 & 副本" -u root --cd / --exec /usr/bin/python3 -I -S -B -c "([^"]+)" (probe|apply [a-f0-9]{64})\z') {
                throw '升级命令未绑定唯一实例'
            }
            $command = $Matches[1]
            $action = $Matches[2]
            if (!$command.Contains($hash) -or $action -cnotin 'probe',"apply $planToken") { throw '升级参数错误' }
            $calls.Add($action.Split(' ')[0])
            $text = if ($action -eq 'probe') { "UPGRADE:PLAN:${planToken}:3:${versions}:1:2:0" } else { 'UPGRADE:UPDATED' }
            if ($oversized) { $text = 'UPGRADE:CONFLICT:' + ('a' * 8192) }
            $fake = [pscustomobject]@{
                ExitCode = if ($oversized) { 2 } else { 0 }
                StandardInput = @{ BaseStream = [IO.MemoryStream]::new() }
                StandardOutput = @{ BaseStream = [IO.MemoryStream]::new([Text.Encoding]::ASCII.GetBytes("$text`n")) }
                StandardError = @{ BaseStream = [IO.MemoryStream]::new([Text.Encoding]::UTF8.GetBytes("模拟私有主机信息")) }
            }
            $fake | Add-Member ScriptMethod WaitForExit {
                $pipe = $this.StandardInput.BaseStream
                if ($pipe.CanWrite -or [Text.Encoding]::ASCII.GetString($pipe.ToArray()) -cne 'abc') { throw '附件传输错误' }
            }
            $fake | Add-Member ScriptMethod Dispose {
                $this.StandardOutput.BaseStream.Dispose()
                $this.StandardError.BaseStream.Dispose()
            }
            return $fake
        }
        $trace = '--list --quiet,probe,--list --quiet'
        Assert-Case 0 "$trace,apply" -Answers @('5','','2','y','q') -Contains '离线升级完成'
        $oversized = $true
        Assert-Case 1 '--list --quiet,probe' -Answers @('5','2','q') -Contains '无法确认检查结果'
        $oversized = $false
        Assert-Case 2 $trace -TargetRemoved -Answers @('5','2','y','q') -Contains '已消失或身份变化'
        $replaced = $true
        Assert-Case 2 $trace -Answers @('5','2','y','q') -Contains '已消失或身份变化'
        Assert-Case 0 '--list --quiet,probe' -Rounds 0 -Answers @('5','2','','0') -Contains '已取消升级，本次未写入'
        Assert-Case 1 '--list --quiet,probe' -Rounds 0 -Answers @('5','2','<EOF>') -Contains '输入已断开'
        foreach ($bad in "a`nA", "a`tb", "a`rb", "a$([char]0x202e)b", '"x"', '-d', ' x', 'x\', 'x ') {
            $listBytes = [Text.Encoding]::Unicode.GetBytes("$bad`r`n")
            Assert-Case 1 '--list --quiet' -Answers @('5','q') -Contains '实例名称'
        }
        $maxPlan = ConvertFrom-WslUpgradeResult @{ Code = 0; Text = "UPGRADE:PLAN:${planToken}:55:${versions}:36:0:1`r`n" }
        if ($maxPlan.Init -or $maxPlan.Count -ne 55 -or $maxPlan.Merged -ne 36 -or $maxPlan.Kept -or !$maxPlan.Resume -or
            $maxPlan.Token -cne $planToken -or $maxPlan.From -cne ('b' * 40) -or $maxPlan.To -cne ('c' * 40)) {
            throw '升级计划边界解析错误'
        }
        $same = "$('c' * 40):$('c' * 40)"
        $initial = ConvertFrom-WslUpgradeResult @{ Code = 0; Text = "UPGRADE:PLAN:${planToken}:57:${versions}:36:0:0:INIT`n" }
        $cleanupPlan = ConvertFrom-WslUpgradeResult @{ Code = 0; Text = "UPGRADE:PLAN:${planToken}:0:${versions}:2:1:1:INIT" }
        if (!$initial.Init -or $initial.Resume -or $initial.Count -ne 57 -or !$cleanupPlan.Init -or
            !$cleanupPlan.Resume -or $cleanupPlan.Count) { throw '建库计划或纯清理解析错误' }
        $current = ConvertFrom-WslUpgradeResult @{ Code = 0; Text = "UPGRADE:CURRENT:${same}:0:36:0" }
        if ($current.Token -or $current.Merged -or $current.Kept -ne 36) { throw '已是当前版本时保留文件数解析错误' }
        foreach ($bad in @(
            @(0,'UPDATED'), @(0,"CURRENT`n`n"), @(0,"CURRENT`nUPGRADE:CURRENT"), @(0,'current'), @(1,'CURRENT'),
            @(0,'CURRENT'), @(0,"PLAN:${planToken}:3"), @(0,"PLAN:${planToken}:0:${versions}:0:0:0"),
            @(0,"PLAN:${planToken}:56:${versions}:0:0:0"), @(0,"PLAN:${planToken}:01:${versions}:0:0:0"),
            @(0,"PLAN:${planToken}:58:${versions}:0:0:0:INIT"), @(0,"PLAN:${planToken}:0:${versions}:0:0:0:INIT"),
            @(0,"PLAN:${planToken}:1:${versions}:0:0:0:init"), @(0,"PLAN:${planToken}:1:${versions}:0:0:0:INIT:INIT"),
            @(0,"CURRENT:${same}:0:0:0:INIT"), @(0,"PLAN:${planToken}:1:${versions}:18:19:0:INIT"),
            @(2,'SOURCE:x'), @(2,'REPOSITORY:x'), @(1,'SOURCE'), @(0,'REPOSITORY'),
            @(2,'MISSING'), @(2,'MISSING:/home/agent'), @(2,'MISSING:home/../x'), @(2,"MISSING:a`nUPGRADE:SOURCE"),
            @(0,"PLAN:${planToken}:55:${versions}:18:19:0"), @(0,"CURRENT:${versions}:0:0:0"),
            @(0,"PLAN:$('A' * 64):2:${versions}:0:0:0"), @(0,"PLAN:${planToken}:2:${versions}:37:0:0"),
            @(0,"CURRENT:${same}:0:37:0"), @(0,"CURRENT:${same}:1:36:0"), @(0,"CURRENT:${same}:0:0:1"),
            @(0,"CURRENT:${same}:0:0:2"), @(0,"CURRENT:${same}:00:0:0"),
            @(0,"CURRENT:$($same.ToUpperInvariant()):0:0:0"), @(0,"CURRENT:$($same.Substring(1)):0:0:0"),
            @(0,"CURRENT:${same}:0:0:0:extra"), @(0,"CURRENT:${same}:0:0:0`nUPGRADE:UPDATED"),
            @(2,'MERGE'), @(2,'MERGE:/etc'), @(2,'MERGE:a/../b'), @(2,'DEPENDENCY'), @(2,'DEPENDENCY:a//b'),
            @(2,'DEPENDENCY:usr/bin/git:extra'), @(2,'BRANCH:path'), @(2,'PENDING:path'), @(2,'BASELINE:path'),
            @(1,'BRANCH'), @(2,'CONFLICT:../x'),
            @(2,'CONFLICT:/home'), @(2,'CONFLICT:a//b'), @(2,"CONFLICT:a$([char]27)"), @(2,'FAILED'), @(1,'ROLLBACK_FAILED'),
            @(1,'CLEANUP_FAILED'), @(0,'CLEANUP_FAILED')
        )) {
            try { ConvertFrom-WslUpgradeResult @{ Code = $bad[0]; Text = "UPGRADE:$($bad[1])" } }
            catch { if ($_.Exception.Message -match '无效|缺少升级路径') { continue }; throw }
            throw "错误接受非法回复：$($bad[1])"
        }
        if ([Environment]::OSVersion.Platform -eq [PlatformID]::Unix) {
            # 仅用本地 Python 和自制样本验证引导代码、参数边界及截断拒绝。
            function Start-WslClientProcess($Info) {
                $Info.FileName = '/usr/bin/python3'
                $Info.WorkingDirectory = $fixture
                $Info.Arguments = $Info.Arguments -replace '^.* --exec /usr/bin/python3 ', ''
                if (!$prefixBytes) { return [Diagnostics.Process]::Start($Info) }
                # 模拟 .NET Framework 在 BaseStream 写入前已发出 UTF-8 前导码，不改宿主编码。
                $Info.Arguments = $Info.Arguments -replace "p=bytes.fromhex\('[A-F0-9]*'\)", "p=bytes.fromhex('EFBBBF')"
                $child = [Diagnostics.Process]::Start($Info)
                $child.StandardInput.BaseStream.Write($prefixBytes, 0, $prefixBytes.Length)
                return $child
            }
            $bytes = [Text.Encoding]::UTF8.GetBytes("print(*sys.argv[1:])`n# 中文")
            $sha = [Security.Cryptography.SHA256]::Create()
            try { $digest = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant() }
            finally { $sha.Dispose() }
            $payload = @{ Bytes = $bytes; Hash = $digest }
            $probe = Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload
            $apply = Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload $planToken
            $prefixBytes = [Text.Encoding]::UTF8.GetPreamble()
            $prefixed = Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload
            $prefixBytes = [byte[]]($prefixBytes + $prefixBytes)
            $double = Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload
            $prefixBytes = [byte[]](1,2,3)
            $wrong = Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload
            $prefixBytes = $null
            if ($prefixed.Code -or $prefixed.Text -cne "probe`n" -or $double.Code -ne 1 -or $double.Text -or
                $wrong.Code -ne 1 -or $wrong.Text) { throw '升级传输前导码处理错误' }
            $payload.Bytes = [byte[]]$bytes[0..20]
            $short = Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload
            if ($probe.Code -or $apply.Code -or $probe.Text -cne "probe`n" -or $apply.Text -cne "apply $planToken`n" -or
                $short.Code -ne 1 -or $short.Text) { throw '升级引导参数或截断处理错误' }
            # 子进程先填满两条输出管道才读大附件。必须排空而不死锁，不接受截断的协议行。
            function Start-WslClientProcess($Info) {
                $Info.FileName = '/usr/bin/python3'
                $Info.WorkingDirectory = $fixture
                $Info.Arguments = '-I -S -B -c "import sys;sys.stderr.write(''x''*262144);sys.stdout.write(''x''*262144);sys.stdin.buffer.read()"'
                return [Diagnostics.Process]::Start($Info)
            }
            $payload.Bytes = [byte[]]::new(262144)
            try {
                Invoke-WslUpgradeProcess '/system/wsl.exe' '开发 副本' $payload
                throw '未拒绝超长输出'
            } catch { if ($_.Exception.Message -ne '升级回复过长。') { throw } }
        }
    }
    function Get-WslClientRoot { return $localRoot }
    function Get-WslWindowsRoot { return 'D:\系统 & Windows' }
    & {
        function Get-Item($LiteralPath, [switch]$Force, $ErrorAction) {
            if ($LiteralPath -eq $wt) { return @{ Attributes = $attributes; LinkType = $linkType } }
        }
        $attributes = [IO.FileAttributes]::Normal
        if (Get-WslTerminalPath) { throw '不应将用户目录中的普通文件当作 wt.exe 执行别名' }
        $attributes = [IO.FileAttributes]::ReparsePoint
        $linkType = 'SymbolicLink'
        if (Get-WslTerminalPath) { throw '不应接受 wt.exe 符号链接' }
        $linkType = 'AppExecLink'
        if ((Get-WslTerminalPath) -ne $wt) { throw '未找到用户目录的 wt.exe 执行别名' }
    }
    function Get-WslTerminalPath {
        if ($NoClientMenu) { $calls.Add('unexpected-wt') }
        if ($hasTerminal) { return $wt }
    }
    function Start-WslClientProcess($Info) {
        if ($Info.RedirectStandardInput) {
            if ($Info.FileName -ne '/system/wsl.exe' -or $Info.UseShellExecute -or $Info.Verb -or !$Info.CreateNoWindow -or
                !$Info.RedirectStandardOutput -or !$Info.RedirectStandardError -or $locks.Count -ne 4 -or !$locks[0].CanRead -or
                $Info.Arguments -cnotmatch '\A-d debian13-agent -u agent --cd /home/agent --exec /usr/bin/python3 -I -S -B -c "import base64,sys;exec\(base64.b64decode\(sys.argv.pop\(1\)\)\)" ([a-zA-Z0-9+/=]+) (check|install) (\S+) ([0-9a-f]{64})\z') {
                throw '服务端命令或客户端锁定错误'
            }
            $mode = $Matches[2]
            if ($Matches[3] -cne $serverSpec.version -or $Matches[4] -cne $serverSpec.binarySha256 -or
                [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Matches[1])) -cne (Get-WslZedServerScript)) {
                throw '服务端清单或代码错误'
            }
            $calls.Add("server:$mode")
            $reply = if ($mode -eq 'check') { $probeReply } else { $installReply }
            $fake = [pscustomobject]@{
                ExitCode = [int]($reply -eq 'Failed')
                StandardInput = @{ BaseStream = [IO.MemoryStream]::new() }
                StandardOutput = [IO.StringReader]::new("ZED_SERVER:$reply`n")
                StandardError = [IO.StringReader]::new("模拟诊断`n")
                Mode = $mode
            }
            $fake | Add-Member ScriptMethod WaitForExit {
                $bytes = $this.StandardInput.BaseStream.ToArray()
                if ($this.StandardInput.BaseStream.CanWrite -or
                    ($this.Mode -eq 'check' -and $bytes.Length) -or
                    ($this.Mode -eq 'install' -and [Convert]::ToBase64String($bytes) -cne [Convert]::ToBase64String($serverBytes))) {
                    throw '服务端二进制传输或关闭管道错误'
                }
            }
            $fake | Add-Member ScriptMethod Dispose {
                $this.StandardOutput.Dispose()
                $this.StandardError.Dispose()
                $calls.Add('closed')
            }
            return $fake
        }
        if ($Info.UseShellExecute -or $Info.Verb -or $Info.RedirectStandardInput -or $Info.RedirectStandardOutput -or
            $Info.RedirectStandardError -or $Info.WorkingDirectory -ne [IO.Path]::GetDirectoryName($Info.FileName) -or
            !$Info.EnvironmentVariables['PATH'].StartsWith([IO.Path]::GetDirectoryName('/system/wsl.exe') + ';')) { throw '启动参数或标准流错误' }
        $kind = switch ($Info.FileName) {
            '/system/wsl.exe' {
                if ($Info.Arguments -cne '-d debian13-agent --cd /home/agent') { throw '交互参数错误' }
                'ps'
            }
            $wt {
                if ($Info.Arguments -cne '-w new new-tab "/system/wsl.exe" -d debian13-agent --cd /home/agent') { throw '终端参数错误' }
                'wt'
            }
            $cli {
                if ($Info.Arguments -cne "--user-data-dir `"$data`" --wsl debian13-agent /home/agent" -or
                    $locks.Count -ne 4 -or $locks[0].CanRead -ne $true) { throw 'Zed 参数或锁定错误' }
                'zed'
            }
            default { throw '未知启动程序' }
        }
        $calls.Add($kind)
        if ($startFails) { throw '模拟启动失败' }
        $fake = [pscustomobject]@{ ExitCode = $exitCode }
        $fake | Add-Member ScriptMethod WaitForExit {
            if ($args.Count) { $calls.Add("gui:$($args[0])"); return $true }
            $calls.Add('interactive')
        }
        $fake | Add-Member ScriptMethod Dispose { $calls.Add('dispose') }
        return $fake
    }
    function New-TestZed([string]$Extra) {
        $stream = [IO.File]::Create($zip)
        try {
            $archive = [IO.Compression.ZipArchive]::new($stream, 'Create')
            try {
                foreach ($entry in 'Zed.exe','bin/zed.exe','conpty.dll','Start-Zed.cmd','data/config/settings.json',$Extra) {
                    if (!$entry) { continue }
                    $out = $archive.CreateEntry($entry).Open()
                    try { $out.Write([Text.Encoding]::ASCII.GetBytes('abc'),0,3) } finally { $out.Dispose() }
                }
            } finally { $archive.Dispose() }
        } finally { $stream.Dispose() }
        $zed.portable = @{ fileName = "$packageName.zip"; sha256 = (Get-FileHash -LiteralPath $zip).Hash
            files = @{ 'Zed.exe' = $hash; 'bin/zed.exe' = $hash; 'conpty.dll' = $hash; 'Start-Zed.cmd' = $hash } }
        Read-TestPackages @($first) -Zed $zed -Terminal $terminal
    }
    try {
        $verified = '--list --quiet,--list --quiet'
        $bound = "$verified,binding-check,bind"
        $checkText = 'agent-bind'
        $checkCode = $bindCode = 0
        & {
            # 选项 4 使用真实的包校验和发布逻辑，不提供 WSL、镜像或可用的启动接口。
            $Service = $null
            $mockPackages = Read-TestPackages @($first)
            function Get-WslDashboardPackage([switch]$PrepareOnly) {
                if (!$PrepareOnly) { throw '独立部署不应要求镜像' }
                & $getDashboard -PrepareOnly
            }
            function Open-WslDashboard($Package, [switch]$PrepareOnly, $Workspace) {
                & $openDashboard $Package -PrepareOnly:$PrepareOnly -Workspace $Workspace
            }
            function Show-WslDashboardWindow { throw '不应进行窗口操作' }
            function Get-CimInstance { $calls.Add('unexpected-cim'); throw '不应检测系统' }
            function Test-WslAdministrator { throw '不应检测权限' }
            Assert-Case 0 -SkipDispatch -Answers @('4','Q') -Contains '已取消部署工具'
            Assert-Case 0 -SkipDispatch -Answers @('4','0','4','','4','q') -Contains '已取消部署工具'
            Assert-Case 1 -Answers @('4','x','1','q') -Contains '请输入 1 或 2'
            Assert-Case 1 -Answers @('4','2','q') -Contains '工具部署失败'
            $folder = [IO.Path]::Combine($parent, 'Dashboard-1.2.3')
            $leaf = 'WSLDashboard.1.2.3.Portable.x64.exe'
            $exe = [IO.Path]::Combine($folder, $leaf)
            $attachment = [IO.Path]::Combine($clientFiles, 'WSLDashboard.1.2.3.Portable.x64.zip')
            Add-Type -AssemblyName System.IO.Compression
            $stream = [IO.File]::Create($attachment)
            try {
                $archive = [IO.Compression.ZipArchive]::new($stream, 'Create')
                try {
                    $out = $archive.CreateEntry($leaf).Open()
                    try { $out.Write([Text.Encoding]::ASCII.GetBytes('abc'),0,3) } finally { $out.Dispose() }
                } finally { $archive.Dispose() }
            } finally { $stream.Dispose() }
            Assert-Case 1 -Answers @('4','1','q') -Contains 'Dashboard ZIP 校验失败'
            $mockPackages.Dashboard.zipSha256 = (Get-FileHash -LiteralPath $attachment).Hash
            Assert-Case 1 -Staged -Answers @('4','1','q') -Contains 'Dashboard 解压校验失败'
            if ([IO.Directory]::GetFileSystemEntries($parent).Length -ne 1) { throw 'Dashboard 校验失败后有残留' }
            $mockPackages.Dashboard.exeSha256 = $hash
            if ($IsLinux) {
                [void][IO.Directory]::CreateSymbolicLink($folder, $clientFiles)
                Assert-Case 1 -Answers @('4','1','q') -Contains '目标不是普通目录'
                [IO.Directory]::Delete($folder)
                if ([IO.Directory]::GetFileSystemEntries($clientFiles).Length -ne 1) { throw '沿重解析点写入了文件' }
            }
            Assert-Case 0 -Staged -Answers @('4','','4','0','4','1','q') -Contains "可双击打开：$exe"
            Assert-Case 0 -Answers @('4','1','q') -Contains $exe
            if ($IsLinux) {
                # 允许脚本根和 ZIP 经链接到达，实际内容仍须通过摘要校验。
                $aliasRoot = [IO.Path]::Combine($sandbox, 'linked-tools')
                $sourceZip = $attachment + '.source'
                [IO.File]::Move($attachment, $sourceZip)
                [void][IO.File]::CreateSymbolicLink($attachment, $sourceZip)
                [void][IO.Directory]::CreateSymbolicLink($aliasRoot, $parent)
                try {
                    & {
                        $clientFiles = [IO.Path]::Combine($aliasRoot, 'files')
                        Assert-Case 0 -Answers @('4','1','q') -Contains ($exe.Replace($parent, $aliasRoot))
                    }
                } finally {
                    [IO.Directory]::Delete($aliasRoot)
                    [IO.File]::Delete($attachment)
                    [IO.File]::Move($sourceZip, $attachment)
                }
            }
            [IO.File]::WriteAllText($exe, 'tampered')
            Assert-Case 1 -Answers @('4','1','q') -Contains '已有 Dashboard 程序校验失败'
            if ([IO.File]::ReadAllText($exe) -ne 'tampered') { throw '覆盖了原有 Dashboard' }
            [IO.File]::Delete($exe)
            if ($IsLinux) {
                $outside = [IO.Path]::Combine($clientFiles, 'text')
                [IO.File]::WriteAllText($outside, 'abc')
                [void][IO.File]::CreateSymbolicLink($exe, $outside)
                Assert-Case 1 -Answers @('4','1','q') -Contains '重解析点'
                [IO.File]::Delete($exe)
                [IO.File]::Delete($outside)
            }
            [IO.Directory]::Delete($folder)
            [IO.File]::Delete($attachment)
        }
        Assert-Case 0 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','q') -Contains 'Windows Terminal（未找到）'
        Assert-Case 0 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','0','0') -Contains '选择缺少的应用可查看安装指引'
        Assert-Case 0 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','','q') -Contains '请选择 [0 或回车返回主菜单，Q 取消并退出]'
        Assert-Case 1 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','<EOF>') -Contains '输入已断开'
        $Service = $null
        Assert-Case 2 -NoClientMenu -Answers @('3','q') -Contains '未安装现代 WSL，请返回主菜单选 2 安装'
        $Service = 'Manual'
        $NoKernel = $true
        Assert-Case 2 -NoClientMenu -Answers @('3','','0') -Contains '请返回主菜单选 1 排查'
        $NoKernel = $false
        $savedList = $listBytes
        $listBytes = [Text.Encoding]::UTF8.GetBytes("debian13-agent-copy`nother-debian13-agent")
        Assert-Case 2 '--list --quiet' -NoClientMenu -Answers @('3','q') -Contains '选 2，在 Dashboard 中按此名称手动导入'
        $listBytes = $savedList
        $listCode = 4
        Assert-Case 1 '--list --quiet' -NoClientMenu -Answers @('3','q') -Contains '查询发行版列表失败'
        $listCode = 0
        $checkText = 'agent-legacy'
        $checkCode = 127
        Assert-Case 127 "$verified,binding-check" -Answers @('3','1','q') -Contains '探测退出码=127'
        $checkCode = 0
        Assert-Case 0 "$verified,binding-check,ps,interactive,dispose" -Answers @('3','1','q') -Contains '旧版镜像'
        foreach ($checkText in '',"agent-legacy`n",'AGENT-BIND') {
            Assert-Case 1 "$verified,binding-check" -Answers @('3','1','q') -Contains '无法识别探测结果'
        }
        $checkText = 'agent-bind'
        $bindCode = 127
        Assert-Case 127 $bound -Answers @('3','1','q') -Contains '--rebind'
        $bindCode = 0
        $exitCode = 17
        Assert-Case 17 "$bound,ps,interactive,dispose" -Answers @('3','x','1','q') -Contains '当前窗口的 wsl.exe 已退出，退出码=17。'
        Assert-Case 17 "$bound,ps,interactive,dispose,--list --quiet" -CancelClient -Answers @('3','1','','3','q') -Contains '已取消启动'
        Assert-Case 17 "$bound,ps,interactive,dispose,--list --quiet" -CancelClient -Answers @('3','1','','3','0','0')
        $exitCode = 0
        Assert-Case 0 "$bound,ps,interactive,dispose" -Answers @('3','1','','0') -Contains '设置 root 和 agent'
        $mockPackages = Read-TestPackages @($first) -Zed $zed -Terminal $terminal
        Assert-Case 2 $verified -Answers @('3','2','q') -Contains '缺少普通附件'
        [IO.File]::WriteAllText($bundle, 'abc')
        Assert-Case 2 $verified -Answers @('3','2','q') -Contains '手动双击安装 Windows Terminal'
        [IO.File]::WriteAllText($bundle, 'bad')
        Assert-Case 2 $verified -Answers @('3','2','q') -Contains 'SHA-256 不符'
        $hasTerminal = $true
        Assert-Case 0 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','q') -Contains 'Windows Terminal（可用）'
        $bindCode = 9
        Assert-Case 9 $bound -Answers @('3','2','q') -Contains '--rebind'
        $bindCode = 0
        Assert-Case 0 "$bound,wait,wt,gui:750,dispose" -Answers @('3','2','q') -Contains '已请求 Windows Terminal'
        $exitCode = 3
        Assert-Case 1 "$bound,wait,wt,gui:750,dispose" -Answers @('3','2','q') -Contains '启动进程退出码=3'
        $exitCode = 0
        [IO.File]::WriteAllText($zedPath, 'abc')
        Assert-Case 1 $verified -Answers @('3','3','q') -Contains '可手动双击安装 Zed'
        Add-Type -AssemblyName System.IO.Compression
        foreach ($bad in '../outside','data/../../escape','C:/outside','bin\bad','extra.dll') {
            $mockPackages = New-TestZed $bad
            Assert-Case 1 $verified -Staged -Answers @('3','3','q') -Contains 'Zed 启动失败'
            if ([IO.Directory]::GetFileSystemEntries($parent).Length -ne 1) { throw 'ZIP 越界或临时目录残留' }
        }
        $mockPackages = New-TestZed
        [IO.File]::AppendAllText($zip, 'tamper')
        Assert-Case 0 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','q') -Contains 'Zed（便携版）'
        Assert-Case 1 $verified -Answers @('3','3','q') -Contains 'ZIP SHA-256 不符'
        $mockPackages = New-TestZed
        Assert-Case 2 $verified -TargetRemoved -Answers @('3','3','q') -Contains '未找到 debian13-agent'
        if ([IO.Directory]::Exists($root)) { throw '实例已移除却仍然解压了 Zed' }
        $mockPackages.Zed.portable.files.'bin/zed.exe' = '0' * 64
        Assert-Case 1 $verified -Staged -Answers @('3','3','q') -Contains '程序文件不符'
        if ([IO.Directory]::GetFileSystemEntries($parent).Length -ne 1) { throw '核验失败后不应发布或遗留程序目录' }
        $mockPackages.Zed.portable.files.'bin/zed.exe' = $hash
        $zedTrace = "$bound,wait,zed,gui:750,dispose"
        $launcher = [IO.Path]::Combine($root, 'Start-Zed.cmd')
        $Service = $null
        if ($IsLinux) {
            [void][IO.Directory]::CreateSymbolicLink($root, $clientFiles)
            Assert-Case 1 -Answers @('4','2','q') -Contains '目标不是普通目录'
            [IO.Directory]::Delete($root)
        }
        Assert-Case 0 -Staged -Answers @('4','2','q') -Contains "双击连接已导入的 debian13-agent 实例：$launcher"
        $Service = 'Manual'
        Assert-Case 0 $zedTrace -Answers @('3','3','q') -Contains '已请求 Zed'
        $settings = [IO.Path]::Combine($data, 'config', 'settings.json')
        [IO.File]::WriteAllText($settings, 'personal')
        Assert-Case 0 -Answers @('4','2','q') -Contains $launcher
        [IO.File]::WriteAllText($zedPath, 'bad')
        Assert-Case 0 '--list --quiet' -CancelClient -Rounds 0 -Answers @('3','q') -Contains 'Zed（便携版）'
        Assert-Case 0 $zedTrace -Answers @('3','3','q') -Contains '缺少服务端附件'
        if ([IO.File]::ReadAllText($settings) -ne 'personal') { throw '复用时覆盖了 Zed 用户数据' }
        $serverBytes = [byte[]]@(31,139,8,0,13,10,255,0,128)
        $serverFile = [IO.Path]::Combine($clientFiles, 'zed-remote-server-linux-x86_64.gz')
        $serverSpec = [pscustomobject]@{
            fileName = [IO.Path]::GetFileName($serverFile)
            version = '1.2.3+stable.395.' + ('a' * 40)
            sha256 = $hash
            binarySha256 = $hash
        }
        $mockPackages.Zed | Add-Member NoteProperty server $serverSpec
        Assert-Case 0 $zedTrace -Answers @('3','3','q') -Contains '缺少服务端附件'
        [IO.File]::WriteAllBytes($serverFile, $serverBytes)
        $bindCode = 8
        Assert-Case 8 $bound -Answers @('3','3','q') -Contains '--rebind'
        $bindCode = 0
        Assert-Case 1 $bound -Answers @('3','3','q') -Contains '服务端附件 SHA-256 不符'
        $serverSpec.sha256 = (Get-FileHash -LiteralPath $serverFile).Hash.ToLowerInvariant()
        foreach ($field in 'version','fileName','binarySha256') {
            $original = $serverSpec.$field
            $serverSpec.$field += ' ../bad'
            Assert-Case 1 $bound -Answers @('3','3','q') -Contains '附件定义无效'
            $serverSpec.$field = $original
        }
        $serverSpec.version = $serverSpec.version.Replace('1.2.3','1.2.4')
        Assert-Case 1 $bound -Answers @('3','3','q') -Contains '便携版版本不符'
        Assert-Case 0 "$bound,ps,interactive,dispose" -Answers @('3','1','q')
        Assert-Case 0 "$bound,wait,wt,gui:750,dispose" -Answers @('3','2','q')
        $serverSpec.version = $serverSpec.version.Replace('1.2.4','1.2.3')
        $probe = "$bound,server:check,closed"
        $transfer = "$probe,server:install,closed"
        $probeReply = 'Absent'
        $installReply = 'Installed'
        Assert-Case 0 "$transfer,wait,zed,gui:750,dispose" -Answers @('3','3','q') -Contains '已补齐 Zed 服务端'
        $installReply = 'Failed'
        Assert-Case 1 $transfer -Answers @('3','3','q') -Contains '模拟诊断'
        $probeReply = 'Failed'
        Assert-Case 1 $probe -Answers @('3','3','q') -Contains '模拟诊断'
        $probeReply = 'Unknown'
        Assert-Case 1 $probe -Answers @('3','3','q') -Contains '退出码=0'
        $probeReply = 'Ready'
        Assert-Case 0 "$probe,wait,zed,gui:750,dispose" -Answers @('3','3','q') -Contains '已请求 Zed'
        $startFails = $true
        Assert-Case 1 "$probe,wait,zed" -Answers @('3','3','q') -Contains '模拟启动失败'
        [IO.File]::WriteAllText($cli, 'tampered')
        Assert-Case 1 -Answers @('4','2','q') -Contains '程序文件不符'
        Assert-Case 1 $verified -Answers @('3','3','q') -Contains '程序文件不符'
        if ([IO.File]::ReadAllText($cli) -ne 'tampered') { throw '不应覆盖已有程序' }
        [IO.File]::Delete($cli)
        Assert-Case 1 $verified -Answers @('3','3','q') -Contains '程序文件缺失'
        if ([IO.Directory]::Exists($localRoot)) { throw '便携工具写入旧目录' }
    } finally {
        $env:USERPROFILE = $sandbox
        [IO.Directory]::Delete($fixture)
        [IO.Directory]::Delete($parent, $true)
    }
}
foreach ($other in 'Install', 'Configure', 'Check', 'Processors', 'MemoryGB', 'SwapGB') {
    $combined = @{ Preview = $true }
    $combined[$other] = if ($other -in 'Processors','MemoryGB','SwapGB') { '1' } else { $true }
    Assert-Case 1 -Options $combined -Contains '必须单独使用'
}
Assert-Case 0 -Options $previewOptions -Answers @('','','','','Y','') -PreviewValues '5,6,1' -Contains '已选择：离线安装 WSL 7.8.9'
$Modules = @(8GB,8GB)
Assert-Case 0 -Options $previewOptions -Answers @('','','','','Y','') -PreviewValues '5,6,1' -Contains '内存上限（GiB） [4 到 16，回车用 6，Q 退出]'
$NoModules = $true
foreach ($case in @(
    @{ Bytes = 16GB - 256MB; Expected = 6 }, @{ Bytes = 16GB + 1MB; Expected = 8 },
    @{ Bytes = 24GB; Expected = 12 }, @{ Bytes = 11GB; Expected = 5 },
    @{ Bytes = 8GB + 256MB; Expected = 4 }, @{ Bytes = 8GB; Expected = 4 },
    @{ Bytes = 8GB - 256MB; Expected = 4 }
)) {
    $Fallback = $case.Bytes
    $expectedSwap = if ($case.Expected -eq 12) { 2 } else { 1 }
    Assert-Case 0 -Options $previewOptions -Answers @('','','','','Y','') -PreviewValues "5,$($case.Expected),$expectedSwap" `
        -Contains "内存上限（GiB） [4 到 $([math]::Floor($Fallback / 1GB))，回车用 $($case.Expected)，Q 退出]" -LowMemoryWarning ($Fallback -le 8GB)
}
$NoModules = $false
$Fallback = 12GB
$Modules = @(8GB,7GB)
Assert-Case 0 -Options $previewOptions -Existing -Answers @('2','12','0','4','16','x','6','0','x','y','') -PreviewValues '4,6,0' -Contains '已选择：离线安装 WSL 8.9.0（预览版）'
Assert-Case 0 -Options $previewOptions -Answers @('','','','','x','N') -Contains '回车、N 或 Q 取消预览'
$mockPackages = Read-TestPackages @($first)
Assert-Case 0 -Options $previewOptions -Answers @('2','q') -Contains '已选择：微软联网安装'
$mockPackages = Read-TestPackages @($second,$third,$first)
Assert-Case 0 -Options $previewOptions -Answers @('3','q') -Contains '已选择：离线安装 WSL 9.0.1'
Assert-Case 0 -Options $previewOptions -Answers @('4','q') -Contains '已选择：微软联网安装'
if ((New-WslSystemLaunch -Install -Offline 3).Definition.Hash -ne $third.sha256) { throw '提升窗口版本错误' }
$mockPackages = $null
Assert-Case 0 -Options $previewOptions -Answers @('','1','q') -Contains '请输入 0 到 1 之间的编号'
try { New-WslSystemLaunch -Install -Offline 1; throw '提升时未拒绝损坏清单' }
catch { if ($_.Exception.Message -notmatch 'SHA-256 校验失败') { throw } }
try { & $getDashboard; throw 'Dashboard 未拒绝损坏清单' }
catch { if ($_.Exception.Message -notmatch 'SHA-256 校验失败') { throw } }
$mockPackages = $pair
Assert-Case 0 -Options $previewOptions -Answers @('3','','','','y','') -PreviewValues '5,6,1' -Contains '已选择：微软联网安装'
Assert-Case 0 -Options $previewOptions -Answers @('0') -Contains '已取消预览'
Assert-Case 0 -Options $previewOptions -Answers @('Q') -Contains '已取消预览'
Assert-Case 0 -Options $previewOptions -Answers @('','q') -Contains '已取消预览'
foreach ($answer in '', 'n', 'Q') {
    Assert-Case 0 -Options $previewOptions -Answers @('','','','',$answer) -Existing -Contains '已取消预览'
}
Assert-Case 1 -Options $previewOptions -Answers @('','<EOF>') -Contains '预览中断'
Assert-Case 0 -Options $previewOptions -Answers @('','','','Q') -Contains '已取消预览'
Assert-Case 1 -Options $previewOptions -Answers @('','','','<EOF>') -Contains '预览中断'
Assert-Case 0 -Options $previewOptions -Answers @('','3','4','3','9','00','-1','1.5','2147483648','7','y','') -PreviewValues '4,9,7' -Contains '回车用 2，Q 退出'
Assert-Case 1 -Options $previewOptions -Answers @('','','','','y','<EOF>') -PreviewValues '5,6,1' -Contains '结束确认失败'
$Logical = 0
Assert-Case 1 -Options $previewOptions -Answers @('','') -PreviewFailure -Contains '预览失败'
$Logical = 11
$ConsoleAvailable = $false
$Denied = $true
Assert-Case 1 -Apply -Contains '需要管理员'
$Denied = $false
$Arch = 12
$Firmware = @($false)
Assert-Case 1 -Apply -Contains 'x64 Windows'
$Arch = 9
$Feature = 'Disabled'
$ComputeService = $null
$Hypervisor = $false
$Service = $null
$MockServiceState = 'Stopped'
$Missing = $NoKernel = $Register = $false
$StopBeforeFeatures = $true
Assert-Case 2 -Apply -Contains 'AMD SVM' -Diagnostic '诊断：虚拟化=固件虚拟化未启用；虚拟机平台=未检查；WSL=未检查；vmcompute=未检查'
$Firmware = @($true, $null)
Assert-Case 2 -Apply -Contains '虚拟化：未知'
$StopBeforeFeatures = $false
$Firmware = @($true)
Assert-Case 2 -Contains '固件虚拟化已启用'
Assert-Case 2 -Options @{Check=$true} -Contains '版本：未查询'
Assert-Case 2 -Options @{Configure=$true}
Assert-Case 1 -Apply -Options @{Processors=12} -Contains '不能超过'
Assert-Case 1 -Apply -Options @{Processors=3} -Contains '-Processors 至少为 4'
$Missing = $true
Assert-Case 2 -Apply -Contains '缺少系统启动器'
$Missing = $false
$HelpText = "--install`r`n    --no-distribution-extra"
$HelpCode = 0
Assert-Case 2 '--help' -Apply
$HelpText = "用法：`r`n    --install [选项]`r`n        --no-distribution`r`n"
$HelpCode = 1
Assert-Case 2 '--help' -Apply
$HelpCode = 0
$traceInstall = '--help,--install --no-distribution'
$Native = 42
Assert-Case 1 $traceInstall -Apply -Contains '退出码 42'
$Native = 0
Assert-Case 2 $traceInstall -Apply -Contains '仍未满足'
$FeatureAfterInstall = 'EnablePending'
Assert-Case 3010 $traceInstall -Apply -Resources '5,7,1'
$FeatureAfterInstall = $null
foreach ($Feature in 'EnablePending', 'DisablePending') { Assert-Case 3010 -Apply }
$Feature = 'Enabled'
$Native = 3010
Assert-Case 3010 $traceInstall -Apply -Options @{MemoryGB=15} -Resources '5,15,2'
Assert-Case 3010 $traceInstall -Apply -Options @{MemoryGB=15; SwapGB=0} -Resources '5,15,0' -Contains 'Swap：禁用'
$Native = 0
Assert-Case 2 $traceInstall -Apply -Contains '仍未满足'
$Hypervisor = $true
$Firmware = @($false)
$Register = $true
# 启用平台前可能没有 vmcompute，安装成功后必须重新查询，不能沿用首次结果。
$Feature = 'Disabled'
$FeatureAfterInstall = 'Enabled'
$AfterRegistration = @{ StartMode = 'Manual'; State = 'Stopped' }
Assert-Case 0 $traceInstall -Apply -Resources '5,7,1' -Diagnostic ''
$FeatureAfterInstall = $AfterRegistration = $null
$ComputeService = @{ StartMode = 'Auto'; State = 'Running' }
Assert-Case 0 -Apply -Contains '监控程序已运行' -Resources '5,7,1'
Assert-Case 0 '--version' -Contains 'WSL 程序版本：2.6.3.0；内核版本：6.6.87.2-1'
$ConsoleAvailable = $null
Assert-Case 0 '--version' -Contains '仅检测'
$ConsoleAvailable = $true
$Firmware = @($false, $false)
Assert-Case 0 '--version' -Options @{Check=$true} -Contains 'CPU 型号：Test CPU 0、Test CPU 1'
Assert-Case 0 '--version' -Options @{Check=$true} -Contains '物理核心总数：7；逻辑处理器：11'
Assert-Case 0 '--version' -Options @{Check=$true} -Contains '物理内存：15 GiB'
Assert-Case 0 '--version' -Options @{Check=$true} -Contains 'WSL 建议分配：5 个逻辑处理器，内存上限 7 GiB。'
Assert-Case 0 '--version' -Answers @('1','q') -Contains 'WSL 建议分配：5 个逻辑处理器，内存上限 6 GiB。'
$Firmware = @($false)
$VersionBytes = [Text.Encoding]::UTF8.GetBytes("WSL version: 2.5.7.0`nKernel version: 6.6.87.1-microsoft-standard-WSL2")
Assert-Case 0 '--version' -Options @{Check=$true} -Contains 'WSL 程序版本：2.5.7.0；内核版本：6.6.87.1-microsoft-standard-WSL2'
$VersionCode = 1
Assert-Case 0 '--version' -Options @{Check=$true} -Contains '无法获取'
$VersionCode = 0
$VersionError = $true
Assert-Case 0 '--version' -Options @{Check=$true} -Contains '查询失败'
$VersionError = $false
$VersionBytes = [Text.Encoding]::Unicode.GetBytes("Windows version: 10.0.26100`r`nWSLg version: 1.0.70")
Assert-Case 0 '--version' -Options @{Check=$true} -Contains 'WSL 程序版本：无法识别；内核版本：无法识别'
$NoKernel = $true
Assert-Case 2 -Options @{Check=$true} -Contains '版本：未查询'
Assert-Case 2 -Answers @('2','Q') -Contains '服务或内核无法确认'
$NoKernel = $false
Assert-Case 1 -Apply -Options @{Check=$true} -Contains '-Check'
Assert-Case 0 '--version' -Answers @('','q') -WithDashboard -Contains "  1  查看本机环境与 WSL 状态`n"
Assert-Case 0 '--version' -Answers @('x','1','Q') -Contains '请输入 0'
Assert-Case 0 '--version,package,dashboard' -WithDashboard -Answers @('1','','2','Q') -Rounds 2 -Contains '已有 WSL，未修改配置。'
Assert-Case 0 'package,dashboard' -WithDashboard -Answers @('2','Q') -Contains '  2  首次部署：按需安装 WSL，在 Dashboard 手动导入'
Assert-Case 0 '--version' -Answers @('1','Q') -Contains 'WslService 服务状态：已停止'
Assert-Case 2 'package' -Answers @('2','Q') -Contains '放在脚本旁的 files 目录'
Assert-Case 0 'package,dashboard' -WithDashboard -Answers @('2','q') -Contains '已确认 Dashboard 在前台。'
& {
    $listBytes = [Text.Encoding]::Unicode.GetBytes("Other`r`n")
    $listCode = 0
    Assert-Case 2 'package,dashboard,--list --quiet' -WithDashboard -Rounds 2 -NoClientMenu -Answers @('2','','3','q') -Contains '导入后回到这里，按回车返回菜单，选 3 完成绑定并启动'
}
Assert-Case 2 'package,dashboard' -WithDashboard -DashboardPending -Answers @('2','q') -Contains '请用 Alt+Tab 切换。尚未导入'
Assert-Case 1 'package,dashboard' -WithDashboard -DashboardError -Answers @('2','q') -Contains '模拟校验失败'
$MockServiceState = 'Running'
$ComputeCode = 0
$RecheckState = 'Running'
& {
    # 虚拟机平台已启用、监控程序和 WslService 均运行，仍可能缺少主机计算服务。
    $ComputeService = $null
    $summary = '诊断：虚拟化=监控程序已运行；虚拟机平台=已启用；WSL=服务和内核已安装；vmcompute=未找到服务'
    Assert-Case 0 '--version' -Answers @('1','q') -Contains '下一步：请保存工作，重启 Windows 后复查' -Diagnostic $summary
    Assert-Case 2 '--version' -Options @{Check=$true} -Contains 'vmcompute：未找到服务'
    Assert-Case 2 -WithDashboard -Answers @('2','q') -Contains '无需重装 Debian' -Diagnostic $summary
    Assert-Case 2 -Options @{Configure=$true} -Contains 'Windows 系统组件'
    Assert-Case 2 -Apply -Contains '管理员检查并修复虚拟机平台'
    foreach ($Feature in 'EnablePending','DisablePending') {
        Assert-Case 0 '--version' -Answers @('1','q') -Contains '下一步：请保存工作，重启 Windows 后复查。'
        $label = if ($Feature -eq 'EnablePending') { '待重启启用' } else { '待重启禁用' }
        Assert-Case 3010 -WithDashboard -Answers @('2','q') -Contains '手动重启 Windows' -Diagnostic ($summary.Replace('已启用',$label))
    }
    foreach ($Feature in 'Disabled','DisabledWithPayloadRemoved') {
        Assert-Case 0 '--version' -Answers @('1','q') -Contains '在 Windows 可选功能中启用「虚拟机平台」'
        Assert-Case 2 -WithDashboard -Answers @('2','q') -Contains '在 Windows 可选功能中启用「虚拟机平台」'
        $Native = 3010
        Assert-Case 3010 $traceInstall -Apply -Resources '5,7,1'
    }
    $Feature = 'Enabled'
    $ComputeService = @{ StartMode = 'Disabled'; State = 'Running' }
    Assert-Case 2 -WithDashboard -Answers @('2','q') -Contains '启动设置和设备策略' -Diagnostic ($summary.Replace('未找到服务','已禁用'))
    $ComputeService = @{ StartMode = 'Manual'; State = 'Stopped' }
    Assert-Case 0 '--version' -Answers @('1','q') -Diagnostic ($summary.Replace('未找到服务','已停止，未禁用（未测试启动）'))
    Assert-Case 0 '--version' -Options @{Check=$true}
    Assert-Case 0 -Options @{Configure=$true} -Resources '5,7,1'
    Assert-Case 0 -Apply -Resources '5,7,1'
    Assert-Case 0 'compute,package,dashboard' -WithDashboard -Answers @('2','q') -Contains '已复查 vmcompute 正在运行'
    $Feature = 'EnablePending'
    Assert-Case 3010 -WithDashboard -Answers @('2','q')
    $Feature = 'Enabled'
    $NoKernel = $true
    Assert-Case 2 -WithDashboard -Answers @('2','q')
    $NoKernel = $false
    $Hypervisor = $false
    $Firmware = @($true)
    Assert-Case 2 -WithDashboard -Answers @('2','q') -Contains '未确认虚拟机监控程序'
    $Hypervisor = $true
    $RecheckState = 'Stopped'
    Assert-Case 2 'compute' -WithDashboard -Answers @('2','q') -Contains '复查未通过：服务已停止'
    $RecheckState = 'Running'
    $RecheckError = $true
    Assert-Case 2 'compute' -WithDashboard -Answers @('2','q') -Contains '复查未通过：查询失败'
    $RecheckError = $false
    foreach ($ComputeCode in 5,1058,1060,1460,1061,1) {
        Assert-Case 2 'compute' -WithDashboard -Answers @('2','q') -Contains "vmcompute 启动未确认（代码 $ComputeCode）"
    }
    $ComputeCode = 0
    $ComputeError = $true
    Assert-Case 2 -WithDashboard -Answers @('2','q') -Contains "请管理员检查：`n  系统查询权限和 Windows 管理服务（WMI/CIM）状态。" -Diagnostic ($summary.Replace('未找到服务','查询失败或状态无法确认'))
    $StandardUser = $true
    $CheckResult = 20
    Assert-Case 2 'UAC:check' -WithDashboard -Answers @('2','q') -Contains '查询失败'
    $ComputeError = $false
    Assert-Case 0 'UAC:check,UAC:compute,package,dashboard' -WithDashboard -Answers @('2','q') -Contains '启动 vmcompute 需要管理员权限'
    $ComputeCode = 1223
    Assert-Case 2 'UAC:check,UAC:compute' -WithDashboard -Answers @('2','q') -Contains '已取消启动 vmcompute 的 UAC 授权'
    $ComputeService = $null
    Assert-Case 2 'UAC:check' -WithDashboard -Answers @('2','q') -Contains 'vmcompute：未找到服务'
}
Assert-Case 0 'package,dashboard' -WithDashboard -Answers @('2','Q') -Existing -Contains 'WslService 服务状态：运行中'
$MockServiceState = $null
Assert-Case 0 '--version' -Answers @('1','Q') -Contains 'WslService 服务状态：未知'
Assert-Case 0 '--version' -Answers @('1','<EOF>') -Contains '输入已断开'
$StandardUser = $true
$CheckResult = 20
Assert-Case 2 '--version' -Options @{Check=$true} -Contains '完整检测需管理员权限'
Assert-Case 1 -Apply -Contains '自动化模式'
Assert-Case 1 -Options @{Configure=$true} -Contains '自动化模式'
$ConsoleAvailable = $false
Assert-Case 2 '--version' -Contains '虚拟机平台状态未确认'
$ConsoleAvailable = $true
Assert-Case 0 '--version,UAC:check' -Answers @('1','q') -WithDashboard -Contains '虚拟机平台：已启用'
$Hypervisor = $false
Assert-Case 0 '--version,UAC:check' -Answers @('1','q') -WithDashboard -Contains '固件虚拟化未启用'
Assert-Case 2 -Answers @('2','q') -WithDashboard -Contains '固件虚拟化未启用'
$Hypervisor = $true
Assert-Case 0 'UAC:check,package,dashboard' -WithDashboard -Answers @('2','q') -Contains '不要从 Dashboard 启动'
$CancelUac = $true
$VersionBytes = [Text.Encoding]::Unicode.GetBytes("WSL 版本：3.0.3.0`r`n内核版本：6.18.54.1-1")
Assert-Case 2 '--version,UAC:check' -Answers @('1','q') -Contains 'WSL 程序版本：3.0.3.0；内核版本：6.18.54.1-1'
Assert-Case 2 '--version,UAC:check' -Answers @('','q') -Contains '虚拟机平台：未检查（已取消 UAC 授权）' -Diagnostic '诊断：虚拟化=监控程序已运行；虚拟机平台=未检查（已取消 UAC 授权）；WSL=服务和内核已安装；vmcompute=运行中'
Assert-Case 2 'UAC:check' -WithDashboard -Answers @('2','q') -Contains '结论：监控程序已运行，WSL 已安装。虚拟机平台状态未确认'
$CancelUac = $false
$CheckResult = 0
Assert-Case 1 'UAC:check' -Answers @('2','q') -Contains '未返回有效结果'
$CheckResult = 32
Assert-Case 1 'UAC:check' -Answers @('2','q') -Contains '未确认关闭'
$CheckResult = 23
Assert-Case 3010 'UAC:check' -WithDashboard -Answers @('2','q') -Contains '重启 Windows 后重新选 2'
$CheckResult = 21
Assert-Case 2 'UAC:check' -Answers @('2','q') -Contains '虚拟机平台未确认启用'
$Service = $null
Assert-Case 0 'UAC:check' -Answers @('1','q') -Contains '选 2 部署'
Assert-Case 1 'probe,UAC:check,probe' -ProbeCounts @(0,0) -Answers @('2','q') -Contains '无法确认主机逻辑处理器数或物理内存'
Assert-Case 0 'probe,UAC:check,probe' -ProbeCounts @(0,8) -Answers @('2','','q') -Rounds 0 -StopBeforeInstall -Contains '建议分配：4 个逻辑处理器'
Assert-Case 0 'probe,UAC:check' -ProbeCounts @(0,0) -ExistingDirectory -Answers @('2','','q') -Rounds 0 -StopBeforeInstall -Contains '保留已有配置'
Assert-Case 1 'probe,UAC:check' -ProbeCounts @(3,3) -Answers @('2','q') -Contains '无合规分配建议'
$HelpCode = 1
Assert-Case 2 'UAC:check,--help' -Answers @('2','3','q') -Contains '无法确认支持'
$mockPackages = $null
Assert-Case 0 'UAC:check' -Answers @('1','q') -Contains '已查看本机环境'
Assert-Case 0 'UAC:check' -Answers @('2','','0','q') -Rounds 0 -StopBeforeInstall -Contains '离线安装不可用'
Assert-Case 2 'UAC:check,--help' -Answers @('2','1','q') -Contains '无法确认支持'
$mockPackages = $pair
$StableProblem = '文件缺失'
$SecondProblem = 'SHA-256 不符'
Assert-Case 0 'UAC:check' -Answers @('2','','2','0','0') -Rounds 0 -StopBeforeInstall -Contains '不可用：文件缺失'
Assert-Case 0 -Options $previewOptions -Answers @('','2','q') -Contains '不可用：SHA-256 不符'
$StableProblem = $SecondProblem = $null
Assert-Case 0 'UAC:check,UAC:check' -Answers @('2','0','1','q') -StopBeforeInstall -Contains '已查看本机环境'
$HelpCode = 0
Assert-Case 0 'UAC:check,--help' -Answers @('2','3','','','','n','q') -Rounds 0 -StopBeforeInstall -Contains '已取消安装'
$uacTrace = 'UAC:check,--help,UAC:install'
$CancelInstallUac = $true
Assert-Case 2 $uacTrace -WithDashboard -Answers @('2','3','','','','y','q') -Contains '已取消安装，未写入配置'
Assert-Case 2 'UAC:check,UAC:msi1' -Answers @('2','','','','','y','q') -Contains '已取消安装'
$CancelInstallUac = $false
$InstallResult = 21
Assert-Case 2 $uacTrace -Answers @('2','3','','','','y','q') -Contains '前置条件仍未满足'
$InstallResult = 23
Assert-Case 3010 $uacTrace -Answers @('2','3','','','','y','q') -Resources '5,6,1'
$InstallResult = 30
Assert-Case 2 $uacTrace -Answers @('2','3','','','','y','q') -Contains '已取消安装'
$InstallResult = 1
Assert-Case 1 $uacTrace -Answers @('2','3','','','','y','q') -Contains '管理员窗口执行失败'
$InstallResult = 31
Assert-Case 3010 $uacTrace -Answers @('2','3','','','','y','q') -Resources '5,6,1'
Assert-Case 3010 'UAC:check,UAC:msi2' -Answers @('2','2','','','','y','q') -Resources '5,6,1'
$InstallResult = 33
Assert-Case 1 'UAC:check,UAC:msi1' -Answers @('2','','','','','y','q') -Contains '本地 Windows 组件源'
$InstallResult = 34
Assert-Case 1 'UAC:check,UAC:msi2' -Answers @('2','2','','','','y','q') -Contains 'SHA-256 校验失败'
$InstallResult = 40
Assert-Case 1 'UAC:check,UAC:msi2' -Answers @('2','2','','','','y','q') -Contains '无法共享或复制所选离线包'
$InstallResult = 20
$ComputeService = $null
Assert-Case 2 'UAC:check,UAC:msi1' -WithDashboard -Answers @('2','','','','','y','q') -Contains '无需重装 Debian' -Diagnostic '诊断：虚拟化=监控程序已运行；虚拟机平台=已启用；WSL=服务和内核已安装；vmcompute=未找到服务'
$Service = $null
$ComputeService = @{ StartMode = 'Manual'; State = 'Stopped' }
$ComputeCode = 5
Assert-Case 2 'UAC:check,UAC:msi1,UAC:compute' -WithDashboard -Answers @('2','','','','','y','q') -Contains '访问被拒绝'
$Service = $null
$ComputeCode = 0
$RecheckState = 'Stopped'
Assert-Case 2 'UAC:check,UAC:msi1,UAC:compute' -WithDashboard -Answers @('2','','','','','y','q') -Contains '复查未通过'
$Service = $null
$RecheckState = 'Running'
Assert-Case 0 'UAC:check,UAC:msi1,UAC:compute,package,dashboard' -WithDashboard -Answers @('2','','','','','y','q') -Resources '5,6,1'
$ComputeService = @{ StartMode = 'Manual'; State = 'Running' }
$Service = $null
$CheckResult = $InstallResult = 20
Assert-Case 0 "$uacTrace,package,dashboard" -WithDashboard -Answers @('2','3','','','','y','q') -Resources '5,6,1'
$StandardUser = $false
Assert-Case 0 -Answers @('0') -SkipDispatch -Contains '已取消'
Assert-Case 0 -Answers @('Q') -SkipDispatch
Assert-Case 0 -Answers @('6','Q') -SkipDispatch -Contains '请输入 0、1、2、3、4 或 5'
$Service = $null
Assert-Case 0 -Answers @('2','q') -Rounds 0 -StopBeforeInstall
Assert-Case 0 -Answers @('2','','Q') -Rounds 0 -StopBeforeInstall
Assert-Case 0 -Answers @('2','','','','Q') -Rounds 0 -StopBeforeInstall -Contains 'Swap 大小'
Assert-Case 0 -Answers @('2','','','','','','q') -Rounds 0 -StopBeforeInstall -Contains '已取消'
Assert-Case 0 -Answers @('2','1','4','4','','n','q') -Rounds 0 -StopBeforeInstall
Assert-Case 0 -Answers @('2','2','4','4','','x','Q') -Rounds 0 -StopBeforeInstall -Contains '请输入 Y 确认安装；回车或 N 返回菜单，Q 退出向导'
Assert-Case 1 -Answers @('<EOF>') -SkipDispatch -Contains '输入已断开'
Assert-Case 1 -Answers @('2','<error>') -Rounds 0 -StopBeforeInstall -Contains '输入失败'
Assert-Case 1 -Answers @('2','','','','<EOF>') -Rounds 0 -StopBeforeInstall -Contains '输入已断开'
Assert-Case 1 -Answers @('2','','','','','<EOF>') -Rounds 0 -StopBeforeInstall -Contains '输入已断开'
$LocalMsiCode = 30
Assert-Case 2 'msi1' -Answers @('2','','','','','y','q') -Contains '已取消安装'
$LocalMsiCode = 38
Assert-Case 2 'msi1' -Answers @('2','','','','','y','q') -Contains '虚拟机平台已更改，请手动重启'
$LocalMsiCode = 39
Assert-Case 1 'msi1' -Answers @('2','','','','','y','q') -Contains '虚拟机平台已更改，请手动重启'
$LocalMsiCode = 31
Assert-Case 3010 'msi1' -Answers @('2','','','','','y','q') -Resources '5,6,1' -Contains '安装命令退出码=3010，需手动重启 Windows。'
Assert-Case 3010 'msi1' -Answers @('2','','y','q') -DuringSource -Contains '保留已有配置'
$Modules = @(8GB)
Assert-Case 0 -Answers @('2','','','','','n','q') -Rounds 0 -StopBeforeInstall -Contains '不建议启用 WSL'
Assert-Case 3010 'msi1' -Answers @('2','','','','','y','q') -Resources '5,4,1' -LowMemoryWarning $true
Assert-Case 3010 'msi1' -Answers @('2','','y','q') -Existing -Contains '不建议启用 WSL'
& {
    $Logical = 3
    Assert-Case 1 -Answers @('2','q') -Contains '无合规分配建议' -LowMemoryWarning $true
    Assert-Case 3010 'msi1' -Answers @('2','','y','q') -Existing -Contains '保留已有配置'
    $Logical = 4
    $Modules = @(4GB)
    Assert-Case 3010 'msi1' -Answers @('2','','','','0','y','q') -Resources '4,4,0' -Contains '仅新建：4 个逻辑处理器，内存上限 4 GiB，Swap：禁用'
}
$Modules = @(8GB,7GB)
$LocalMsiCode = 0
$Register = $false
Assert-Case 2 'msi1' -Answers @('2','','','','','y','q') -Contains '前置条件仍未满足'
$Register = $true
$Missing = $true
Assert-Case 0 -Answers @('2','1','q') -Rounds 0 -StopBeforeInstall -Contains '缺少系统启动器'
$Missing = $false
$deployTrace = "$traceInstall,package,dashboard"
Assert-Case 0 $deployTrace -WithDashboard -Answers @('2','3','','','','Y','q') -Resources '5,6,1' -Contains '建议分配：5'
$Service = $null
Assert-Case 0 'msi1,package,dashboard' -WithDashboard -Answers @('2','','0','12','4','1.5','16','6','','y','q') -Resources '4,6,1' -Contains '仅新建：4 个逻辑处理器，内存上限 6 GiB'
$Service = $null
Assert-Case 0 'msi2,package,dashboard' -WithDashboard -Answers @('2','2','11','15','','y','q') -Resources '11,15,2'
$Service = $null
Assert-Case 0 'msi1,package,dashboard' -WithDashboard -Answers @('2','','y','q') -Existing -Contains '保留已有配置'
$Service = $null
Assert-Case 0 $deployTrace -WithDashboard -Answers @('2','3','y','q') -Existing -RemoveBeforeConfirm -Contains '不补建'
$Service = $null
Assert-Case 0 $deployTrace -WithDashboard -Answers @('2','3','','','','y','q') -Race -Contains '其他进程'
$Denied = $true
Assert-Case 1 -Answers @('1','Q') -Contains '需要管理员'
Assert-Case 1 -Answers @('1','','0') -Contains '需要管理员'
$Denied = $false
$Feature = 'Disabled'
Assert-Case 2 -Answers @('2','Q')
Assert-Case 0 '--version' -Answers @('1','<EOF>') -Contains '输入已断开'
Assert-Case 1 '--version' -Answers @('1','','4','<EOF>') -Contains 'RESULT 退出码=1；错误：输入已断开'
Assert-Case 0 '--version' -Answers @('1','','4','0','q') -Contains 'RESULT 退出码=0；已退出向导。'
$Service = $null
Assert-Case 0 -Answers @('1','','2','q') -StopBeforeInstall
Assert-Case 0 -Answers @('1','','2','0','q') -StopBeforeInstall -Contains 'RESULT 退出码=0；已退出向导。'
Assert-Case 1 -Answers @('1','','2','','','','<EOF>') -StopBeforeInstall -Contains 'RESULT 退出码=1；错误：输入已断开'
Assert-Case 2 $traceInstall -Answers @('1','','2','3','4','4','','y','Q') -Rounds 2 -Contains '前置条件仍未满足'
$Feature = 'Enabled'
Assert-Case 1 -Options @{Processors=2} -Contains '-Configure 或 -Install'
Assert-Case 1 -Options @{MemoryGB=2} -Contains '-Configure 或 -Install'
Assert-Case 1 -Options @{SwapGB=0} -Contains '-Configure 或 -Install'
Assert-Case 1 -Options @{Check=$true; SwapGB=0} -Contains '-Configure 或 -Install'
foreach ($bad in '', '00', '-1', '+1', ' 0', '1.5', '2GB', "0`n", '2147483648') {
    Assert-Case 1 -Options @{Configure=$true; SwapGB=$bad} -Contains '-SwapGB 必须是 0'
}
Assert-Case 1 -Apply -Options @{Configure=$true} -Contains '不能同时使用'
foreach ($bad in '0', '-1', '1.5', '2GB', '', '999999999999') {
    Assert-Case 1 -Options @{Configure=$true; MemoryGB=$bad} -Contains '正整数'
}
Assert-Case 1 -Options @{Configure=$true; MemoryGB=16} -Contains '不能超过'
Assert-Case 0 -Options @{Configure=$true; Processors=11} -Resources '11,7,1'
Assert-Case 1 -Options @{Configure=$true; Processors=3} -Contains '-Processors 至少为 4'
Assert-Case 1 -Options @{Configure=$true; MemoryGB=3} -Contains '-MemoryGB 至少为 4'
Assert-Case 0 -Options @{Configure=$true; Processors=4; MemoryGB=4; SwapGB=0} -Resources '4,4,0'
Assert-Case 0 -Options @{Configure=$true; SwapGB=2147483647} -Resources '5,7,2147483647'
Assert-Case 0 -Options @{Configure=$true; Processors=2; MemoryGB=2; SwapGB=0} -Existing -Contains '保持不变'
Assert-Case 0 -Options @{Configure=$true} -Race -Contains '其他进程'
$NoModules = $true
Assert-Case 0 -Options @{Configure=$true} -Resources '5,6,1'
$Logical = $Fallback = 0
Assert-Case 0 -Apply -Existing -Contains '保持不变'
Assert-Case 0 -Options @{Configure=$true; Processors=9} -Existing -Contains '保持不变'
if ($IsLinux -and [IO.File].GetMethod('CreateSymbolicLink')) {
    # Windows PowerShell 5.1 无此 API，且创建链接可能要求额外权限。
    $link = [IO.Path]::Combine($fixture, '.wslconfig')
    [void][IO.File]::CreateSymbolicLink($link, 'missing')
    if (!(Test-WslConfigEntry $link)) { throw '未识别断开的链接' }
    [IO.File]::Delete($link)
}
Assert-Case 1 -Options @{Configure=$true} -Contains '无法确认主机'
$Logical = 3
$Fallback = 4GB
Assert-Case 0 '--version' -Options @{Check=$true} -Contains '无合规分配建议'
Assert-Case 1 -Options @{Configure=$true} -Contains '无合规分配建议'
$Logical = 4
$Fallback = 4GB - 1MB
Assert-Case 1 -Apply -Contains '无合规分配建议'
Assert-Case 0 -Options @{Configure=$true} -Existing -Contains '保持不变'
$Fallback = 4GB
Assert-Case 0 -Options @{Configure=$true} -Resources '4,4,1'
$NoKernel = $true
Assert-Case 2 -Apply
$NoKernel = $false
$Service = 'Disabled'
Assert-Case 2 -Apply
$Service = 'Manual'
$Hypervisor = $false
$Firmware = @($true)
Assert-Case 2 -Apply -Contains '未确认虚拟机监控程序'
} finally {
    $env:USERPROFILE = $savedProfile
    [IO.Directory]::Delete($fixture, $true)
}
Write-Host 'OK Prepare-WSL 离线测试通过'
