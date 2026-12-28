# WSL Agent Image 镜像维护约定

## 母版与交付边界

- 本项目构建团队使用的独立 WSL 2 RootFS，不安装到当前 WSL，不读取个人 dotfiles，不引入个人配置或上级项目文件。
- 构建、封包、导入验收是独立阶段。构建只能写本轮的 staging 与显式 RootFS 输出，封包不修改 RootFS。正式交付目录、WSL 导入与注销分别需要明确授权。
- 外部制品记录版本、来源、校验值与适用许可。不可从个人 home 或已有母机抽取登录态、历史、机器身份或凭据来补足缺失制品。
- 母版保留首次改密状态，不预生成 Linux 密码、Paseo 身份与密码或 Magpie Web key。Paseo 和 Magpie 仅在副本启动时初始化；只在本地交互终端提供经批准的初始密码回显。
- 增量封包只以已校验、未初始化的干净归档为基础，不回收已登录或验收过的副本。保留旧版交付目录。Debian 归档名保持 `debian13-agent.tar.gz`；Ubuntu 使用独立产品名与基线，[复用归档](BUILD.md#ubuntu-完整试装包与复用)须提供独立可信摘要。

## 选择输出位置

- 构建、封包、制作候选或离线测试前，按[临时输出与正式交付](BUILD.md#临时输出与正式交付)在**仓库根 `.tmp/`** 下按事项创建独立目录。显式指定尚不存在的输出子目录，不直接写到仓库根，也不混入可复用缓存。此约定不限制工具接受用户显式指定的路径。
- Windows PE 临时操作遵守[Windows 测试隔离](BUILD.md#windows-测试隔离)。正式交付另获授权，在批准的交付根下按产品、日期和源码版本新建独立目录。
- 收尾时核对归属和引用，只清理本轮不再需要的临时产物。保留可复用缓存、独立审核记录及仍需追溯的证据。

## 按改动选择验证

- 改首页、指南或随包说明：按[文档维护](CONTRIBUTING.md#文档维护)区分源码与交付布局，运行[定向回归](docs/maintainers/TESTING.md#只检查文档与预览)。分别检查两个产品各四份渲染文档的内容、链接和锚点，不把维护指南放入交付包。
- 改模拟菜单：按[交互预览](docs/maintainers/PREVIEW.md)核对模拟边界，不使用真实凭据。改官方模板或升级附件：按[升级维护流程](docs/maintainers/UPGRADE.md#维护升级附件)保留已发布历史，分别复核两个产品的摘要绑定。
- 改首次登录、密码或用户服务：先读[首次登录与用户配置](docs/INSTANCE.md#首次登录与用户配置)。后台登录不能抢初始化锁；改密后先验证用户服务恢复，再测试重启。
- 改 Windows 向导、提权或安装判断：先读[部署向导维护要点](docs/maintainers/WINDOWS-WIZARD.md#部署向导维护要点)。保持查看、部署、预览和自动化的权限与副作用分离；已有 WSL 不升级、降级或补写配置。
- 换 Debian 的 MSI 或 Dashboard：按[更换安装包](docs/maintainers/WINDOWS-WIZARD.md#维护者更换安装包)运行 `update_packages.py`，不用重建 RootFS。该工具仅用于 Debian；共享输入变化后复核 Ubuntu 绑定。两产品完整包都要预备[已审的对应 Zed ZIP](BUILD.md#自行制作同版-zed-便携包)。不要直接信任共享目录中的清单或执行其中的提权代码。
- 按[开发验证](docs/maintainers/TESTING.md#开发验证)运行离线回归和受影响入口的语法检查。真实 APT 构建、Windows 安装、Dashboard 导入和 Windows 访问须另获授权，按[最终交付验收](docs/maintainers/TESTING.md#验收最终交付包)分别记录实测条件和未测项。
