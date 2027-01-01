function Assert-WslWincPath([string]$Relative) {
    foreach ($part in $Relative.Split('/')) {
        if (!$part -or $part -match '[\\:*?"<>|\p{Cc}]|[. ]$|^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)') {
            throw '便携 Winc 包含非法相对路径。'
        }
    }
}

function Assert-WslWincData([string]$Root, [switch]$Initialize) {
    # 没有 data 会改用宿主目录；没有配置时可能从宿主导入。启动前再次检查。
    $data = [IO.Path]::Combine($Root, 'data')
    foreach ($path in $Root, $data) {
        $dir = [IO.DirectoryInfo]::new($path)
        if (!$dir.Exists -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Winc 便携目录或 data 缺失或为重解析点，拒绝使用。'
        }
    }
    $config = [IO.Path]::Combine($data, 'config.json')
    $attributes = [IO.FileInfo]::new($config).Attributes
    if ([int]$attributes -eq -1 -and $Initialize) {
        $stream = [IO.File]::Open($config, 'CreateNew', 'Write', 'None')
        try { $stream.Write([Text.Encoding]::UTF8.GetBytes('{}'), 0, 2) }
        finally { $stream.Dispose() }
    } elseif ([int]$attributes -eq -1 -or ($attributes -band [IO.FileAttributes]::ReparsePoint) -or
        ($attributes -band [IO.FileAttributes]::Directory)) {
        throw 'Winc data/config.json 缺失或不是普通文件，拒绝使用。'
    }
}

function Assert-WslWincTree([string]$Root, [hashtable]$Files, $Locks, [switch]$Initialize) {
    # data 内只核对随包说明，不枚举用户文件。不可变区域不接受额外文件。
    $pending = [Collections.Generic.Stack[string]]::new()
    $pending.Push($Root)
    $remaining = $Files.Clone()
    while ($pending.Count) {
        $dir = [IO.DirectoryInfo]::new($pending.Pop())
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Winc 目录含重解析点。' }
        $pattern = if ($dir.FullName -eq [IO.Path]::Combine($Root, 'data')) { 'README.txt' } else { '*' }
        foreach ($entry in $dir.GetFileSystemInfos($pattern)) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Winc 文件含重解析点。' }
            $relative = $entry.FullName.Substring($Root.Length + 1).Replace('\','/')
            if ($entry -is [IO.DirectoryInfo]) {
                if ($Files.ContainsKey($relative)) { throw "Winc 文件被目录替代：$relative" }
                $pending.Push($entry.FullName)
                continue
            }
            if (!$remaining.ContainsKey($relative)) { throw "Winc 含清单外或重复文件：$relative" }
            $stream = [IO.File]::OpenRead($entry.FullName)
            try {
                if ((Get-FileHash -InputStream $stream -Algorithm SHA256).Hash -ne $Files[$relative]) {
                    throw "Winc 程序文件不符：$relative"
                }
                # 已发布目录中的不可变程序一直以只读方式锁定到启动，不能在阅读提示时被换包。
                if ($null -ne $Locks) { $Locks.Add($stream); $stream = $null }
            } finally { if ($stream) { $stream.Dispose() } }
            $remaining.Remove($relative)
        }
    }
    if ($remaining.Count) { throw 'Winc 程序文件缺失。' }
    Assert-WslWincData $Root -Initialize:$Initialize
}

function Expand-WslWinc($Archive, [string]$Root, [hashtable]$Files, [hashtable]$Workspace) {
    $stage = $Root + '.tmp-' + [guid]::NewGuid().ToString('N')
    [void][IO.Directory]::CreateDirectory($stage)
    $Workspace.Status = "待清理：$(Format-WslDetail $stage)"
    try {
        foreach ($entry in $Archive.Entries) {
            $relative = $entry.FullName
            if ($relative.EndsWith('/')) { throw 'Winc ZIP 不接受目录项。' }
            # 旧版 .NET Framework 可能没有此属性；始终只按清单新建普通文件，不还原 ZIP 属性。
            if ($entry.PSObject.Properties['ExternalAttributes']) {
                $attributes = $entry.ExternalAttributes
                $unixType = ($attributes -shr 16) -band 0xF000
                if ($unixType -notin 0,0x8000 -or ($attributes -band [IO.FileAttributes]::Directory) -or
                    ($attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    throw 'Winc ZIP 包含非普通文件属性。'
                }
            }
            Assert-WslWincPath $relative
            if (!$Files.ContainsKey($relative)) { throw 'Winc ZIP 含清单外文件。' }
            $path = [IO.Path]::Combine($stage, $relative.Replace('/', [IO.Path]::DirectorySeparatorChar))
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
            $stream = [IO.File]::Open($path, 'CreateNew', 'Write', 'None')
            try {
                $reader = $entry.Open()
                try { $reader.CopyTo($stream) } finally { $reader.Dispose() }
            } finally { $stream.Dispose() }
        }
        Assert-WslWincTree $stage $Files -Initialize
        [IO.Directory]::Move($stage, $Root)
        $stage = $null
    } finally {
        if ($stage) { [IO.Directory]::Delete($stage, $true) }
        $Workspace.Status = '已清理'
    }
}

function Get-WslWincLocation {
    $spec = (Get-WslPackages).Winc
    if ($null -eq $spec) { throw '本发行版尚无已核验的便携 Winc 启动器，请使用 PowerShell 或 Windows Terminal。' }
    $zip = Get-WslClientPackage $spec '\AWinc-[0-9]+\.[0-9]+\.[0-9]+-windows-x64-portable\.zip\z'
    $root = Get-WslToolDirectory ([IO.Path]::GetFileNameWithoutExtension($zip))
    return @{ Spec = $spec; Zip = $zip; Root = $root }
}

function Get-WslPortableWinc($Locks, [hashtable]$Workspace) {
    $location = Get-WslWincLocation
    $spec = $location.Spec
    $zip = $location.Zip
    $root = $location.Root
    if ($spec.files -isnot [pscustomobject]) { throw '缺少便携 Winc 文件清单。' }
    $files = @{}
    foreach ($prop in $spec.files.PSObject.Properties) {
        Assert-WslWincPath $prop.Name
        if (($prop.Name -like 'data/*' -and $prop.Name -cne 'data/README.txt') -or
            $prop.Value -isnot [string] -or $prop.Value -cnotmatch '\A[0-9a-fA-F]{64}\z') {
            throw '便携 Winc 文件清单无效。'
        }
        $files.Add($prop.Name, $prop.Value)
    }
    if (!$files['winc.exe'] -or !$files['winc-server-Linux-x86_64'] -or !$files['data/README.txt']) {
        throw '便携 Winc 清单缺少程序、内置服务端或便携目录说明。'
    }
    $file = [IO.File]::OpenRead($zip)
    try {
        if ((Get-FileHash -InputStream $file -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'Winc ZIP SHA-256 不符。' }
        $reuse = [IO.Directory]::Exists($root)
        if (!$reuse) {
            Add-Type -AssemblyName System.IO.Compression
            $file.Position = 0
            $archive = [IO.Compression.ZipArchive]::new($file, [IO.Compression.ZipArchiveMode]::Read)
            try { Expand-WslWinc $archive $root $files $Workspace } finally { $archive.Dispose() }
        }
        Assert-WslWincTree $root $files $Locks -Initialize:$reuse
    } finally { $file.Dispose() }
    return @{ Root = $root; Files = $files }
}

function Start-WslClientProcess($Info) {
    return [Diagnostics.Process]::Start($Info)
}
