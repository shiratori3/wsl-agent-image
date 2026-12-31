#requires -Version 5.1

<#
.SYNOPSIS
在内存中演练 Prepare-WSL.ps1 的完整菜单，不安装或启动任何程序。
.EXAMPLE
.\scripts\preview.ps1 -Scenario Imported -Answers '3','3','q'
.EXAMPLE
.\scripts\preview.ps1 -Scenario Multiple -Answers '5','2','y','q'
.EXAMPLE
.\scripts\preview.ps1 -MemoryGiB ask
.EXAMPLE
.\scripts\preview.ps1 -MemoryGiB 16 -Answers '2','','','','','y','q'
.EXAMPLE
.\scripts\preview.ps1 -PracticeUac -Answers '2','','','','','','y','y','','','q'
.PARAMETER Help
仅显示预览帮助，不进入模拟菜单。使用 pwsh -File 时也可传 --help。
.PARAMETER PracticeUac
练习管理员窗口的安装确认和回车关窗。系统授权固定模拟为同意，-Fail Uac 除外。
两个模拟窗口共用 -Answers。答案耗尽会中断演练，不等于按回车或单独关闭管理员窗口。
#>
[CmdletBinding()]
param(
    [ValidateSet('Fresh', 'Ready', 'Imported', 'Multiple', 'LongName', 'Resume', 'CleanupOnly', 'Current',
        'PrefixCollision', 'SlowProbe', 'Init', 'InitResume', 'InitCleanupOnly')]
    [string]$Scenario = 'Fresh',
    [ValidateSet('Uac', 'Restart', 'Vmcompute', 'VmcomputeDisabled', 'VmcomputeUnknown',
        'VmcomputeDenied', 'Dashboard', 'Zed', 'Conflict', 'LongConflict', 'Changed', 'Rollback', 'Cleanup', 'Unsupported',
        'Baseline', 'Dependency', 'Merge', 'Zshrc', 'ZshrcSource', 'Aliases', 'Pending', 'Branch', 'Unknown', 'Failed',
        'Source', 'Repository', 'Missing')]
    [string]$Fail,
    [AllowEmptyCollection()][AllowEmptyString()][string[]]$Answers,
    [string]$MemoryGiB = '32',
    [switch]$PracticeUac,
    [Alias('-help')][switch]$Help
)

if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
if ($Help) {
    Get-Help -Name $PSCommandPath -Full
    exit 0
}
$projectRoot = Split-Path -Parent $PSScriptRoot
$replay = $PSBoundParameters.ContainsKey('Answers')
$hasDefaultInstance = $Scenario -notin 'Fresh','Ready','LongName'
$simulation = @{
    Index = 0
    Installed = $Scenario -ne 'Fresh'
    Imported = $hasDefaultInstance
    ComputeRunning = $hasDefaultInstance -and $Fail -ne 'VmcomputeDenied'
    UpgradeState = @{}
    Pending = $false
    Config = $null
    Server = $false
    Tools = @{}
}
if ($Scenario -eq 'SlowProbe') {
    $simulation.Timer = [pscustomobject]@{ Elapsed = [TimeSpan]::Zero }
    $simulation.Timer | Add-Member ScriptMethod Restart { $this.Elapsed = [TimeSpan]::Zero }
}

# 不点源生产脚本。只取指定的顶层函数，替换其中内联的系统调用后，
# 再校验即将编译的完整文本。更新摘要前须重新审查调用链和所有替换结果。
function Get-PreviewWizard {
    $names = @(
        'Format-WslDetail', 'Test-WslConsole', 'Read-WslLine', 'ConvertTo-WslNumber', 'Read-WslNumber',
        'ConvertFrom-WslPackages', 'Get-WslMsiDefinition', 'Read-WslInstallSource',
        'Wait-WslWindowNotice', 'Invoke-WslSystemOperation', 'ConvertFrom-WslSystemResult', 'Start-WslComputeService',
        'Get-WslVirtualization', 'Get-WslPlatform', 'Show-WslVersions', 'Get-WslResources',
        'Get-WslConfigContext', 'Get-WslConfigPlan', 'Read-WslWizard', 'Read-WslTool', 'Invoke-WslTool',
        'Get-WslClientTarget', 'Invoke-WslClientMenu',
        'Get-WslUpgradeNames', 'Write-WslUpgradeField', 'Show-WslUpgradeZshGuide', 'ConvertFrom-WslUpgradeResult',
        'Show-WslUpgradeSummary', 'Invoke-WslUpgradeMenu',
        'Read-WslInstallPlan', 'Invoke-WslPreparation', 'Invoke-WslRound', 'Start-WslPreparation'
    )
    $source = [IO.File]::ReadAllText([IO.Path]::Combine($projectRoot, 'Prepare-WSL.ps1'))
    $tokens = $errors = $null
    $tree = [Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
    if ($errors.Count) { throw '无法解析 Prepare-WSL.ps1。' }
    $parts = foreach ($node in $tree.EndBlock.Statements) {
        if ($node -isnot [Management.Automation.Language.FunctionDefinitionAst]) { continue }
        if ($node.Name -eq 'Get-WslPackages') {
            if ($node.Extent.Text -notmatch "(?m)^    \`$expectedPackagesHash = '([0-9a-f]{64})'\r?$") {
                throw '无法识别 packages.json 绑定。'
            }
            $simulation.Hash = $Matches[1]
        }
        if ($node.Name -eq 'Open-WslDashboard') {
            # 仅复用面板的显示和切窗预告；不加载文件校验、解压或窗口操作。
            $display = $node.Body.FindAll({
                param($item)
                $item -is [Management.Automation.Language.CommandAst] -and
                    $item.GetCommandName() -in 'Write-Host', 'Wait-WslWindowNotice'
            }, $false)
            if ($display.Count -ne 5) { throw '请复核 Dashboard 预览提示。' }
            'function Show-PreviewDashboard($Package, $exe, [switch]$PrepareOnly) {'
            $display[0].Extent.Text
            'if ($PrepareOnly -and $Fail -eq "Dashboard") { throw "模拟 Dashboard ZIP 校验失败。" }'
            'Set-PreviewTool "Dashboard"'
            $display[1].Extent.Text
            'if ($PrepareOnly) { return $exe }'
            $display[2..3] | ForEach-Object { $_.Extent.Text }
            'if ($Fail -eq "Dashboard") { throw "模拟 Dashboard 窗口启动失败。" }'
            $display[4].Extent.Text
            '}'
        }
        if ($node.Name -eq 'Invoke-WslSystemOperation') {
            # 模拟窗口共用输入源。回放中断交回向导处理，不包装成真实的提权失败。
            $node.Extent.Text.Replace('} catch {', '} catch [IO.EndOfStreamException] { throw } catch {')
        } elseif ($node.Name -in $names) { $node.Extent.Text }
    }
    $code = ($parts -join "`n").Replace("`r`n", "`n")
    $code = $code.Replace('Get-CimInstance ', 'Get-PreviewHardware ')
    $code = $code.Replace('[Environment]::Is64BitOperatingSystem', '$true')
    $code = $code.Replace('Get-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform', 'Get-PreviewFeature')
    $code = $code.Replace('Test-Path -LiteralPath $path -PathType Leaf', 'Test-PreviewLauncher $path')
    $code = $code.Replace('[IO.Path]::Combine($env:USERPROFILE, ''.wslconfig'')', "'C:\Users\Preview\.wslconfig'")
    $code = $code.Replace('$env:USERPROFILE', "'C:\Users\Preview'")
    $code = $code.Replace('[IO.Path]::Combine($root, ''bin'', ''zed.exe'')', '"$root\bin\zed.exe"')
    $code = $code.Replace('[IO.Path]::Combine($root, ''data'')', '"$root\data"')
    $code = $code.Replace('[IO.Path]::Combine($root, ''Start-Zed.cmd'')', '"$root\Start-Zed.cmd"')
    $code = $code.Replace('Start-Sleep -Seconds $delaySeconds', 'Write-Host "  [模拟] 跳过等待。"')
    $code = $code.Replace('!(Test-WslConsole)', '$false')
    $code = $code.Replace('[Diagnostics.Stopwatch]::StartNew()', '$simulation.Timer')
    # 正式向导仅在部署成功并确认面板位于前台时返回 0。沿用原有的确认循环，
    # 回车才模拟用户完成导入；Q、输入中断和所有未成功的轮次都不会导入。
    $exitCheck = 'if ($next -eq ''q'') { break }'
    $code = $code.Replace($exitCheck, $exitCheck + "`n" + '                if ($selection.Install -and $round.Code -eq 0) { Complete-PreviewImport }')
    # ProcessStartInfo 会在访问 EnvironmentVariables 时复制当前进程环境。
    $code = $code.Replace('[Diagnostics.ProcessStartInfo]::new($exe, $arguments)', '@{ FileName = $exe; Arguments = $arguments }')
    $code = $code.Replace('$info.EnvironmentVariables[''PATH''] = [IO.Path]::GetDirectoryName($nativeWsl) + '';'' + $env:PATH', '')
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($code))).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($digest -ne '00E0A4D7D37B84F11BFDDFA043F2A12CB16BECDA6A89E59EAFBA3E04D5A91433') {
        throw "向导函数与已审核版本不符，拒绝执行。请复核模拟边界。SHA-256=$digest"
    }
    return [scriptblock]::Create($code)
}

function Read-WslConsoleInput {
    if (!$replay) { return [Console]::ReadLine() }
    if ($simulation.Index -ge $Answers.Length) { throw [IO.EndOfStreamException]::new('-Answers 已耗尽（EOF）。') }
    $answer = $Answers[$simulation.Index++]
    Write-Host (Format-WslDetail $answer)
    return $answer
}

function Get-WslPackages { return $simulation.Packages }
function Get-WslFilesDirectory { return 'C:\Preview\files' }
function Get-WslMsiProblem { return $null }
function Test-WslAdministrator { return $false }
function Get-WslSystemPath { return 'C:\Windows\System32\wsl.exe' }
function Test-PreviewLauncher($Path) { return $Path -eq (Get-WslSystemPath) }
function Send-WslAttention($Message) { Write-Host "[模拟] $Message" }
function Get-PreviewHardware($Class) {
    switch ($Class) {
        Win32_Processor { return @{ Architecture = 9; Name = '模拟 x64 CPU'; NumberOfCores = 8 } }
        Win32_ComputerSystem { return @{ NumberOfLogicalProcessors = 16; TotalPhysicalMemory = $simulation.MemoryBytes; HypervisorPresent = $true } }
        Win32_PhysicalMemory { return @{ Capacity = $simulation.MemoryBytes } }
        default { throw "不支持的模拟硬件：$Class" }
    }
}

function Get-WslRuntime($Path, [switch]$AllowOffline) {
    if ($simulation.Installed) {
        Write-Host '  WslService 服务状态：运行中'
        return '服务和内核已安装'
    }
    Write-Host '  WSL：未检测到现代 WSL'
    return '未检测到现代 WSL'
}

function Invoke-WslCommand($Path, $Arguments) {
    $text = switch ($Arguments) {
        '--help' { "--install`n--no-distribution" }
        '--version' { "WSL version: $($simulation.Version).0`nKernel version: 6.6.87.2" }
        '--list --quiet' {
            if ($Scenario -eq 'Multiple') { "debian13-agent`n开发 副本" }
            elseif ($Scenario -eq 'LongName') { '开发副本-' + ('项目测试环境-' * 7) + '终点' }
            elseif ($simulation.Imported) { 'debian13-agent' } else { '' }
        }
        default { throw "不支持的模拟 WSL 命令：$Arguments" }
    }
    return @{ Code = 0; Text = $text }
}

function Get-WslUpgradeIdentity($Name) { return $Name }
function Get-WslUpgradePayload { return @{ Simulated = $true } }
function Invoke-WslUpgradeProcess($Path, $Name, $Payload, $Token) {
    if (!$Payload.Simulated) { throw '必须使用模拟附件。' }
    if (!$Token) {
        if ($Fail -in 'Baseline','Pending','Branch','Source','Repository') { return @{ Code = 2; Text = "UPGRADE:$($Fail.ToUpperInvariant())" } }
        if ($Fail -eq 'Missing') { return @{ Code = 2; Text = 'UPGRADE:MISSING:home/agent/.local/share/chezmoi/dot_zshrc' } }
        if ($Fail -eq 'Dependency') { return @{ Code = 2; Text = 'UPGRADE:DEPENDENCY:usr/local/lib/debian13-agent/optional.py' } }
        if ($Fail -eq 'Merge') { return @{ Code = 2; Text = 'UPGRADE:MERGE:home/agent/.config/just/justfile' } }
        if ($Fail -eq 'Zshrc') { return @{ Code = 2; Text = 'UPGRADE:MERGE:home/agent/.zshrc' } }
        if ($Fail -eq 'ZshrcSource') { return @{ Code = 2; Text = 'UPGRADE:MERGE:home/agent/.local/share/chezmoi/dot_zshrc' } }
        if ($Fail -eq 'Aliases') { return @{ Code = 2; Text = 'UPGRADE:MERGE:home/agent/.config/zsh/50.aliases.sh' } }
        if ($Fail -eq 'Unsupported') { return @{ Code = 2; Text = 'UPGRADE:UNSUPPORTED' } }
        if ($Fail -eq 'Conflict') { return @{ Code = 2; Text = 'UPGRADE:CONFLICT:home/agent/.config/just/justfile' } }
        if ($Fail -eq 'LongConflict') {
            return @{ Code = 2; Text = 'UPGRADE:CONFLICT:home/agent/.local/share/pnpm/debian13-agent-apps/paseo/node_modules/@opencode/client/dist/promise/service.js' }
        }
        $old = '0123456789abcdef0123456789abcdef01234567'
        $new = 'fedcba9876543210fedcba9876543210fedcba98'
        if ($Scenario -eq 'PrefixCollision') { $new = '0123456789ab6789abcdef0123456789abcdef01' }
        if ($Scenario -eq 'SlowProbe') { $simulation.Timer.Elapsed = [TimeSpan]::FromSeconds(30) }
        $state = $simulation.UpgradeState[$Name]
        if ($state -eq 'Current' -or $Scenario -eq 'Current') {
            return @{ Code = 0; Text = "UPGRADE:CURRENT:${new}:${new}:0:3:0" }
        }
        # 正式续升沿用待决记录的模板版本和统计，只重算剩余待写数。
        $plan = if ($Scenario -eq 'CleanupOnly') { "0:${new}:${new}:0:3:1" }
                elseif ($state -eq 'PendingCleanup' -or $Scenario -eq 'InitCleanupOnly') { "0:${old}:${new}:2:1:1" }
                elseif ($Scenario -in 'Resume','InitResume') { "6:${old}:${new}:2:1:1" }
                elseif ($Scenario -eq 'Init') { "56:${old}:${new}:2:1:0" }
                else { "54:${old}:${new}:2:1:0" }
        if ($Scenario -in 'Init','InitResume','InitCleanupOnly') { $plan += ':INIT' }
        return @{ Code = 0; Text = "UPGRADE:PLAN:$('a' * 64):$plan" }
    }
    if ($Fail -eq 'Changed') { return @{ Code = 2; Text = 'UPGRADE:CHANGED' } }
    if ($Fail -eq 'Unknown') { return @{ Code = 0; Text = '模拟非协议输出，不应回显' } }
    if ($Fail -eq 'Failed') { return @{ Code = 1; Text = 'UPGRADE:FAILED' } }
    if ($Fail -eq 'Rollback') { return @{ Code = 1; Text = 'UPGRADE:ROLLBACK_FAILED' } }
    if ($Fail -eq 'Cleanup') {
        # 模拟验证通过、移除待决记录前失败；再次清理失败仍保留同一实例的记录。
        $simulation.UpgradeState[$Name] = 'PendingCleanup'
        return @{ Code = 1; Text = 'UPGRADE:CLEANUP_FAILED' }
    }
    $simulation.UpgradeState[$Name] = 'Current'
    return @{ Code = 0; Text = 'UPGRADE:UPDATED' }
}

function Get-PreviewFeature { throw '模拟查询必须通过模拟 UAC。' }
function Get-WslComputeService {
    # 首次启用虚拟机平台前，主机计算服务可能还不存在。
    if (!$simulation.Installed -or $Fail -eq 'Vmcompute') { return 'Missing' }
    if ($Fail -eq 'VmcomputeDisabled') { return 'Disabled' }
    if ($Fail -eq 'VmcomputeUnknown') { return 'Unknown' }
    if (!$simulation.ComputeRunning) { return 'Stopped' }
    return 'Running'
}
function New-WslSystemLaunch { throw '模拟入口不应调用管理员直连分支。' }
function Invoke-WslLocalMsi { throw '模拟安装必须通过模拟 UAC。' }
function Invoke-WslPreview { throw '本入口只演练完整菜单。' }
function Read-PreviewAdmin([string]$Prompt, [string]$Automatic) {
    if ($PracticeUac) { return Read-WslLine "[模拟] $Prompt" }
    $key = if ($Automatic) { $Automatic } else { '回车' }
    Write-Host "[模拟] $Prompt（自动：$key）"
    return $Automatic
}
function Start-WslSystemProcess([switch]$Install, [string]$Offline, [switch]$StartCompute) {
    if ($Fail -eq 'Uac') { throw [ComponentModel.Win32Exception]::new(1223) }
    Write-Host '[模拟] 已同意 UAC，进入管理员窗口。'
    if ($StartCompute) {
        if ((Get-WslComputeService) -ne 'Stopped' -or $simulation.Pending) { throw '模拟启动前提不符。' }
        $code = if ($Fail -eq 'VmcomputeDenied') { 5 } else { 0 }
        $simulation.ComputeRunning = $code -eq 0
        Write-Host "[模拟] 启动 vmcompute，返回码：$code"
    } else {
        $code = if ($simulation.Pending) { 23 } elseif ($simulation.Installed) { 20 } else { 21 }
        if ($Install) {
            if ($Offline) {
                $spec = Get-WslMsiDefinition $Offline
                Write-Host "[模拟] $($spec.Label)（$($spec.Name)）"
                $prompt = '确认离线安装？[y/N]'
            } else {
                Write-Host '[模拟] 联网安装 WSL，不安装发行版，不自动重启。'
                $prompt = '确认安装？[y/N]'
            }
            $answer = Read-PreviewAdmin $prompt 'Y'
            if ($answer -notmatch '\Ay\z') { $code = 30 }
            else {
                if ($Offline) { $simulation.Version = $spec.Name.Split('.')[1..3] -join '.' }
                $simulation.Installed = $true
                $simulation.Pending = $Fail -eq 'Restart'
                $code = if ($simulation.Pending) { 31 } else { 20 }
            }
        }
        $label = switch ($code) {
            20 { '虚拟机平台：已启用' }
            21 { '虚拟机平台：未启用' }
            23 { '虚拟机平台：待重启启用' }
            30 { '安装已取消。' }
            31 { '安装后需要手动重启。' }
        }
        Write-Host "[模拟] $label"
    }
    do { $line = Read-PreviewAdmin '按回车关闭管理员窗口，返回原向导' '' } until ($line.Length -eq 0)
    return $code
}

function Test-WslConfigEntry($Path) { return $null -ne $simulation.Config }
function New-WslConfig($Plan) {
    if (!$Plan -or $Plan.Keep) { return }
    Write-Host "START [模拟] 创建 $($Plan.Path)"
    $simulation.Config = $Plan.Text
    Write-Host ($simulation.Config.TrimEnd("`r","`n").Replace("`r`n","`n"))
    Write-Host 'OK [模拟] 仅在内存中创建 .wslconfig，未写入文件。'
}

function Set-PreviewTool([string]$Name) {
    if ($simulation.Tools[$Name]) { Write-Host "[模拟] 复用 $Name" }
    else {
        Write-Host "[模拟] 解压 $Name"
        $simulation.Tools[$Name] = $true
    }
}
function Get-WslDashboardPackage([switch]$PrepareOnly) {
    $version = (Get-WslPackages).Dashboard.version
    $package = @{ Version = $version; Zip = "C:\Preview\files\WSLDashboard.$version.Portable.x64.zip" }
    if (!$PrepareOnly) { $package.Image = 'C:\Preview\files\debian13-agent.tar.gz' }
    return $package
}
function Open-WslDashboard($Package, [switch]$PrepareOnly, [hashtable]$Workspace) {
    $version = $Package.Version
    $exe = "C:\Preview\Dashboard-$version\WSLDashboard.$version.Portable.x64.exe"
    if ($PrepareOnly) { return Show-PreviewDashboard $Package $exe -PrepareOnly }
    Show-PreviewDashboard $Package $exe
    if ($simulation.Imported) {
        Write-Host '[模拟] 已有 debian13-agent，保留原实例，不重复导入。'
    } else {
        Write-Host '[模拟] 回车将模拟在 Dashboard 中手动导入；Q 退出，不导入。'
    }
}

function Complete-PreviewImport {
    if ($simulation.Imported) { return }
    $simulation.Imported = $true
    Write-Host '[模拟] 已手动导入 debian13-agent，仅在本次预览中有效。选 3 可选择打开方式。'
}

function Get-WslTerminalPath { return 'C:\Preview\wt.exe' }
function Get-WslNativeClientPath($Path) { return $Path }
function Invoke-WslWindowsBinding($Path) {
    if ($simulation.Bound) { Write-Host '[模拟] 复查五个 Windows 互操作入口。' }
    else {
        Write-Host '[模拟] 首次绑定五个 Windows 互操作入口。'
        $simulation.Bound = $true
    }
}
function Get-WslZedLocation {
    $folder = [IO.Path]::GetFileNameWithoutExtension((Get-WslPackages).Zed.portable.fileName)
    return "C:\Preview\$folder"
}
function Get-WslPortableZed($Locks, [hashtable]$Workspace, [switch]$PrepareOnly) {
    if ($Fail -eq 'Zed') { throw '模拟便携 Zed 校验失败。' }
    Set-PreviewTool 'Zed'
    return Get-WslZedLocation
}
function Show-WslManualInstaller { Write-Host '  [模拟] 可手动安装 Zed，也可选择 PowerShell。' }
function Install-WslZedServer {
    if ($simulation.Server) { return 'Ready' }
    $simulation.Server = $true
    return 'Installed'
}
function Start-WslClientProcess($Info) {
    Write-Host "[模拟] $($Info.FileName) $($Info.Arguments)"
    $client = [pscustomobject]@{ ExitCode = 0 }
    $client | Add-Member ScriptMethod WaitForExit { if ($args.Count) { return $false } }
    $client | Add-Member ScriptMethod Dispose {}
    return $client
}

. (Get-PreviewWizard)
if ($MemoryGiB -ne 'ask') {
    $capacity = ConvertTo-WslNumber $MemoryGiB
    if (!$capacity) {
        Write-Host '-MemoryGiB 请指定 1 到 2147483647 之间的正整数（例如 16）或 ask。'
        Write-Host 'RESULT 退出码=1；模拟内存无效。临时工作区：未创建。'
        exit 1
    }
}
if (!$replay -and !(Test-WslConsole)) {
    throw '预览需要可交互的控制台；重定向或 -NonInteractive 时请显式提供 -Answers。'
}
$bytes = [IO.File]::ReadAllBytes([IO.Path]::Combine($projectRoot, 'files', 'packages.json'))
$simulation.Packages = ConvertFrom-WslPackages $bytes $simulation.Hash
$simulation.Version = $simulation.Packages.Wsl[0].Name.Split('.')[1..3] -join '.'
Write-Host "【本机模拟】场景：$Scenario。不修改系统、不写文件、不启动程序。"
if ($PracticeUac) { Write-Host '管理员窗口演练：请按提示确认安装、回车关窗，不会真正提权。' }
else { Write-Host '模拟管理员窗口自动应答。加 -PracticeUac 可练习确认和关窗。' }
if ($MemoryGiB -eq 'ask') {
    $wizardActivity = $null
    try {
        $capacity = Read-WslNumber '模拟物理内存（GiB）' ([int]::MaxValue) 32
    } catch [IO.EndOfStreamException] {
        Write-Host "RESULT 退出码=1；预览中断：$(Format-WslDetail $_.Exception.Message) 临时工作区：未创建。"
        exit 1
    }
    if (!$capacity) {
        Write-Host 'RESULT 退出码=0；已取消预览。临时工作区：未创建。'
        exit 0
    }
} elseif (!$PSBoundParameters.ContainsKey('MemoryGiB')) {
    Write-Host '模拟主机内存：加 -MemoryGiB ask 交互选择，或用 -MemoryGiB 16 指定。'
}
$simulation.MemoryBytes = [long]$capacity * 1GB
Write-Host "模拟物理内存：$capacity GiB"
if ($Fail) { Write-Host "模拟故障：$Fail" }
exit (Start-WslPreparation)
