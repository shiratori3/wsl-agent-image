#!/bin/bash
set -euo pipefail

if (( $# != 1 )); then
    printf '用法：%s <本地输入目录>\nRESULT 失败；workspace=未创建\n' "$0" >&2
    exit 2
fi

here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if [[ "$here" != /tmp/debian13-agent-build || "${SYSTEMD_OFFLINE:-}" != 1 ||
    ! -d /proc/1/root || / -ef /proc/1/root ]]; then
    printf 'RESULT 失败：只允许在构建 staging chroot 内装配应用；workspace=未创建\n' >&2
    exit 2
fi
exec /usr/bin/python3 -I -B "$here/assets/apps/provision.py" "$1"
