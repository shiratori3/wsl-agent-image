# 本机交互预览

[首页](../../README.md) · [贡献指南](../../CONTRIBUTING.md) · [实例手册](../INSTANCE.md)

所有示例都使用模拟状态。不要输入真实密码、密钥、订阅或项目数据。先选[Windows 菜单](#windows-部署向导)或[Linux 首次配置](#debian-首次配置与配置中心)。

## Windows 部署向导

在源码根目录操作。`just preview wsl` 使用 `PATH` 中的 PowerShell 7（`pwsh`）；下面的快捷命令需要 `just` 1.40+ 和 POSIX Shell。Linux 也可演练，不需要安装包或 WSL 实例。

没有 `just` 时，直接用 `pwsh -NoLogo -NoProfile -File ./scripts/preview.ps1`，在命令末尾追加场景参数。脚本声明最低版本为 5.1，在 Windows 上也可用 `powershell.exe -NoLogo -NoProfile -File .\scripts\preview.ps1`。系统自带的 Windows PowerShell 5.1 不提供 `pwsh` 命令。此模拟入口与交付包的 [BAT 和提权流程](WINDOWS-WIZARD.md)不同。

```bash
just preview wsl
just preview wsl -MemoryGiB ask
just preview wsl -MemoryGiB 16
just preview wsl -MemoryGiB 16 -PracticeUac
just preview wsl -Scenario Imported
just preview wsl -Scenario Multiple
```

默认 `Fresh` 模拟尚未安装 WSL。选 `2`，按提示选择安装来源、处理器、内存和 VM 交换空间，再输入 `Y` 确认。即使选联网安装，也只更新本轮模拟状态。

默认由模拟器回答管理员窗口的问题。加 `-PracticeUac` 可自己练习：检查虚拟机平台后按回车关闭模拟窗口；确认安装方案后，在模拟管理员窗口再输入 `Y` 确认安装，查看结果后按回车。若还需启动 `vmcompute`，看完结果再按一次回车。不会真的申请提权。安装方案页按回车或 `N` 取消本次并回主菜单，`Q` 退出。

`-MemoryGiB` 指定的是**模拟主机的物理内存**，不是给 WSL 的上限。传 `ask` 时可在菜单前选择，回车用 32，输错会重问，`Q` 取消；也可直接指定正整数。选 `1` 看建议；选 `2` 后依次回车接受安装来源、处理器、内存和 Swap，输入 `Y` 看生成的 `memory=` 和 `swap=`，再按 `Q` 退出。手填不同内存可检查 Swap 是否按最终值重算。

例如 8 GiB 会提示不建议启用 WSL，继续时默认内存 / Swap 为 4 / 1 GiB；16 GiB 默认 6 / 1 GiB，填写 `3` 可体验大额 Swap 提醒；24、32、64 GiB 分别默认 12 / 2、16 / 2、32 / 4 GiB。用 `-MemoryGiB 3` 选 `1` 看低配建议，选 `2` 会在模拟平台检查后、选择安装来源前停止。加 `-Scenario Ready` 可验证已有 WSL 不补写配置。PowerShell 回放时 `ask` 还会消耗首条答案。

也可以先选 `4 → 1` 或 `4 → 2` 模拟单独部署 Dashboard 或 Winc。此时按回车只返回主菜单，不模拟导入。再走 `2` 或 `3 → 3` 可查看同一目录的复用效果。

**模拟 Dashboard 成功打开后，按回车表示已在 Dashboard 中手动导入 `debian13-agent`，并返回主菜单。** 接着选 `3` 就能选择启动方式，无需重开预览。输入 `Q` 直接退出，不模拟导入。重新运行会重置本轮状态。真实部署仍需在 Dashboard 中手动导入，单按回车不会创建实例。

- `-Scenario Ready`：WSL 已安装、`vmcompute` 已停止、还没导入实例。选 `1` 只查看，选 `2` 模拟启动服务并复查，再按回车模拟导入。返回菜单选 `1` 可看到服务已运行，选 `3` 体验启动。
- `-Scenario Imported`：已导入 `debian13-agent`。选 `3` 后可分别体验当前窗口、Windows Terminal 和 Winc 的启动流程。首次启动模拟绑定 Windows 命令，后续启动模拟复核；重新运行预览会重置状态。
- `-Scenario Multiple`：选 `5`，指定第二个实例，核对计划后按 `Y`，再选同一实例验证无需升级。`Resume`、`CleanupOnly`、`Current` 分别演练中断续升、只剩事务清理和已是新版。`-Fail Zshrc` 和 `-Fail ZshrcSource` 分别演练活动入口和来源冲突。还可加 `-Fail Baseline`、`Dependency`、`Branch`、`Merge`、`Pending`、`Unsupported`、`Conflict`、`Changed`、`Rollback` 或 `Cleanup` 演练拒绝与恢复。`-Scenario LongName` 和 `-Scenario Imported -Fail LongConflict` 用于核对长名称和长路径换行。均不访问真实发行版。
- `-Scenario Init`、`InitResume`、`InitCleanupOnly` 分别演练建立本地历史、中断续升和只清理遗留事务；`-Fail Source`、`Repository`、`Missing` 分别演练来源不安全、仓库不适合自动建库和旧配置缺失。均为模拟，不检查真实实例。
- `-Scenario Imported -Fail Aliases`：演练新增官方 `50.aliases.sh` 与本地同名普通文件内容不同（`MERGE`），不是文件状态检查失败（`CONFLICT`）。`-Scenario PrefixCollision`、`-Scenario SlowProbe` 分别模拟版本短前缀相同、检查时间较长。预览复用正式提示和协议解析，实例、用时、文件数和合并统计均为模拟值，不能据此推断实际改动数。
- `-Scenario Imported -Fail Cleanup`：模拟新版已生效但待决记录未清掉。同一轮预览里再次检查该实例，可看到待写 0 个文件的清理计划。此时版本和合并统计来自原计划，并非又合并了一遍。真实清理失败时先保留现场，请维护者核对，不要照演练重试。
- `-Fail Uac`：模拟取消授权。`-Fail Restart` 模拟安装后需重启。另可用 `-Scenario Ready -Fail Dashboard` 或 `-Scenario Imported -Fail Winc` 查看对应失败提示。
- `-Scenario Ready -Fail Vmcompute`：模拟虚拟机平台已启用、WSL 服务正在运行，但找不到主机计算服务。选 `1` 查看诊断，再选 `2` 确认向导停在导入前。省略 `-Scenario Ready` 可演练首次安装后的同一故障。
- `-Scenario Ready -Fail VmcomputeDenied`：模拟尝试启动时被拒绝访问。换用 `-Fail VmcomputeDisabled` 或 `-Fail VmcomputeUnknown`，分别模拟服务被禁用和无法查询，两者都不尝试启动。

在 PowerShell 中也可以传入答案自动回放，空字符串表示回车。例如，用默认安装来源和资源配置完成部署、模拟导入，再选 Winc：

```powershell
& ./scripts/preview.ps1 -Answers '2','','','','','y','','3','3','q'
# 演练管理员窗口，导入后用当前窗口首次启动
& ./scripts/preview.ps1 -PracticeUac -Answers '2','','','','','','y','y','','','','3','1','q'
```

`-PracticeUac` 的模拟管理员窗口与主菜单共用 `-Answers`。答案耗尽表示整个演练输入中断，不代表按了回车、拒绝安装或单独关窗，也不会继续执行后续步骤。

这是仓库里的开发工具，不随交付包发布。预览使用正式向导的交互流程和仓库清单，硬件、附件校验结果、安装、UAC 和窗口切换均为模拟，不写 `.wslconfig`、不联网、不启动实际应用。屏幕上的等待秒数仅供预览。交付脚本自带的 `Prepare-WSL.ps1 -Preview` 仍只预览首次配置，使用本机硬件和实际离线包，不是这套完整模拟。

维护时，`scripts/preview.ps1` 只加载从正式脚本提取并替换过系统调用的函数。若提示摘要不符，请先复核 `Get-PreviewWizard` 提取的代码，确认没有真实的系统查询、进程启动、文件写入或网络访问，再更新其中的 SHA-256 并运行 `tests/test_preview_wsl.ps1`。

## Debian 首次配置与配置中心

在已有 Linux 或 WSL 终端用 Python 3.11+ 和 Bash 运行。`scripts/preview.py` 默认进入首次配置流程，依次询问网络代理、编程工具、中文输入法和预装插件；`--menu` 直接进入配置中心，`--summary` 只打印模拟完成页后退出。无需导入或卸载实例。

```bash
python3 -IB scripts/preview.py
python3 -IB scripts/preview.py --summary
python3 -IB scripts/preview.py --menu
```

使用 `just` 时可将 `python3 -IB scripts/preview.py` 换为 `just preview debian`：

```bash
just preview debian
just preview debian --accounts --fail password
just preview debian --practice
just preview debian --practice --fail opencode
```

在第一步按菜单输入。选 `3` 后回车只开面板，输入 `demo` 并确认则模拟启用订阅。结束后按回车重新开始，输入 `m` 沿用本轮选择进入配置中心，`j` 带着当前配置进入实例演练，`q` 退出。

预览不读取用户订阅文件、密码或个人配置，不联网、不调用系统服务、不安装软件。所有 `DEMO-` 凭据均为示例，**不要输入真实凭据**。模拟订阅提示会临时关闭终端回显，非空输入一律当作 `demo`，不解析实际内容。正式实例的订阅链接或路径输入仍会显示在终端中。

- `--accounts`：额外预览账号步骤，自动模拟密码输入。配合 `--fail password` 让 `agent` 两次输入不一致，自动重试当前账号；`--practice` 也支持该场景。不要键入密码。
- `--menu --mode panel`：从已选装面板的配置中心开始。
- `--summary`：只看结束画面。`--mode` 可选 `none`、`windows`、`panel`、`mihomo`。
- `--fail subscription`：让首次订阅应用失败。也可选 `panel`、`agy`、`codex`、`input`；`--summary --fail panel` 预览服务异常。
- `--once`：完成一轮后直接退出。重定向输入也只运行一轮。

### 演练初始化、管理与恢复

用 `just preview debian --practice` 从未初始化的模拟实例开始。**在 `模拟 agent@demo` 提示后输入** `just -g` 查看常用入口和分组，输入 `just -g list` 查看完整分层清单，再输入 `just -g init`。账号密码自动模拟。默认场景下回车保留当前代理并跳过（出厂无代理），再回车两次跳过编程工具和输入法；第四步回车确认默认全选的四款 Magpie 插件，再回车保持 Better Paseo 关闭。也可输入 `0` 全关或 `Q` 取消。选 `1` 明确设为无代理。再次输入 `init` 可检查是否会重复初始化。演练中可省略 `just -g` 前缀，输入 `:help` 查场景，`q` 结束并丢弃本轮状态。

三档均可在模拟提示中输入 `status`、`doctor --json`、`version`、`network`、`plugins`、`services`、`upgrade-check`。用 `python3 -B scripts/preview.py --practice --profile agent` 单独演练精简档查询，或将 `agent` 换为 `core`。精简档不演练初始化。模拟结果不能用来判断宿主健康状态，外层提示也不是 JSON 接口。

以下冒号命令只控制预览，**不是实例配方**：

| 想检查什么 | 在模拟提示中依次输入 |
| --- | --- |
| 受管范围与首次备份 | `:scope`、`config history`。若首次选了 Windows 代理或编程工具，可看到额外的模拟提交。 |
| 取消与确认恢复 | `:edit`、`config diff`、`config restore`，输入 `n` 取消；重查差异后再次恢复，输入 `yes`，再用 `config diff` 核对。 |
| 按文件恢复 | `:edit` 后执行 `config restore 20.mise.sh`，输入 `yes`，用 `config diff` 确认 `.zshrc` 和 `.tmux.conf` 差异仍在。再执行 `config restore zsh` 并确认，复查只剩 `.tmux.conf`。 |
| 应用组内存 | `init` 后输入 `memory status`、`:boot8`、`memory high 75`、`memory limits`，比较当前软限和下次应用值；`:boot6` 后比例保留，交换额度随档位变化。再试 `memory swap 0`、`:reload`、`memory status`、`memory reset`。查询和保存复用正式输出格式，数值为模拟快照，`limits` 省略祖先委派树，不读真实控制文件。 |
| 共享服务冷启动和借用 | `:cold` 或 `:external`，然后 `service paseo restart`、`service opencode status`、`services`。也可在首次 `init` 前选择场景。 |
| 启动失败或端点超时 | `:fail` 或 `:slow`，然后 `service paseo restart`。后台预检不在前台输出，输入 `service opencode ready` 查看失败原因。用 `:recover` 解除故障，再试 `service opencode ready`，观察 Paseo 仍缓存旧选择，再用 `service paseo restart` 重新选择。`--practice --fail opencode` 可直接从启动失败场景开始。 |
| MCP 归属 | `service magpie library`、`service mcp list`、`:mcp`。在子菜单按 `1 → 2 → 4` 模拟自己连接后有其他会话使用，断开被拒；`3 → 4` 在其他会话离开后断开。先按 `2` 创建的外部连接只借用，`0` 返回。 |
| 凭据与代理 | `passwd paseo hide`、`:login`、`passwd paseo show`；`proxy setup` 选 `3`，订阅提示回车，再试 `proxy sub add 工作`，在下一行输入 `demo`，再试 `proxy sub list`、`proxy off`、`services`。 |

分层导航和参数检查复用[正式命令路由](../../assets/setup/instance_commands.py)，原生清单和旧命令签名来自 `assets/base/instance.just`。演练不执行配方正文，也不提供 Shell。正式终端入口、配置向导、差异与恢复确认、共享预检使用内存替身；Git 历史、进程、Paseo 的选择和 MCP 会话是模拟结果。`:mcp` 假设另装了获授权的 `demo-local`，不表示镜像自带此工具。演示订阅不读取文件或链接，凭据、重绑与图形恢复不会实际执行。可从仓库根目录回放：

```bash
printf 'just -g init\n\n\n\n\n\n:edit\nconfig restore\nyes\nconfig diff\nq\n' | just preview debian --practice
```

预览复用源码中的交互、确认、重试和服务摘要逻辑，安装结果、配置差异、端口及凭据为模拟数据，不代表实机验收。改动 `debian13-agent-help` 摘要后，先确认外部命令、绝对路径和端口检查均已被 `tests/preview_services.py` 替代，再更新其中的片段摘要，运行 `python3 -B -m unittest discover -s tests -p 'test_preview*.py'`。预览工具不进入交付镜像。
