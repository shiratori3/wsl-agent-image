# Debian 13 amd64 Core 应用原件复核

**正式 Core 含这些应用，公开瘦种子不含。** 21 件普通原件与仓库 SHA-256 一致。两项 Git 另记对象与实验依据。复算本身不联网、不执行制品，安装路径是按代码推导，不是成品测量。以下缺口针对再次分发装配成品，不是要求公开种子携带这些程序的源码。

离线测试用 [v2 投影规则](../../../lib/public_projection.py)核对清单中的安装路径均在剔除范围内，包括 Lightpanda 程序、许可与源码。它不能发现其他路径下的意外副本。[本地装配](../../../lib/archive_backend.py)从另备的缓存按目标档位重新加入应用；这份清单仅覆盖 Core，不覆盖 Agent、Full 的增量。Chromium 及其专用依赖已在[系统锁裁减](debian-core.md)时移除，不属于延后应用。

## 复算与边界

在仓库根、可信工作树中运行，需 Python 3.11+ 和只读原件目录。命令不枚举缓存，不读 bundle，不把输出写回锁或缓存：

```bash
set -o pipefail
python3 -B lib/audit_debian_core_apps.py .tmp/debian13-agent-reproduce |
  cmp - docs/maintainers/audit/debian-core-apps.json
python3 -B -m unittest discover -s tests -p 'test_audit_debian_core_apps.py'
```

[清单](debian-core-apps.json)按 `lib/native_inputs.py` 的 `inventory("core")` 对齐 `lib/app_inputs.py`、`assets/apps/provision.py` 和 `components.lock.json`：8 件程序原件、10 件许可、3 件源码。`ordinary` 的键是原件相对路径，`sha256` 指整个原件，`url` 是锁及构造规则给出的来源，不证明发布者签名。`installed` 是主要落点，`additional_installs` 包含 uvx、bunx 及 mise 垫片。`git_evidence_only` 不计入 21 件。`assembly_only` 列出延后角色，`public_seed_roles` 为空。系统包、基础发行版、项目自有文件及其他档位不在本清单内。

`lib/mkosi_core.py` 调用 `_licenses` 制备许可包。除 chezmoi 外，通知进入 `/home/agent/.local/share/doc/debian13-agent-apps/`，按角色命名为 `.txt`，另有三个原样源码包和装配生成的 `SHA256SUMS`。`assets/apps/provision.py` 的 `checkout`、`destinations` 及 `lib/team.py` 决定落点。后续应对成品复核这些文件、链接、版权和免责声明是否保留，不能只比对下载摘要。

## 移出公开层的关键原因

1. **gitstatusd v1.5.4。** 程序包只有 `gitstatusd-linux-x86_64`，装入 Powerlevel10k 的 `gitstatus/usrbin/gitstatusd`。独立许可与源码根 `LICENSE` 同摘要，是 GPLv3 正文；`src/gitstatus.cc` 明示第 3 版或以后版本。`Makefile` 链接 `-lgit2`，`build` 会校验依赖包并启用内置 zlib。源码 `build.info` 要求 `tag-0ad3d776aa86dd607dc86dcd7f77ad3ed7ebec61`、SHA-256 `c5d0117ae74d3ef244c26f10cce022019077dbc4563e6251fa9f56d36868ce74`，实际随附 `tag-2ecf33948a4df9ef45a66c68b8ef24a5e60eaac6`、`4ce11d71ee576dbbc410b9fa33a9642809cc1fa687b315f7c23eeb825b251e93`。后者 `COPYING` 是 GPLv2 限定版附链接例外，例外不覆盖所有修改和单独分发；`deps/` 另含 pcre、http-parser、zlib 等文本。**不能仅凭任一标签反推二进制实际依赖**。须取得该发布二进制的构建依据，核准对应源码、补丁、构建与安装脚本、依赖、通知及分发方式，或改用可追溯构建。当前装配只验证已锁的包，不能证明对应关系。
   静态补查已锁原件：`gitstatusd-linux-x86_64` 中可见两处 `libgit2 1.1.0`，随附 `tag-2ecf339…` 源码的 `include/git2/version.h` 也声明 `LIBGIT2_VERSION "1.1.0"`。版本号一致不足以区分同一版本的不同提交或补丁，不能消除 `build.info` 的摘要冲突。未执行该程序。

2. **Bun 1.4.2。** ZIP 仅目录和 `bun`，`bunx` 是链接。`LICENSE.md` 首句称本体 MIT，但未附完整 MIT 授权与版权段；文中明确静态链接 JavaScriptCore/WebKit，称 LGPL-2，提及 WebCore、可重链接对象及拉取补丁版 WebKit 的步骤。表格另列 tinycc（LGPL v2.1）、BoringSSL、libarchive、ICU、Apache/BSD 组件、多许可选择、嵌入的 JS polyfills 和 esbuild 移植来源。表格含平台限定，不能当作 Linux 实际链接清单。原件中没有独立对应源码或重链接对象包，链接和构建指引本身不证明履约。须确认确切版本、适用许可、修改、完整文本和通知、可得源码与可实际重链接的材料和方式；不能解决时应调整选材后重审。

3. **Lightpanda 1.0.11。** [发布资产](https://github.com/lightpanda-io/browser/releases/tag/1.0.11)不是不可变 Release。锁定 Linux x86_64 原件 SHA-256、[提交](https://github.com/lightpanda-io/browser/tree/6e6e18813f52794f00bf1809cd60f4798e3e4992)对应的 AGPL-3.0 文本及源码归档摘要。两产品三档装到 `~/.local/bin/lightpanda`，不自启。源码归档不含全部外部依赖和预编译 V8；若分发或修改后提供网络服务，须按实际情形核对 [AGPLv3](https://www.gnu.org/licenses/agpl-3.0.en.html) 和依赖许可。

## 其他组件和内嵌材料

- **Node.js 22.23.1** 整树保留，另从根 `LICENSE` 逐字复制 `node.txt`，SHA-256 `c738ae413cf561f174e34f6961f8ca458aae2369a73640dda6234c629b98bcc4`。原文含 Node 贡献者和 Joyent 授权、43 个 `located at` 分节，包括 ICU、OpenSSL、V8、libuv、corepack、npm 等，并非单一 MIT。包内 npm 10.9.8 的 `LICENSE` 附 Artistic License 2.0，明确依赖各按自身条款；另有 corepack 0.34.6。197 个带名称版本的清单中 7 个同目录未见常规通知名，需逐项核对上级汇总、源文件及实际条款。
- **pnpm 11.15.1** 的入口与 `dist/` 一并安装。独立 MIT 文本保留 Rico Sta. Cruz、Zoltan Kochan 及贡献者版权。入口中可见已启用的 `NODE_SEA_FUSE_…:1` 和 `v26.0.0` 字串，是另含 Node 运行时的线索，并非精确来源证明，不能以 Node 22 通知替代。22 个包清单中 6 个同目录未见常规通知名；还要核查打包 JS、node-gyp 及 `dist/vendor/fastlist-0.3.0-{x64,x86}.exe` 两个随附 Windows 程序的来源和通知，不能因目标是 Linux 就忽略。
- **mise 2026.7.3、uv 0.11.28** 分别为单文件和仅含 uv、uvx 的归档。mise 独立 MIT 文本署 Jeff Dickey；uv 将 Astral 的 MIT 文本和 Apache 2.0 正文按此顺序直接拼接，不能从两份文件推出全部依赖的授权方式。只读字串抽查两者均见 `rustls-0.23.41`、`tokio-1.52.3`、`reqwest-0.13.4` 路径。须按实际构建特性核对 Rust、原生库、静态资源和适用的 NOTICE、修改说明。
- **chezmoi 2.75.0** 仅安装 `/usr/local/bin/chezmoi` 与 `/usr/local/share/doc/chezmoi/LICENSE`。程序成员摘要符合组件锁；独立 MIT 许可（Tom Payne）与包内 `LICENSE` 同摘要，README 和补全脚本不在这个安装步骤中。程序内 `dep` 记录去重得 170 个模块与版本对，含 go-git、cobra 等；不是完整依赖或授权证明，需核查 Go 运行时、模块及内嵌资源通知。
- **Zinit、Powerlevel10k** 各自独立 MIT 文本含多方版权与保留条款。按 Git blob 格式计算许可对象 ID，均等于 `lib/mkosi_git.py` 已审根树条目；清单记录仓库、提交、树、入口与许可对象。`experiment_sha256` 仅按提交抄录 `.tmp/core-ci.sRrv6wUv/reproduction.log` 的 `independent_sha256`，复算不重新生成或验签，**不是旧缓存摘要或签核**。安装流程克隆并分离检出，不能只审入口和根许可，还须确认成品所含工作树、`.git` 历史、第三方文件及其通知和再分发范围。

`archive` 只统计普通文件；`notice_dirs` 按 LICENSE、LICENCE、COPYING、NOTICE 及点号或短横线后缀计目录。`no_adjacent_notice` 只检查 `node_modules` 下含名称、版本的 `package.json` 同目录，不判断是否违规，也无法发现全部打包依赖。二进制字串仅作复查线索。更新任一锁、安装流程或独立实验时，应重新审阅差异和未闭合项，不能直接覆盖清单视为通过。
