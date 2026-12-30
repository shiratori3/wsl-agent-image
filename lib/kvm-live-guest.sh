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
        platform|media|recipe|version|workspace|base|summary|build|archive|write|browser|browser_8[0-9]) ;;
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
    local src=$job/payload/build
    distro=debian
    if [[ -f $src/system.ubuntu-24.04.lock ]]; then
        distro=ubuntu
        [[ ! -e $src/system.lock ]]
        printf '%s  %s\n' \
            76badb27715edf144f34b2545f0902c12dfcd46703f6576a7205c29b39fd8540 "$src/system.ubuntu-24.04.lock" \
            76697a1675dc9a3c3c1283ae56f8e9d636a83bff0358d8078dc92258d9f3b759 "$src/lib/kvm_noble_audit.py" |
            sha256sum --check --strict --status
    fi
    case "$distro:$(cat "$job/payload/phase")" in
        debian:baseline) stage=baseline; config=163448d73a21fd388465fabf5dcb215a7028a85cf2c877ed88f7b6d24ec8b58b ;;
        debian:restore)  stage=core; config=0cdafc845fcc1a8259d3ac0147b87ad5dabf698f2e967721ed87181c03f99a1f ;;
        ubuntu:baseline) stage=baseline; config=7b20f7f59be0b523e8be0c35c47e3a6fa8da594c0d86f3018e58cc9f9d1961e2 ;;
        ubuntu:restore)  stage=core; config=bd93ebe2efb84926fab20f0de8c39487074f15c4a4146ccf5f3eaf471fe6b687 ;;
        *) return 1 ;;
    esac
    printf '%s  %s\n' "$config" "$job/mkosi.conf" \
        3786816ba283b325f31b783ae6b9b22236c3b7dacfa2486dea87e543036d7f47 "$job/finalize.chroot" |
        sha256sum --check --strict --status
}

noble_tree() {
    # v26 直接读 tar 不恢复 security.capability。只在一次性客体中以数字属主保真展开。
    local tree=$work/base kind=wsl ring=/usr/share/keyrings/ubuntu-archive-keyring.gpg
    if [[ $stage == core ]]; then kind=baseline; fi
    mkdir -m 0755 "$tree"
    tar --extract --gzip --file="$job/base.tar.gz" --directory="$tree" --numeric-owner \
        --same-owner --same-permissions --acls --xattrs '--xattrs-include=*' --anchored \
        --exclude={,./}{dev,proc,sys,tmp,run,var/tmp}'/*'
    /usr/bin/python3 -IBS "$job/payload/build/lib/kvm_noble_audit.py" "$tree" "$kind"
    # mkosi 会在 Live 工具树检查目标发行版公钥。只使用上一步验过的公钥环，不覆盖已有文件。
    [[ ! -L $ring ]]
    if [[ ! -e $ring ]]; then install -m 0644 "$tree$ring" "$ring"; fi
    [[ -f $ring ]] && cmp -- "$tree$ring" "$ring"
}

mk() {
    env -i PATH="$PATH" LANG=C.UTF-8 HOME=/root MKOSI_INTERPRETER=/usr/bin/python3 \
        /mnt/pilot/tools/bin/mkosi "$@"
}

browser() {
    # 输入盘的父目录仅 root 可读。将已审测试文件复制到一次性 Live 系统，不写入目标树。
    local dir=/kvm-browser rc
    mkdir -m 0755 "$dir"
    install -m 0444 /mnt/pilot/browser/{probe.py,*.whl} "$dir/"
    printf '%s  %s\n' b3f1fe4523945eee54be01889465c03e3d63c19ad9c9a4adda90287d6c04da03 "$dir/probe.py" |
        sha256sum --check --strict --status
    env -i LANG=C.UTF-8 PATH=/usr/bin:/bin /usr/bin/timeout -k 5s 180s \
        /usr/bin/setpriv --reuid=65534 --regid=65534 --clear-groups --no-new-privs \
        --bounding-set=-all --inh-caps=-all --ambient-caps=-all \
        /usr/bin/python3 -IBS "$dir/probe.py" "$distro" < "$1" || {
            rc=$?
            if (( rc >= 80 && rc <= 89 )); then step=browser_$rc; fi
            return 1
        }
}

build() {
    step=version
    local version
    version=$(mk --version)
    [[ $version == 'mkosi 26' ]]
    step=workspace
    mkdir -m 0700 "$work"
    local limit=8G
    if [[ $distro == ubuntu ]]; then limit=10G; fi
    mount -t tmpfs -o size="$limit",mode=0700 tmpfs "$work"
    mkdir -m 0700 "$work"/{work,cache,packages,out}
    if [[ $distro == ubuntu ]]; then
        step=base
        noble_tree
    fi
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
    if [[ $stage == core ]]; then
        step=browser
        browser "$archive"
    fi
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
