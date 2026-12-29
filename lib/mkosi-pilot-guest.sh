#!/bin/bash
# 仅供独立、无凭据的 NoCloud 临时客体。外部审核工作包和介质后才允许手动进入下一步。
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
umask 077
[[ $0 == /mnt/pilot/guest.sh && $EUID == 0 && $# == 1 && $(systemd-detect-virt --vm) == kvm ]] || exit 71
[[ $(uname -m) == x86_64 && -d /sys/class/net/lo ]] || exit 72
# 允许本地回环；不依据 operstate 推断外部网络是否可达。
interfaces=(/sys/class/net/*)
[[ ${#interfaces[@]} == 1 && ${interfaces[0]} == /sys/class/net/lo ]] || exit 73
input=/dev/disk/by-id/virtio-pilot-input
output=/dev/disk/by-id/virtio-pilot-return
[[ -b $input && -b $output && ! $input -ef $output && $(blockdev --getro "$input") == 1 &&
   $(blockdev --getro "$output") == 0 && $(blockdev --getsize64 "$output") == 2147483648 ]] || exit 74
[[ $(findmnt -n -M /mnt/pilot -o SOURCE) -ef $input ]] || exit 75
opts=,$(findmnt -n -M /mnt/pilot -o OPTIONS),
[[ $opts == *,ro,* && $opts != *,noexec,* && $opts == *,nosuid,* && $opts == *,nodev,* ]] || exit 76
[[ $(cat /mnt/pilot/job/payload/phase) == baseline && -s /usr/share/keyrings/debian-archive-keyring.gpg ]] || exit 77
cd /
work=/var/tmp/wsl-mkosi
mk() {
  env -i PATH="$PATH" LANG=C.UTF-8 HOME=/root MKOSI_INTERPRETER=/usr/bin/python3 \
    /mnt/pilot/tools/bin/mkosi "$@"
}
[[ $(mk --version) == 'mkosi 26' ]] || exit 78
case "$1" in
  summary)
    mkdir -m 0700 "$work"
    mount -t tmpfs -o size=6G,mode=0700 tmpfs "$work"
    mkdir -m 0700 "$work"/{work,cache,packages,out}
    mk --directory=/mnt/pilot/job summary
    touch "$work/summary-ok"
    ;;
  build)
    [[ $(findmnt -n -M "$work" -o FSTYPE) == tmpfs && -f $work/summary-ok ]] || exit 79
    rm -- "$work/summary-ok"
    mk --directory=/mnt/pilot/job build
    archive=$work/out/baseline.tar.gz
    [[ -f $archive && ! -L $archive && $(stat -c %h "$archive") == 1 ]] || exit 80
    size=$(stat -c %s "$archive")
    (( size > 0 && size < 2147483648 )) || exit 81
    # 只交接归档字节，不在宿主解析客体磁盘的分区或文件系统。
    dd if="$archive" of="$output" bs=1M conv=notrunc,fsync status=none
    printf '候选字节数：%s\n' "$size"
    sha256sum -- "$archive"
    ;;
  *) exit 82 ;;
esac
