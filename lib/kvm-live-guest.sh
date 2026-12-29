#!/bin/bash
# 仅供已验签的 Debian Live 13.8.0 standard 客体。由宿主固定以下内核参数，无需改 initrd：
# boot=live live-media=/dev/sr0 nopersistence noeject console=tty0 panic=1
# systemd.mask=live-config.service systemd.getty_auto=no systemd.swap=no
# systemd.mount-extra=/dev/disk/by-id/virtio-pilot-input:/mnt/pilot:ext4:ro,noload,nodev,nosuid,exec
# systemd.run=/mnt/pilot/guest.sh systemd.run_success_action=poweroff systemd.run_failure_action=poweroff
# 宿主提供 VGA（不显示），串口不是控制台。guest.sh 须为 0755；job/ 和 tools/ 由宿主独立校验。
set -euo pipefail
exec </dev/null >/dev/null 2>&1
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
umask 077
input=/dev/disk/by-id/virtio-pilot-input
output=/dev/disk/by-id/virtio-pilot-return
work=/var/tmp/wsl-mkosi
job=/mnt/pilot/job

report() {
    # 每次重新设置串口，避免换行转换；不把文件描述符传给构建进程。
    { stty raw -echo 115200 && printf '%s\n' "$1"; } <>/dev/ttyS0 >&0
}

failed() {
    case "$step" in
        platform|media|recipe|version|workspace|summary|build|archive|write) ;;
        *) step=internal ;;
    esac
    report "KVM_LIVE ERROR $step"
}

platform() {
    [[ $(uname -m) == x86_64 && $(uname -r) == 6.12.117+deb13-amd64 ]]
    [[ $(cat /etc/debian_version) == 13.8 && -s /usr/share/keyrings/debian-archive-keyring.gpg ]]
    udevadm wait --timeout=30 "$input" "$output" /dev/sr0
    local interfaces=(/sys/class/net/*) device
    [[ ${#interfaces[@]} == 1 && ${interfaces[0]} == /sys/class/net/lo ]]
    # 未加载驱动的 PCI 网卡也拒绝；只允许两块 virtio 块设备，排除 9p、virtiofs 等通道。
    for device in /sys/bus/pci/devices/*/class; do
        [[ $(<"$device") != 0x02* ]]
    done
    local devices=(/sys/bus/virtio/devices/*/device)
    [[ ${#devices[@]} == 2 ]]
    for device in "${devices[@]}"; do
        [[ $(<"$device") == 0x0002 ]]
    done
}

media() {
    [[ -b /dev/sr0 && $(blockdev --getro /dev/sr0) == 1 &&
       $(findmnt -n -M /run/live/medium -o SOURCE) -ef /dev/sr0 ]]
    [[ -b $input && -b $output && ! $input -ef $output && $(blockdev --getro "$input") == 1 &&
       $(blockdev --getro "$output") == 0 && $(blockdev --getsize64 "$output") == 2147483648 ]]
    [[ $(findmnt -n -M /mnt/pilot -o SOURCE) -ef $input &&
       $(findmnt -n -M /mnt/pilot -o FSTYPE) == ext4 ]]
    local opts
    opts=,$(findmnt -n -M /mnt/pilot -o OPTIONS),
    [[ $opts == *,ro,* && $opts != *,noexec,* && $opts == *,nosuid,* && $opts == *,nodev,* ]]
}

recipe() {
    # 不解析可本地化的 summary。只接受和已审离线配方完全一致的配置与收尾守卫。
    case "$(cat "$job/payload/phase")" in
        baseline) stage=baseline; config=163448d73a21fd388465fabf5dcb215a7028a85cf2c877ed88f7b6d24ec8b58b ;;
        restore)  stage=core; config=0cdafc845fcc1a8259d3ac0147b87ad5dabf698f2e967721ed87181c03f99a1f ;;
        *) return 1 ;;
    esac
    printf '%s  %s\n' "$config" "$job/mkosi.conf" \
        10b8516b6d78b104fbddeb7b486ece67f8f8741fee8a699c3d2e081133df1491 "$job/finalize.chroot" |
        sha256sum --check --strict --status
}

mk() {
    env -i PATH="$PATH" LANG=C.UTF-8 HOME=/root MKOSI_INTERPRETER=/usr/bin/python3 \
        /mnt/pilot/tools/bin/mkosi "$@"
}

build() {
    step=version
    local version
    version=$(mk --version)
    [[ $version == 'mkosi 26' ]]
    step=workspace
    mkdir -m 0700 "$work"
    mount -t tmpfs -o size=8G,mode=0700 tmpfs "$work"
    mkdir -m 0700 "$work"/{work,cache,packages,out}
    step=summary
    mk --directory="$job" summary
    step=build
    mk --directory="$job" build
    step=archive
    local archive=$work/out/$stage.tar.gz size digest
    [[ -f $archive && ! -L $archive && $(stat -c %h "$archive") == 1 ]]
    size=$(stat -c %s "$archive")
    (( size > 0 && size < 2147483648 ))
    digest=$(sha256sum -- "$archive")
    digest=${digest%% *}
    [[ $digest =~ ^[0-9a-f]{64}$ ]]
    step='write'
    dd if="$archive" of="$output" bs=1M conv=notrunc,fsync status=none
    trap - EXIT
    report "KVM_LIVE OK $stage $size $digest"
}

[[ $0 == /mnt/pilot/guest.sh && $EUID == 0 && $# == 0 &&
   $(systemd-detect-virt --vm) == kvm && -c /dev/ttyS0 ]]
step=platform
trap failed EXIT
[[ $PPID == 1 ]]
[[ " $(cat /proc/cmdline) " == *" systemd.run=/mnt/pilot/guest.sh "* &&
   " $(cat /sys/class/tty/console/active) " != *" ttyS0 "* ]]
cd /
platform
step=media
media
step=recipe
recipe
build
