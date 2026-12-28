# 来源与许可范围

## 根许可证适用范围

**本项目有权授权的自有源码和[下表列明的六份附带文件](#六份附带文件的许可)均采用 [Apache License 2.0（Apache-2.0）](LICENSE)。** 这项授权不改变上游作品的权属，也不改变其他材料的许可。

- **源码树内的其他材料**：第三方代码、引用或改编中的上游部分、其他模板及附带材料保留各自适用的许可和声明。文件没有单独的许可头、与项目同处一个目录或出现在历史快照中，都不能证明它是自有源码。权属或授权范围未核清的部分不能据根许可证推定为已授权。
- **构建输入**：下载的软件、依赖、模型、技能、字体、数据和安装附件按各自条款使用。版本锁和哈希用于核对内容，不证明分发权。
- **生成制品**：根许可证不统一覆盖 RootFS、Windows 交付包或重封装的 ZIP。随制品携带的上述源码和六份文件仍依 Apache-2.0 授权；其余内容及整包的分发条件须按实际版本、修改、接收范围和提供方式复核。

### 预构建制品的试装范围

本项目不对外分发预构建整包。现有制品的试装范围如下，不限制 Apache-2.0 授予的源码和文件使用、修改及再分发权利。

- **Debian 13**：仅限原有内部试装，不转发整包或使用过的便携目录。
- **Ubuntu 24.04**：仅限原获准者本人内部试装，不得分发。该限制也适用于已核验的 Ubuntu Zed 便携包。

### 许可证与通知

再分发适用 Apache-2.0 的作品或衍生作品时，按[第 4 条](LICENSE)提供许可证副本，标明修改过的文件，保留适用的版权、专利、商标及归属声明。若上游随作品提供 `NOTICE`，按该条保留与所分发内容相关的归属通知。

当前源码快照中未发现需合并到根目录的独立 `NOTICE`。这不免除逐项核对制品的义务。例如，[Codex 的 `codex.NOTICE`](components.lock.json)、[Better Paseo 的 `THIRD-PARTY-NOTICES.txt`](assets/apps/provision.py) 和[技能锁列出的上游通知](assets/apps/magpie-skills.lock.json)都应随对应内容保留。根 `LICENSE` 不替代这些文件，也不会由现有封包流程自动加入交付目录；分发前需另行核对实际随附材料。

## 源码基线与附带文件

独立版以源码快照 `e5d8013d382ff24b23e793b12b3e714fd753cd38` 中的镜像项目为基线（树标识 `b55a5e65e0391c7e6f8f4eea696dd299eb1d415d`，167 个文件）。这些标识仅用于溯源，不是构建输入。构建、验证、预览和缓存都从本项目解析，不依赖外部工作树、提交历史或个人配置。

### 六份附带文件的许可

已确认下表六份文件均为原创或已取得按 **Apache-2.0** 发布的权利，全部纳入根 [LICENSE](LICENSE) 的适用范围。该确认只涉及表中列出的文件，不推定具体作者，也不延伸到来源项目的其他内容。

这六份文件来自同一源码快照，内容未经改动。WSLg 图形恢复项目的 `restart-wslg-graphics.sh` 按实例内命令改名，另五份来自 Fcitx5 项目的同名默认偏好模板。未引入这些项目的安装器、用户单元或词库。下表保留各文件在基线时的最近变更和内容摘要，供溯源核对。

| 项目文件 | 最近变更 | SHA-256 |
| --- | --- | --- |
| `assets/base/wslg-restart` | `5f968e6` | `2c02235081c47491a9ccb7793a87f7da8667cfb86d73caacec4cb949fad2390d` |
| `assets/setup/fcitx5/templates/profile` | `8fe8661` | `1d3142c4831de8c2b2a5f9dddfab11f4ec21409f0975f60c8b4e8bd86602c3c0` |
| `assets/setup/fcitx5/templates/config` | `b542732` | `3e5c0e988a187d0b016146695c4b91703adf1e31d2d1a6c3b02d3b4e1b910708` |
| `assets/setup/fcitx5/templates/classicui.conf` | `8fe8661` | `bbab1bf5b2e2310d7bb8a50a82f8698a3431bc1c059e801c93c86280ca555147` |
| `assets/setup/fcitx5/templates/default.custom.yaml` | `8fe8661` | `d449acaab657ffb0e97f3cee031d9dec5771dec40c3ee3fbddfae5c3785e7bcb` |
| `assets/setup/fcitx5/templates/wanxiang-default.custom.yaml` | `c08d8d6` | `4287d1095272987774ef5074cdecb9c87a95f087580379e8a79d5dd1f90bcccd` |

WSLg 脚本仅供手动恢复，默认不发信号。应用前保存工作，所有发行版的图形窗口都可能断开。输入法模板仅作首次播种，不替代现有偏好。

### 源码与模板

- [出厂模板记录](assets/setup/official-templates.json)用于旧实例升级。基线有五版模板差异和三版旧 Zsh 配置，已用原导出逻辑在内存中重算，逐字节一致，SHA-256 为 `544b0a5b11290aba5db1c67e6856795900f38856d40b9e38dc375247f964c8f0`。其中的标识和文本不是源码仓库历史。保留这些数据是为了识别旧版与本地修改；不得从已登录实例收集模板。
- `assets/base/p10k.zsh`、`zshrc` 和 `zsh/90.theme.zshrc` 是主题配置与加载逻辑，不是 zinit、Powerlevel10k 完整源码。`assets/setup/clash-bridge.sh` 与 `clash_install.py` 适配并在安装时调整锁定的 `wnlen/clash-for-linux` 脚本。`lib/zed_extract_worker.py` 使用外部 Binary Refinery 接口。`lib/official_history.py`、`lib/upgrade_init.py` 处理 Git 格式。离线检查未发现明显的整套第三方源码拷贝，未与上游逐行比对；公开前仍需确认原创、改编和署名范围。
- `files/` 只有附件清单。源码树不附带操作系统归档、安装器、插件运行树、技能包、模型、个人配置或第三方许可证归档。清单列出的版本、许可字段和摘要不等于已经核验许可正文。

## 构建输入与分发前复核

准备输入时按实际版本核对上游条款、版权说明、通知和对应源码，保存能与交付包对应的证据。不要用源码许可替代附件许可，或把内部试装当成公开分发授权。

| 范围 | 已记录的来源与仍需确认的事项 |
| --- | --- |
| Linux 及 Docker | [构建指南](BUILD.md)与 `lib/system*.lock` 记录发行版和包版本。按实际 Debian、Ubuntu、Docker 等包核对版权、对应源码及发行版政策；签名只验证来源。 |
| CLI、代理和数据 | [组件说明](COMPONENTS.md)和 [组件锁](components.lock.json)记录 Codex、AGY、Mihomo、Zashboard、Clash、yq、subconverter 等。AGY 的适用协议、复制及分发权未核实；不能以原样打包代替授权。核对 GPL 组件完整对应源码、构建依赖、提供方式及 GEO 数据各上游条款。 |
| 应用、模型与插件 | [制品说明](assets/apps/README.md)和 [输入工具](lib/app_inputs.py)记录来源。保留 Paseo、Better Paseo、Magpie、DSH、模型和插件各自的通知及许可。按 [npm 锁](lib/app-locks/) 逐包核查，包括 LibreOffice Kit 的 MPL、libvips 的 LGPL 和 Claude Agent SDK 的专门条款。Better Paseo 是非沙箱插件，不应把许可核验当作运行安全保证。 |
| 技能 | [技能锁](assets/apps/magpie-skills.lock.json)中 28 项均选入内部镜像：16 项 Apache-2.0、11 项 MIT、1 项 `NOASSERTION`（`doc-coauthoring`）。须补核最后一项授权，以及字体、XML Schema 等内嵌资产的许可。 |
| Windows 与 Zed | [附件清单](files/packages.json)、[Ubuntu Zed 清单](files/zed.ubuntu-24.04.json)和[构建指南](BUILD.md)列出输入。核对 Dashboard 的 GPL 对应源码、WSL MSI、Terminal、Zed 安装包、服务端及所有附带组件。重封装不额外授予分发权；已核验的 Ubuntu 便携包见[试装范围](#预构建制品的试装范围)。 |
| 构建工具 | [Ubuntu 工具锁](lib/noble_tools.py)记录 just 与 dust 的程序和许可摘要。[提取工具锁](lib/zed_extract.json)列出构建时使用的工具，未逐项登记许可；本次未下载核对，不能据此认定可把工具随包提供。 |

公开源码前逐项核对来源未决的文件、改编部分及署名。对尚未核清的内容，应先补齐授权或合规材料，再决定是否纳入拟分发的制品。**未核实不等于一律禁止，也不表示已有分发权。**
