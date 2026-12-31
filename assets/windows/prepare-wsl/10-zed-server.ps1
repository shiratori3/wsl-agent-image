function Get-WslZedServerScript {
    # 不经过登录脚本或 shell。所有文件操作都相对已打开的目录，拒绝跟随链接。
    return @'
import gzip, hashlib, os, pwd, secrets, shutil, stat, sys

mode, version, digest = sys.argv[1:]
if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != "agent":
    sys.exit("expected agent")
target = "zed-remote-server-stable-" + version
directory = os.O_DIRECTORY | os.O_NOFOLLOW

def verify(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as binary:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            sys.exit("not a regular file: " + name)
        header = binary.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[16:18] not in (b"\x02\x00", b"\x03\x00") or header[18:20] != b"\x3e\x00":
            sys.exit("not an x86_64 ELF executable: " + name)
        binary.seek(0)
        if hashlib.file_digest(binary, "sha256").hexdigest() != digest:
            sys.exit("SHA-256 mismatch: " + name)
        if not os.access(name, os.X_OK, dir_fd=folder, follow_symlinks=False):
            sys.exit("not executable: " + name)

def prepare():
    home = os.open("/home/agent", directory)
    if mode == "install":
        try:
            os.mkdir(".zed_server", 0o700, dir_fd=home)
        except FileExistsError:
            pass
    try:
        folder = os.open(".zed_server", directory, dir_fd=home)
    except FileNotFoundError:
        return "Absent"
    try:
        verify(folder, target)
        return "Ready"
    except FileNotFoundError:
        if mode == "check":
            return "Absent"
    temp = ".server-" + secrets.token_hex(16)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        # Windows PowerShell 5.1 创建标准输入流时可能先写入 UTF-8 前导字节。
        stream = sys.stdin.buffer
        if stream.peek(3).startswith(b"\xef\xbb\xbf"):
            stream.read(3)
        with os.fdopen(fd, "wb") as out, gzip.GzipFile(fileobj=stream, mode="rb") as archive:
            shutil.copyfileobj(archive, out, 1024 * 1024)
            out.flush()
            os.fchmod(fd, 0o700)
        verify(folder, temp)
        # 硬链接发布不替换任何已有目录项；并发发布时也要核实最终文件。
        try:
            os.link(temp, target, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            result = "Installed"
        except FileExistsError:
            result = "Ready"
        verify(folder, target)
        return result
    finally:
        os.unlink(temp, dir_fd=folder)

print("ZED_SERVER:" + prepare())
'@
}

function Invoke-WslZedServer($Spec, [IO.Stream]$Archive) {
    $mode = if ($Archive) { 'install' } else { 'check' }
    $script = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes((Get-WslZedServerScript)))
    $command = '-d debian13-agent -u agent --cd /home/agent --exec /usr/bin/python3 -I -S -B -c "import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))"'
    $wsl = Get-WslSystemPath
    $info = [Diagnostics.ProcessStartInfo]::new($wsl, "$command $script $mode $($Spec.version) $($Spec.binarySha256)")
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($wsl)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = Start-WslClientProcess $info
    try {
        # 同时排空两路输出。直接写底层管道，避免文本编码或换行破坏 gzip。
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $pipe = $process.StandardInput.BaseStream
        $writeError = $null
        try { if ($Archive) { $Archive.CopyTo($pipe) } }
        catch { $writeError = $_.Exception.Message }
        finally { $pipe.Close() }
        $process.WaitForExit()
        $text = $stdout.GetAwaiter().GetResult().Trim()
        $errorText = $stderr.GetAwaiter().GetResult().Trim()
        if ($process.ExitCode -ne 0 -or $text -cnotmatch '\AZED_SERVER:(Ready|Installed|Absent)\z') {
            $detail = Format-WslDetail "$errorText $text $writeError"
            throw "Zed 服务端 $mode 失败（退出码=$($process.ExitCode)）：$detail"
        }
        # 并发安装已完成时，接收端可能在写完前关闭管道；只接受已复核的 Ready。
        if ($writeError -and $Matches[1] -ne 'Ready') { throw "Zed 服务端传输失败：$writeError" }
        return $Matches[1]
    } finally { $process.Dispose() }
}

function Install-WslZedServer {
    $zed = (Get-WslPackages).Zed
    $spec = $zed.server
    if ($null -eq $spec) { return 'Missing' }
    if ($spec -isnot [pscustomobject] -or $spec.fileName -cne 'zed-remote-server-linux-x86_64.gz' -or
        $spec.version -isnot [string] -or $spec.version -cnotmatch '\A([0-9]+\.[0-9]+\.[0-9]+)\+stable\.[0-9]+\.[0-9a-f]{40}\z' -or
        $zed.portable.fileName -cne "Zed-$($Matches[1])-Portable-x64.zip" -or
        $spec.binarySha256 -isnot [string] -or $spec.binarySha256 -cnotmatch '\A[0-9a-f]{64}\z' -or
        $spec.sha256 -isnot [string] -or $spec.sha256 -cnotmatch '\A[0-9a-f]{64}\z') {
        throw 'Zed 服务端附件定义无效或与便携版版本不符。'
    }
    if (![IO.Directory]::GetFileSystemEntries((Get-WslFilesDirectory), $spec.fileName).Length) { return 'Missing' }
    $path = Get-WslClientPackage $spec '\Azed-remote-server-linux-x86_64\.gz\z'
    $archive = [IO.File]::OpenRead($path)
    try {
        if ((Get-FileHash -InputStream $archive -Algorithm SHA256).Hash -ne $spec.sha256) { throw 'Zed 服务端附件 SHA-256 不符。' }
        $state = Invoke-WslZedServer $spec
        if ($state -eq 'Ready') { return $state }
        if ($state -ne 'Absent') { throw '无法确认 Zed 服务端状态。' }
        $archive.Position = 0
        $state = Invoke-WslZedServer $spec $archive
        if ($state -notin 'Ready','Installed') { throw '未能补齐 Zed 服务端。' }
        return $state
    } finally { $archive.Dispose() }
}
