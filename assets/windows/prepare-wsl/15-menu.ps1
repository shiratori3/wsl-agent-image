function Invoke-WslPreview {
    if (!(Test-WslConsole)) {
        return @{ Code = 1; Message = '-Preview 需要可交互的本地控制台，请取消重定向后重试。' }
    }
    Write-Host 'START 模拟首次配置：只核对离线包并读取硬件信息，不检查或安装 WSL，不提权，不写入文件。'
    try {
        $options = @{ Preview = $true }
        $source = Read-WslInstallSource $options
        if (!$source) { return @{ Code = 0; Message = '已取消预览，未做更改。' } }
        $plan = Read-WslInstallPlan $options
        if (!$plan) { return @{ Code = 0; Message = '已取消预览，未做更改。' } }
        Write-Host 'OK 模拟生成的 .wslconfig 全文：'
        Write-Host $plan.Text
        $result = @{ Code = 0; Message = '预览完成，未做更改。' }
    } catch [IO.EndOfStreamException] {
        return @{ Code = 1; Message = "预览中断：$(Format-WslDetail $_.Exception.Message)" }
    } catch {
        $result = @{ Code = 1; Message = "预览失败：$(Format-WslDetail $_.Exception.Message)" }
    }
    Write-Host $result.Message
    try { $null = Read-WslLine '按回车结束预览' }
    catch {
        $result.Code = 1
        $result.Message += "结束确认失败：$(Format-WslDetail $_.Exception.Message)"
    }
    return $result
}

function Start-WslPreparation([switch]$Install, [switch]$Configure, [string]$Processors, [string]$MemoryGB, [switch]$Check, [switch]$Preview, [string]$SwapGB) {
    $ErrorActionPreference = 'Stop'
    $workspace = @{ Status = '未创建' }
    $wizardActivity = $null
    $upgradeRound = $false
    $round = $null
    if ($Preview) {
        if ($PSBoundParameters.Count -ne 1) {
            $result = @{ Code = 1; Message = '-Preview 必须单独使用，不能与其他操作或资源参数组合。' }
        } else { $result = Invoke-WslPreview }
    } elseif ($PSBoundParameters.Count -or !(Test-WslConsole)) {
        $result = Invoke-WslRound @PSBoundParameters
    } else {
        $result = $null
        $exitMessage = '已取消，未执行操作。'
        $wizardActivity = [Diagnostics.Stopwatch]::StartNew()
        try {
            while ($true) {
                $selection = Read-WslWizard
                if (!$selection) {
                    if (!$result) { $result = @{ Code = 0; Message = $exitMessage } }
                    break
                }
                $upgradeRound = [bool]$selection.Upgrade
                # 每轮独立执行并完成清理，再询问是否继续；不复用上一轮的配置计划。
                # 子菜单输入中断属于新一轮，不等同于完成操作后等待回车时断开。
                try {
                    if ($selection.Launch) { $round = Invoke-WslClientMenu $workspace }
                    elseif ($selection.Tool) { $round = Invoke-WslTool $workspace }
                    elseif ($selection.Upgrade) { $round = Invoke-WslUpgradeMenu }
                    else { $round = Invoke-WslRound @selection -Interactive -Workspace $workspace }
                } catch [IO.EndOfStreamException] {
                    $round = @{ Cancelled = $true; Code = 1; Message = "错误：$(Format-WslDetail $_.Exception.Message)" }
                }
                # 上轮结论已经显示。取消或返回时只标明退出码来源，不把旧结论当作本轮结果。
                if (($round.Back -or $round.Cancelled) -and $result -and $result.Code -ne 0) {
                    $result.Message = if ($result.Code -eq 3010) { '保留上次退出码，请手动重启 Windows。' }
                                      else { '保留上次退出码。' }
                }
                if ($round.Back) {
                    if ($round.Cancelled) { Write-Host $round.Message }
                    if ($result.Code -eq 0) { $result = $null }
                    $exitMessage = '已退出向导。'
                    $round = $null
                    continue
                }
                if ($round.Cancelled) {
                    # 取消和中断都保留已有非零码，但不把上轮成功消息当成本轮结果。
                    if ($result -and $result.Code -ne 0) { Write-Host $round.Message }
                    else { $result = $round }
                    break
                }
                $result = $round
                Write-Host ''
                Write-Host "结论：$($result.Message)"
                if ($upgradeRound -and $result.Code -ne 0) {
                    if ($result.Protect) {
                        Write-Host '请保留现场、备份和 Linux 实例内的 /etc/.debian13-upgrade-*。'
                        Write-Host '不要批量删除、盲目重试或恢复。请维护者核对，勿发送配置或凭据。'
                    }
                    Write-Host '排障：请查阅随包 files/常见问题与排障.md 的升级说明。'
                }
                if ($round.Code -eq 0 -and $selection.Check) {
                    if ($round.NextStep) { Write-Host "下一步：$($round.NextStep)" }
                    else { Write-Host '下一步：按回车返回菜单，选 2 部署 Debian 13 Agent。' }
                } elseif ($round.Code -eq 0 -and $selection.Install) {
                    Write-Host '下一步：首次请手动导入 debian13-agent，不要从 Dashboard 启动。'
                    Write-Host '导入后回到这里，按回车返回菜单，选 3 完成绑定并启动。'
                }
                do {
                    $next = Read-WslLine '按回车返回菜单，或输入 Q 退出' '本轮操作结束，请查看向导结果，返回菜单或退出。' -TerminalOnly:$selection.Tool
                } until ($next.Length -eq 0 -or $next -eq 'q')
                if ($next -eq 'q') { break }
            }
        } catch {
            $detail = Format-WslDetail $_.Exception.Message
            if ($result) {
                Write-Host "向导已结束，保留上次操作结果：$detail"
            } else {
                $result = @{ Code = 1; Message = "错误：$detail" }
            }
        }
    }
    $summary = if ($round -and !$round.Cancelled) { '' } else { $result.Message }
    $scope = if ($upgradeRound) { 'Windows ' } else { '' }
    $note = if ($upgradeRound -and !$summary) { '（不代表 Linux 事务状态）' } else { '' }
    Write-Host "RESULT 退出码=$($result.Code)；${summary}${scope}临时工作区：$($workspace.Status)${note}。"
    return $result.Code
}
