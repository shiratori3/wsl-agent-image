function Test-WslAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $principal = [Security.Principal.WindowsPrincipal]::new($identity)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } finally {
        $identity.Dispose()
    }
}

function Get-WslSystemPath {
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        throw '请在 x64 Windows 上运行。'
    }
    $directory = [Environment]::SystemDirectory
    if (-not [Environment]::Is64BitProcess -and [Environment]::Is64BitOperatingSystem) {
        $directory = [IO.Path]::Combine([IO.Path]::GetDirectoryName($directory), 'Sysnative')
    }
    [IO.Path]::Combine($directory, 'wsl.exe')
}

function Get-WslFilesDirectory {
    return [IO.Path]::Combine($PSScriptRoot, 'files')
}

function Get-WslPackages {
    $expectedPackagesHash = '@PACKAGES_SHA256@'
    $bytes = [IO.File]::ReadAllBytes([IO.Path]::Combine((Get-WslFilesDirectory), 'packages.json'))
    ConvertFrom-WslPackages $bytes $expectedPackagesHash
}

function ConvertFrom-WslPackages([byte[]]$Bytes, [string]$ExpectedHash) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($Bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($hash -ne $ExpectedHash) { throw 'packages.json SHA-256 校验失败。' }
    $json = [Text.UTF8Encoding]::new($false, $true).GetString($Bytes)
    if ($json -notmatch '\A\s*\{') { throw 'packages.json 必须是对象。' }
    $data = ConvertFrom-Json -InputObject $json -ErrorAction Stop
    $version = '\A[0-9]+\.[0-9]+\.[0-9]+\z'
    $digest = '\A[0-9a-fA-F]{64}\z'
    $dashboard = $data.dashboard
    if ($data.wsl -isnot [array] -or !$data.wsl.Length -or
        $dashboard -isnot [pscustomobject] -or
        $dashboard.version -isnot [string] -or $dashboard.version -cnotmatch $version -or
        $dashboard.zipSha256 -isnot [string] -or $dashboard.zipSha256 -cnotmatch $digest -or
        $dashboard.exeSha256 -isnot [string] -or $dashboard.exeSha256 -cnotmatch $digest) {
        throw 'packages.json 的 WSL 列表或 Dashboard 定义无效。'
    }
    $seen = @{}
    $default = $null
    $others = [Collections.Generic.List[object]]::new()
    foreach ($entry in $data.wsl) {
        if ($entry -isnot [pscustomobject] -or
            $entry.version -isnot [string] -or $entry.version -cnotmatch $version -or
            $entry.sha256 -isnot [string] -or $entry.sha256 -cnotmatch $digest -or
            $entry.default -isnot [bool] -or $entry.prerelease -isnot [bool] -or
            $seen.ContainsKey($entry.version) -or ($entry.default -and $default)) {
            throw 'packages.json 的 WSL 版本、摘要或默认项无效。'
        }
        $seen[$entry.version] = $true
        $label = "离线安装 WSL $($entry.version)"
        if ($entry.prerelease) { $label += '（预览版）' }
        $spec = @{ Name = "wsl.$($entry.version).0.x64.msi"; Label = $label; Hash = $entry.sha256 }
        if ($entry.default) { $default = $spec } else { $others.Add($spec) }
    }
    if (!$default) { throw 'packages.json 缺少默认 WSL 版本。' }
    # 可选附件只在选中对应启动方式时校验，不影响 WSL 安装与 Dashboard。
    return @{ Wsl = @($default) + $others.ToArray(); Dashboard = $dashboard; Winc = $data.winc; Terminal = $data.terminal }
}

function Get-WslMsiDefinition([string]$Source) {
    $packages = Get-WslPackages
    if ($Source -cnotmatch '\A[1-9][0-9]*\z' -or [int]$Source -gt $packages.Wsl.Length) {
        throw '未知的离线安装来源。'
    }
    return $packages.Wsl[([int]$Source - 1)]
}

function Get-WslMsiProblem([string]$Path, [string]$Hash) {
    if (![IO.File]::Exists($Path)) { return '文件缺失' }
    try {
        if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash -ne $Hash) {
            return 'SHA-256 不符'
        }
    } catch { return '无法读取' }
}

function Read-WslInstallSource([hashtable]$Options) {
    $unavailable = @{}
    Write-Host '选择 WSL 安装来源（不会自动切换或联网）'
    $entries = @()
    try { $entries = (Get-WslPackages).Wsl }
    catch { Write-Host "离线安装不可用：请检查 files/packages.json。$(Format-WslDetail $_.Exception.Message)" }
    for ($i = 0; $i -lt $entries.Length; $i++) {
        $key = [string]($i + 1)
        $spec = $entries[$i]
        $path = [IO.Path]::Combine((Get-WslFilesDirectory), $spec.Name)
        $problem = Get-WslMsiProblem $path $spec.Hash
        $status = if ($problem) { $unavailable[$key] = $true; "不可用：$problem" } else { '校验通过' }
        $default = if ($key -eq '1') { '（默认）' } else { '' }
        Write-Host "  $key  $($spec.Label)$default [$status]"
        Write-Host "     files/$($spec.Name)"
    }
    $online = [string]($entries.Length + 1)
    Write-Host "  $online  联网安装（微软官方命令）"
    if ($Options.Preview) { Write-Host '  0  退出预览' } else { Write-Host '  0  返回主菜单' }
    $prompt = if ($entries.Length) { '请选择 [回车默认 1，Q 退出]' } else { '请明确输入编号 [无默认项，Q 退出]' }
    while ($true) {
        $choice = Read-WslLine $prompt '安装来源检查结束，请返回向导选择安装方式。'
        if ($choice.Length -eq 0 -and $entries.Length) { $choice = '1' }
        if ($choice -eq '0') { $Options.Back = $true; return }
        if ($choice -eq 'q') { return }
        $index = 0
        if ($choice -cnotmatch '\A[1-9][0-9]*\z' -or ![int]::TryParse($choice, [ref]$index) -or $index -gt [int]$online) {
            Write-Host "请输入 0 到 $online 之间的编号。"; continue
        }
        if ($unavailable[$choice]) { Write-Host '该安装包不可用，请在 files 目录补齐正确文件后重新进入，或手动选择其他来源。'; continue }
        if ($choice -eq $online) { Write-Host '已选择：微软联网安装。' }
        else {
            $Options.Offline = $choice
            $spec = $entries[$index - 1]
            Write-Host "已选择：$($spec.Label)。"
        }
        return $choice
    }
}
