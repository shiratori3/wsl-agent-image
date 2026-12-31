# {{title}} 发行版说明

> **仅供本人内部试装，未做 Windows 或 WSL 实机验证。** 请勿分发。

本版基于 Canonical 的 Ubuntu 24.04.5 WSL amd64 镜像（noble），使用锁定的软件包和独立的官方配置基线。适合需要 Ubuntu 24.04 用户空间、通过 Windows 浏览器调试网页的项目。

- 导入文件：`{{win_archive}}`。向导和便携 Zed 固定连接 `{{slug}}`。
- `just` 1.60.0 和 `dust` 1.2.8 来自各自上游发布的 x86-64 静态程序，不由系统 APT 更新。选项 `5` 也不会更新它们，不能借用其他产品的升级历史。
- 镜像保留 WSLg，不预装 GUI 或 Chromium，也不接入 Chrome DevTools MCP；Linux 输入法和图形应用仍待实机验证。
- 各档按锁装配 Lightpanda 1.0.11（AGPL-3.0）用于自动化，不放入公开瘦种子；它是有兼容性限制的无头 CDP/Playwright 浏览器，不是图形浏览器，在真实 WSL 环境尚未实测。

## 网页调试

在实例中启动开发服务，先确认服务在 Linux 内可用。人工可视化使用 Windows 宿主浏览器（例如 Windows Chrome）打开 `http://localhost:<端口>`，按 `F12`，刷新并查看控制台和网络请求；例如端口为 `5173` 时打开 `http://localhost:5173/`。这依赖 WSL 的 `localhostForwarding=true`。

使用 Windows 输入法即可，不需要启用远程调试端口。仅 Windows 侧打不开时，先核对监听地址、端口占用和 WSL 的 localhost 转发。

## 便携 Zed 的旧说明

本版对应 `{{zed_dir}}.zip`。已审 ZIP 内 README 所说的“未接入部署向导”是候选阶段的旧说明。当前向导已支持该包，不要改名、改包或混用其他版本。

`3 → 3` 校验并打开 Zed，首次离线连接还需要清单中配套的 Linux 服务端；`4 → 2` 只准备 Windows 程序。附件已通过离线核对，不代表已在实机连通。见[日常使用](快速开始.md#开始开发)。
