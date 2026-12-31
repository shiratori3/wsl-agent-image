function Get-WslNativeClientPath([string]$Path) {
    # Sysnative 仅对 32 位宿主有效，64 位 Terminal 和 Zed 需要原生系统目录。
    return $Path -replace '\\Sysnative\\wsl\.exe$', '\System32\wsl.exe'
}

function Get-WslClientTarget([string]$Path) {
    try {
        if (!$Path) { $Path = Get-WslSystemPath }
        $runtime = Get-WslRuntime $Path 6>$null
        if ($runtime -eq '未检测到现代 WSL') {
            return @{ Code = 2; Message = '未安装现代 WSL，请返回主菜单选 2 安装。' }
        }
        if ($runtime -ne '服务和内核已安装') {
            return @{ Code = 2; Message = "无法确认 WSL 状态（$runtime），请返回主菜单选 1 排查。" }
        }
    } catch {
        return @{ Code = 1; Message = "无法确认 WSL 状态，请返回主菜单选 1 排查。$(Format-WslDetail $_.Exception.Message)" }
    }
    try {
        $list = Invoke-WslCommand $Path '--list --quiet'
        if ($list.Code -ne 0) { throw "退出码=$($list.Code)。" }
    } catch {
        return @{ Code = 1; Message = "查询发行版列表失败，无法确认实例状态。请返回主菜单选 1 排查。$(Format-WslDetail $_.Exception.Message)" }
    }
    if ([array]::IndexOf(($list.Text -split '[\r\n]+'), 'debian13-agent') -lt 0) {
        return @{ Code = 2; Message = '未找到 debian13-agent，未启动其他实例。请返回主菜单选 2，在 Dashboard 中按此名称手动导入。' }
    }
    return @{ Code = 0; Path = $Path }
}

function Get-WslWindowsRoot {
    return [IO.Path]::GetDirectoryName([Environment]::SystemDirectory)
}

function Invoke-WslWindowsBinding([string]$Path) {
    Write-Host 'START 检查 debian13-agent 的 Windows 互操作入口'
    $prefix = '-d debian13-agent -u root --cd / --exec'
    # 新旧镜像共用 v1 标记。缺少工具时排除新版的预置链接、绑定和配置，
    # 即使链接目标尚未挂载也要识别。grep 只有返回 1 才表示确实未匹配。
    $probe = 'test ! -L /etc/debian13-agent-image && test -f /etc/debian13-agent-image && ' +
        'printf ''debian13-agent-v1\n'' | /usr/bin/cmp -s - /etc/debian13-agent-image || exit 1; ' +
        'cd /usr/local/sbin || exit 1; if test -L debian13-agent-bind-windows; then exit 1; ' +
        'elif test ! -e debian13-agent-bind-windows; then ' +
        'test ! -L /etc/debian13-agent-windows-root && test ! -e /etc/debian13-agent-windows-root || exit 1; ' +
        'if test -L /usr/local/bin/wsl.exe; then ' +
        'case $(/usr/bin/readlink /usr/local/bin/wsl.exe) in /etc/debian13-agent-windows-root/System32/wsl.exe | '''') exit 1;; esac; fi; ' +
        'test -f /etc/wsl.conf || exit 1; ' +
        '/usr/bin/grep -Ei ''^[[:space:]]*appendWindowsPath[[:space:]]*=[[:space:]]*false'' /etc/wsl.conf >/dev/null; ' +
        'test $? -eq 1 || exit 1; printf agent-legacy; ' +
        'elif test -f debian13-agent-bind-windows && test -x debian13-agent-bind-windows; then printf agent-bind; else exit 1; fi'
    try {
        $check = Invoke-WslCommand $Path "$prefix /bin/sh -c `"$probe`"" -CaptureOutput
        if ($check.Code -ne 0) {
            return @{ Code = $check.Code; Message = "无法确认 Windows 互操作入口（探测退出码=$($check.Code)），请检查 WSL 和项目镜像。" }
        }
        if ($check.Text -ceq 'agent-legacy') {
            Write-Host 'OK 旧版镜像没有绑定工具，保留原有入口。'
            return
        }
        if ($check.Text -cne 'agent-bind') { throw '无法识别探测结果。' }
        # Windows 目录名不能含双引号；系统根目录作为单个参数直接传给入口，不经过 shell。
        $windowsRoot = Get-WslWindowsRoot
        if (!$windowsRoot) { throw '无法确定 Windows 系统根目录。' }
        Write-Host "  Windows 系统根目录：$(Format-WslDetail $windowsRoot)"
        $result = Invoke-WslCommand $Path "$prefix /usr/local/sbin/debian13-agent-bind-windows `"$windowsRoot`""
        if ($result.Code -ne 0) {
            return @{ Code = $result.Code; Message = "Windows 互操作绑定失败（退出码=$($result.Code)）。请排查上方错误，仅在确认需要更换目标时手动使用 --rebind。" }
        }
        Write-Host 'OK Windows 互操作入口已就绪。'
    } catch {
        return @{ Code = 1; Message = "无法确认 Windows 互操作入口，请检查 WSL 和项目镜像。$(Format-WslDetail $_.Exception.Message)" }
    }
}

function Invoke-WslClientMenu([hashtable]$Workspace) {
    Write-Host "`nSTART 检查 debian13-agent"
    $target = Get-WslClientTarget
    if ($target.Code) { return $target }
    # 只查看入口和附件是否存在，不校验或解压 ZIP，也不阻塞其他启动方式。
    try { $terminal = Get-WslTerminalPath } catch { $terminal = $null }
    $wtStatus = if ($terminal) { '可用' } else { '未找到' }
    $zedStatus = try { $null = Get-WslZedLocation; '便携版' } catch { '缺包' }
    Write-Host 'OK 请选择打开方式（/home/agent）'
    Write-Host '  启动前用实例内 root 首次绑定或复查 Windows 命令，不自动改绑。'
    Write-Host '  1  PowerShell（当前窗口）  推荐首次使用，直接进入 Debian'
    Write-Host "  2  Windows Terminal（$wtStatus）  在新窗口打开终端"
    Write-Host "  3  Zed（$zedStatus）  打开编辑器，在内置终端继续设置"
    Write-Host '  0  返回主菜单'
    if (!$terminal -or $zedStatus -eq '缺包') { Write-Host '  选择缺少的应用可查看安装指引。' }
    while ($true) {
        $client = Read-WslLine '请选择 [0 或回车返回主菜单，Q 取消并退出]' '启动条件检查完成，请返回向导选择打开方式。'
        if ($client -eq 'q') { return @{ Cancelled = $true; Code = 0; Message = '已取消启动。' } }
        if ($client -in '0','') { return @{ Back = $true } }
        if ($client -in '1','2','3') { break }
        Write-Host '请输入 0、1、2 或 3。'
    }
    $label = @{'1'='PowerShell'; '2'='Windows Terminal'; '3'='Zed'}[$client]
    $confirmed = Get-WslClientTarget $target.Path
    if ($confirmed.Code) { return $confirmed }
    $wsl = $confirmed.Path
    $info = $null
    $root = $null
    $locks = [Collections.Generic.List[IO.FileStream]]::new()
    try {
        $nativeWsl = Get-WslNativeClientPath $wsl
        $arguments = '-d debian13-agent --cd /home/agent'
        $exe = $wsl
        $guide = '首次登录按提示设置 root 和 agent 密码。'
        if ($client -eq '2') {
            $exe = Get-WslTerminalPath
            if (!$exe) {
                Show-WslManualInstaller $client
                return @{ Code = 2; Message = '未找到 Windows Terminal 启动别名。也可在启动菜单选 1。' }
            }
            $arguments = "-w new new-tab `"$nativeWsl`" $arguments"
        } elseif ($client -eq '3') {
            Write-Host 'START 准备便携 Zed，按需补齐 ~/.zed_server'
            $root = Get-WslPortableZed $locks $Workspace
        }
        $failure = Invoke-WslWindowsBinding $wsl
        if ($failure) { return $failure }
        if ($client -eq '3') {
            $server = Install-WslZedServer
            if ($server -eq 'Missing') { Write-Host 'OK 便携 Zed 已就绪。缺少服务端附件，Zed 可能联网下载。' }
            elseif ($server -eq 'Installed') { Write-Host 'OK 已补齐 Zed 服务端。' }
            else { Write-Host 'OK Zed 已就绪。' }
            $exe = [IO.Path]::Combine($root, 'bin', 'zed.exe')
            $data = [IO.Path]::Combine($root, 'data')
            $arguments = "--user-data-dir `"$data`" --wsl debian13-agent /home/agent"
            $guide = "请打开 Zed 内置终端。$guide"
        }
        $info = [Diagnostics.ProcessStartInfo]::new($exe, $arguments)
        $info.UseShellExecute = $false
        $info.WorkingDirectory = [IO.Path]::GetDirectoryName($exe)
        $info.EnvironmentVariables['PATH'] = [IO.Path]::GetDirectoryName($nativeWsl) + ';' + $env:PATH
        if ($client -eq '1') {
            Write-Host "  $guide"
            if ($wizardActivity -and $wizardActivity.Elapsed.TotalSeconds -ge 30) {
                Send-WslAttention '启动准备完成，请返回当前窗口登录。'
            }
        } else {
            Wait-WslWindowNotice -Client $guide "将打开 $label。" '启动准备完成'
        }
        $process = Start-WslClientProcess $info
        try {
            if ($client -eq '1') {
                $process.WaitForExit()
                $code = $process.ExitCode
                if ($wizardActivity) { $wizardActivity.Restart() }
                $message = if ($code -eq 0) { '已退出 Debian 终端（退出码=0）。' }
                           else { "当前窗口的 wsl.exe 已退出，退出码=$code。" }
                return @{ Code = $code; Message = $message }
            }
            if ($process.WaitForExit(750) -and $process.ExitCode -ne 0) { throw "启动进程退出码=$($process.ExitCode)。" }
            return @{ Code = 0; Message = "已请求 $label 打开 debian13-agent。" }
        } finally { $process.Dispose() }
    } catch {
        $detail = Format-WslDetail $_.Exception.Message
        if ($client -ne '1') {
            if ($client -eq '2' -or !$root) { Show-WslManualInstaller $client }
            $detail += ' 也可在启动菜单选 1 使用 PowerShell。'
        }
        return @{ Code = 1; Message = "$label 启动失败：$detail" }
    } finally { foreach ($stream in $locks) { $stream.Dispose() } }
}
