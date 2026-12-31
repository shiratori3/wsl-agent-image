function Get-WslDashboardPackage([switch]$PrepareOnly) {
    $dashboard = (Get-WslPackages).Dashboard
    $files = Get-WslFilesDirectory
    $zip = [IO.Path]::Combine($files, "WSLDashboard.$($dashboard.version).Portable.x64.zip")
    if ($PrepareOnly) {
        if (![IO.File]::Exists($zip)) { throw "缺少 Dashboard 便携包：$zip" }
        return @{ Zip = $zip }
    }
    $image = [IO.Path]::Combine($files, 'debian13-agent.tar.gz')
    if ([IO.File]::Exists($zip) -and [IO.File]::Exists($image)) {
        return @{ Zip = $zip; Image = $image }
    } else { Write-Host "需要部署文件：$(Format-WslDetail $zip) 和 $(Format-WslDetail $image)" }
}

function Start-WslDashboardProcess([string]$Exe) {
    $info = [Diagnostics.ProcessStartInfo]::new($Exe)
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($Exe)
    $info.UseShellExecute = $false
    return [Diagnostics.Process]::Start($info)
}

function Get-WslWindowApi {
    # Windows PowerShell 5.1 的 Add-Type 源码编译会落盘；仅在内存中声明所需的系统接口。
    if ($script:WslWindowApi -and $script:WslWindowApi.GetMethod('QueryFullProcessImageNameW')) { return $script:WslWindowApi }
    $name = [Reflection.AssemblyName]::new('WslDashboardWindows')
    $assembly = if ($PSVersionTable.PSEdition -eq 'Desktop') {
        [AppDomain]::CurrentDomain.DefineDynamicAssembly($name, 'Run')
    } else { [Reflection.Emit.AssemblyBuilder]::DefineDynamicAssembly($name, 'Run') }
    $type = $assembly.DefineDynamicModule($name.Name).DefineType('DashboardWindows', 'Public')
    $signatures = @{
        OpenProcess = @([IntPtr], [uint32], [bool], [uint32])
        QueryFullProcessImageNameW = @([bool], [IntPtr], [uint32], [Text.StringBuilder], [uint32].MakeByRefType())
        OpenProcessToken = @([bool], [IntPtr], [uint32], [IntPtr].MakeByRefType())
        GetTokenInformation = @([bool], [IntPtr], [int], [uint32].MakeByRefType(), [uint32], [uint32].MakeByRefType())
        CloseHandle = @([bool], [IntPtr])
        GetForegroundWindow = @([IntPtr])
        FindWindowExW = @([IntPtr], [IntPtr], [IntPtr], [IntPtr], [IntPtr])
        GetWindowThreadProcessId = @([uint32], [IntPtr], [uint32].MakeByRefType())
        GetWindowTextW = @([int], [IntPtr], [Text.StringBuilder], [int])
        GetClassNameW = @([int], [IntPtr], [Text.StringBuilder], [int])
        IsWindowVisible = @([bool], [IntPtr])
        IsIconic = @([bool], [IntPtr])
        MonitorFromWindow = @([IntPtr], [IntPtr], [uint32])
        ShowWindowAsync = @([bool], [IntPtr], [int])
        SetForegroundWindow = @([bool], [IntPtr])
    }
    foreach ($key in $signatures.Keys) {
        $signature = $signatures[$key]
        [type[]]$parameters = @()
        if ($signature.Length -gt 1) { $parameters = $signature[1..($signature.Length - 1)] }
        $library = if ($key -in 'OpenProcess','QueryFullProcessImageNameW','CloseHandle') { 'kernel32.dll' }
                   elseif ($key -in 'OpenProcessToken','GetTokenInformation') { 'advapi32.dll' }
                   else { 'user32.dll' }
        $method = $type.DefinePInvokeMethod($key, $library, 'Public, Static, PinvokeImpl',
            'Standard', $signature[0], $parameters, 'Winapi', 'Unicode')
        $method.SetImplementationFlags('PreserveSig')
    }
    $script:WslWindowApi = $type.CreateType()
    return $script:WslWindowApi
}

function Get-WslDashboardProcessInfo($Api, [int]$ProcessId) {
    # 普通进程可能读不到提升进程的 MainModule。仅请求 PROCESS_QUERY_LIMITED_INFORMATION 和 TOKEN_QUERY。
    $result = @{ Path = $null; Elevated = $null }
    $handle = $Api::OpenProcess(0x1000, $false, $ProcessId)
    if ($handle -eq [IntPtr]::Zero) { return $result }
    try {
        [uint32]$length = 32768
        $path = [Text.StringBuilder]::new([int]$length)
        if ($Api::QueryFullProcessImageNameW($handle, 0, $path, [ref]$length)) { $result.Path = $path.ToString() }
        $token = [IntPtr]::Zero
        if ($Api::OpenProcessToken($handle, 8, [ref]$token)) {
            try {
                [uint32]$elevated = 0
                [uint32]$size = 0
                if ($Api::GetTokenInformation($token, 20, [ref]$elevated, 4, [ref]$size) -and $size -eq 4) {
                    $result.Elevated = [bool]$elevated
                }
            } finally { [void]$Api::CloseHandle($token) }
        }
    } finally { [void]$Api::CloseHandle($handle) }
    return $result
}

function Get-WslDashboardVersion([string]$Path) {
    return [Diagnostics.FileVersionInfo]::GetVersionInfo($Path)
}

function Get-WslDashboardProcesses($Api, [string]$Exe) {
    $currentProcess = [Diagnostics.Process]::GetCurrentProcess()
    try { $session = $currentProcess.SessionId } finally { $currentProcess.Dispose() }
    foreach ($process in Get-Process -Name 'wsl*' -ErrorAction SilentlyContinue) {
        try {
            if ($process.SessionId -ne $session -or
                $process.ProcessName -notmatch '^WSL[ _-]?Dashboard(?:\.\d+\.\d+\.\d+\.Portable\.x64)?$') { continue }
            $info = try { Get-WslDashboardProcessInfo $Api $process.Id }
                    catch { @{ Path = $null; Elevated = $null } }
            $path = $info.Path
            $verified = $false
            if ($path) {
                if (![IO.Path]::IsPathRooted($path) -or [IO.Path]::GetFileName($path) -ne "$($process.ProcessName).exe") { continue }
                if ($path -eq $Exe) { $verified = $true }
                else {
                    $version = try { Get-WslDashboardVersion $path } catch { $null }
                    if ($version) {
                        if ($version.ProductName -ne 'WSL Dashboard' -and $version.OriginalFilename -ne 'wsldashboard.exe') { continue }
                        $verified = $true
                    }
                }
            }
            # 身份未知时，精确主窗只用于提示，不作为可操作或已成功的依据。
            if (!$verified -and !(Get-WslDashboardWindow $Api @($process.Id) -ExactOnly)) { continue }
            [pscustomobject]@{ Id = $process.Id; Path = $path; Elevated = $info.Elevated; Verified = $verified }
        } catch {
            # 单实例启动器可能在枚举期间退出，下一轮重新查找接收窗口的进程。
            continue
        } finally { $process.Dispose() }
    }
}

function Get-WslDashboardWindow($Api, [int[]]$ProcessIds, [switch]$ExactOnly, [switch]$Unique) {
    # 0.14.0 最小化到托盘后，输入法和托盘窗口可能排在隐藏主窗之前，且同属一个进程。
    $handle = [IntPtr]::Zero
    $title = [Text.StringBuilder]::new(256)
    $className = [Text.StringBuilder]::new(256)
    $fallback = $null
    for ($i = 0; $i -lt 1024; $i++) {
        $handle = $Api::FindWindowExW([IntPtr]::Zero, $handle, [IntPtr]::Zero, [IntPtr]::Zero)
        if ($handle -eq [IntPtr]::Zero) { return $fallback }
        [uint32]$owner = 0
        [void]$Api::GetWindowThreadProcessId($handle, [ref]$owner)
        if ($owner -notin $ProcessIds -or
            $Api::GetClassNameW($handle, $className, $className.Capacity) -le 0 -or
            $className.ToString() -match '^(?:#32770|MSCTFIME UI|IME)$|Tray|Message|Dialog|Event Target|ToolTip|Helper' -or
            $Api::GetWindowTextW($handle, $title, $title.Capacity) -le 0) { continue }
        $caption = $title.ToString()
        if ($caption -eq 'WSL Dashboard Main' -and $className.ToString() -eq 'Window Class') {
            if (!$Unique) { return @{ Id = $owner; Handle = $handle } }
            if ($fallback) { throw '存在多个 Dashboard 主窗口。' }
            $fallback = @{ Id = $owner; Handle = $handle }
            continue
        }
        # 其他版本可显示产品名或版本号。保留候选，继续找明确的主窗，不按标题前缀猜测。
        if (!$ExactOnly -and !$fallback -and $caption -match '^WSL[ _-]?Dashboard(?: Main)?(?:[ -]+v?\d+(?:\.\d+){1,3})?$' -and
            ($className.ToString() -eq 'Window Class' -or $Api::IsWindowVisible($handle))) {
            $fallback = @{ Id = $owner; Handle = $handle }
        }
    }
    if ($Unique) { throw '未能完成主窗口枚举。' }
    return $fallback
}

function Test-WslDashboardBuild([string]$Path, [string]$Exe, [string]$ExeHash) {
    # 只读核对已运行文件。启动始终使用外层仍持锁的便携版，不运行探测到的路径。
    try {
        if ($Path -eq $Exe) { return $true }
        return ($Path -and (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash -eq $ExeHash)
    } catch { return $false }
}

function Get-WslDashboardWindowState($Api, $Window) {
    if (!$Window) { return 'Missing' }
    $handle = $Window.Handle
    [uint32]$owner = 0
    [void]$Api::GetWindowThreadProcessId($handle, [ref]$owner)
    if ($owner -ne $Window.Id) { return 'Missing' }
    if ($Api::IsIconic($handle) -or !$Api::IsWindowVisible($handle)) { return 'Hidden' }
    if ($Api::MonitorFromWindow($handle, 0) -eq [IntPtr]::Zero) { return 'Offscreen' }
    if ($Api::GetForegroundWindow() -eq $handle) { return 'Foreground' }
    return 'Background'
}
