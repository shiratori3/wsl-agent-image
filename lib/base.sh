#!/usr/bin/env bash
set -euo pipefail

BUILD=/tmp/debian13-agent-build
INPUTS=/tmp/debian13-agent-inputs
DOCKER_FINGERPRINT=9DC858229FC7DD38854AE2D88D81803C0EBFCD88
SYSTEM_PACKAGES=(
  ca-certificates gpg systemd systemd-sysv dbus-user-session libpam-systemd
  zsh git openssh-client curl unzip rsync ripgrep file zip man-db lsof tmux
  btop vim less jq iproute2 iputils-ping xz-utils
  python3 python3-bcrypt dnsmasq-base bind9-dnsutils sudo
)
DOCKER_PACKAGES=(docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin)

log() {
  printf '[debian13-agent-build] %s\n' "$*"
}

die() {
  printf '[debian13-agent-build] %s\n' "$*" >&2
  exit 1
}

export AGENT_DISTRO=${AGENT_DISTRO-debian-13}
export AGENT_PROFILE=${AGENT_PROFILE-full}
case "$AGENT_PROFILE" in full|agent|core) ;; *) die "未知配置：$AGENT_PROFILE" ;; esac
case "$AGENT_DISTRO" in
  debian-13)
    OS_ID=debian OS_VERSION=13 OS_SUITE=trixie IMAGE_NAME=debian13-agent SYSTEM_LOCK=system.lock
    SYSTEM_PACKAGES+=(du-dust just chromium chromium-sandbox)
    ;;
  ubuntu-24.04)
    OS_ID=ubuntu OS_VERSION=24.04 OS_SUITE=noble IMAGE_NAME=ubuntu2404-agent SYSTEM_LOCK=system.ubuntu-24.04.lock
    # 独立版 pnpm 在 Noble 上动态加载 libatomic.so.1，其他系统包不保证带入。
    SYSTEM_PACKAGES+=(ubuntu-keyring libatomic1)
    ;;
  *) die "未知发行版：$AGENT_DISTRO" ;;
esac
readonly AGENT_DISTRO OS_ID OS_VERSION OS_SUITE IMAGE_NAME SYSTEM_LOCK
readonly DNS_UNIT=$IMAGE_NAME-dnsmasq.service

check_system_lock() {
  [[ -f "$1/$SYSTEM_LOCK" && -s "$1/$SYSTEM_LOCK" && ! -L "$1/$SYSTEM_LOCK" ]] ||
    die "缺少有效的系统锁：$SYSTEM_LOCK"
}

is_locked_phase() {
  [[ $1 == locked || $1 == audit-noble || $1 == baseline || $1 == restore ]]
}

check_system_inputs() {
  if is_locked_phase "$1"; then check_system_lock "$BUILD"; fi
  if [[ $OS_ID == ubuntu && $1 != restore ]]; then
    [[ -f "$BUILD/lib/noble_tools.py" ]] || die '缺少 Ubuntu 工具安装模块 noble_tools.py'
    [[ -d "$INPUTS/tools" ]] || die "缺少 Ubuntu 工具输入：$INPUTS/tools"
  fi
}

declare -a mounts=()
enter_mount() {
  local dest=${!#}
  mount "$@"
  mounts+=("$dest")
}

finish_namespace() {
  local status=$? index
  trap - EXIT
  for ((index = ${#mounts[@]} - 1; index >= 0; index--)); do
    if ! umount -- "${mounts[index]}"; then
      printf '[debian13-agent-build] 卸载失败: %s\n' "${mounts[index]}" >&2
      status=1
    fi
  done
  exit "$status"
}

check_phase() {
  if [[ $OS_ID == ubuntu ]]; then
    if (( $# != 1 )) || ! is_locked_phase "$1"; then
      die 'Ubuntu 24.04 仅允许 locked 或 audit-noble、baseline、restore 阶段'
    fi
    return
  fi
  if [[ $# == 1 && $1 == audit-noble ]]; then
    die 'audit-noble 仅限 Ubuntu 24.04'
  fi
  (( $# == 0 )) || [[ $# == 1 && ( "$1" == system || "$1" == apps || "$1" == locked || "$1" == baseline || "$1" == restore ) ]] ||
    die "未知构建阶段: $*"
}

check_local_assets() {
  local file
  for file in base/wslg-restart setup/fcitx5/templates/{profile,config,classicui.conf,default.custom.yaml,wanxiang-default.custom.yaml}; do
    [[ -f "$1/$file" && -s "$1/$file" && ! -L "$1/$file" ]] || die "缺少有效的构建素材：assets/$file"
  done
}

in_namespace() {
  local root=$1 inputs=$2 project=$3 phase=${4-full} dir node var name major minor index leftover
  check_phase "${@:4}"
  if is_locked_phase "$phase"; then check_system_lock "$project/lib"; fi
  local work=$root$BUILD media=$root$INPUTS
  local -a stdio=(stdin stdout stderr)
  local -a proxy_env=()
  trap finish_namespace EXIT
  for dir in etc proc run tmp dev; do
    [[ -d "$root/$dir" && ! -L "$root/$dir" ]] || die "RootFS 的 /$dir 必须是普通目录"
  done
  mkdir -m 0755 -- "$work"
  mkdir -m 0755 -- "$work/assets"
  install -D -m 0644 -- "$project/lib/base.sh" "$work/base.sh"
  if is_locked_phase "$phase"; then
    install -m 0644 -- "$project/lib/$SYSTEM_LOCK" "$work/$SYSTEM_LOCK"
  fi
  if [[ $phase != system ]]; then mkdir -m 0755 -- "$media"; fi
  if [[ $phase == system || $phase == baseline ]]; then
    install -Dm0644 -t "$work/assets/base" -- "$project/assets/base/"{"$OS_ID.sources",policy-rc.d}
    if [[ $OS_ID == ubuntu ]]; then
      install -Dm0644 -- "$project/lib/noble_tools.py" "$work/lib/noble_tools.py"
    fi
  else
    install -m 0644 -- "$project/lib/provision-apps.sh" "$work/provision-apps.sh"
    if [[ $AGENT_PROFILE == full ]]; then
      cp -R -- "$project/assets/base" "$project/assets/apps" "$project/assets/setup" "$work/assets/"
    else
      cp -R -- "$project/assets/." "$work/assets/"
    fi
    check_local_assets "$work/assets"
    install -D -m 0644 -- "$project/lib/team.py" "$work/lib/team.py"
    if [[ $AGENT_PROFILE != full || -f $project/lib/profiles.py ]]; then
      install -m 0644 -- "$project/lib/profiles.py" "$work/lib/profiles.py"
    fi
    install -m 0644 -- "$project/lib/official_history.py" "$work/lib/official_history.py"
    install -m 0644 -- "$project/components.lock.json" "$work/components.lock.json"
    if [[ $OS_ID == ubuntu ]]; then
      install -m 0644 -- "$project/lib/targets.py" "$work/lib/targets.py"
      install -m 0644 -- "$project/lib/noble_tools.py" "$work/lib/noble_tools.py"
      python3 -I -B "$project/lib/targets.py" stage "$work"
    fi
  fi
  if [[ $phase != apps && $phase != restore ]]; then
    install -m 0644 -- /etc/resolv.conf "$work/build-resolv.conf"
  fi
  for var in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
    if [[ -v "$var" ]]; then proxy_env+=("$var=${!var}"); fi
  done

  enter_mount -t proc -o nosuid,nodev,noexec proc "$root/proc"
  enter_mount -t tmpfs -o mode=0755,nosuid,nodev,noexec tmpfs "$root/run"
  enter_mount -t tmpfs -o mode=0755,nosuid tmpfs "$root/dev"
  mkdir -- "$root/dev/pts" "$root/dev/shm"
  enter_mount -t devpts -o newinstance,ptmxmode=0666,mode=0620,gid=5,nosuid,noexec devpts "$root/dev/pts"
  enter_mount -t tmpfs -o mode=1777,nosuid,nodev,noexec tmpfs "$root/dev/shm"
  for node in 'null 1 3' 'zero 1 5' 'full 1 7' 'random 1 8' 'urandom 1 9' 'tty 5 0'; do
    read -r name major minor <<< "$node"
    mknod -m 0666 -- "$root/dev/$name" c "$major" "$minor"
  done
  ln -s pts/ptmx "$root/dev/ptmx"
  ln -s /proc/self/fd "$root/dev/fd"
  for node in 0 1 2; do
    ln -s "fd/$node" "$root/dev/${stdio[node]}"
  done
  if [[ "$phase" != system ]]; then
    enter_mount --bind -- "$inputs" "$media"
    mount -o remount,bind,ro,nosuid,nodev -- "$media"
  fi

  env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 TERM=dumb \
    DEBIAN_FRONTEND=noninteractive SYSTEMD_OFFLINE=1 AGENT_DISTRO="$AGENT_DISTRO" AGENT_PROFILE="$AGENT_PROFILE" \
    DEBIAN13_AGENT_DOCKER_SOURCE="${DEBIAN13_AGENT_DOCKER_SOURCE:-aliyun}" "${proxy_env[@]}" \
    chroot -- "$root" /bin/bash "$BUILD/base.sh" --chroot "${@:4}"

  # 没有挂载可见于最终产物；任何卸载失败都会阻止发布。
  for ((index = ${#mounts[@]} - 1; index >= 0; index--)); do
    umount -- "${mounts[index]}"
    unset 'mounts[index]'
  done
  rm -rf -- "$work"
  if [[ "$phase" != system ]]; then rmdir -- "$media"; fi
  local -a leftovers=("$root"/tmp/debian13-agent-*)
  if [[ $OS_ID == ubuntu ]]; then leftovers+=("$root/tmp/$IMAGE_NAME"-*); fi
  for leftover in "${leftovers[@]}"; do
    if [[ -e "$leftover" || -L "$leftover" ]]; then
      die "产物仍有构建专用路径: /tmp/${leftover##*/}"
    fi
  done
}

check_base() {
  local ID='' VERSION_ID='' VERSION_CODENAME=''
  # shellcheck source=/dev/null
  . "${1-/etc/os-release}"
  [[ "$ID" == "$OS_ID" && "$VERSION_ID" == "$OS_VERSION" && "$VERSION_CODENAME" == "$OS_SUITE" &&
    "$(dpkg --print-architecture)" == amd64 ]] || die "基础归档不是 ${OS_ID^} $OS_VERSION amd64"
  if getent passwd agent >/dev/null || getent passwd 1000 >/dev/null ||
    getent group agent >/dev/null || getent group 1000 >/dev/null; then
    die '基础归档中的 agent 或 UID/GID 1000 已被占用'
  fi
}

block_service_starts() {
  local policy=$1
  # 保留官方归档自己的 policy；构建临时 policy 不进入产物。
  if [[ -e "$policy" || -L "$policy" ]]; then
    mv -T -- "$policy" "$BUILD/original-policy-rc.d"
  fi
  install -m 0755 -- "$BUILD/assets/base/policy-rc.d" "$policy"
}

restore_service_policy() {
  local policy=$1
  rm -f -- "$policy"
  if [[ -e "$BUILD/original-policy-rc.d" || -L "$BUILD/original-policy-rc.d" ]]; then
    mv -T -- "$BUILD/original-policy-rc.d" "$policy"
  fi
}

configure_debian_sources() {
  # Debian 系 APT 共用装配流程，签名信任根由各自的基础归档提供。
  local apt_dir=/etc/apt/sources.list.d
  if [[ $OS_ID == ubuntu ]]; then
    [[ -s /usr/share/keyrings/ubuntu-archive-keyring.gpg ]] || die '缺少 Ubuntu archive keyring'
  fi
  rm -f -- /etc/apt/sources.list "$apt_dir"/*.list "$apt_dir"/*.sources
  install -D -m 0644 -- "$BUILD/assets/base/$OS_ID.sources" "$apt_dir/$OS_ID.sources"
  rm -f -- /etc/resolv.conf
  install -m 0644 -- "$BUILD/build-resolv.conf" /etc/resolv.conf
}

install_system_packages() {
  configure_debian_sources
  apt-get update
  apt-get install -y --no-install-recommends "${SYSTEM_PACKAGES[@]}"
}

matches_docker_key() {
  # 只接受单个主公钥，不接受在正确公钥旁夹带另一主公钥的 keyring。
  awk -F : -v fingerprint="$DOCKER_FINGERPRINT" '
    $1 == "pub" { ++keys; primary=1 }
    $1 == "sub" { primary=0 }
    $1 == "fpr" && primary { ++primary_fprs; matched=($10 == fingerprint); primary=0 }
    END { exit !(keys == 1 && primary_fprs == 1 && matched) }
  '
}

docker_repository() {
  case "${DEBIAN13_AGENT_DOCKER_SOURCE:-aliyun}" in
    aliyun) printf '%s\n' "https://mirrors.aliyun.com/docker-ce/linux/$OS_ID" ;;
    official) printf '%s\n' "https://download.docker.com/linux/$OS_ID" ;;
    *) die 'DEBIAN13_AGENT_DOCKER_SOURCE 必须是 aliyun 或 official' ;;
  esac
}

configure_docker_source() {
  local key=$1 keyhome=$BUILD/gpg
  mkdir -m 0700 -- "$keyhome"
  if [[ "$(head -n 1 "$key")" != '-----BEGIN PGP PUBLIC KEY BLOCK-----' ]] ||
    ! gpg --batch --no-options --no-autostart --homedir "$keyhome" --with-colons --show-keys "$key" |
      matches_docker_key; then
    die 'Docker APT 签名公钥与官方主密钥指纹不匹配'
  fi
  install -D -m 0644 -- "$key" /etc/apt/keyrings/docker.asc
  docker_sources > /etc/apt/sources.list.d/docker.sources
}

docker_sources() {
  local repo
  repo=$(docker_repository)
  cat <<EOF
Types: deb
URIs: $repo
Suites: $OS_SUITE
Components: stable
Architectures: amd64
Signed-By: /etc/apt/keyrings/docker.asc $DOCKER_FINGERPRINT
EOF
}

install_docker_packages() {
  local key=$BUILD/docker.asc
  curl -q --fail --silent --show-error --location --proto '=https' --tlsv1.2 \
    --output "$key" "$(docker_repository)/gpg"
  configure_docker_source "$key"
  apt-get update
  apt-get install -y --no-install-recommends "${DOCKER_PACKAGES[@]}"
  # 仅操作目标单元文件链接，不接触任何 systemd manager。
  systemctl --root=/ disable docker.service docker.socket containerd.service
}

verify_locked_system() {
  local lock=$1
  dpkg-query -W -f='${Package} ${Version} ${Architecture} ${db:Status-Status}\n' |
    awk '$4 == "installed" { print $1, $2, $3 }' | LC_ALL=C sort > "$BUILD/installed"
  cut -d ' ' -f 1-3 "$lock" | LC_ALL=C sort > "$BUILD/expected"
  diff -u "$BUILD/expected" "$BUILD/installed" || die '已安装软件包与发行版版本锁不符'
  if [[ $OS_ID == ubuntu ]]; then
    local mark
    for mark in auto manual; do
      awk -v mark="$mark" '$4 == mark { print $1 }' "$lock" | LC_ALL=C sort > "$BUILD/expected-$mark"
      apt-mark "show$mark" | LC_ALL=C sort > "$BUILD/installed-$mark"
      diff -u "$BUILD/expected-$mark" "$BUILD/installed-$mark" || die "APT $mark 标记与发行版版本锁不符"
    done
  fi
}

install_locked_system() {
  local name mark digest file
  local -a debs=() auto=() manual=()
  check_system_lock "$BUILD"
  configure_debian_sources
  # 按源码锁逐个校验，绝不将输入目录中未列出的 deb 交给 APT。
  while read -r name _ _ mark digest _; do
    if [[ $mark == auto ]]; then auto+=("$name"); fi
    if [[ $OS_ID == ubuntu && $mark == manual ]]; then manual+=("$name"); fi
    [[ $digest != - ]] || continue
    file="$INPUTS/system/$name.deb"
    [[ -f $file && ! -L $file ]] || die "缺少锁定软件包：$name"
    printf '%s  %s\n' "$digest" "$file" | sha256sum --check --status - || die "软件包摘要不符：$name"
    debs+=("$file")
  done < "$BUILD/$SYSTEM_LOCK"
  # 不读取滚动源，安装后恢复与母版一致的自动依赖标记。
  mkdir "$BUILD/no-sources"
  : > "$BUILD/empty.list"
  apt-get -o Dir::Etc::sourceparts="$BUILD/no-sources" -o Dir::Etc::sourcelist="$BUILD/empty.list" \
    install -y --no-install-recommends "${debs[@]}"
  if (( ${#auto[@]} )); then apt-mark auto "${auto[@]}" >/dev/null; fi
  if (( ${#manual[@]} )); then apt-mark manual "${manual[@]}" >/dev/null; fi
  configure_docker_source "$INPUTS/system/docker.asc"
  systemctl --root=/ disable docker.service docker.socket containerd.service
  verify_locked_system "$BUILD/$SYSTEM_LOCK"
}

check_system_packages() {
  local -a packages=("${SYSTEM_PACKAGES[@]}" "${DOCKER_PACKAGES[@]}")
  dpkg-query -W -f='${db:Status-Status}\n' "${packages[@]}" |
    awk -v count="${#packages[@]}" '$0 != "installed" { bad=1 } END { exit (bad || NR != count) }' ||
    die '系统层软件包未完整安装，不能装配应用'
}

create_agent_account() {
  useradd --create-home --user-group --uid 1000 --shell /bin/zsh --password '!' agent
  chage -d 0 agent
  usermod --password '!' root
  # 在离线 RootFS 中预设 linger，不调用宿主的 logind。
  install -D -o root -g root -m 0644 -- /dev/null /var/lib/systemd/linger/agent
}

install_terminal_hooks() {
  local etc=$1
  # Debian 登录 Bash 经 /etc/profile 加载同一份 bash.bashrc。
  grep -Eq '^[[:space:]]*(\.|source)[[:space:]]+/etc/bash\.bashrc([[:space:]]|$)' "$etc/profile" ||
    die '登录 Bash 未加载 /etc/bash.bashrc'
  cat >> "$etc/bash.bashrc" <<'EOF'

if [[ $- == *i* && -z ${BASH_EXECUTION_STRING+x} && -t 0 && -t 1 && -t 2 && ( $EUID == 0 || $EUID == 1000 ) ]]; then
EOF
  sed -e "s/@IMAGE@/$IMAGE_NAME/g" -e "s/@STATE@/${IMAGE_NAME//-/_}/g" >> "$etc/zsh/zshrc" <<'EOF'

if [[ -o interactive && -z ${ZSH_EXECUTION_STRING+x} && -t 0 && -t 1 && -t 2 && ( $EUID == 0 || $EUID == 1000 ) ]]; then
  # 恢复首次向导的登录会话也由终端入口集中显示摘要，避免用户模板重复打印。
  if [[ $EUID == 1000 && ! -f /home/agent/.local/state/@IMAGE@/configured ]]; then
    _@STATE@_setup_session=1
  fi
EOF
  local startup
  for startup in "$etc/bash.bashrc" "$etc/zsh/zshrc"; do
    sed "s/@IMAGE@/$IMAGE_NAME/g" >> "$startup" <<'EOF'
  # 只用系统配方，不查找当前项目或用户目录。root 不继承 just 和 Shell 的环境选项。
  if [[ $EUID == 0 ]]; then
    /usr/bin/env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root LANG=C.UTF-8 WSL_DISTRO_NAME="${WSL_DISTRO_NAME-}" /usr/bin/just --no-dotenv --justfile /usr/local/share/@IMAGE@/instance.just init || exit 1
  else
    /usr/bin/just --no-dotenv --justfile /usr/local/share/@IMAGE@/instance.just init || exit 1
  fi
fi
EOF
  done
}

install_agent() {
  local assets=$BUILD/assets/base
  create_agent_account
  install -o agent -g agent -m 0644 -- "$assets/zshenv" /home/agent/.zshenv
  install -o agent -g agent -m 0644 -- "$assets/zshrc" /home/agent/.zshrc
  install -o agent -g agent -m 0644 -- "$assets/p10k.zsh" /home/agent/.p10k.zsh
  install -o agent -g agent -m 0644 -- "$assets/tmux.conf" /home/agent/.tmux.conf
  if [[ $AGENT_PROFILE == full ]]; then
    install -D -m 0755 -- "$assets/$IMAGE_NAME-help" "/usr/local/bin/$IMAGE_NAME-help"
    install -D -o root -g root -m 0755 -- "$assets/$IMAGE_NAME-init" "/usr/local/sbin/$IMAGE_NAME-init"
    install -D -o root -g root -m 0755 -- "$assets/$IMAGE_NAME-terminal" "/usr/local/bin/$IMAGE_NAME-terminal"
  fi
  install -D -o root -g root -m 0755 -- "$assets/wslg-restart" /usr/local/bin/wslg-restart
  install_terminal_hooks /etc
}

install_windows_links() {
  local bin=$1 windows=/etc/$IMAGE_NAME-windows-root target link
  local targets=(
    System32/wsl.exe System32/WindowsPowerShell/v1.0/powershell.exe
    System32/cmd.exe System32/clip.exe explorer.exe
  )
  # 在应用层创建，不解析目标；由副本首次启动向导绑定实际 Windows 目录。
  for target in "${targets[@]}"; do
    link=$bin/${target##*/}
    [[ ! -L "$link" && ! -e "$link" ]] || die "Windows 互操作入口已存在：$link"
  done
  for target in "${targets[@]}"; do
    link=$bin/${target##*/}
    ln -sT -- "$windows/$target" "$link"
    chown -h root:root -- "$link"
  done
}

install_windows_binding() {
  local source=$1 target=$2
  install -D -o root -g root -m 0755 -- "$source" "$target"
  if [[ $AGENT_PROFILE != full ]]; then
    # Ubuntu 在进入 chroot 前已完成发行版展开；只改安装副本的标记。
    grep -Fq -- "$IMAGE_NAME-v1" "$target" || die 'Windows 绑定程序缺少产品标记'
    sed -i -e "s/$IMAGE_NAME-v1/$IMAGE_NAME-v1-$AGENT_PROFILE/g" \
      -e 's/；已改密的 agent 可运行 just -g recover windows rebind 系统目录//' "$target"
  fi
}

prepare_wsl() {
  local assets=$BUILD/assets/base
  # WSL 注入自身的 /init；不用基础归档可能带的发行版 OOBE 账号创建入口。
  rm -f -- /init /etc/wsl-distribution.conf
  install -m 0644 -- "$assets/wsl.conf" /etc/wsl.conf
  [[ ! -L /etc/$IMAGE_NAME-windows-root && ! -e /etc/$IMAGE_NAME-windows-root ]] ||
    die '母版不应包含 Windows 目录绑定'
  install_windows_binding "$assets/$IMAGE_NAME-bind-windows" "/usr/local/sbin/$IMAGE_NAME-bind-windows"
  install_windows_links /usr/local/bin
  install -m 0644 -- "$assets/dnsmasq.conf" "/etc/$IMAGE_NAME-dnsmasq.conf"
  install -D -m 0644 -- "$assets/$DNS_UNIT" "/etc/systemd/system/$DNS_UNIT"
  dnsmasq --test --conf-file="/etc/$IMAGE_NAME-dnsmasq.conf"
  systemctl --root=/ enable "$DNS_UNIT"
}

check_image_accounts() {
  local pkg groups
  pkg=$(dpkg-query -W -f='${db:Status-Status}' openssh-server 2>/dev/null) || pkg=
  [[ "$pkg" != installed ]] || die '产物不应包含 openssh-server'
  groups=$(id -nG agent)
  [[ " $groups " != *' docker '* && " $groups " != *' sudo '* ]] ||
    die 'agent 不应属于 docker 或 sudo 组'
}

finalize_image() {
  check_image_accounts
  write_image_identity /etc /var/lib/dbus
}

reset_build_identity() {
  local etc=$1 dbus=$2
  rm -f -- "$etc/resolv.conf" "$etc/machine-id" "$etc/$IMAGE_NAME-image"
  install -m 0444 -- /dev/null "$etc/machine-id"
  if [[ -d "$dbus" ]]; then
    ln -sfnT -- /etc/machine-id "$dbus/machine-id"
  fi
}

finish_system_layer() {
  local etc=$1 state=$2
  reset_build_identity "$etc" "$state/dbus"
  rm -f -- "$state/systemd/random-seed"
}

prepare_image_identity() {
  local etc=$1 dbus=$2
  if [[ $OS_ID == ubuntu && ( -e $etc/debian13-agent-image || -L $etc/debian13-agent-image ) ]]; then
    die 'Ubuntu 母版混入 Debian 产品标记'
  fi
  reset_build_identity "$etc" "$dbus"
  install -m 0644 -- "$BUILD/assets/base/resolv.conf" "$etc/resolv.conf"
}

write_image_identity() {
  local etc=$1 dbus=$2
  prepare_image_identity "$etc" "$dbus"
  local suffix=''
  if [[ $AGENT_PROFILE != full ]]; then suffix=-$AGENT_PROFILE; fi
  printf '%s-v1%s\n' "$IMAGE_NAME" "$suffix" > "$BUILD/image-marker"
  install -m 0644 -- "$BUILD/image-marker" "$etc/$IMAGE_NAME-image"
}

in_chroot() {
  local phase=${1-full} policy=/usr/sbin/policy-rc.d
  check_phase "$@"
  log 'START 基础系统'
  check_base /etc/os-release
  check_system_inputs "$phase"
  if [[ $phase == apps || $phase == restore ]]; then
    if [[ $phase == restore ]]; then
      [[ ! -e $INPUTS/system && ! -L $INPUTS/system ]] || die '恢复基线不应包含系统安装输入'
      verify_locked_system "$BUILD/$SYSTEM_LOCK"
      log 'OK restore：系统锁复核通过，未提供系统安装输入，跳过 apt-get'
    fi
    check_system_packages
  else
    block_service_starts "$policy"
    if [[ $OS_ID == ubuntu ]]; then
      trap 'restore_service_policy /usr/sbin/policy-rc.d' EXIT
    fi
    if [[ $phase == audit-noble ]]; then
      log 'START audit-noble：仅验证独立 staging，非交付；不写产品标记'
    fi
    if is_locked_phase "$phase"; then
      install_locked_system
      if [[ $OS_ID == ubuntu ]]; then
        check_system_packages
        /usr/bin/python3 -I -B "$BUILD/lib/noble_tools.py" install "$INPUTS/tools"
      fi
    else
      install_system_packages
      install_docker_packages
    fi
    if [[ $phase == system || $phase == baseline ]]; then
      # 在发布缓存前确认本轮安装完整，避免后续构建反复命中不可用的系统层。
      check_system_packages
      if [[ $OS_ID == ubuntu ]]; then trap - EXIT; fi
      restore_service_policy "$policy"
      finish_system_layer /etc /var/lib
      log 'OK 基础系统'
      return
    fi
  fi
  install_agent
  prepare_wsl
  log 'OK 基础系统'
  log 'START 应用制品'
  /bin/bash "$BUILD/provision-apps.sh" "$INPUTS"
  /usr/bin/python3 -I -B "$BUILD/lib/team.py"
  log 'OK 应用制品'
  log 'START 收尾'
  if [[ $phase == audit-noble ]]; then
    check_image_accounts
    prepare_image_identity /etc /var/lib/dbus
    trap - EXIT
    restore_service_policy "$policy"
    log 'OK 收尾 audit-noble：非交付；已验证团队模板和 just -g 导航，未验证首次登录及服务运行'
    return
  fi
  if [[ $OS_ID == ubuntu ]]; then trap - EXIT; fi
  if [[ "$phase" == full || "$phase" == locked ]]; then restore_service_policy "$policy"; fi
  finalize_image
  log 'OK 收尾'
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  case "${1:-}:$#" in
    --namespace:4|--namespace:5)
      [[ $$ == 1 && "$2" == */.debian13-agent-build.*/rootfs && -d "$2" && ! -L "$2" ]] ||
        die '只允许 build.sh 在私有 PID 命名空间装配 staging'
      in_namespace "${@:2}"
      ;;
    --chroot:1|--chroot:2)
      [[ "$0" == "$BUILD/base.sh" && "${SYSTEMD_OFFLINE:-}" == 1 &&
          -d /proc/1/root && ! / -ef /proc/1/root ]] ||
        die '拒绝在 staging chroot 外运行基础系统步骤'
      in_chroot "${@:2}"
      ;;
    *) die 'base.sh 是 build.sh 的内部步骤' ;;
  esac
fi
