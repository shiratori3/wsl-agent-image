# {{title}} 发行版说明

> **内部试装。** 离线验收不能代替 Windows 和 WSL 实机验证；请勿转发整包或使用过的便携目录。

本版基于 Debian 官方的 WSL amd64 镜像（Debian 13，trixie）。适合要在 Linux 里运行 Chromium、检查浏览器沙箱或调试 Linux 图形应用的项目。

- 导入文件：`{{win_archive}}`。向导和便携 Zed 固定连接 `{{slug}}`。
- 便携包：`{{zed_dir}}.zip`，由本产品清单校验。离线连接还需要配套的 Linux 服务端。若清单未登记便携包，上述名称仅为示例，不能使用便携入口。
- `just` 和 `dust` 来自发行版的 APT 软件包 `just`、`du-dust`。系统预装 Chromium 及其沙箱；中文输入法另行联网选装。

## 网页调试

在实例内启动开发服务并确认页面可用。在 Windows 浏览器打开 `http://localhost:5173/`（换成项目实际地址），按 `F12` 查看控制台和网络请求。此时使用 Windows 输入法。

需要测试 Linux 浏览器时，在支持 WSLg 的环境中以 `agent` 启动 `chromium`。需要中文输入时，先按[选装说明](快速开始.md#编程工具与中文输入法)配置输入法，保存并退出已有 Chromium 窗口，再在 Linux 终端运行：

```bash
just -g config run chromium --ozone-platform=x11
```

Windows 浏览器能打开页面，不代表 Linux 图形显示、输入法或沙箱已经正常。遇到沙箱错误请保留报错，不要关闭沙箱。

## 已有实例

旧版能否升级取决于原始配置和官方模板历史能否核实，不取决于是否还能运行旧的平铺命令。选项 `5` 不会更新 Chromium 或操作系统。见[升级已有实例](快速开始.md#升级已有实例)。
