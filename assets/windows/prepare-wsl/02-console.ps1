function Format-WslDetail([string]$Text) {
    return $Text -replace '[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]', ' '
}

function Test-WslConsole {
    try {
        if ($Host.Name -ne 'ConsoleHost' -or ![Environment]::UserInteractive -or
            [Console]::IsInputRedirected -or [Console]::IsOutputRedirected -or [Console]::IsErrorRedirected) {
            return $false
        }
        # 包括 -NonI 等缩写，即使宿主仍有控制台句柄也不读取。
        if ([Environment]::GetCommandLineArgs() -match '^[-/\u2013\u2014\u2015]{1,2}noni') { return $false }
        # 只验证控制台输入句柄，不取走按键。
        $null = [Console]::KeyAvailable
        return $true
    } catch { return $false }
}

function Read-WslConsoleInput {
    return [Console]::ReadLine()
}

function Read-WslLine([string]$Prompt, [string]$Notice = '准备步骤结束，请返回向导继续输入。', [switch]$TerminalOnly) {
    if ($wizardActivity -and $wizardActivity.Elapsed.TotalSeconds -ge 30) {
        Write-Host "提醒：$Notice"
        if (!$TerminalOnly) { Send-WslAttention $Notice }
    }
    Write-Host -NoNewline "$Prompt："
    try { $line = Read-WslConsoleInput }
    catch { throw [IO.EndOfStreamException]::new($_.Exception.Message) }
    if ($null -eq $line) { throw [IO.EndOfStreamException]::new('输入已断开。') }
    if ($wizardActivity) { $wizardActivity.Restart() }
    return $line
}

function ConvertTo-WslNumber([string]$Text, [switch]$AllowZero) {
    if ($AllowZero -and $Text -match '\A0\z') { return 0 }
    $value = 0
    if ($Text -match '\A[0-9]+\z' -and [int]::TryParse($Text, [ref]$value) -and $value -gt 0) {
        return $value
    }
}

function Read-WslNumber([string]$Label, [int]$Limit, [int]$Suggested, [int]$Minimum = 1, [switch]$AllowZero) {
    $range = if ($AllowZero) { '0 禁用，或填正整数' } else { "$Minimum 到 $Limit" }
    while ($true) {
        $line = Read-WslLine "$Label [$range，回车用 $Suggested，Q 退出]"
        if ($line -eq 'q') { return }
        if ($line.Length -eq 0) { return $Suggested }
        $number = ConvertTo-WslNumber $line -AllowZero:$AllowZero
        if ($null -ne $number -and ($number -eq 0 -or $number -ge $Minimum) -and $number -le $Limit) { return $number }
        if ($AllowZero) { Write-Host "请输入 0 禁用，或填有效的正整数，例如 $Suggested。" }
        else { Write-Host "请输入 $Minimum 到 $Limit 之间的正整数，例如 $Suggested。" }
    }
}
