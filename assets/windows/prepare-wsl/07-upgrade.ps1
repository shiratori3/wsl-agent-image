function Get-WslUpgradePayload {
    $expectedUpgradeHash = 'fcd8f35c708ccbe8daf476098b5a6572f764a4f01d57be56630a759dcef8aa02'
    $path = [IO.Path]::Combine((Get-WslFilesDirectory), 'upgrade-commands.py')
    if (![IO.File]::Exists($path) -or ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint)) {
        throw '升级附件不是普通文件。'
    }
    $bytes = [IO.File]::ReadAllBytes($path)
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $hash = [BitConverter]::ToString($sha.ComputeHash($bytes)).Replace('-', '') }
    finally { $sha.Dispose() }
    if ($hash -ne $expectedUpgradeHash) { throw '升级附件 SHA-256 校验失败。' }
    return @{ Bytes = $bytes; Hash = $expectedUpgradeHash }
}

function Get-WslUpgradeNames([string]$Path) {
    $list = Invoke-WslCommand $Path '--list --quiet'
    if ($list.Code -ne 0) { throw '查询发行版失败。' }
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($name in ($list.Text -split '\r?\n')) {
        if (!$name.Length) { continue }
        # 参数始终加双引号；排除引号、路径分隔符、选项及无法明确显示的名称。
        if ($name -match '\A[-\s]|\s\z|["\\/\p{Cc}\p{Cf}\p{Zl}\p{Zp}\uFFFD]' -or
            !$seen.Add($name.Normalize())) { throw '实例名称无效或重复。' }
        $name
    }
}

function Get-WslUpgradeIdentity([string]$Name) {
    # 有注册信息时，额外防止用户确认期间注销并同名重建。
    $root = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Lxss')
    if (!$root) { return '' }
    try {
        $identity = ''
        foreach ($key in $root.GetSubKeyNames()) {
            $guid = [guid]::Empty
            if (![guid]::TryParse($key, [ref]$guid)) { continue }
            $entry = $root.OpenSubKey($key)
            try { $registered = $entry.GetValue('DistributionName') }
            finally { if ($entry) { $entry.Dispose() } }
            if ([string]::Equals($registered, $Name, [StringComparison]::OrdinalIgnoreCase)) {
                if ($identity -or ![string]::Equals($registered, $Name, [StringComparison]::Ordinal)) {
                    throw '实例注册信息不明确。'
                }
                $identity = $guid.ToString()
            }
        }
        return $identity
    } finally { $root.Dispose() }
}

function Invoke-WslUpgradeProcess([string]$Path, [string]$Name, $Payload, [string]$Token) {
    $mode = if ($Token) { "apply $Token" } else { 'probe' }
    # 不把脚本路径传给 Linux；先验证完整的二进制输入，避免截断后执行部分脚本。
    # .NET Framework 创建重定向输入的 StreamWriter 时会启用 AutoFlush，可能先写入编码前导码。
    # 只识别与控制台输入编码和附件长度都吻合的一份前导码，仍按原始附件摘要验完整字节。
    $preamble = [BitConverter]::ToString([Console]::InputEncoding.GetPreamble()).Replace('-', '')
    $bootstrap = "import hashlib,sys;b=sys.stdin.buffer.read();p=bytes.fromhex('$preamble');" +
        "b=b[len(p):] if p and len(b)==$($Payload.Bytes.Length)+len(p) and b.startswith(p) else b;" +
        "hashlib.sha256(b).hexdigest()=='$($Payload.Hash)' or sys.exit(1);exec(compile(b,'upgrade-commands.py','exec'))"
    $command = "-d `"$Name`" -u root --cd / --exec /usr/bin/python3 -I -S -B -c `"$bootstrap`" $mode"
    $info = [Diagnostics.ProcessStartInfo]::new($Path, $command)
    $info.WorkingDirectory = [IO.Path]::GetDirectoryName($Path)
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    $process = Start-WslClientProcess $info
    try {
        $stdout = $process.StandardOutput.BaseStream
        $stderr = $process.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
        $pipe = $process.StandardInput.BaseStream
        # 单行协议最多缓存 4 KiB，额外一字节用于识别超限。并行写入，避免双向管道互等。
        $buffer = [byte[]]::new(4097)
        $size = 0
        $overflow = $null
        $send = $pipe.WriteAsync($Payload.Bytes, 0, $Payload.Bytes.Length)
        $pending = $true
        try {
            while ($size -lt $buffer.Length) {
                $read = $stdout.ReadAsync($buffer, $size, $buffer.Length - $size)
                if ($pending -and [Threading.Tasks.Task]::WaitAny($send, $read) -eq 0) {
                    $pipe.Close()
                    $pending = $false
                }
                $count = $read.GetAwaiter().GetResult()
                if (!$count) { break }
                $size += $count
            }
            if ($size -eq $buffer.Length) { $overflow = $stdout.CopyToAsync([IO.Stream]::Null) }
            if ($pending) { [void][Threading.Tasks.Task]::WaitAny($send) }
        } finally { $pipe.Close() }
        $process.WaitForExit()
        if ($overflow) { $null = $overflow.GetAwaiter().GetResult() }
        $null = $stderr.GetAwaiter().GetResult()
        $null = $send.GetAwaiter().GetResult()
        if ($overflow) { throw '升级回复过长。' }
        return @{ Code = $process.ExitCode; Text = [Text.Encoding]::ASCII.GetString($buffer, 0, $size) }
    } finally { $process.Dispose() }
}

function Write-WslUpgradeField([string]$Label, [string]$Value) {
    # 非 ASCII 按每个 UTF-16 码元两列估算。续行带固定标识，不截断或拆开代理对。
    $line = $Label
    $width = ($Label -replace '[^\x00-\x7f]', 'xx').Length
    for ($i = 0; $i -lt $Value.Length; $i += $length) {
        $length = if ([char]::IsSurrogatePair($Value, $i)) { 2 } else { 1 }
        $columns = if ([int]$Value[$i] -lt 128) { 1 } else { 2 * $length }
        if ($width + $columns -gt 78) {
            Write-Host $line
            $line = '    | '
            $width = $line.Length
        }
        $line += $Value.Substring($i, $length)
        $width += $columns
    }
    Write-Host $line
}

function Show-WslUpgradeZshGuide {
    Write-Host '  个人扩展默认路径为 ~/.config/zsh/99.local.sh，自动加载，不要再手动加载。'
    Write-Host '  自定义 XDG_CONFIG_HOME 时，使用该目录下的 zsh/99.local.sh。'
}

function ConvertFrom-WslUpgradeResult($Reply, [switch]$Apply, [switch]$CleanupOnly) {
    $line = $Reply.Text -creplace '\r?\n\z', ''
    if ($Reply.Code -eq 0) {
        # 18 项各有两层，另有 13 个系统组件和 6 份元数据；全新建库还会创建 config 和 index。
        $probe = '\AUPGRADE:(?:PLAN:(?<token>[0-9a-f]{64}):(?<files>[1-9]?[0-9])|CURRENT)' +
            ':(?<from>[0-9a-f]{40}):(?<to>[0-9a-f]{40}):(?<merged>[1-9]?[0-9]):(?<kept>[1-9]?[0-9]):(?<resume>[01])(?<init>:INIT)?\z'
        if (!$Apply -and $line -cmatch $probe) {
            $limit = if ($Matches.init) { 57 } else { 55 }
            if ([int]$Matches.files -gt $limit -or ([int]$Matches.merged + [int]$Matches.kept) -gt 36 -or
                (!$Matches.token -and ($Matches.init -or $Matches.resume -ne '0' -or $Matches.from -cne $Matches.to))) {
                throw '无效升级统计或版本状态。'
            }
            if ($Matches.token -and $Matches.files -eq '0' -and $Matches.resume -ne '1') {
                throw '无效升级计划：仅中断续升允许零变更。'
            }
            return @{
                Code = 0; Token = $Matches.token; Count = [int]$Matches.files
                From = $Matches.from; To = $Matches.to; Merged = [int]$Matches.merged
                Kept = [int]$Matches.kept; Resume = $Matches.resume -eq '1'; Init = [bool]$Matches.init
            }
        }
        if ($Apply -and $line -cmatch '\AUPGRADE:UPDATED\z') {
            if ($CleanupOnly) {
                return @{ Code = 0; Message = '已核验并清理待决事务，未重新升级。旧备份仍需单独核对。' }
            }
            return @{ Code = 0; Message = '离线升级完成。Zsh 配置在新终端生效。请用 just -g 查看命令。' }
        }
    } elseif ($Reply.Code -eq 2) {
        if ($line -cmatch '\AUPGRADE:UNSUPPORTED\z') {
            return @{ Code = 2; Message = '所选实例不支持此升级。请核对镜像版本。' }
        }
        if ($line -cmatch '\AUPGRADE:CHANGED\z') {
            return @{ Code = 2; Protect = $true; Message = "实例状态已变化，不能据此判断哪些文件已写入。`n请维护者先核对原进程、实例身份和配置变化，再决定能否重新检查。" }
        }
        if ($line -cmatch '\AUPGRADE:BASELINE\z') {
            return @{ Code = 2; Message = "无法识别原版或已安装的官方历史。请维护者核对基线。`n不要盲目建库或借用其他实例的模板历史。" }
        }
        if ($line -cmatch '\AUPGRADE:SOURCE\z') {
            return @{ Code = 2; Message = "chezmoi 来源目录缺失或不安全。`n请保留活动配置和备份，请维护者核对来源目录、属主和权限，不要自行重建。" }
        }
        if ($line -cmatch '\AUPGRADE:REPOSITORY\z') {
            return @{ Code = 2; Message = "无法确认是安全空仓，或仓库异常、缺少索引，不适合自动建库。`n请保留 .git、索引、来源、活动配置和备份，交维护者核对。`n不要手动 git init、重置索引或删除锁文件。" }
        }
        if ($line -cmatch '\AUPGRADE:BRANCH\z') {
            return @{ Code = 2; Message = "分支冲突或仓库状态不兼容。`n请保留并核对 main、stable、latest 和暂存区及未提交修改。`n先查未完成的 Git 操作，不要强制切换、重置或删除分支与锁。" }
        }
        if ($line -cmatch '\AUPGRADE:PENDING\z') {
            return @{ Code = 2; Protect = $true; Message = "遗留升级事务不符或尚待核对，不能自动续升。`n请保留 /etc/.debian13-upgrade-pending.json 和相关锁。" }
        }
        if ($line -cmatch '\AUPGRADE:(CONFLICT|DEPENDENCY|MERGE|MISSING)(?::([A-Za-z0-9._@+/-]+))?\z') {
            $kind = $Matches[1]
            $file = $Matches[2]
            if (!$file -and $kind -ne 'CONFLICT') { throw '缺少升级路径。' }
            if ($file) {
                if ($file -match '(?:\A|/)\.{0,2}(?:/|\z)') { throw '无效升级路径。' }
                if ($kind -eq 'DEPENDENCY') {
                    Write-WslUpgradeField '  所需路径：/' $file
                    return @{ Code = 2; Message = '缺少升级所需的能力。请核对上述路径及依赖版本。' }
                }
                if ($kind -eq 'MISSING') {
                    Write-WslUpgradeField '  缺失路径：/' $file
                    return @{ Code = 2; Message = "旧配置缺失，无法判断是否有意删除，不自动补写。`n请保留现场和备份，交维护者比对来源与活动配置，不要盲目恢复。" }
                }
                Write-WslUpgradeField '  冲突文件：/' $file
                if ($kind -eq 'MERGE') {
                    Write-Host '  请分别备份来源和活动文件，对照上次与新版模板。不要用配置恢复代替合并。'
                    if ($file -cin 'home/agent/.zshrc','home/agent/.local/share/chezmoi/dot_zshrc') {
                        Write-Host '  请检查文件是否缺失，先备份并比对旧 .zshrc 和对应的 chezmoi 来源。'
                        Show-WslUpgradeZshGuide
                        return @{ Code = 2; Message = '.zshrc 或其来源无法安全合并，未覆盖现有文件。' }
                    }
                    if ($file -cin 'home/agent/.config/zsh/50.aliases.sh','home/agent/.local/share/chezmoi/dot_config/zsh/50.aliases.sh') {
                        Write-Host '  请检查新增片段 50.aliases.sh 是否与个人文件同名，不要直接删除。'
                        Show-WslUpgradeZshGuide
                    }
                    return @{ Code = 2; Message = '来源或活动文件无法安全合并，已保留原件。请先核对差异。' }
                }
            }
            return @{ Code = 2; Message = "文件或路径状态冲突，未覆盖冲突项。`n请保留原件，核对类型、属主和权限，不要强制覆盖。" }
        }
    } elseif ($Reply.Code -eq 1) {
        if ($Apply -and $line -cmatch '\AUPGRADE:CLEANUP_FAILED\z') {
            $message = if ($CleanupOnly) { '核验通过，但待决事务未完全清理。不要重复清理。' }
                       else { '已更新且验证通过，新版已生效，但未完全清理。不要重复升级。' }
            return @{ Code = 1; Protect = $true; Message = $message }
        }
        if ($Apply -and $line -cmatch '\AUPGRADE:ROLLBACK_FAILED\z') {
            return @{ Code = 1; Protect = $true; Message = '操作失败，回滚不完整。现场可能只恢复了一部分，请停止写入。' }
        }
        if ($line -cmatch '\AUPGRADE:FAILED\z') {
            if (!$Apply) { return @{ Code = 1; Message = '只读检查失败，请核对实例和升级附件。' } }
            $message = if ($CleanupOnly) { '清理失败，待决事务状态需核对。' } else { '升级执行失败，需核对文件和事务状态。' }
            return @{ Code = 1; Protect = $true; Message = $message }
        }
    }
    throw '升级结果无效。'
}

function Show-WslUpgradeSummary([string]$Name, $Plan) {
    # 把本次决定所需的信息放在提示前；答错重显，避免长说明把目标和风险推出屏幕。
    Write-WslUpgradeField '  目标实例：' $Name
    $from = $Plan.From.Substring(0, 12)
    $to = $Plan.To.Substring(0, 12)
    if ($from -ceq $to -and $Plan.From -cne $Plan.To) {
        Write-Host "  原模板版本：  $($Plan.From)"
        Write-Host "  目标模板版本：$($Plan.To)"
    } else { Write-Host "  模板版本：$from → $to" }
    $resume = if ($Plan.Resume) { '是' } else { '否' }
    Write-Host "  中断续升：$resume。实际待写 $($Plan.Count) 个文件（含变更的版本元数据）。"
    Write-Host "  三方合并 $($Plan.Merged) 个文件，仅用户修改的文件保留 $($Plan.Kept) 个。"
    if (!$Plan.Token) { return }
    if ($Plan.Count -eq 0) {
        Write-Host '  只核验并清理上次的待决事务，不重写组件、配置或分支。'
    } else {
        if ($Plan.Init) {
            if ($Plan.Resume) { Write-Host '  本次将离线建立本地配置历史；续升时若已建立，则只复核。' }
            else { Write-Host '  本次将离线建立本地配置历史。' }
            Write-Host '  stable 基于可信旧版官方模板，latest 对照官方新版。不提交个人内容。'
        }
        Write-Host '  警告：13 个专属系统组件中有差异的直接覆盖，自改内容会丢失。'
    }
    Write-Host '  请先关闭配置中心、停止改动文件并备份实例。'
    if ($Plan.Resume) {
        Write-Host '  旧备份可能含私人配置，续升后仍需维护者核对，不要批量删除。'
    }
}

function Invoke-WslUpgradeMenu {
    Write-Host "`nSTART 离线升级已有实例的受管命令与官方配置"
    $failure = '无法核对实例列表。请检查 WSL 和实例名称是否有效、唯一。'
    $applying = $false
    try {
        $path = Get-WslSystemPath
        if ((Get-WslRuntime $path 6>$null) -ne '服务和内核已安装') {
            return @{ Code = 2; Message = '现代 WSL 尚未就绪，请返回主菜单选 1 排查。' }
        }
        $names = @(Get-WslUpgradeNames $path)
        if (!$names.Count) { return @{ Code = 2; Message = '未找到 WSL 实例，请先导入。' } }
        Write-Host 'OK 已列出 WSL 实例。请只选择由本镜像导入且可信的实例。'
        Write-Host '  将以实例内的 root 身份进行只读检查，可能启动所选实例和自启服务。'
        for ($i = 0; $i -lt $names.Count; $i++) { Write-WslUpgradeField "  $($i + 1)  " $names[$i] }
        do {
            $choice = Read-WslLine '输入一个实例编号 [无默认，0 返回，Q 退出]'
            if ($choice -eq '0') { return @{ Back = $true } }
            if ($choice -eq 'q') { return @{ Cancelled = $true; Code = 0; Message = '已取消升级。' } }
            $index = ConvertTo-WslNumber $choice
            if ($index -and $index -le $names.Count) { break }
            Write-Host "请输入 1 到 $($names.Count) 之间的一个编号，或输入 0 返回、Q 退出。"
        } while ($true)
        $name = $names[$index - 1]
        $identity = Get-WslUpgradeIdentity $name
        Write-Host 'START 校验 files/upgrade-commands.py'
        $failure = '升级附件缺失或 SHA-256 校验失败。请核对交付包。'
        $payload = Get-WslUpgradePayload
        Write-Host 'OK 校验通过。'
        Write-WslUpgradeField 'START 只读检查：' $name
        $failure = '无法确认检查结果。请核对实例和升级附件。'
        $plan = ConvertFrom-WslUpgradeResult (Invoke-WslUpgradeProcess $path $name $payload)
        if ($plan.Code -ne 0) { return $plan }
        Write-Host 'OK 只读检查完成。'
        if (!$plan.Token) {
            Show-WslUpgradeSummary $name $plan
            return @{ Code = 0; Message = '已匹配交付包的模板版本，保留本地自定义，无需升级。' }
        }
        $cleanup = $plan.Count -eq 0
        $action = if ($cleanup) { '清理待决事务' } else { '升级' }
        if (!$cleanup) {
            Write-Host '  更新受管命令、Zsh 和用户单元。chezmoi 来源和活动配置分别三方合并。'
            if (!$plan.Init) {
                Write-Host '  stable 为工作分支，保留 main。latest 仅供对照 18 项官方模板。'
                Write-Host '  保留历史和工作修改，不自动提交或重置暂存区。'
            }
            Write-Host '  不动凭据、项目、个人设置、.p10k.zsh 和 99.local.sh。'
            Write-Host '  不重装系统，不升级 Debian 软件包或应用本体，不重跑初始化。'
            Write-Host '  不重启服务。内存与共享服务变更在用户管理器重载、服务下次启动后生效。'
        }
        Write-Host '  组件清单见 files/快速开始.md，排障见 files/常见问题与排障.md。'
        $prompt = if ($cleanup) { '确认仅清理待决事务？' } else { '确认升级此实例？' }
        do {
            Show-WslUpgradeSummary $name $plan
            $answer = Read-WslLine "$prompt [y/N，回车取消，Q 退出]" '检查已结束，请核对计划再确认。'
            if ($answer -match '\A[ynq]?\z') { break }
            Write-Host '请输入 Y、N 或 Q。回车默认取消。'
        } while ($true)
        if ($answer -ne 'y') {
            return @{ Cancelled = $true; Back = ($answer -ne 'q'); Code = 0; Message = "已取消$action，本次未写入。" }
        }
        Write-WslUpgradeField "START 复核并${action}：" $name
        $failure = "无法复核实例，未执行$action。"
        if ([array]::IndexOf(@(Get-WslUpgradeNames $path), $name) -lt 0 -or
            (Get-WslUpgradeIdentity $name) -cne $identity) {
            return @{ Code = 2; Message = '所选实例已消失或身份变化，请重新选择。' }
        }
        $applying = $true
        $failure = "${action}结果未知。无法确认执行或回滚状态，请停止写入。"
        $result = ConvertFrom-WslUpgradeResult (Invoke-WslUpgradeProcess $path $name $payload $plan.Token) -Apply -CleanupOnly:$cleanup
        if ($result.Code -eq 0) { Write-Host "OK ${action}核验通过。" }
        return $result
    } catch [IO.EndOfStreamException] { throw }
    catch { return @{ Code = 1; Message = $failure; Protect = $applying } }
}
