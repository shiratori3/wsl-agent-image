#requires -Version 5.1
<#
用显式答案回放开发预览。仅运行 PowerShell，不需要 Windows、WSL 或安装附件。
#>
$ErrorActionPreference = 'Stop'
$project = Split-Path $PSScriptRoot
$preview = Join-Path $project 'scripts/preview.ps1'
$packages = ConvertFrom-Json ([IO.File]::ReadAllText((Join-Path $project 'files/packages.json')))
$online = [string]($packages.wsl.Count + 1)
$defaultVersion = ($packages.wsl | Where-Object { $_.default }).version

# 即使向导捕获了异常，也要让误用宿主命令的测试失败。
$unexpected = [Collections.Generic.List[string]]::new()
function Stop-Unexpected([string]$Name) {
    $unexpected.Add($Name)
    throw "预览不应调用 $Name"
}
function Start-Process { Stop-Unexpected 'Start-Process' }
function Start-Sleep { Stop-Unexpected 'Start-Sleep' }
function Get-CimInstance { Stop-Unexpected 'Get-CimInstance' }
function Get-Service { Stop-Unexpected 'Get-Service' }
function Start-Service { Stop-Unexpected 'Start-Service' }
function Get-WindowsOptionalFeature { Stop-Unexpected 'Get-WindowsOptionalFeature' }
function Invoke-WebRequest { Stop-Unexpected 'Invoke-WebRequest' }
function Add-Type { Stop-Unexpected 'Add-Type' }
function wsl.exe { Stop-Unexpected 'wsl.exe' }
function msiexec.exe { Stop-Unexpected 'msiexec.exe' }
function wt.exe { Stop-Unexpected 'wt.exe' }
function Read-Host { Stop-Unexpected 'Read-Host' }

$synopsis = '在内存中演练'
if ((Get-Help -Name $preview).Synopsis -notlike "*$synopsis*") { throw '预览脚本缺少帮助摘要' }
$shortHelp = & $preview -Help -MemoryGiB ask 6>&1 | Out-String
if ($LASTEXITCODE -ne 0 -or $shortHelp -notlike "*$synopsis*") { throw '-Help 未显示预览帮助' }
# PowerShell 的 & 会把裸 --help 当作位置参数；按 pwsh -File 的绑定方式传入别名。
$helpAlias = @{ '-help' = $true }
$longHelp = & $preview @helpAlias -MemoryGiB ask 6>&1 | Out-String
if ($LASTEXITCODE -ne 0 -or $longHelp -ne $shortHelp) { throw '--help 与 -Help 输出不一致' }

function Assert-Preview {
    param(
        [string[]]$Answers, [string[]]$Expected, [int]$Code = 0,
        [string]$Scenario, [string]$Fail, [string[]]$Absent = @(), [string]$MemoryGiB, [switch]$PracticeUac
    )
    $options = @{ Answers = $Answers }
    if ($PracticeUac) { $options.PracticeUac = $true }
    if ($Scenario) { $options.Scenario = $Scenario }
    if ($Fail) { $options.Fail = $Fail }
    if ($PSBoundParameters.ContainsKey('MemoryGiB')) { $options.MemoryGiB = $MemoryGiB }
    $before = $env:USERPROFILE
    $lines = @(& $preview @options 6>&1)
    $actual = $LASTEXITCODE
    $text = $lines -join "`n"
    if ($Answers.Count -and $Answers[0] -eq '5') {
        # 这些回放只含 ASCII 和全角中文，按终端列宽核对每一行。
        $rows = $text -split "`n"
        $start = 0
        $page = -1
        for ($i = 0; $i -lt $rows.Count; $i++) {
            $line = $rows[$i]
            if (($line -replace '[^\x00-\x7f]', 'xx').Length -gt 80) { throw "升级预览超过 80 列：$line" }
            if ($line -eq 'OK 只读检查完成。') { $page = $i }
            if ($line -notmatch '^确认(升级此实例|仅清理待决事务)？') { continue }
            if ($page -ge 0) {
                # 从检查完成到首次确认，计入首尾两行。长名、双完整版本及模拟提醒另留空间。
                $limit = if ($Scenario -in 'LongName','PrefixCollision','SlowProbe') { 18 } else { 16 }
                if ($i - $page + 1 -gt $limit) { throw "首次确认页超过 $limit 行：$text" }
                $page = -1
            }
            # 在拼回长字段前按物理行截取末屏；每次重问必须重新给出完整摘要。
            $first = [Math]::Max($start, $i - 23)
            $screen = ($rows[$first..$i] -join "`n").Replace("`n    | ", '')
            $start = $i + 1
            $beforePrompt = ($rows[0..$i] -join "`n").Replace("`n    | ", '')
            $target = [regex]::Matches($beforePrompt, 'START 只读检查：([^\n]+)')[-1].Groups[1].Value
            $visible = @("目标实例：$target",'中断续升：','三方合并','仅用户修改的文件保留','备份实例','y/N，回车取消')
            if ($Scenario -eq 'PrefixCollision') {
                $visible += @('原模板版本：  0123456789abcdef0123456789abcdef01234567','目标模板版本：0123456789ab6789abcdef0123456789abcdef01')
            } elseif ($Scenario -eq 'CleanupOnly') { $visible += '模板版本：fedcba987654 → fedcba987654' }
            else { $visible += '模板版本：0123456789ab → fedcba987654' }
            if ($line.StartsWith('确认仅清理待决事务')) {
                $visible += @('中断续升：是','实际待写 0 个文件','只核验并清理')
                if ($Scenario -eq 'CleanupOnly') { $visible += '三方合并 0 个文件，仅用户修改的文件保留 3 个' }
                else { $visible += '三方合并 2 个文件，仅用户修改的文件保留 1 个' }
            }
            else {
                $count = if ($Scenario -in 'Resume','InitResume') { 6 } elseif ($Scenario -eq 'Init') { 56 } else { 54 }
                $visible += @("实际待写 $count 个文件",'13 个专属系统组件','直接覆盖','自改内容会丢失')
                if ($Scenario -in 'Init','InitResume') {
                    $visible += @('本次将离线建立本地配置历史','stable 基于可信旧版官方模板','latest 对照官方新版','不提交个人内容')
                    if ($Scenario -eq 'InitResume') { $visible += '续升时若已建立，则只复核' }
                }
            }
            foreach ($field in $visible) {
                if (!$screen.Contains($field)) { throw "80×24 确认末屏缺少「$field」：$screen" }
            }
        }
        # 去掉续行标识后，长字段必须仍与原始名称或路径完全一致。
        $text = $text.Replace("`n    | ", '')
    }
    if ($text.Contains("`r")) { throw '模拟输出含回车符，可能在终端产生重复空行。' }
    if ($unexpected.Count -or $before -cne $env:USERPROFILE) {
        throw "未隔离宿主：$unexpected；请检查 USERPROFILE 是否已恢复。"
    }
    if ($actual -ne $Code -or [regex]::Matches($text, 'RESULT 退出码=').Count -ne 1 -or
        !$text.Contains("RESULT 退出码=$Code；") -or $text.Contains("RESULT 退出码=$Code； 临时工作区")) {
        throw "预期退出码 $Code，实际 $actual，或最终结果数量不符：$text"
    }
    $start = 0
    foreach ($part in $Expected) {
        $index = $text.IndexOf($part, $start, [StringComparison]::Ordinal)
        if ($index -lt 0) { throw "未按顺序找到「$part」：$text" }
        $start = $index + $part.Length
    }
    foreach ($part in $Absent) {
        if ($text.Contains($part)) { throw "意外显示「$part」：$text" }
    }
}

# 只有 ask 会在主菜单前消费答案。查看、资源输入、确认摘要和模拟文件均使用正式建议。
Assert-Preview -Answers @('0') -Expected @('-MemoryGiB ask','-MemoryGiB 16','模拟物理内存：32 GiB','部署向导')
Assert-Preview -Answers @('1','q') -Expected @(
    "诊断：虚拟化=监控程序已运行；虚拟机平台=未启用`n      WSL=未检测到现代 WSL；vmcompute=未找到服务",
    'RESULT 退出码=0；临时工作区：未创建。'
)
Assert-Preview -MemoryGiB 3 -Answers @('1','','2','q') -Code 1 -Expected @(
    '不建议启用 WSL','无合规分配建议','下一步：主机资源不足以新建配置','部署前检查','已同意 UAC','虚拟机平台：未启用',
    '检查配置','无合规分配建议'
) -Absent @('选 2 部署','选择 WSL 安装来源','WSL 建议分配','逻辑处理器数量','Swap 大小','确认执行','安装后复查','[wsl2]','EOF')
Assert-Preview -MemoryGiB 8 -Answers @('1','q') -Expected @('下一步：物理内存较少，建议暂缓部署') -Absent @('检查配置','选 2 部署')
Assert-Preview -MemoryGiB 3 -Scenario Ready -Answers @('2','q') -Expected @('已有 WSL，未修改配置') -Absent @('检查配置','选择 WSL 安装来源')
Assert-Preview -MemoryGiB 3 -Scenario Ready -Fail Vmcompute -Answers @('1','q') -Expected @(
    '无合规分配建议','下一步：请保存工作，重启 Windows 后复查'
) -Absent @('检查配置','下一步：主机资源不足')
Assert-Preview -MemoryGiB 3 -Fail Uac -Answers @('2','q') -Code 2 -Expected @('已取消 UAC 授权') -Absent @('检查配置','选择 WSL 安装来源')
foreach ($pair in @(@(4,4,1),@(8,4,1),@(9,4,1),@(11,5,1),@(15,6,1),@(16,6,1),@(17,8,1),
    @(18,9,2),@(24,12,2),@(32,16,2),@(34,17,3),@(48,24,3),@(50,25,4),@(64,32,4),@(128,64,4))) {
    $size, $limit, $swap = $pair
    $expected = @("模拟物理内存：$size GiB",'查看本机环境')
    $absent = @('模拟物理内存（GiB','EOF')
    if ($size -le 8) { $expected += '不建议启用 WSL' }
    else { $absent += '不建议启用 WSL' }
    $expected += @("物理内存：$size GiB","内存上限 $limit GiB",'部署前检查')
    if ($size -le 8) { $expected += @('不建议启用 WSL','建议按 Q 退出') }
    elseif ($size -le 16) { $expected += "建议用 $limit GiB，给 Windows 和浏览器留些内存" }
    else { $expected += '建议用主机内存的一半' }
    $expected += @('WSL 按需使用',"内存上限（GiB） [4 到 $size，回车用 $limit，Q 退出]",
        'Swap 大小（GiB）',"回车用 $swap，Q 退出",
        "仅新建：8 个逻辑处理器，内存上限 $limit GiB，Swap：$swap GiB",'确认执行',"memory=${limit}GB","swap=${swap}GB")
    Assert-Preview -MemoryGiB $size -Answers @('1','','2','','','','','y','q') -Expected $expected -Absent $absent
}
$prompt = '模拟物理内存（GiB'
Assert-Preview -MemoryGiB ask -Answers @('','1','q') -Expected @(
    $prompt,'回车用 32，Q 退出','模拟物理内存：32 GiB','部署向导','内存上限 16 GiB'
)
Assert-Preview -MemoryGiB ask -Answers @('0','x','16','2','','','','','','q') -Expected @(
    $prompt,'之间的正整数',$prompt,'之间的正整数',$prompt,'模拟物理内存：16 GiB','回车用 6','确认执行','已取消安装'
) -Absent @('[wsl2]')
Assert-Preview -MemoryGiB ask -Answers @('Q') -Expected @($prompt,'已取消预览') -Absent @('部署向导','EOF')
Assert-Preview -MemoryGiB ask -Answers @() -Code 1 -Expected @($prompt,'-Answers 已耗尽（EOF）') -Absent @('部署向导')
foreach ($bad in '', '0', '-1', '1.5', '16GB', '2147483648', 'Q') {
    Assert-Preview -MemoryGiB $bad -Answers @() -Code 1 -Expected @('-MemoryGiB','正整数','ask') -Absent @($prompt,'部署向导','EOF')
}

# 查看、返回、重新选择、改正输入错误、确认安装，再回到主菜单验证内存状态。
Assert-Preview -Answers @('9','','','2','999','','3','4','3','8','-1','6','y','','3','3','','2','','3','1','q') -Expected @(
    '部署向导','部署 WSL 工具','请输入 0、1、2、3、4 或 5','查看本机环境','CPU 型号','内存上限 16 GiB','未检测到现代 WSL',
    '已查看本机环境与 WSL 状态','按回车返回菜单','部署向导','选择 WSL 安装来源',
    "离线安装 WSL $defaultVersion",'之间的编号','逻辑处理器数量','之间的正整数',
    '内存上限（GiB） [4 到 32，回车用 16，Q 退出]','之间的正整数','虚拟机交换文件','当前 Windows 用户的所有 WSL 2 发行版共用',
    'Swap 大小（GiB）','回车用 1','请输入 0 禁用','Swap 大小（GiB）','会占用更多磁盘空间','频繁交换可能拖慢系统',
    '仅新建：4 个逻辑处理器，内存上限 8 GiB，Swap：6 GiB',
    '确认执行','自动使用已选的离线包','安装后复查','[模拟] 启动 vmcompute','[wsl2]','processors=4','memory=8GB','swap=6GB','START 校验 Dashboard 便携包',
    '添加实例 → 本地 RootFS','D:\WSL\debian13-agent','不要选安装包所在的 files 目录','已确认 Dashboard 窗口在前台','将模拟在 Dashboard 中手动导入',
    'WSL 安装完成','按回车返回菜单，或输入 Q 退出','已手动导入 debian13-agent','部署向导',
    '请选择打开方式','已请求 Winc','保留原实例','已有 WSL，未修改配置','已退出 Debian 终端（退出码=0）。'
) -Absent @('未找到 debian13-agent','-Scenario Imported','重新选择 files','2147483647','应用组')
Assert-Preview -Answers @('2','','','','2147483648','4','y','q') -Expected @(
    'Swap 大小（GiB）','请输入 0 禁用','Swap 大小（GiB）','swap=4GB'
) -Absent @('2147483647','超过建议值','频繁交换','EOF')
Assert-Preview -Answers @('2','','','','5','y','q') -Expected @(
    '超过建议值的两倍','频繁交换可能拖慢系统','确认执行','swap=5GB'
) -Absent @('EOF')
if ($packages.wsl.Count -gt 1) {
    $otherVersion = @($packages.wsl | Where-Object { !$_.default })[0].version
    Assert-Preview -Answers @('2','2','','','','y','q') -Expected @(
        "已选择：离线安装 WSL $otherVersion","安装包：files/wsl.$otherVersion.0.x64.msi",
        '确认执行','自动使用已选的离线包','安装后复查','WSL 安装完成'
    ) -Absent @('重新选择 files',"安装包：files/wsl.$defaultVersion.0.x64.msi")
}
Assert-Preview -Answers @('2',$online,'','','','y','q') -Expected @(
    '已选择：微软联网安装','已确认安装选项','将联网安装 WSL','确认执行','WSL 安装完成'
) -Absent @('已手动导入')
Assert-Preview -Answers @('2','0','2','','','','','','q') -Expected @(
    '选择 WSL 安装来源','部署向导','确认执行','已取消安装'
) -Absent @('安装后复查','添加实例 → 本地 RootFS')
Assert-Preview -Answers @('2','','4') -Code 1 -Expected @('-Answers 已耗尽（EOF）') -Absent @('确认执行','安装后复查')
Assert-Preview -Answers @('2','','','','0','y','q') -Expected @('Swap：禁用','确认执行','swap=0GB')
Assert-Preview -Answers @('2','','','','q') -Expected @('Swap 大小','已取消安装') -Absent @('确认执行','安装后复查','[wsl2]','EOF')
Assert-Preview -Answers @('2','','','') -Code 1 -Expected @('Swap 大小','-Answers 已耗尽（EOF）') -Absent @('确认执行','安装后复查','[wsl2]')
Assert-Preview -Answers @('1','','2','','','') -Code 1 -Expected @(
    '已查看本机环境与 WSL 状态','部署前检查','Swap 大小','RESULT 退出码=1；错误：-Answers 已耗尽（EOF）'
) -Absent @('确认执行','安装后复查','[wsl2]','已取消安装')
Assert-Preview -Answers @('3','','2','','','') -Code 2 -Expected @('未安装现代 WSL','Swap 大小','-Answers 已耗尽（EOF）','RESULT 退出码=2')
Assert-Preview -Answers @('1','','2','','','','q') -Expected @('Swap 大小','RESULT 退出码=0；已取消安装')
# 等待完成确认时保留结果；收到下一轮菜单选择后，输入中断不再沿用成功码。
Assert-Preview -Answers @('1') -Expected @('按回车返回菜单','保留上次操作结果','-Answers 已耗尽（EOF）','RESULT 退出码=0')
foreach ($choice in '3','4') {
    Assert-Preview -Scenario Imported -Answers @('1','',$choice) -Code 1 -Expected @(
        '已查看本机环境','0 或回车返回主菜单','RESULT 退出码=1；错误：-Answers 已耗尽（EOF）'
    ) -Absent @('保留上次操作结果','[模拟] 首次绑定','[模拟] 解压')
}
foreach ($choice in '2','4') {
    Assert-Preview -Answers @('1','',$choice,'0','q') -Expected @(
        '已查看本机环境','返回主菜单','部署向导','RESULT 退出码=0；已退出向导。'
    ) -Absent @('RESULT 退出码=0；已查看','EOF')
}
Assert-Preview -Answers @('3','','4') -Code 2 -Expected @('未安装现代 WSL','-Answers 已耗尽（EOF）','RESULT 退出码=2；保留上次退出码。')
Assert-Preview -Answers @('3','','4','0','q') -Code 2 -Expected @('未安装现代 WSL','返回主菜单','RESULT 退出码=2；保留上次退出码。')
Assert-Preview -Fail Restart -Answers @('2','','','','','y','','4') -Code 3010 -Expected @(
    '手动重启 Windows','-Answers 已耗尽（EOF）','RESULT 退出码=3010；保留上次退出码，请手动重启 Windows。'
)
foreach ($answer in '', 'N') {
    Assert-Preview -Answers @('1','','2','','','','',$answer,'q') -Expected @(
        '已查看本机环境','确认执行？[Y 安装，回车或 N 取消并返回菜单，Q 退出向导]','已取消安装','部署向导','RESULT 退出码=0；已退出向导'
    ) -Absent @('RESULT 退出码=0；已查看','[wsl2]','安装后复查','EOF')
}
Assert-Preview -Answers @('1','','2','','','','','Q') -Expected @('确认执行','RESULT 退出码=0；已取消安装') -Absent @('EOF','安装后复查')
foreach ($answer in '', 'N', 'Q') {
    $answers = @('3','','2','','','','',$answer)
    if ($answer -ne 'Q') { $answers += 'q' }
    Assert-Preview -Answers $answers -Code 2 -Expected @(
        '未安装现代 WSL','已取消安装','RESULT 退出码=2；保留上次退出码。临时工作区：未创建。'
    ) -Absent @('EOF','安装后复查')
}

# 默认演示管理员窗口的自动应答；练习模式只额外读取三次关窗和一次安装确认。
$close = '按回车关闭管理员窗口，返回原向导'
$interrupted = 'RESULT 退出码=1；错误：-Answers 已耗尽（EOF）'
$noContinuation = @('无法执行管理员操作','管理员窗口执行失败','按回车返回菜单','安装命令退出码','[wsl2]','START 校验 Dashboard','WSL 安装完成')
Assert-Preview -PracticeUac -Answers @('2') -Code 1 -Expected @($close,$interrupted) -Absent ($noContinuation + '选择 WSL 安装来源')
$confirmAdmin = @('2','','','','','','y')
Assert-Preview -PracticeUac -Answers $confirmAdmin -Code 1 -Expected @(
    '确认离线安装？[y/N]',$interrupted
) -Absent ($noContinuation + @('安装已取消','[模拟] 虚拟机平台：已启用'))
foreach ($answer in 'y','n') {
    Assert-Preview -PracticeUac -Answers ($confirmAdmin + $answer) -Code 1 -Expected @(
        '确认离线安装？[y/N]',$close,$interrupted
    ) -Absent ($noContinuation + '安装后复查')
}
Assert-Preview -PracticeUac -Scenario Ready -Answers @('2','') -Code 1 -Expected @(
    '[模拟] 启动 vmcompute',$close,$interrupted
) -Absent ($noContinuation + 'OK 已复查 vmcompute')
$flow = @('首次部署','导入后首次启动或日常使用','部署 WSL 工具（可选）','只查看，不改设置','[模拟] 虚拟机平台：未启用',$close,
    '选择 WSL 安装来源','确认执行','再输入 Y','确认离线安装？[y/N]','[模拟] 虚拟机平台：已启用',$close,
    '启动 vmcompute 需要管理员权限','[模拟] 启动 vmcompute',$close,'OK 已复查 vmcompute','[wsl2]',
    "START 校验 Dashboard 便携包：`n  C:\Preview\files\WSLDashboard.$($packages.dashboard.version).Portable.x64.zip",
    '首次不要从 Dashboard 启动','已确认 Dashboard 在前台','不要从 Dashboard 启动','选 3 完成绑定并启动')
Assert-Preview -Answers @('2','','','','','y','q') -Expected $flow -Absent @('EOF')
Assert-Preview -PracticeUac -Answers @('2','','','','','','y','y','','','','3','1','q') -Expected (
    $flow + @('推荐首次使用','[模拟] 首次绑定','已退出 Debian 终端（退出码=0）。')
) -Absent @('自动：','EOF')
Assert-Preview -PracticeUac -Answers @('2','x','',$online,'','','','y','n','','q') -Code 2 -Expected @(
    $close,$close,'确认执行','确认安装？[y/N]','安装已取消',$close,'已取消安装，未写入配置'
) -Absent @('[wsl2]','安装后复查','EOF')
Assert-Preview -PracticeUac -Scenario Ready -Answers @('2','','','q') -Expected @(
    $close,'[模拟] 启动 vmcompute',$close,'已有 WSL，未修改配置'
) -Absent @('确认安装？','确认离线安装？','EOF')
Assert-Preview -PracticeUac -Fail Uac -Answers @('2','q') -Code 2 -Expected @('已取消 UAC 授权') -Absent @($close,'EOF')
Assert-Preview -Answers @('3','q') -Code 2 -Expected @('未安装现代 WSL') -Absent @('请选择打开方式')
Assert-Preview -Scenario Ready -Answers @('3','','2','','3','2','q') -Expected @(
    '未找到 debian13-agent','部署向导','已有 WSL，未修改配置','已手动导入 debian13-agent',
    '部署向导','请选择打开方式','已请求 Windows Terminal'
) -Absent @('选择 WSL 安装来源','逻辑处理器数量')
Assert-Preview -Scenario Ready -Answers @('1','q') -Expected @(
    'vmcompute：已停止','已查看本机环境'
) -Absent @('[模拟] 启动 vmcompute','START 校验 Dashboard')
Assert-Preview -Scenario Ready -Answers @('2','x','','1','q') -Expected @(
    'vmcompute：已停止','[模拟] 启动 vmcompute','OK 已复查 vmcompute 正在运行','START 校验 Dashboard','已有 WSL，未修改配置',
    '查看本机环境','vmcompute：运行中'
) -Absent @('请管理员检查并修复')
Assert-Preview -Scenario Ready -Fail VmcomputeDenied -Answers @('2','q') -Code 2 -Expected @(
    'vmcompute：已停止','[模拟] 启动 vmcompute','代码 5','访问被拒绝'
) -Absent @('START 校验 Dashboard','已手动导入','[wsl2]')
Assert-Preview -Fail VmcomputeDenied -Answers @('2','','','','','y','q') -Code 2 -Expected @(
    '安装后复查','[模拟] 启动 vmcompute','代码 5'
) -Absent @('START 校验 Dashboard','WSL 安装完成','[wsl2]')
foreach ($case in @(@('VmcomputeDisabled','已禁用'), @('VmcomputeUnknown','查询失败'))) {
    Assert-Preview -Scenario Ready -Fail $case[0] -Answers @('2','q') -Code 2 -Expected @(
        "vmcompute：$($case[1])"
    ) -Absent @('[模拟] 启动 vmcompute','START 校验 Dashboard','[wsl2]')
}
Assert-Preview -Scenario Ready -Answers @('2','x','q') -Expected @(
    'vmcompute：已停止','START 校验 Dashboard','已有 WSL，未修改配置'
) -Absent @('已手动导入','请管理员检查并修复')
Assert-Preview -Scenario Imported -Answers @('2','','3','1','q') -Expected @(
    '保留原实例','请选择打开方式','已退出 Debian 终端（退出码=0）。'
) -Absent @('已手动导入','将模拟在 Dashboard 中手动导入','[模拟] 启动 vmcompute')
Assert-Preview -Scenario Imported -Answers @('3','q') -Expected @('首次绑定或复查','已取消启动') -Absent @('[模拟] 首次绑定')
Assert-Preview -Scenario Imported -Answers @('3','','3','0','q') -Expected @(
    '请选择打开方式','0 或回车返回主菜单','部署向导','请选择打开方式','部署向导'
) -Absent @('请输入 0、1、2 或 3','[模拟] 首次绑定','已请求','按回车返回菜单','EOF')
Assert-Preview -Scenario Imported -Answers @('3','0','3','1','','3','2','','3','3','q') -Expected @(
    '请选择打开方式','部署向导','[模拟] 首次绑定','已退出 Debian 终端（退出码=0）。','[模拟] 复查五个','已请求 Windows Terminal',
    'START 准备便携 Winc','[模拟] 复查五个','请打开 Winc 内置终端','[模拟] 启动前复查 Winc','已请求 Winc'
)
Assert-Preview -Fail Uac -Answers @('2','q') -Code 2 -Expected @('已取消 UAC 授权','暂不能判断') -Absent @('选择 WSL 安装来源')
Assert-Preview -Fail Restart -Answers @('2','','','','','y','q') -Code 3010 -Expected @(
    '安装命令退出码=3010，需手动重启 Windows。','复查离线安装后的 WSL 服务及内核','手动重启 Windows'
) -Absent @('WSL 安装完成','添加实例 → 本地 RootFS','[模拟] 启动 vmcompute')
Assert-Preview -Fail Restart -Answers @('2','','','','','y') -Code 3010 -Expected @('手动重启 Windows','保留上次操作结果','-Answers 已耗尽（EOF）')
Assert-Preview -PracticeUac -Fail Restart -Answers @('2','','','','','','y','y','','','4','q') -Code 3010 -Expected @(
    '安装后需要手动重启',$close,'手动重启 Windows','已取消部署工具','RESULT 退出码=3010；保留上次退出码，请手动重启 Windows。'
) -Absent @('[模拟] 启动 vmcompute','EOF')
# 实机故障：监控程序与 WSL 服务都在运行，虚拟机平台也已启用，但缺少主机计算服务。
$missingCompute = "诊断：虚拟化=监控程序已运行；虚拟机平台=已启用`n      WSL=服务和内核已安装；vmcompute=未找到服务"
Assert-Preview -Scenario Ready -Fail Vmcompute -Answers @('1','','2','q') -Code 2 -Expected @(
    '查看本机环境','WslService 服务状态：运行中',$missingCompute,'已查看本机环境','部署前检查',$missingCompute,'重启'
) -Absent @('选择 WSL 安装来源','START 校验 Dashboard','已手动导入','[wsl2]','[模拟] 启动 vmcompute')
Assert-Preview -Fail Vmcompute -Answers @('2','','','','','y','q') -Code 2 -Expected @(
    '确认执行','安装后复查',$missingCompute,'重启'
) -Absent @('START 校验 Dashboard','已手动导入','[wsl2]','WSL 安装完成')
Assert-Preview -Fail Dashboard -Scenario Ready -Answers @('2','q') -Code 1 -Expected @('Dashboard 打开失败')
foreach ($failure in 'Uac','Restart','Dashboard') {
    $answers = if ($failure -eq 'Uac') { '2','','3','q' } else { '2','','','','','y','','3','q' }
    $missing = if ($failure -eq 'Uac') { '未安装现代 WSL' } else { '未找到 debian13-agent' }
    Assert-Preview -Fail $failure -Answers $answers -Code 2 -Expected @($missing) -Absent @(
        '将模拟在 Dashboard 中手动导入','已手动导入','请选择打开方式'
    )
}
Assert-Preview -Fail Winc -Scenario Imported -Answers @('3','3','q') -Code 1 -Expected @('Winc 启动失败')

# 单独准备程序不产生实例或安装服务端。再次走正常部署和启动路径时复用同一目录。
$dashboardVersion = $packages.dashboard.version
$dashboardExe = "C:\Preview\Dashboard-$dashboardVersion\WSLDashboard.$dashboardVersion.Portable.x64.exe"
$wincRoot = 'C:\Preview\' + [IO.Path]::GetFileNameWithoutExtension($packages.winc.fileName)
$noLaunch = @('START 检查 debian13-agent','Windows 互操作入口','[模拟] UAC','部署前检查','START 打开 WSL Dashboard',
    '添加实例 → 本地 RootFS','已手动导入','已请求 Winc','启动前复查 Winc','--launcher','[wsl2]','AppData\Local')
Assert-Preview -Answers @('4','9','1','','4','2','','4','1','q') -Expected @(
    '部署 WSL 工具','WSL Dashboard','Winc','请输入','[模拟] 解压 Dashboard',$dashboardExe,
    '按回车返回菜单','[模拟] 解压 Winc',"$wincRoot\winc.exe",'[模拟] 复用 Dashboard',$dashboardExe
) -Absent $noLaunch
Assert-Preview -Scenario Ready -Answers @('4','1','','4','2','','2','','3','3','q') -Expected @(
    '[模拟] 解压 Dashboard','[模拟] 解压 Winc','部署前检查','[模拟] 复用 Dashboard',$dashboardExe,
    'START 打开 WSL Dashboard','已手动导入','[模拟] 复用 Winc',"$wincRoot\winc.exe --launcher --wsl debian13-agent /home/agent/",'已请求 Winc'
)
Assert-Preview -Fail Dashboard -Answers @('4','1','q') -Code 1 -Expected @('模拟 Dashboard ZIP 校验失败') -Absent $noLaunch
Assert-Preview -Fail Winc -Answers @('4','2','q') -Code 1 -Expected @('模拟便携 Winc 校验失败') -Absent $noLaunch
Assert-Preview -Answers @('4','0','4','','0') -Expected @('部署 WSL 工具','部署向导','部署向导') -Absent (
    $noLaunch + @('[模拟] 解压','按回车返回菜单','EOF')
)
Assert-Preview -Answers @('4','q') -Expected @('部署 WSL 工具','已取消部署工具') -Absent (
    $noLaunch + @('[模拟] 解压','按回车返回菜单','EOF')
)
# 逐次选实例，当前状态只对确认过的目标生效。
$upgrade = @('5  离线升级已有实例的受管命令与官方配置','只选择由本镜像导入且可信的实例','实例内的 root 身份进行只读检查','可能启动所选实例和自启服务','1  debian13-agent','2  开发 副本')
Assert-Preview -Scenario Multiple -Answers @('5','','3','2','yes','y','','5','2','','5','1','','q') -Expected (
    $upgrade + @('请输入 1 到 2','0 返回、Q 退出','请输入 1 到 2','只读检查：开发 副本',
        '更新受管命令、Zsh 和用户单元','chezmoi 来源和活动配置分别三方合并',
        'stable 为工作分支','保留 main','latest 仅供对照 18 项官方模板','保留历史和工作修改','不自动提交或重置暂存区',
        '不动凭据、项目、个人设置、.p10k.zsh 和 99.local.sh','不重装系统','不升级 Debian 软件包或应用本体',
        '不重跑初始化','不重启服务','用户管理器重载、服务下次启动后生效','组件清单见 files/快速开始.md',
        'files/常见问题与排障.md','目标实例：开发 副本','模板版本：0123456789ab → fedcba987654','中断续升：否',
        '实际待写 54 个文件','含变更的版本元数据','三方合并 2 个文件','仅用户修改的文件保留 1 个',
        '13 个专属系统组件','直接覆盖','自改内容会丢失','关闭配置中心','备份实例',
        '确认升级此实例','请输入 Y','复核并升级：开发 副本','离线升级完成','新终端生效','按回车返回菜单',
        '只读检查：开发 副本','无需升级','只读检查：debian13-agent','确认升级此实例','已取消升级，本次未写入')
) -Absent @('已同意 UAC','复核并升级：debian13-agent','EOF','不改本地 Git',('a' * 64),'memory_report.py','Git Bundle','XDG_CONFIG_HOME')
Assert-Preview -Scenario Current -Answers @('5','1','q') -Expected @(
    '模板版本：fedcba987654 → fedcba987654','中断续升：否','三方合并 0 个文件','仅用户修改的文件保留 3 个',
    '保留本地自定义，无需升级','按回车返回菜单'
) -Absent @('确认升级此实例','直接覆盖','复核并升级')
Assert-Preview -Scenario Resume -Answers @('5','1','y','q') -Expected @(
    '中断续升：是','实际待写 6 个文件','自改内容会丢失','含私人配置','不要批量删除','确认升级此实例','复核并升级','离线升级完成'
)
Assert-Preview -Scenario CleanupOnly -Answers @('5','1','y','q') -Expected @(
    '中断续升：是','实际待写 0 个文件','只核验并清理上次的待决事务','确认仅清理待决事务','复核并清理待决事务',
    '已核验并清理待决事务，未重新升级','旧备份仍需单独核对','Windows 临时工作区'
) -Absent @('直接覆盖','HEAD 指向','无需升级','离线升级完成','确认升级此实例','已更新所选实例')
Assert-Preview -Scenario CleanupOnly -Answers @('5','1','','q') -Expected @('确认仅清理待决事务','已取消清理待决事务，本次未写入') -Absent @('复核并清理','按回车返回菜单')
Assert-Preview -Scenario Init -Answers @('5','1','?','','q') -Expected @(
    '本次将离线建立本地配置历史','确认升级此实例','请输入 Y','本次将离线建立本地配置历史','已取消升级，本次未写入'
) -Absent @('保留 main','复核并升级','按回车返回菜单')
foreach ($scenarioName in 'Init','InitResume') {
    Assert-Preview -Scenario $scenarioName -Answers (@('5','1') + (@('?') * 8) + @('y','','5','1','q')) -Expected @(
        '本次将离线建立本地配置历史','stable 基于可信旧版官方模板','latest 对照官方新版','不提交个人内容',
        '确认升级此实例','请输入 Y','复核并升级','离线升级完成','中断续升：否。实际待写 0 个文件','无需升级'
    ) -Absent @('保留 main','确认仅清理待决事务','EOF')
}
Assert-Preview -Scenario InitCleanupOnly -Answers @('5','1','?','y','','5','1','q') -Expected @(
    '中断续升：是。实际待写 0 个文件','确认仅清理待决事务','请输入 Y','确认仅清理待决事务',
    '已核验并清理待决事务','无需升级'
) -Absent @('建立本地配置历史','保留 main','直接覆盖','确认升级此实例')
Assert-Preview -Scenario Init -Fail Cleanup -Answers @('5','1','y','','5','1','q') -Code 1 -Expected @(
    '本次将离线建立本地配置历史','已更新且验证通过','实际待写 0 个文件','确认仅清理待决事务','已取消清理待决事务'
) -Absent @('保留 main','无需升级')
# 升级后的清理失败只影响所选实例。取消不会清空记录，下一轮仍可核对原计划。
Assert-Preview -Scenario Multiple -Fail Cleanup -Answers @(
    '5','2','y','','5','2','','5','1','n','5','2','y','','5','2','q'
) -Code 1 -Expected @(
    '复核并升级：开发 副本','已更新且验证通过','目标实例：开发 副本','中断续升：是。实际待写 0 个文件',
    '三方合并 2 个文件，仅用户修改的文件保留 1 个','确认仅清理待决事务','已取消清理待决事务',
    '目标实例：debian13-agent','中断续升：否。实际待写 54 个文件','确认升级此实例','已取消升级',
    '目标实例：开发 副本','确认仅清理待决事务','复核并清理待决事务：开发 副本','待决事务未完全清理',
    '目标实例：开发 副本','实际待写 0 个文件','确认仅清理待决事务','已取消清理待决事务'
) -Absent @('无需升级','复核并升级：debian13-agent','已核验并清理待决事务','EOF')
Assert-Preview -Scenario CleanupOnly -Fail Cleanup -Answers @('5','1','y','','5','1','y','','5','1','q') -Code 1 -Expected @(
    '待决事务未完全清理','实际待写 0 个文件','复核并清理待决事务','待决事务未完全清理',
    '实际待写 0 个文件','确认仅清理待决事务','已取消清理待决事务'
) -Absent @('无需升级','已更新且验证通过','确认升级此实例','EOF')
Assert-Preview -Scenario CleanupOnly -Answers @('5','1','y','','5','1','q') -Expected @(
    '已核验并清理待决事务','中断续升：否','无需升级'
) -Absent @('确认升级此实例','EOF')
Assert-Preview -Scenario PrefixCollision -Answers @('5','1','y','q') -Expected @('原模板版本','目标模板版本','确认升级此实例','离线升级完成')
Assert-Preview -Scenario SlowProbe -Answers (@('5','1') + (@('无效') * 12) + @('y','q')) -Expected @(
    '提醒：检查已结束','[模拟] 检查已结束','确认升级此实例','请输入 Y','目标实例：debian13-agent','确认升级此实例','离线升级完成'
)
foreach ($case in @(
    @('Baseline','无法识别原版或已安装的官方历史','不要盲目建库'),
    @('Source','chezmoi 来源目录缺失或不安全','保留活动配置和备份','不要自行重建'),
    @('Repository','不适合自动建库','保留 .git、索引、来源、活动配置和备份','不要手动 git init、重置索引或删除锁文件'),
    @('Missing','缺失路径：/home/agent/.local/share/chezmoi/dot_zshrc','无法判断是否有意删除','保留现场和备份','不要盲目恢复'),
    @('Branch','分支冲突或仓库状态不兼容','保留并核对 main、stable、latest 和暂存区','不要强制切换'),
    @('Pending','遗留升级事务不符或尚待核对','/etc/.debian13-upgrade-pending.json','保留现场'),
    @('Dependency','所需路径：/usr/local/lib/debian13-agent/optional.py','缺少升级所需的能力'),
    @('Merge','冲突文件：/home/agent/.config/just/justfile','不要用配置恢复代替合并','来源或活动文件无法安全合并','已保留原件'),
    @('Aliases','冲突文件：/home/agent/.config/zsh/50.aliases.sh','新增片段','同名','不要直接删除','99.local.sh','无法安全合并'),
    @('Zshrc','冲突文件：/home/agent/.zshrc','检查文件是否缺失','备份并比对旧 .zshrc 和对应的 chezmoi 来源',
        '默认路径为 ~/.config/zsh/99.local.sh','不要再手动加载','自定义 XDG_CONFIG_HOME 时，使用该目录下的 zsh/99.local.sh','未覆盖现有文件'),
    @('ZshrcSource','冲突文件：/home/agent/.local/share/chezmoi/dot_zshrc','备份并比对','默认路径为 ~/.config/zsh/99.local.sh',
        '不要再手动加载','自定义 XDG_CONFIG_HOME 时，使用该目录下的 zsh/99.local.sh','未覆盖现有文件')
)) {
    Assert-Preview -Scenario Imported -Fail $case[0] -Answers @('5','1','q') -Code 2 -Expected (
        $case[1..($case.Length - 1)] + @('files/常见问题与排障.md','按回车返回菜单')
    ) -Absent @('确认升级此实例','复核并升级','直接覆盖','旧 .zshrc 有自改内容')
}
Assert-Preview -Scenario Ready -Answers @('5','q') -Code 2 -Expected @('未找到 WSL 实例') -Absent @('输入一个实例编号')
Assert-Preview -Scenario Imported -Answers @('5','0','5','q') -Expected @('输入一个实例编号','部署向导','已取消升级') -Absent @('只读检查：','按回车返回菜单')
Assert-Preview -Scenario Imported -Answers @('5','1') -Code 1 -Expected @('确认升级此实例','EOF') -Absent @('复核并升级')
Assert-Preview -Scenario Imported -Answers @('5','1','n','q') -Expected @('已取消升级，本次未写入','部署向导') -Absent @('复核并升级','按回车返回菜单')
Assert-Preview -Scenario Imported -Fail Conflict -Answers @('5','1','q') -Code 2 -Expected @('冲突文件：/home/agent/.config/just/justfile','未覆盖','类型、属主和权限','按回车返回菜单') -Absent @('确认升级此实例')
Assert-Preview -Scenario Imported -Fail Unsupported -Answers @('5','1','q') -Code 2 -Expected @('不支持此升级') -Absent @('确认升级此实例')
foreach ($case in @(
    @('Imported','Changed',2,'实例状态已变化','不能据此判断哪些文件已写入','维护者先核对原进程、实例身份和配置变化','再决定能否重新检查'),
    @('Imported','Rollback',1,'回滚不完整','停止写入'),
    @('Imported','Cleanup',1,'已更新且验证通过','新版已生效','未完全清理','不要重复升级'),
    @('Imported','Unknown',1,'升级结果未知','无法确认执行或回滚状态'),
    @('Imported','Failed',1,'升级执行失败'),
    @('CleanupOnly','Cleanup',1,'待决事务未完全清理','不要重复清理'),
    @('CleanupOnly','Unknown',1,'清理待决事务结果未知'),
    @('CleanupOnly','Failed',1,'清理失败')
)) {
    Assert-Preview -Scenario $case[0] -Fail $case[1] -Answers @('5','1','y','q') -Code $case[2] -Expected (
        $case[3..($case.Length - 1)] + @('保留现场','/etc/.debian13-upgrade-*','不要批量删除、盲目重试或恢复',
            'files/常见问题与排障.md','按回车返回菜单','Windows 临时工作区','不代表 Linux 事务状态')
    ) -Absent @('本次未写入','离线升级完成','模拟非协议输出')
}
$longName = '开发副本-' + ('项目测试环境-' * 7) + '终点'
Assert-Preview -Scenario LongName -Answers @('5','1','y','q') -Expected @(
    "1  $longName","只读检查：$longName","实例：$longName","复核并升级：$longName",'离线升级完成'
)
Assert-Preview -Scenario Imported -Fail LongConflict -Answers @('5','1','q') -Code 2 -Expected @(
    '冲突文件：/home/agent/.local/share/pnpm/debian13-agent-apps/paseo/node_modules/@opencode/client/dist/promise/service.js','未覆盖'
) -Absent @('确认升级此实例')
Write-Host 'OK Windows 向导离线预览：菜单、安装与取消、启动方式、异常场景及宿主隔离检查通过。'
