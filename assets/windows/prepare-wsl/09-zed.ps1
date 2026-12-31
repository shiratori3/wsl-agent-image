function Assert-WslZedPath([string]$Relative) {
    foreach ($part in $Relative.Split('/')) {
        if (!$part -or $part -match '[\\:*?"<>|\p{Cc}]|[. ]$|^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            throw '便携 Zed 包含非法相对路径。'
        }
    }
}

function Assert-WslZedTree([string]$Root, [hashtable]$Files, $Locks) {
    # 不跟随重解析点，也不遍历或修改用户的 data 内容。不可变区域不接受额外文件。
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($Root)
    $count = 0
    while ($pending.Count) {
        $dir = [IO.DirectoryInfo]::new($pending.Pop())
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Zed 目录含重解析点。' }
        foreach ($entry in $dir.GetFileSystemInfos()) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Zed 文件含重解析点。' }
            $relative = $entry.FullName.Substring($Root.Length + 1).Replace('\','/')
            if ($entry -is [IO.DirectoryInfo]) {
                if ($relative -ne 'data') { $pending.Push($entry.FullName) }
                continue
            }
            if (!$Files.ContainsKey($relative)) { throw "Zed 含清单外文件：$relative" }
            $stream = [IO.File]::OpenRead($entry.FullName)
            try {
                if ((Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ne $Files[$relative]) {
                    throw "Zed 程序文件不符：$relative"
                }
                # 已发布目录中的不可变程序一直以只读方式锁定到启动，不能在阅读提示时被换包。
                if ($null -ne $Locks) { $Locks.Add($stream); $stream = $null }
            } finally { if ($stream) { $stream.Dispose() } }
            $count++
        }
    }
    if ($count -ne $Files.Count) { throw 'Zed 程序文件缺失。' }
}

function Expand-WslZed($Archive, [string]$Root, [hashtable]$Files, [hashtable]$Workspace) {
    $stage = $Root + '.tmp-' + [guid]::NewGuid().ToString('N')
    [void][IO.Directory]::CreateDirectory($stage)
    $Workspace.Status = "待清理：$(Format-WslDetail $stage)"
    try {
        foreach ($entry in $Archive.Entries) {
            $relative = $entry.FullName -replace '/$', ''
            Assert-WslZedPath $relative
            $path = [IO.Path]::Combine($stage, $relative.Replace('/', [IO.Path]::DirectorySeparatorChar))
            if ($entry.FullName.EndsWith('/')) { [void][IO.Directory]::CreateDirectory($path); continue }
            if ($relative -notlike 'data/*' -and !$Files.ContainsKey($relative)) { throw 'Zed ZIP 含清单外文件。' }
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
            $stream = [IO.File]::Open($path, 'CreateNew', 'Write', 'None')
            try {
                $reader = $entry.Open()
                try { $reader.CopyTo($stream) } finally { $reader.Dispose() }
            } finally { $stream.Dispose() }
        }
        Assert-WslZedTree $stage $Files
        [IO.Directory]::Move($stage, $Root)
        $stage = $null
    } finally {
        if ($stage) { [IO.Directory]::Delete($stage, $true) }
        $Workspace.Status = '已清理'
    }
}

function Get-WslZedLocation {
    $spec = (Get-WslPackages).Zed.portable
    if ($null -eq $spec) { throw '本发行版尚无已核验的便携 Zed 启动器，请使用 PowerShell 或 Windows Terminal。' }
    $zip = Get-WslClientPackage $spec '\AZed-[0-9]+\.[0-9]+\.[0-9]+-Portable-x64\.zip\z'
    $root = Get-WslToolDirectory ([IO.Path]::GetFileNameWithoutExtension($zip))
    return @{ Spec = $spec; Zip = $zip; Root = $root }
}

function Get-WslPortableZed($Locks, [hashtable]$Workspace, [switch]$PrepareOnly) {
    $location = Get-WslZedLocation
    $spec = $location.Spec
    $zip = $location.Zip
    $root = $location.Root
    if ($spec.files -isnot [pscustomobject]) { throw '缺少便携 Zed 文件清单。' }
    $files = @{}
    foreach ($prop in $spec.files.PSObject.Properties) {
        Assert-WslZedPath $prop.Name
        if ($prop.Name -like 'data/*' -or $prop.Value -isnot [string] -or $prop.Value -cnotmatch '\A[0-9a-fA-F]{64}\z') {
            throw '便携 Zed 文件清单无效。'
        }
        $files.Add($prop.Name, $prop.Value)
    }
    if (!$files['Zed.exe'] -or !$files['bin/zed.exe']) { throw '便携 Zed 清单缺少程序入口。' }
    if ($PrepareOnly -and !$files['Start-Zed.cmd']) { throw '便携 Zed 清单缺少 Start-Zed.cmd。' }
    $file = [IO.File]::OpenRead($zip)
    try {
        if ((Get-FileHash -InputStream $file -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'Zed ZIP SHA-256 不符。' }
        if (![IO.Directory]::Exists($root)) {
            Add-Type -AssemblyName System.IO.Compression
            $file.Position = 0
            $archive = [IO.Compression.ZipArchive]::new($file, [IO.Compression.ZipArchiveMode]::Read)
            try { Expand-WslZed $archive $root $files $Workspace } finally { $archive.Dispose() }
        }
        Assert-WslZedTree $root $files $Locks
    } finally { $file.Dispose() }
    return $root
}

function Start-WslClientProcess($Info) {
    return [Diagnostics.Process]::Start($Info)
}
