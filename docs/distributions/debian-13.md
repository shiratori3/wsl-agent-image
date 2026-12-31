# {{title}} 发行版说明

> **内部试装。** 离线验收不能代替 Windows 和 WSL 实机验证；请勿转发整包或使用过的便携目录。

本版基于 Debian 官方的 WSL amd64 镜像（Debian 13，trixie），可使用 Windows 浏览器调试实例内的网页服务。

- 导入文件：`{{win_archive}}`。向导和便携 Zed 固定连接 `{{slug}}`。
- 便携包：`{{zed_dir}}.zip`，由本产品清单校验。离线连接还需要配套的 Linux 服务端。若清单未登记便携包，上述名称仅为示例，不能使用便携入口。
- `just` 和 `dust` 来自发行版的 APT 软件包 `just`、`du-dust`。中文输入法另行联网选装。母版不预装 GUI 或 Chromium，保留 WSLg；旧包可能仍含旧浏览器。
- 各档按锁装配 Lightpanda 1.0.11（AGPL-3.0）用于自动化，不放入公开瘦种子；它是有兼容性限制的无头 CDP/Playwright 浏览器，不是图形浏览器，在真实 WSL 环境尚未实测。

## 网页调试

在实例内启动开发服务并确认页面可用。人工可视化使用 Windows 宿主浏览器（例如 Windows Chrome）打开 `http://localhost:<端口>`，按 `F12` 查看控制台和网络请求；例如端口为 `5173` 时打开 `http://localhost:5173/`。这依赖 WSL 的 `localhostForwarding=true`；使用 Windows 输入法。

Windows 浏览器能打开页面，不代表 Linux 图形显示或输入法已经正常。

## 已有实例

旧版能否升级取决于原始配置和官方模板历史能否核实，不取决于是否还能运行旧的平铺命令。选项 `5` 不更新操作系统，也不移除旧实例已有浏览器。见[升级已有实例](快速开始.md#升级已有实例)。
