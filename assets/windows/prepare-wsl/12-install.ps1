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
