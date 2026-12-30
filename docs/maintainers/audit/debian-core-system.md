# Debian 13 瘦种子系统输入：版权与源码基线

本文记录已完成的离线核对和仍需确认的交付边界，不构成法律意见或分发授权。[总体范围](debian-core.md)和[试装限制](../../../SOURCES.md#预构建制品的试装范围)不变。

## 系统与通知

系统锁 256 行，包括 WSL 继承 132 行、Debian Snapshot 119 行和 Docker 5 行。继承包核对了身份元数据，未取得或逐字节验证全部原始 deb；锁定下载包按来源和摘要核对。Debian 已离线裁减 138 项，保留 `libatomic1` 并将其 APT 标记改为 manual；这不是一次新的 APT 求解或实装证明。

系统输入核对中，版权文件有 245 个直接文件、7 个经链接命中、4 个缺失；公共许可和其他通知须按实际引用保留。输入清单不证明最终归档安装、裁减或覆盖后仍保留这些内容，发布前仍须核对成品。

Docker 五包单独处理：`containerd.io` 保留原版权；投影补入 Moby Engine、CLI、Compose 各自的 `LICENSE` 和 `NOTICE`，以及 Buildx 的 `LICENSE`，合计七份上游原文。补件由 [Docker 通知清单](../../../lib/docker_notices.py)固定摘要并在投影及消费时复核，不改动原始 deb。七份原文不能自动证明所有内含依赖的声明和源码义务已满足。

## Debian 对应源码

251 个 Debian 二进制包按精确源包名和版本对应 162 组直接源包，另取得 9 组 `Built-Using`。两批合计 **559 件、620,975,504 字节（约 592 MiB）**，均在取材进程结束后离线回读，并与获取时的完整回执逐字节一致。该记录不含索引与传输开销，也不是对实际二进制的完整重建证明。

两份完整回执的 SHA-256 分别为：

- 162 组直接源包：`45cd151ac8a14c659c3640a746146f23160b38e61078f62a2473b78a8e8bf575`。
- 另 9 组 `Built-Using`：`f8ea99be692ab74fc961d019c895f515472ba95821070311ceb04b618a30a899`。

签名索引绑定源包文件长度和 SHA-256；离线回读核对实际字节，未单独验证每个维护者 `.dsc` 签名或上游签名。WSL 修改、实际安装脚本和成品通知仍需对照；继承包的原始 deb 字节没有全部验证。

本次合规基线不继续追取 138 组间接线索，不追 Tini 重链接材料或全量二进制重建。该范围决定不是许可豁免，也不证明额外源码或通知永远无须提供。正式分发前仍需依据实际内容和适用许可确认对应源码、构建安装信息及提供方式；若无法满足，须解决问题或调整分发范围。

## 源码附件发布路径

**[对应源码 Release](https://github.com/shiratori3/wsl-agent-image/releases/tag/debian13-sources-4ec0643d6432) 已公开并通过匿名回读。** 锁定源码基线 `b86471a`；[原件清单](debian-core-source-files.json)绑定系统锁和上述 559 件。Snapshot 的 SHA-1 仅用于定位原件，验收按可信清单中的文件名、大小和 SHA-256 执行。离线复算附件 `debian13-sources-4ec0643d6432.tar` 为 **621,578,240 字节**，SHA-256 为 `e3eccf229735510abb2db6c0393d4e4c34ae190e34c5a62a86960370871c7c3b`；这是含封装的归档大小，不是上述原件总字节数。

`.github/workflows/debian-sources.yml` 设计为手动 `workflow_dispatch`，只允许受保护的 `main`，必须勾选 `reviewed`。当前提交须继承该基线并使用同一系统锁；Release 标签目标固定为基线。勾选意味着已同意公开，**作业不会在上传草稿后暂停等待另一次人工确认**，因此须在派发前分别取得运行地点、联网、上传和公开授权。在可信环境、本轮私有工作区中，输出子目录必须不存在；`--cache` 可选，指向含 `cache/` 和 `built-using/` 的本地库存根目录，省略它会联网取材：

```bash
set -euo pipefail
python3 -IBS lib/debian_sources_release.py fetch-and-pack \
  --output "$WORK/sources" --cache "$INVENTORY_ROOT"
python3 -IBS lib/debian_sources_release.py verify-local --directory "$WORK/sources"
```

附件只留在同一 Runner 的临时目录，不通过公开仓库的 Actions 制品中转。GitHub 按作业授予 `contents: write`，固定版本的检出步骤不保留凭据；只有发布脚本显式接收令牌。发布期间不要并发修改草稿、附件或标签。脚本核对当前分支，新建草稿，核对标题、正文、目标提交和全部附件摘要，全部匹配才自动公开，然后调用 `python3 -IBS lib/debian_sources_release.py verify-release` 匿名回读。

**匿名回读失败不能撤回已公开的事实**：停止后续发布，记录状态并处理，不能称为未公开或验收通过。若中途失败，先核对草稿、附件和标签；不要直接公开残缺草稿。

## 维护时复算

在仓库根使用已核验的 WSL 和 deb 缓存，对照[系统输入](debian-core-system.json)、[直接源包映射](debian-core-sources.json)和[应用原件](debian-core-apps.md)。闭包检查需要宿主 `python3-apt`，从 `.tmp/debian13-agent-reproduce/` 读取 WSL 原件；系统审计从 `.tmp/debian13-agent-base/` 读取同一版原件。

```bash
set -euo pipefail
/usr/bin/python3 -IB lib/check_debian_closure.py
python3 -IBS lib/audit_debian_core_system.py | cmp - docs/maintainers/audit/debian-core-system.json
python3 -IBS lib/debian_sources.py map | cmp - docs/maintainers/audit/debian-core-sources.json
python3 -IBS lib/audit_debian_core_apps.py .tmp/debian13-agent-reproduce | cmp - docs/maintainers/audit/debian-core-apps.json
```

这些命令只核对输入和映射，不复现上述两份历史取材回执。`debian_sources.py fetch/verify` 使用自己的 Snapshot 清单和回执格式，不要把历史回执摘要用作其 `--sha256`。系统清单的 `not_approved` 和 `not_verified` 表明脚本本身不签核分发，也不证明对应源码完备。
