function Read-WslTool {
    Write-Host "`n部署 WSL 工具"
    Write-Host '选择后将校验便携包，解压到脚本旁或校验复用已有程序。不覆盖、不启动。'
    Write-Host '  1  WSL Dashboard'
    Write-Host '  2  Zed'
    Write-Host '  0  返回主菜单'
    do {
        $tool = Read-WslLine '请选择 [0 或回车返回主菜单，Q 取消并退出]' -TerminalOnly
        if ($tool -in '0','') { return '0' }
        if ($tool -in '1','2','q') { return $tool }
        Write-Host '请输入 1 或 2，或按回车返回主菜单。'
    } while ($true)
}

function Invoke-WslTool([hashtable]$Workspace) {
    $tool = Read-WslTool
    if ($tool -eq '0') { return @{ Back = $true } }
    if ($tool -eq 'q') { return @{ Cancelled = $true; Code = 0; Message = '已取消部署工具。' } }
    $locks = [Collections.Generic.List[IO.FileStream]]::new()
    try {
        if ($tool -eq '1') {
            $package = Get-WslDashboardPackage -PrepareOnly
            $entry = Open-WslDashboard $package -PrepareOnly -Workspace $Workspace
            $guide = 'WSL Dashboard 已就绪，可双击打开'
        } else {
            Write-Host 'START 校验并准备便携 Zed'
            $root = Get-WslPortableZed $locks $Workspace -PrepareOnly
            $entry = [IO.Path]::Combine($root, 'Start-Zed.cmd')
            $guide = 'Zed 已就绪，可双击连接已导入的 debian13-agent 实例'
        }
        Write-Host 'OK 便携工具校验通过，未启动。'
        return @{ Code = 0; Message = "${guide}：$(Format-WslDetail $entry)" }
    } catch {
        return @{ Code = 1; Message = "工具部署失败，未启动：$(Format-WslDetail $_.Exception.Message)" }
    } finally { foreach ($stream in $locks) { $stream.Dispose() } }
}

function Get-WslToolDirectory([string]$Name) {
    $parent = [IO.Directory]::GetParent((Get-WslFilesDirectory))
    if (!$parent -or !$parent.Exists) { throw '脚本所在目录不存在。' }
    $path = [IO.Path]::Combine($parent.FullName, $Name)
    $attributes = [IO.DirectoryInfo]::new($path).Attributes
    if ([int]$attributes -ne -1 -and (($attributes -band [IO.FileAttributes]::ReparsePoint) -or
        !($attributes -band [IO.FileAttributes]::Directory))) {
        throw '便携程序目标不是普通目录，拒绝写入或复用。'
    }
    return $path
}

function Get-WslClientRoot {
    $root = [Environment]::GetFolderPath('LocalApplicationData')
    if (![IO.Path]::IsPathRooted($root)) { throw '找不到当前用户的本地应用目录。' }
    return $root
}

function Get-WslTerminalPath {
    # 只使用当前用户的应用执行别名，不从 PATH 或当前工作目录查找 wt.exe。
    $apps = [IO.Path]::Combine((Get-WslClientRoot), 'Microsoft', 'WindowsApps')
    foreach ($name in 'Microsoft.WindowsTerminal_8wekyb3d8bbwe\wt.exe','wt.exe') {
        $path = [IO.Path]::Combine($apps, $name)
        $item = Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue
        if ($item -and !$item.PSIsContainer -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -and
            $item.LinkType -notin 'SymbolicLink','Junction') { return $path }
    }
}

function Get-WslClientPackage($Spec, [string]$Pattern) {
    if ($Spec -isnot [pscustomobject] -or $Spec.fileName -isnot [string] -or $Spec.fileName -cnotmatch $Pattern -or
        $Spec.sha256 -isnot [string] -or $Spec.sha256 -cnotmatch '\A[0-9a-fA-F]{64}\z') { throw '附件定义缺失或无效。' }
    $path = [IO.Path]::Combine((Get-WslFilesDirectory), $Spec.fileName)
    if (![IO.File]::Exists($path) -or ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
        throw '缺少普通附件文件。'
    }
    return $path
}

function Show-WslManualInstaller([string]$Client) {
    try {
        if ($Client -eq '2') {
            $spec = (Get-WslPackages).Terminal
            $pattern = '\AMicrosoft\.WindowsTerminal_[0-9]+(?:\.[0-9]+){3}_8wekyb3d8bbwe\.msixbundle\z'
        } else {
            $spec = (Get-WslPackages).Zed
            $pattern = '\Azed#[0-9]+\.[0-9]+\.[0-9]+#[0-9a-fA-F]+\.exe\z'
        }
        $path = Get-WslClientPackage $spec $pattern
        if ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'SHA-256 不符。' }
        Write-Host "  可选安装包 SHA-256 校验通过：$(Format-WslDetail $path)"
        if ($Client -eq '2') { Write-Host '  可手动双击安装 Windows Terminal，再回到启动菜单选 2。' }
        else { Write-Host '  若希望使用安装版，可手动双击安装 Zed；已有安装版则跳过。' }
    } catch { Write-Host "  未提供可核验的安装包，请勿运行未核验附件。$(Format-WslDetail $_.Exception.Message)" }
    if ($Client -eq '3') {
        Write-Host '  安装版请手动选择 Remote Projects → Add WSL Distro → debian13-agent → /home/agent，再打开内置终端。'
    }
}
