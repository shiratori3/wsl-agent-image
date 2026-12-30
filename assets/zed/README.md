# Zed 1.29.3 · Windows x64 便携启动器

请先导入名为 `debian13-agent` 的 WSL 发行版。推荐在 `Prepare-WSL.ps1` 中选 `3 → 3`，由向导校验、解压并打开 `/home/agent`。也可以自行核对 ZIP 的 SHA-256，完整解压到可写目录，双击 `Start-Zed.cmd`。不要直接在压缩包中运行。

首次连接可能需要联网获取 Zed 远程服务端。打开工作区后，在内置终端完成首次改密。如果双击后未打开，请在 PowerShell 中运行 `.\Start-Zed.cmd` 查看错误。

启动器指定本目录的 `data` 保存用户数据，默认关闭自动更新。请勿直接启动 `Zed.exe`，它不会自动使用这些参数。不同解压目录不共享这份配置；如有其他 Zed 窗口正在运行，建议先保存工作并退出。不要把使用后的目录转发给他人。

这是本项目整理的启动包，不是上游发布的 ZIP。程序原文件来自 [Zed Industries 的 Windows x64 安装包](https://github.com/zed-industries/zed/releases/tag/v1.29.3)，未修改。使用前请阅读 `licenses/Zed-Terms.rtf`，另见[对应源码及许可说明](https://github.com/zed-industries/zed/tree/v1.29.3#license)。本包不授予额外的再分发权。
