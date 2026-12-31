# Windows 部署向导与换包

[首页](../../README.md) · [贡献指南](../../CONTRIBUTING.md) · [实例手册](../INSTANCE.md)

以下以 Debian 为例。Ubuntu 使用同一菜单，但必须选对应交付包、`ubuntu2404-agent` 和本产品的附件。启动方式 `3` 只识别默认实例名，升级 `5` 必须另行指定目标。

先看[权限与退出码](#权限与退出码)，再按需要查看[首次部署](#首次部署与主机计算服务)、[启动实例](#启动与便携工具)、[部署向导维护要点](#部署向导维护要点)或[更换安装包](#维护者更换安装包)。

## Windows 环境准备

核对可信的 SHA-256 后，双击 **`Prepare-WSL.bat`**。它使用系统的 64 位 Windows PowerShell 5.1（`powershell.exe`），以 `-NoProfile -ExecutionPolicy Bypass` 运行相邻的 `Prepare-WSL.ps1`。只对本次进程指定执行策略，不持久修改用户或计算机设置，不提升整个向导。也可以在允许执行脚本的 PowerShell 中直接运行 `.\Prepare-WSL.ps1`。BAT 转交原脚本参数和退出码，不另加暂停；从其他批处理调用时用 `call Prepare-WSL.bat -Check`。

若直接运行 `.ps1` 提示“在此系统上禁止运行脚本”，可改用 BAT。旧版没有 BAT 时，核对可信脚本后在交付目录运行 `powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\Prepare-WSL.ps1"`。若仍失败，在已有 PowerShell 窗口保留完整报错，运行 `Get-ExecutionPolicy -List`。`MachinePolicy` 和 `UserPolicy` 优先于进程策略；组织要求签名或禁止运行时，联系管理员获取签名脚本或获准的部署方式。

### 权限与退出码

无参数进入中文向导，主菜单默认回车只检查。安装方案页仅 `Y` 确认，回车或 `N` 取消本次、返回主菜单，`Q` 退出向导；独立 `-Preview` 取消后结束。普通权限下，向导在查询 Windows 可选组件和实际安装时按需申请 UAC，不以管理员身份重新运行交付目录中的脚本。提升窗口显示结果并等待回车，原窗口负责菜单和当前用户配置。已是管理员时不重复提权。每次操作后停在结果处，按回车返回主菜单，输入 `Q` 退出。无参数且输入不可用时只检查。自动化请在管理员环境显式使用 `-Check`、`-Configure` 或 `-Install`，这些模式不弹 UAC、不读键盘、不等待确认。

从子菜单返回或取消，不会把上一轮的成功结论当作本轮结果。选定新操作后，输入中断返回 `1`；若上一轮已有非零退出码，取消或中断时保留该码，`3010` 仍提醒手动重启。仅在操作完成后等待回车时中断，保留已完成操作的结果。

选项 **1 查看本机环境与 WSL 状态** 只读。普通权限下先显示可读取的结果，再申请 UAC 查询虚拟机平台。取消授权会保留部分结果，返回 `2`，不代表平台已禁用。此选项不启动 Dashboard，不读取或改写 `.wslconfig`。报告包括 CPU 型号、物理核心数、逻辑处理器数、物理内存、建议分配值和虚拟化情况。确认安装后才用系统 `wsl.exe --version` 查询 WSL 和内核版本；版本查询失败不等于未安装，`WslService` 状态不代表发行版运行状态。

命令行参数不启动 Dashboard。普通权限下 `-Check` 返回部分结果及退出码 `2`，`-Install` 和 `-Configure` 仍返回 `1`。

**预览首次配置**：在普通交互式 PowerShell 中单独运行 `.\Prepare-WSL.ps1 -Preview`。无需卸载 WSL 或移走已有的 `.wslconfig`。预览模拟安装方式选择，按本机硬件给出建议，复用资源输入和配置模板，显示拟生成的文件内容。即使输入 `Y` 也不会写文件、申请 UAC、安装 WSL 或打开 Dashboard。此入口不在菜单中显示，不与安装、检测、配置或资源参数混用。

### 首次部署与主机计算服务

选项 **2 首次部署** 独立检查部署条件，无需先运行选项 1。已有 WSL 时不询问资源，也不补建 `.wslconfig`。只有明确未安装且满足安装条件时才进入安装与配置流程。取消 UAC 保留已取得的结果，不继续部署。提示重启时，重启后重新选 2。首次请在 Dashboard 手动导入，不要在那里直接启动，回向导选 `3` 完成绑定。

选项 `2` 会在打开 Dashboard 前确认 `vmcompute` 正在运行。若服务已停止且未禁用，WSL 服务和内核已安装、虚拟机平台已启用且监控程序已运行，向导会尝试启动一次并复查。普通权限下会为启动服务单独申请 UAC；已有管理员权限时直接执行。启动失败、取消授权或无法确认运行状态时，停止本轮部署。向导不修改启动类型、服务权限或设备策略，不会在退出时停止服务。选项 `1`、`3`、预览和自动化参数不执行这一步。

**导入报 `HCS_E_SERVICE_NOT_AVAILABLE` 时**，先选 `1` 查看主机计算服务（`vmcompute`）。`WslService` 正在运行、`HypervisorPresent=True` 和虚拟机平台显示 `Enabled` 仍不能证明 Windows 能创建 WSL 2 虚拟机。`RestartRequired: Possible` 也不代表一定有待重启的更改。

- `vmcompute` 缺失：若刚启用组件，先重启 Windows 再复查。仍缺失时，请管理员检查“虚拟机平台”组件和 Windows 系统文件，不要反复重装 WSL MSI 或重新导入 Debian。
- 服务已禁用：请管理员核对服务设置和设备策略。查询失败则先核对查询权限，不能据此判定服务缺失。
- 服务仅停止、未禁用：选 `2` 尝试启动。若授权后仍报拒绝访问（错误 `5`），请管理员检查服务权限和设备策略。即使服务已启动，也不代表已成功创建虚拟机；向导不会为测试而导入或启动发行版。

多人报错时，收集每台电脑选项 `1` 的诊断摘要、`winver` 显示的 Windows 版本和内部版本号、是否已在启用组件后重启，以及导入时 `CreateVm` 后的具体错误码。先区分虚拟化、平台、服务这几种情况，再对比相同 Windows 版本和管理策略下是否集中出现。不要只按 Dashboard 的 `0xffffffff` 归类，也不需要收集带用户名和本机目录的整屏截图。

### 安装来源与重启

首次安装子菜单按清单列出离线版本。按回车选默认版，或输入编号指定版本。确认方案后，向导自动使用 `files/` 下对应的 MSI。若需要提权，授权后在管理员窗口确认版本即可，不再打开文件选择器。安装时显示进度，不自动重启。安装包无法读取或校验失败时停止，不改用其他版本或联网安装。

选择联网安装或使用 `-Install` 时，仅在需要且可确认支持时调用系统 `wsl.exe --install --no-distribution`。部署退出码 `0` 表示正常结束，`2` 表示待处理或无法确认，`3010` 表示需要手动重启后复查，`1` 表示检查或执行失败。部署不启动发行版，无法代替实际导入测试；在虚拟机内，检测到外层监控程序也不能证明已开放嵌套虚拟化。

### Dashboard 与窗口唤回

选项 2 在 WSL 就绪后校验 Dashboard ZIP 和程序的 SHA-256，解压或复用脚本旁 `Dashboard-<版本>` 中的便携版。向导先显示导入步骤和镜像路径，再打开或唤回当前会话中的 Dashboard。主窗口一到前台就结束等待，确认时间上限约 6 秒。请手动导入本地 RootFS，实例名填 `debian13-agent`，选择独立空目录，不覆盖已有实例。

若同一版本的 Dashboard 已在运行，主窗口还原后仍隐藏或停在屏幕外，向导可通过已校验的便携程序发送一次单实例唤醒请求。窗口回到屏幕内但仍被遮挡时，向导会尝试用 Windows 自带的 UI Automation（UIA）聚焦，不需要额外安装模块或提权。系统仍可能限制切换，请按终端提示使用 `Alt+Tab` 或从系统托盘打开。

建议用普通权限运行向导和 Dashboard。如果当前会话中的 Dashboard 已以管理员身份运行且不在前台，普通权限向导会为唤回该窗口单独申请一次 UAC。授权后按管理员窗口提示回车。此操作不提升整个向导，不安装组件，也不以管理员身份启动另一份 Dashboard。取消授权时，可直接从系统托盘打开原窗口。

向导按提示长度留出阅读时间：Dashboard 为 2–4 秒，组件检查和安装的 UAC 为 4–20 秒。启动 Terminal 或 Zed 只等 1–3 秒，当前窗口进入 Debian 不倒计时。长时间没有操作（约 30 秒）后需要你接手时，向导会在终端显示下一步，优先尝试一条 Windows 原生通知，发送失败时尝试一次系统提示音。此时自动切换窗口前另留 5 秒返回时间。勿扰模式可能隐藏通知，请以终端提示为准。预览和自动化不发送提醒，也不增加阅读等待。

### 启动与便携工具

选项 **3 启动 WSL debian13-agent 实例** 先检查 WSL，再查询当前用户已注册的发行版。未安装 WSL 或未导入 `debian13-agent` 时，提示返回主菜单选 `2`，不显示启动方式。无法确认状态时先排查，不把查询失败当成未安装。

确认实例存在后，向导按从轻到重的顺序列出启动方式。回车或 `0` 返回主菜单，`Q` 退出向导。菜单阶段只检测，不提前解压或启动。选定后再次核对目标，不回退到默认发行版，不申请 Windows UAC、不代装软件。

启动前，向导以**该实例的 Linux `root`** 身份绑定或复核 Windows 系统目录，供[五个互操作入口](../../ARCHITECTURE.md#实例侧账号配置和服务)使用。首次必须在 `agent` 打开交互终端前完成。主菜单选 `1`、`2`、`4` 或从启动子菜单返回都不会绑定。旧版项目镜像没有绑定程序时，向导保留原有入口，不就地升级。

**手动绑定与重绑。** 改名导入、跳过向导或挂载位置改变时，使用对应交付包内 `files/常见问题与排障.md` 的“绑定 Windows 命令”。先核对实例列表，只改首行 `$distro` 为实际注册名，保留 `-bind-windows` 前的产品名前缀。不要复制[源码模板](../common/常见问题与排障.md#绑定-windows-命令)中仍含 `{{slug}}` 的 root 命令。

1. **PowerShell**：当前控制台直接进入 `wsl.exe -d debian13-agent --cd /home/agent`，输入 `exit` 返回向导。
2. **Windows Terminal**：用 `wt.exe` 在新窗口运行同一命令。缺少入口时，按提示核对安装包并手动安装，或先用 PowerShell。
3. **Zed**：校验便携 ZIP，解压或复用脚本旁的 `Zed-<版本>-Portable-x64`，保留 `data`。向导以 `agent` 身份在 `/home/agent/.zed_server` 补齐对应版本的 Linux 服务端，再用 `bin\zed.exe --user-data-dir "<解压目录>\data" --wsl debian13-agent /home/agent` 打开工作区。打开内置终端才开始首次设置。

建议首次用 `3 → 1` 完成初始化。首次用 Zed 时选 **`3 → 3`**，之后相同构建的 Zed 也可以直接通过 **Remote Projects → Add WSL Distro** 连接。服务端不在 RootFS 中。跳过向导、缺少服务端附件或使用其他构建时，Zed 可能仍需联网下载。已存在且校验通过的服务端会复用，同名冲突不覆盖。

选项 **4 部署 WSL 工具** 只准备选定的便携程序，不检查或安装 WSL，不申请 UAC，不打开窗口，也不安装 Zed 的 Linux 服务端。无需提供 RootFS；保留脚本及 `files` 下的绑定清单和所选 ZIP。选择前确保脚本放在个人可写的可信目录中。输入 `0` 或直接回车返回主菜单，输入 `Q` 退出向导。

- `4 → 1`：在脚本旁的 `Dashboard-<版本>` 中双击 `WSLDashboard.<版本>.Portable.x64.exe`。
- `4 → 2`：在脚本旁的 `Zed-<版本>-Portable-x64` 中双击 `Start-Zed.cmd`，连接已导入的实例。直接双击 `Zed.exe` 不会传入便携数据目录与 WSL 目标。

选项 `2` 和 `3 → 3` 仍会按需解压并打开程序，无需提前选 `4`。再次使用向导时仍会校验原 ZIP 和程序。旧版 `%LOCALAPPDATA%\Debian13-Agent` 下的文件不会迁移或删除。便携 Zed 的 `data` 可能包含个人数据，不要将已使用的目录当成交付包分发。

选项 `5` 的覆盖范围、冲突处理和中断恢复见[旧实例离线升级](UPGRADE.md)。资源建议和 `.wslconfig` 的作用范围见[Windows 资源与网络](../INSTANCE.md#windows-资源与网络)。

## 部署向导维护要点

### 组装单脚本

修改[向导源码模块](../../assets/windows/prepare-wsl)，不要直接编辑根目录的 [Prepare-WSL.ps1](../../Prepare-WSL.ps1)。模块是按顺序拼接的源码片段，不单独执行，也不随包分发。新增或重排模块时同步更新[组装器](../../scripts/build_prepare_wsl.py)的 `PARTS`。

**运行 `--write` 前，先确认 `files/packages.json` 没有未经审核的变动。** 组装器会绑定当前清单的原始字节，不验证安装包来源。若清单有意外变化，请先查明原因；需要换包时走[更换安装包](#维护者更换安装包)流程。仅修改向导时，在源码根目录运行：

```bash
python3 -IBS scripts/build_prepare_wsl.py --write
python3 -IBS scripts/build_prepare_wsl.py --check
python3 -B -m unittest discover -s tests -p 'test_prepare_wsl_build.py'
```

`--check` 只读，逐字节比较组装结果。所有片段以 LF 结尾，仅 `01-parameters.ps1` 带 UTF-8 BOM；组装时片段间插入一个空行。模块和根脚本一起提交，Windows 可直接运行根脚本，无需 Python。再跑[向导与预览离线测试](TESTING.md#windows-向导模拟)，涉及预览提取函数时按[预览说明](PREVIEW.md)复核模拟边界和摘要。

### 交互与权限检查

- **区分已安装和已就绪。** 普通权限可以查询服务、程序和内核版本。先确认现代 WSL 服务和随附内核存在，再调用 `--version`，避免未安装的机器弹出安装引导。未查虚拟机平台不等于平台已禁用；取消 UAC 时保留已有结论，不继续安装、写配置或打开 Dashboard。
- **跨版本验收提权窗口。** 即使从 PowerShell 7 启动，提升侧也用系统 Windows PowerShell 5.1。普通交互窗口先说明原因，从最后一行提示显示后开始计算阅读时间，再申请 UAC。关闭模块自动加载后，先导入系统 `Microsoft.PowerShell.Utility`，再导入 `Dism`，否则 `Set-Alias` 可能不可用。保留脚本的 UTF-8 BOM；测试 `wsl.exe` 重定向输出时包含以“用法”开头、无 BOM 的 UTF-16LE 字节，不能只看第二个字节是否为零。
- **区分提醒和确认。** 长任务结束后，由等待用户操作的那个窗口提醒一次。管理员窗口仍要等回车，返回向导时不能把这段等待算作另一项长任务。通知正文不放本机路径或用户输入。测试时模拟发送成功、失败和超时，不向桌面发送真实通知。
- **选项 3 先检查，再问启动方式。** 分别模拟未安装 WSL、查询失败、没有目标实例和仅有近似名称。验证这些路径直接显示结果，不读取启动方式，也不解压 Zed。再模拟菜单显示后目标消失，确认不会改启其他发行版。验证取消时不绑定、绑定失败不继续启动，三个启动方式都在进入实例前完成绑定或复核。区分旧镜像没有绑定程序与 `wsl.exe` 本身执行失败。
- **区分挂载变化和入口损坏。** 绑定程序会核对五个 Linux 入口及 Windows 目标。共用链接 `/etc/debian13-agent-windows-root` 和同目录下的 `.debian13-agent-windows-root.<inode>` 是同一个符号链接的两个硬链接，用于核对归属。不要单独复制、改写或删除其中一项。若从已绑定副本导出再导入，inode 可能变化，不能假设 `--rebind` 仍可用。两项都不进母版。
- **选项 4 只准备所选工具。** 在缺少 RootFS 和另一款工具的情况下分别验证首次解压与再次复用。确认没有检查 WSL、请求提权、启动程序或写入 Linux 服务端。再走选项 `2` 和 `3 → 3`，核对程序路径一致、Zed 的 `data` 保留、校验不符不覆盖。
- **按窗口而非进程验证唤回。** Dashboard 0.14.0 缩到托盘后，同一进程的输入法和托盘辅助窗口可能排在隐藏的 `WSL Dashboard Main` 前面。回归测试要核对还原和聚焦的实际窗口句柄。`IsWindowVisible` 为真时窗口仍可能在 `(-32000, -32000)`，UIA 报告 `HasKeyboardFocus` 也不代表窗口在前台。应复查主窗口是否位于显示器内、未最小化且与 `GetForegroundWindow()` 一致。单实例启动器退出不代表唤回失败。
- **用普通权限复测管理员实例。** 普通 PowerShell 可能读不到管理员进程的 `Path` 或 `MainModule`。用 `PROCESS_QUERY_LIMITED_INFORMATION` 核对进程路径，独立查询提升状态，区分身份不明、权限不同和确实未运行。管理员终端成功唤回不能代替跨权限验收。
- **提权后重新核对安装包。** 原窗口按已选版本打开 MSI，以只读方式向管理员窗口提供文件内容，不把交付路径拼进提升命令，也不要求管理员能访问原映射盘。管理员窗口把收到的内容视为未验证数据，复制到受保护目录，锁定副本并按绑定清单复核 SHA-256。校验通过、复查 WSL 服务仍不存在后才允许启用组件和安装。测试时分别选择默认版和非默认版，确认中途换包、交接失败或取消时不会安装其他版本。
- **按实际系统状态收尾。** 离线启用虚拟机平台用 `-LimitAccess -NoRestart`；组件源不足时提示补齐。组件可能已在 MSI 取消或失败前更改，仍要保留重启提示。安装返回 `0` 后复查，不能凭安装前状态推断需要重启。只有就绪后才打开 Dashboard，打开不代表已导入。

## 维护者：更换安装包

换包前后都运行 `python3 -IBS scripts/build_prepare_wsl.py --check`。`update_packages.py --apply` 会同时更新源码与候选交付目录的 `files/packages.json` 和 `Prepare-WSL.ps1`。组装器从源码清单原始字节计算 SHA-256，填入 `03-packages.ps1` 的 `@PACKAGES_SHA256@`，不需要手改模块。换包后若检查失败，先核对两份清单及脚本差异，不要用 `--write` 掩盖不一致。升级附件使用另一份[独立绑定](UPGRADE.md#维护升级附件)。

以下在线换包流程仅适用于 Debian，先准备独立的未发布副本。改动共享清单也会影响下次生成的 Ubuntu 清单，须复核两产品的完整附件要求及 [Ubuntu Zed 绑定](../../BUILD.md#自行制作同版-zed-便携包)。Ubuntu 只需重新装配时用[可信归档复用流程](../../BUILD.md#ubuntu-完整试装包与复用)。

**不要用附件不全的副本更新共享清单。** `--apply` 按目录实物重建清单，不会保留缺席的可选项。要继续构建两个产品，即使只更换 MSI，也要保留 Debian 的 Zed 安装包、便携 ZIP、Linux 服务端及其共享绑定。否则 Ubuntu 生成基础包时就可能因 `zed` 缺项或共享摘要失配而停止。最小换包预检通过不代表两个产品均可构建；需维持完整包时备齐七件，更新后执行[双目标预检](../../README.md#本地检查与预览)。

将一个或多个 [WSL x64 MSI](https://github.com/microsoft/WSL/releases)（`wsl.X.Y.Z.0.x64.msi`）和一个 [Dashboard 便携 ZIP](https://github.com/owu/wsl-dashboard/releases)（`WSLDashboard.X.Y.Z.Portable.x64.zip`）放在交付目录的 `files/` 中。移走不再提供的旧版本，保留原脚本、清单和归档。参数是交付根目录，不要追加 `files`。先按[工作目录约定](../../BUILD.md#临时输出与正式交付)设置 `WORK`，在其下准备名为 `candidate-delivery` 的完整待更新副本。从源码根目录用 Python 3.11+ 先预检：

```bash
python3 -IB update_packages.py "${WORK:?请先创建独立工作目录}/candidate-delivery"
```

启动附件也放在 `files/`。换包工具按版本核对 [Windows Terminal](https://github.com/microsoft/terminal/releases/tag/v1.25.3131.0) 的官方 `.msixbundle` 和 [Zed Windows x64 安装包](https://github.com/zed-industries/zed/releases/tag/v1.29.3) 的官方 `Zed-x86_64.exe` 摘要。后者保留 Scoop 缓存名 `zed#1.29.3#4d93508.exe`，末段不是校验值。Terminal 1.25.3131.0 的 x64 包需要 `Microsoft.UI.Xaml.2.8`，只有安装包不能保证离线安装成功。安装包及附带组件遵循各自许可，内部使用不代表可以对外再分发。

`Zed-1.29.3-Portable-x64.zip` 是本项目制品，不从交付副本自动采信新摘要。确认有权后可按[自行制作同版便携包](../../BUILD.md#自行制作同版-zed-便携包)用 `scripts/make_zed_portable.py` 核验静态提取文件、保留许可并输出候选 ZIP。`update_packages.py --portable-sha256` 只接受独立复核的同版新整包摘要，仍检查原成员白名单、初始设置及其余附件不变。该参数只适用于 Debian；保留其余六件附件与原默认项，不可同时换版或更换成员。Ubuntu 必须另按[增量锁绑定流程](../../BUILD.md#审核与绑定)处理。换版本需另行审查程序来源、成员、许可与完整构建号。安装版与便携版的配置不主动合并，`--user-data-dir` 不保证系统目录零写入。

Linux x64 服务端使用 [Zed v1.29.3 官方压缩包](https://github.com/zed-industries/zed/releases/download/v1.29.3/zed-remote-server-linux-x86_64.gz)，[源码与许可](https://github.com/zed-industries/zed/tree/v1.29.3/crates/remote_server)为 GPL-3.0-or-later。换版时核对 Windows 客户端完整构建号（含渠道、构建序号和提交），将它与压缩包、解压后二进制的 SHA-256 一起绑定到 `zed.server`。不要只用发布号命名。按 [Zed 的 WSL 探测方式](https://github.com/zed-industries/zed/blob/v1.29.3/crates/remote/src/transport/wsl.rs)验收：在实例默认用户的主目录执行 `.zed_server/zed-remote-server-stable-<完整构建号> version`，确认退出码为 `0`。

省略 `--apply` 只预检。默认沿用仍在目录中的原默认版，否则选版本号最低的正式版；可加 `--default 3.0.5` 指定。仅有预览版且没有保留原默认项时必须显式指定。维护机需能访问 GitHub API；工具不下载安装包，不执行 EXE，不重建 RootFS。它核对原交付哈希及官方资产摘要，计算 ZIP 内唯一同名 EXE 的摘要。若上游改变命名或包结构，停止更新并核对脚本。

`--apply` 更新源码和交付目录的 `packages.json`、`Prepare-WSL.ps1`（自动绑定清单摘要），以及交付目录的 `Prepare-WSL.bat`、`files/upgrade-commands.py` 和 `files/SHA256SUMS.txt`。旧包没有 BAT 或升级附件时由换包工具补齐；不要预先放入未纳入校验的同名文件。交付脚本来自当前源码，更新前先核对本地改动。不要手改清单或只替换交付脚本。更新期间暂停分发，完成后通过可信渠道提供新校验信息；同目录的校验文件本身不能证明来源。安装端无需联网查询 GitHub。

工具只沿用已有归档摘要，不为 RootFS 重新背书。共享目录不可信时加 `--rootfs-sha256` 并传入独立保存的构建摘要。如果自动恢复失败，请按提示核对保留的 `.packages-*` 目录及其中的 `old` 备份，再恢复分发。

参见[微软离线安装说明](https://learn.microsoft.com/zh-cn/windows/wsl/install#offline-install)。Windows 的虚拟机平台组件仍依赖本地组件源。上游 [WSL 源码许可](https://github.com/microsoft/WSL/blob/3.0.5/LICENSE) 为 MIT；预编译 MSI 及随附组件须遵守各自的微软许可与第三方声明，不能把源码许可当作整个安装包的再分发授权。
