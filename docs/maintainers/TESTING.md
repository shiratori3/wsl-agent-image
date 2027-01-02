# 测试与交付验收

[首页](../../README.md) · [贡献指南](../../CONTRIBUTING.md) · [实例手册](../INSTANCE.md)

离线模拟、制品核验和实机验收应分开记录。只做文档调整时可从[定向回归](#只检查文档与预览)开始；[实机验收](#验收最终交付包)不是默认测试步骤。

本文说明测试会读写哪些数据，不授予操作权限。自动化维护仍须遵守 [AGENTS.md](../../AGENTS.md#母版与交付边界) 的范围和分项授权要求，尤其不能把导入许可视为注销许可。

测试按发行版和 `core`、`agent`、`full` 分别记录；10 件或 15 件是附件规格，不代表档位。`image.py verify` 须传与归档一致的 `--distro` 和 `--profile`，省略档位为 Full。锁定基线的可信摘要、配方失效及调用见[构建指南](../../BUILD.md#锁定系统基线)；静态核验不代替实际构建或实机验收。

受限无特权归档路径的[接口和边界](../../BUILD.md#受限无特权归档路径)单独记录：`--seed-sha256` 核对同产品完整 Core 的独立归档摘要；[Debian 瘦种子](PUBLIC-CORE.md)分别用 `--public-release-sha256` 核对登记记录，或用 `--public-seed-sha256` 核对未发布可信种子归档。三者严格互斥，还须核对投影标记、延后项缺席与 Docker 通知。各路径都检查只读缓存和输出档位，再用匹配目标及档位的 `image.py verify`。Full 还须用独立可信的清单摘要执行 `verify-runtime`；核对普通账号、Linux x86_64 和 `libseccomp.so.2`，默认强制 Landlock ABI ≥ 6，失败不自动回退。仅无敏感数据的临时隔离环境可显式选择[例外及代价](PUBLIC-CORE.md#full-从空缓存生成)，仍强制 seccomp。Core、Agent 不接受运行层。运行层校验与归档校验分别记录，不能凭同目录清单建立信任。

旧种子核对独立签核、OCI 清单和版本化归档契约，不用当前源码反推历史配方；新 Full 运行层按当前锁重新生成并独立记录摘要，不得沿用旧摘要。历史结果不证明当前版本已实测。

`docker-locked` 投影另核对实际 Core 构建出处、锁、后端配方和独立 Core 摘要，再分别记录投影、OCI 和审核绑定；不得借用 `mkosi-v26` 的结果或签核。静态通过不证明出处或发布授权，也不自动授权 Colab。

Debian 13 的[源码附件](audit/debian-core-system.md#源码附件发布路径)与[公开种子上传](PUBLIC-CORE-MAINTAINER.md#公开包上传)均有离线检查，首次线上发布结果见[审核记录](audit/debian-core.md)。源码附件公开授权须在手动派发前取得；作业核对草稿后自动公开并匿名回读，公开后回读失败不能当作未公开。上传预检、正式授权、实际上传、登记及回读分别记录，任何一步都不代替其他步骤。

Colab 已完成 Debian 三档公开装配与静态验收，历史 Core 跨端清单严格比较仍未通过。`e95c170` 的 Full 测试中默认门禁因 Landlock `ENOSYS` 停止，显式例外后生成运行层，并完成 Debian 公开种子和本人私有 Ubuntu Core 的 Full 静态装配与校验。请区分[各版本实测范围](PUBLIC-CORE-MAINTAINER.md#消费与实测背景)：这不等于 WSL 实装，也不覆盖 Windows PowerShell 5.1 实机、真实供应商账号登录或 Ubuntu 完整镜像实装。

这些是静态检查，不执行 chroot 中 `just` 动态导航或 WSL，不能报告为 Docker 动态验收、WSL 服务或完整流程实机通过；普通账号输出须使用可信私有父目录。

### Ubuntu 本地装配实测

在 `721d6a3` 上，使用本地缓存断网构建了 Docker 锁定 Core，投影为[本地瘦种子](../../BUILD.md#ubuntu-本地瘦种子)，再无 Docker 装配 Core、Agent 和 Full。Full 直接复用已核验的双发行版运行层。三档均通过 `image.py verify` 和 `sha256sum -c`。

原 Core、种子和三档归档中的 `ping`、`snap-confine`、`gst-ptp-helper` 程序摘要与 `security.capability` 原始字节均一致。946 件应用原件全部来自本地缓存。该次未全量下载 [1,096 件对应源码](../../SOURCES.md#ubuntu-本地使用与源码审计)，未做 Colab 或 WSL 实机验收；后续 `e95c170` 的 Colab Full 静态结果见上文。

## Debian 三档性能与实机采集

选档先看压缩体积和自启项。**历史 RootFS 不是当前 Notebook 的 ZIP**，也不能据此估算导入后的磁盘占用。

| 指标 | Core | Agent | Full |
| --- | ---: | ---: | ---: |
| 历史同批 RootFS（字节） | 893,205,718 | 1,153,970,962 | 2,148,728,338 |
| 默认启用的应用用户服务（个） | 0 | 0 | 2 |
| 公开路线空缓存：种子（字节） | 337,164,131 | 337,164,131 | 337,164,131 |
| 另需预取的缓存对象（件） | 23 | 30 | 946 |
| 空缓存总下载流量 | 未记录 | 未记录 | 未记录 |
| 构建峰值磁盘 | 未采样 | 未采样 | 未采样 |
| Notebook 可用空间门槛（GiB，基础包 / 完整包） | 6 / 9 | 6 / 9 | 16 / 19 |
| 导入并初始化后磁盘（字节） | 待 Windows 实机采集 | 待 Windows 实机采集 | 待 Windows 实机采集 |
| 冷启动（毫秒） | 待 Windows 实机采集 | 待 Windows 实机采集 | 待 Windows 实机采集 |
| 空闲内存（字节） | 待 Windows 实机采集 | 待 Windows 实机采集 | 待 Windows 实机采集 |

- 体积来自以 `995adb6` 为起点的本地《锁定系统基线与 Profile 验收》记录，Docker `--reproduce` 同一 Debian 基线恢复，三份 `debian-13-v2-{core,agent,full}-1` 均通过 `image.py verify`，归档摘要前缀依次为 `41d6d282`、`9e849cd7`、`06b67268`。原件已清理，数值只用于同批比较，不能作为下载校验值。
- [自启链接](../../image.py)仅统计出厂 `default.target.wants` 中的应用。Full 为 Paseo 和 Magpie Web；按需启动的 OpenCode 不计。三档都有系统 DNS 服务，Docker 默认不自启。启用数不等于运行中的进程数。
- [公开种子登记](audit/debian-core-b86471a.json)与[预取范围](PUBLIC-CORE-MAINTAINER.md#消费与实测背景)属于另一条装配路线。对象数含两个 Git bundle，Full 另含 882 个 npm 对象；不含源码和可选 Windows 附件。对象数量、缓存留存量和[预检门槛](../../notebooks/build-debian-wsl.ipynb)都不是流量或磁盘峰值。补测时应在独占环境分档清点网络接收字节，并采样工作盘相对开工前的最大已用增量，注明采样间隔及是否附带 Windows 附件。

<details>
<summary>历史三档比对记录（不是当前发行摘要）</summary>

`D=debian-13`，`P` 依次为 `core`、`agent`、`full`。`B` 是锁定基线目录，`H` 是其 `baseline.json` 摘要，`OUT` 为各档独立新目录，`ARCHIVE` 是其中的 `files/debian13-agent.tar.gz`。基线复核、恢复构建和三次归档校验均正常退出。以下为留存日志摘录，原工作树并非纯净的 `995adb6` 检出。

```bash
bash build.sh --distro "$D" --verify-baseline "$B" --baseline-sha256 "$H"
bash build.sh --distro "$D" --profile "$P" --baseline "$B" --baseline-sha256 "$H" --reproduce "$OUT"
python3 -IB image.py verify --distro "$D" --profile "$P" "$ARCHIVE"
```

```text
baseline.json  49a8d1429a150d90d4782ed2235eb25e794aba179b4aad2d70dae064d7d737c5
Core           41d6d28271f6efd1c9f6564f6d4a38f4d063412933dd718a8ecd1436a68233ec
Agent          9e849cd7012cc3bd675b79b5037582a14e08811a9827e04d427e23c9d894ce63
Full           06b6726806f3ea486bc417ef6fe9c0600754c24cf261ddd7873d255403f174c4
```

</details>

### 在 Windows 采集一次

先验收 Debian Agent，再验收 Debian Full。分别用不同实例名完成首次改密与配置，保存工作、退出所有 WSL 终端，确认其他应用也不再使用 WSL，等待共享虚拟机完全退出。用 **64 位 Windows PowerShell** 在可信源码根目录运行下列命令，替换成实际注册名（区分大小写）：

```powershell
.\scripts\measure-wsl.ps1 -Distro debian13-agent -StartTrustedInitialized -IdleSeconds 30 -Json
```

[采集脚本](../../scripts/measure-wsl.ps1)只查询状态并启动指定的已初始化可信实例，不修改设置、不提权、不停止实例。启动会触发自身服务和日志写入。采样期间不要打开其他实例或运行负载。无法确认冷启动时不记录，排除干扰后重试。

冷启动判定不是原子操作。脚本复核内核运行时间、启动标识和 PID 1 启动时间，但可能漏掉瞬时并发或首次读取标识前的重启。固定等待不保证真正空闲。若有干扰请丢弃该次结果；命令超时后先核对实例状态。

记录 Windows、WSL、硬件、内存限制、插件及服务设置和归档摘要。相同条件下每档独立冷启动三次，保留 JSON，报告中位数。`VhdxFileLengthBytesBeforeStart` 是启动前 VHDX 文件长度，不是宿主实际分配量；`LinuxRootDfUsedBytes` 是根分区已用量。`ColdStartToTrueMs` 计到 `/bin/true` 返回，不代表服务就绪。`IdleUsedBytes` 为等待后共享虚拟机的 `MemTotal - MemAvailable`，不是单个应用占用；`VmmemWSLWorkingSetBytes` 为可选宿主工作集，缺失不记为零。

## 开发验证

对[独立预取入口](PUBLIC-CORE.md#补齐缓存并离线装配)的测试应使用本地替身，不请求真实上游。核对三档普通原件数分别为 21、28、62，各含额外两个固定提交的 Git bundle；仅 Full 选择 882 个 npm 内容对象。真实缓存只读验收可在仓库根执行：

```bash
set -euo pipefail
for p in core agent full; do
  python3 -IBS scripts/prefetch_public.py --profile "$p" \
    --cache "$PWD/.tmp/debian13-agent-reproduce" --check-only
done
```

记录缓存文件内容、属主、模式和修改时间的前后指纹，不能把缓存命中当作从空缓存下载成功。另按已发布摘要核对登记记录，并用外部可信 `RUNTIME_SHA256` 运行 `verify-runtime`；普通预取的技能裁剪、运行层生成和离线装配需分别验收。

在源码根目录运行，Shell 语法检查按实际改动选择。完整测试会写入临时目录，部分用例会创建临时 Git 仓库和合成提交。不能创建仓库时不要运行全量发现；只检查目标可用[首页的两条静态检查命令](../../README.md#本地检查与预览)。验证实例命令解析时请将 `just`（Debian 13 为 1.40）放入 `PATH`，否则跳过该项测试：

```bash
python3 -B -m unittest discover -s tests -v
bash -n build.sh
bash -n lib/base.sh
bash -n lib/reproduce.sh
bash -n lib/system-cache.sh
bash -n lib/provision-apps.sh
bash -n assets/setup/clash-bridge.sh
# 使用校验过的附件测试上游脚本与 yq，网络、转换器和用户服务使用替身
CLASH_TEST_ASSETS=/path/to/components python3 -B -m unittest discover -s tests -p test_clash_bridge.py
# 可选：只读复用含 cache 和 built-using 的库存，另需约 600 MiB 临时空间
DEBIAN_SOURCE_CACHE=/path/to/inventory python3 -B -m unittest discover -s tests -p test_debian_sources_release.py
# 只检查恢复脚本的 Bash 语法，不发送任何信号
bash -n assets/base/wslg-restart
```

`bash -n` 不验证 WSLg 进程识别、信号处理或窗口恢复。封包测试检查的是脚本内容与安装位置，也不是行为测试。实际恢复会断开所有发行版的 WSLg 图形窗口；先保存工作，不要把恢复命令当作语法检查。

### 只检查文档与预览

以下用例只用模拟输入、内存渲染或合成文件，不要求导入 WSL 或构建真实镜像：

```bash
python3 -B -m unittest discover -s tests -p 'test_preview*.py'
(
  cd tests || exit 1
  python3 -B -m unittest test_image.ImageTests.test_document_templates_and_optional_winc \
    test_image.ImageTests.test_pack_and_verify_excludes_transient_data \
    test_image.ImageTests.test_ubuntu_pack_verify_and_cross_product \
    test_upgrade_payload.PayloadTests.test_shipped_guide_covers_direct_overwrites
)
```

档位、基线和精简升级变更时，按实际改动另选 `test_baseline.py`、`test_profile_inputs.py`、`test_profile_image.py`、`test_profile_upgrade.py` 和 `test_lean_runtime.py`；每个用例的文件写入与环境要求须先核对。检查两发行版各档位的四份交付文档和链接；模拟结果不证明真实归档、Windows 或 WSL 可运行。

### Windows 向导模拟

PowerShell 7 使用 `pwsh`，Linux 也用此入口。下列命令不执行真实 Windows 安装：

```bash
pwsh -NoProfile -NonInteractive -File tests/test_prepare_wsl.ps1
pwsh -NoProfile -NonInteractive -File tests/test_preview_wsl.ps1
```

Windows PowerShell 5.1 请在 Windows 上使用系统解释器，不要把 `pwsh` 当作 5.1：

```powershell
powershell.exe -NoProfile -NonInteractive -File .\tests\test_prepare_wsl.ps1
powershell.exe -NoProfile -NonInteractive -File .\tests\test_preview_wsl.ps1
```

改 Windows 向导时，按[Windows 测试约定](../../BUILD.md#windows-测试隔离)准备隔离目录，保留 `Prepare-WSL.ps1`、`files/packages.json` 和 `tests/test_prepare_wsl.ps1` 的相对位置。运行预览回归时，还需按原目录结构复制 `scripts/preview.ps1` 和 `tests/test_preview_wsl.ps1`。分别用 Windows PowerShell 5.1 和 PowerShell 7 运行模拟测试。已有 WSL 或 `.wslconfig` 的机器用 `-Preview` 复查首次安装交互，不移走真实配置。

`tests/test_prepare_wsl_bat.py` 只检查启动命令、参数传递和退出码处理。双击 BAT 会启动真实 Windows 向导，检查系统组件时可能触发 UAC。实机测试使用含空格的隔离目录，确认进入同一菜单、退出不重复暂停。另用 `call` 配合隔离的同名测试脚本检查参数、返回码 `3010` 和调用方能否继续执行。测试前后核对 `Get-ExecutionPolicy -List`，不要为测试修改策略。

换包时先预检，核对默认项、预览版标记和实际文件名。更新后核对源码与交付副本一致、`SHA256SUMS.txt` 五项通过、RootFS 摘要不变。用真实 ZIP 测试首次解压及复用时，可替换启动函数；这只能证明校验、解压和调用路径，不代表已打开 GUI 或导入实例。

## 断网 Core 浏览器功能验收

离线回归：`/usr/bin/python3 -IB -m unittest discover -s tests -p 'test_kvm*.py'`。只用合成数据和替身，不能证明浏览器兼容。

真实试验限获准的受保护 `main`、首轮 [native-probe](../../.github/workflows/native-probe.yml) 的 `core-trial` 和 `noble-core-trial`。先核对提交、独立基线工作包和两份签名 Git 材料的摘要。A、B 都没有外部网卡或共享目录。B 在目标系统内核验版本，另在导出前以无能力的 UID 65534 从只读归档取出锁定的 Lightpanda、目标加载器、libc 和 libm，在 Live 客体中运行。它不是启动完整目标系统。

[测试锁](../../lib/kvm_browser.py)取自 [LiveKit 固定提交的 uv.lock](https://github.com/livekit/agents/blob/08db4e9e727f1ff6246d89a4c50ae1e7a9984543/uv.lock)，与 PyPI 的文件名、大小、SHA-256 逐件比对。Playwright Python 1.61.0（Apache-2.0，含驱动）、greenlet 3.5.3（MIT 和 PSF-2.0）、pyee 13.0.1（MIT）、typing-extensions 4.16.0（PSF-2.0）仅作测试，宿主与客体分别校验，不安装到镜像，不下载 Chromium。

仅在客体回环上用 `connect_over_cdp` 建立 WebSocket 连接，访问固定页面，验证内联 JavaScript 将 DOM 从 `pending` 改为 `ready:42`，再经独立的 CDP 会话核对 `Runtime.evaluate`。要求 `connect_over_cdp=ok dom=ok js=ok cdp_runtime=ok`、两阶段 `audit_rc=0`、`handoff=verified`、`approved=0 publish=0`、清理成功且零制品。`browser_80` 至 `browser_89` 依次表示身份、目标文件、测试依赖、驱动、监听、连接、导航、DOM、CDP、收尾；其余启动或超时错误只报 `browser`。失败不写回归档，不回传页面或异常文本。不据此推断一般站点、完整 CDP、其他客户端或 WSL 兼容性。

## 验收最终交付包

以下以 Debian 为例；Ubuntu 使用本产品归档、向导和 `ubuntu2404-agent`。两产品母版不预装 GUI，也不含 Chromium、OpenH264 或其专属依赖；按各产品核查包集合、程序数据及各档归档，不能以旧记录代替。分别验 WSLg；人工可视化用 Windows 宿主浏览器访问 `http://localhost:<端口>` 并按 `F12`，依赖 `localhostForwarding=true`，不要擅自修改现有 WSL 配置。不要求 Linux Chromium 沙箱验收；这不改变前述 Full 运行层的 Landlock 和 `libseccomp.so.2` 隔离要求。第 1 步是离线复核；后续步骤会在真实主机上注册实例、写入用户数据或启动服务，不能用离线结果代替。

两产品三档按锁装配 Lightpanda 1.0.11（AGPL-3.0）用于自动化，公开瘦种子不含它。按锁与许可核对来源、制品和对应源码。断网 Core 试验不替代各档在 WSL 的 CDP/Playwright 实测。它不是图形浏览器，不自启，不能替代 Windows 宿主浏览器的图形调试验收。上游使用方式如下，仅绑定回环地址，不向网络暴露端口：

```bash
LIGHTPANDA_DISABLE_TELEMETRY=true lightpanda serve --host 127.0.0.1 --port 9222
```

以下服务、配置历史和内存项针对 Full。精简档应改验对应档位的首次改密、绑定、系统 Docker 默认状态、命令与组件存在或缺席，以及同发行版同档位升级边界，不将不存在的服务或模板历史作为验收项。分别记录实测条件，不能用 Full 的结果推断其他档位。

1. 按目标用 `image.py verify` 检查 SHA-256、归档结构、模板身份、内置附件和关键配置。15 件完整包还要运行 `lib/windows_assets.py verify`，命令见 [Debian](../../BUILD.md#核对构建结果) 和 [Ubuntu](../../BUILD.md#ubuntu-完整试装包与复用)。两者都不启动 WSL，也不证明应用实际可运行。
2. 导入会注册新的 WSL 实例并创建虚拟磁盘。用**最终 `.tar.gz`** 在清单指定的 WSL Dashboard 中选择本地 RootFS，换名导入到独立空目录。记录测试实例名和 Dashboard 版本，核对默认用户 `agent`。**在 Dashboard 或 Winc 手动选择测试实例名，不要用向导选 `3`**，该入口固定指向产品默认实例，可能打开正式实例。
   对换名副本，先按交付包内 `files/常见问题与排障.md` 的“绑定 Windows 命令”[手动绑定](WINDOWS-WIZARD.md#启动与便携工具)。只改 `$distro`，不改程序路径，不执行源码占位符。确认编辑器后台命令不会触发初始化，再打开测试副本的交互终端，确认直接出现本实例改密提示。检查 `command -v wsl.exe powershell.exe cmd.exe clip.exe explorer.exe` 均指向 `/usr/local/bin/`，终端 `PATH` 未自动追加 Windows 目录。
3. 在测试副本完成初始化，核对两个账号均已设置密码、重复开终端不再要求改密。**先不要重启**：首次启动时 linger 可能因强制改密而遇到 `224/PAM`。确认改密后 `systemctl is-active user@1000.service` 和 `systemctl --user is-active paseo.service magpie-windows-web.service` 均返回 `active`，并检查本机服务端口。再仅重启**该副本**，复查服务。以 `agent` 执行 `sudo -k` 后 `sudo -n true` 应拒绝，`sudo whoami` 使用 `agent` 密码应输出 `root`；最后执行 `sudo -k`。确认 `id -nG` 包含 `sudo`、不含 `docker`。
   确认出厂插件全关；首次向导第四步默认全选四款 Magpie 插件，Better Paseo 的 `[y/N]` 回车保持关闭。分别验证改选、取消及配置中心选项 `7` 的保存、重启与仅保存路径。确认 Paseo 和 Magpie 用户服务启动，Windows `localhost:6768` 和 `localhost:3431` 认证访问正常。明确启用 Better Paseo 后确认其已运行，检查 Tasks 看板、时间线与代码高亮；在 Magpie 中确认选中的社区插件加载且供应商账号均未登录。检查首次完成与再次登录的凭据展示边界，不留存凭据输出。确认容器服务没有自动启动，并用最小测试核对 runtime 和默认 DNS。
   在首次改密后及冷启动后验证 `just -g service opencode status`，分别从终端和 Paseo 打开 OpenCode，确认共享服务 PID 一致、工具桥可用；另验先有终端服务时再启动 Paseo 不会另建服务。保存工作、确认无并发后再验证 Paseo 重启不停止共享服务。发现和实际接入分别记录。
   在改密后及冷启动后对照 `just -g memory limits`、`status`、`top` 和 `/proc/<PID>/cgroup`，核对三项服务与外部端点的归属、祖先委派、`memory.high`、`memory.swap.max` 和 `memory.max`。两档切换、单项覆盖和双项重置会写入限额配置，只在测试副本中验证。保存时已有会话应保持；检查无 Swap 或接口缺失时的提示。只读快照及离线测试不能证明高负载下的响应性。
4. 检查初次设置仅出现一次，`git -C ~/.local/share/chezmoi remote` 初始为空；验证默认无代理、跳过选装、再次进入配置中心和取消恢复。真实代理、订阅和 CLI 登录会联网，可能留下订阅内容与登录凭据。单独使用测试账号验证，不记录密钥；确认切回无代理后新终端及新启动的用户服务不再使用旧地址。
   验收 Full 的 WSLg 和中文输入法时，仅在获准联网及安装软件的测试副本临时运行 `sudo apt install mousepad`，并按配置中心安装 Fcitx5 + Rime。以 `just -g config run mousepad` 打开，按 `Ctrl+Space` 切换，用 `nihao` 验证能提交“你好”。再运行 `just -g recover wslg check`；`just -g recover wslg restart` 会断开**所有发行版**的 WSLg 窗口，须另获该操作授权并先保存所有图形工作，重启后手动重开应用。记录实际结果；用完仅在已获注销授权时随测试副本销毁，不回收入母版或正式交付。未获权限则跳过并记录，不能凭模拟结果报告实机通过。
5. **注销会永久删除该实例的数据，不是默认清理步骤。** 先保存必要数据并复核注册名和磁盘位置；只有明确允许注销该测试副本时才执行。不要重新封包已初始化的实例。按[交付目录](../../BUILD.md#核对构建结果)核对原归档、两个启动脚本、升级附件、两份清单和四份用户文档。提供离线安装和自动打开 Dashboard 时，一并核对清单列出的 MSI 与 ZIP。提供 Winc 时核对官方 ZIP 及清单成员。
6. 向导选项 `5` 的探测可能启动目标实例，确认升级会写入系统文件和配置历史。单独使用已备份的旧版测试副本，核对选中目标和计划、取消后文件不变、升级前后服务的实际运行状态、导航与再次检查。确认未升级其他同机实例、未改个人配置或重启服务。用户管理器下次加载后的实际限额和共享行为单独验收。
