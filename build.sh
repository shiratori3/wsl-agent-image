#!/usr/bin/env bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
if ! command -v python3 >/dev/null; then export PATH="$PATH:/usr/local/bin"; fi

readonly DEFAULT_BASE='.tmp/debian13-agent-base/Debian_WSL_AMD64_v1.26.0.0.wsl'
readonly DEFAULT_BASE_SHA256='5ec7dc68216e75d1d4d4761474e99d8461a98d316537110314b137122a879e0f'

usage() {
  printf '%s\n' 'WSL Agent Image：首参数可为 --distro debian-13（默认）或 --distro ubuntu-24.04（仅锁定复现，Windows Chrome 手动调试）。' \
    '检查发行版输入登记：bash build.sh [--distro 目标] [--profile core|agent|full] --check-target [--full]' \
    '生成锁定系统基线：bash build.sh [--distro 目标] --build-baseline OUT' \
    '只读复核：bash build.sh [--distro 目标] --verify-baseline DIR --baseline-sha256 HASH（独立可信的 baseline.json 摘要）' \
    '复现时可在 --distro 之后、--reproduce 或 --reproduce-full 之前加 [--profile core|agent|full] [--baseline DIR --baseline-sha256 HASH]，默认 full。' \
    '只读复核 Noble 系统缓存：bash build.sh --distro ubuntu-24.04 --verify-cache PATH' \
    '审核本地归档：bash build.sh [--distro 目标] --inspect-base --base PATH --base-sha256 SHA256' \
    '复现输出目录可含 {product}，按目标展开为 debian13-agent 或 ubuntu2404-agent。'
  printf '%s\n' '复现发行版：bash build.sh --reproduce <不存在的输出目录>（需要本地 Linux amd64 Docker 和网络）'
  printf '%s\n' '复现含 Windows 附件的完整包：bash build.sh [--distro 目标] --reproduce-full <不存在的输出目录> [--windows-offline]' \
    '按 files/packages.json 获取 6 件官方附件；配套 Zed 便携 ZIP 另备到 .tmp/debian13-agent-reproduce-windows/（root 入口为 .tmp/debian13-agent-reproduce-root-windows/）。' \
    'Ubuntu 仅供内部试装，使用独立缓存 .tmp/ubuntu2404-agent-reproduce-windows/ 和已审核的 -ubuntu2404-agent.zip，不自动重组。' \
    '--windows-offline 仅从缓存离线准备 Windows 附件；RootFS 构建和 Docker 镜像拉取仍可能需要网络。'
  printf '%s\n' '用法: sudo bash build.sh [--base <Debian 13 amd64 WSL .tar/.tar.gz/.wsl> --base-sha256 <hex>] [--system-cache <目录> [--system-cache-mode auto|only|refresh]] --inputs <本地制品目录> --rootfs <不存在的目录>' \
    "省略两个基础镜像参数时只读使用仓库根目录下的 $DEFAULT_BASE，不下载基础镜像。" \
    "默认 SHA-256: $DEFAULT_BASE_SHA256" \
    '指定可信系统缓存目录后：auto 命中复用、缺失构建；only 只允许命中；refresh 强制更新系统软件。' \
    '未指定系统缓存目录时照常完整构建，不读写系统缓存。' \
    '可选环境变量：DEBIAN13_AGENT_DOCKER_SOURCE=aliyun（默认）或 official。'
}

die() {
  printf '[debian13-agent-build] %s\n' "$*" >&2
  exit 1
}

workspace=
workspace_fd=
cache_stage=
child=
cleanup() {
  local status=$? result=OK cleaned=无
  trap - EXIT
  trap '' HUP INT TERM
  if [[ -n "$child" ]]; then
    kill -TERM "$child" 2>/dev/null || true
    wait "$child" 2>/dev/null || true
  fi
  if [[ -n "$workspace" ]]; then
    if [[ -n $workspace_fd && ! -L $workspace && $workspace -ef /proc/self/fd/$workspace_fd ]] &&
      rm -rf --one-file-system -- "$workspace"; then
      cleaned=已清理
    else
      cleaned="清理失败: $workspace"
      status=1
    fi
  fi
  if [[ -n "$cache_stage" ]] && ! rm -rf --one-file-system -- "$cache_stage"; then
    cleaned="缓存暂存清理失败: $cache_stage；构建目录: $cleaned"
    status=1
  fi
  if ((status != 0)); then result=FAIL; fi
  printf '[debian13-agent-build] RESULT %s (%d); workspace: %s\n' "$result" "$status" "$cleaned" >&2
  exit "$status"
}

require_host() {
  [[ "$(uname -s)" == Linux && "$EUID" == 0 ]] || die '需要以 root 身份在 Linux 构建'
}

extract_rootfs() {
  TAR_OPTIONS='' tar --extract --numeric-owner --same-permissions --delay-directory-restore \
    --file "$1" --directory "$2" "${@:3}"
}

run_phase() {
  local project=$1 stage=$2 inputs=$3 docker_source=$4 status=0
  local -a phase=("${@:5}")
  printf '[debian13-agent-build] START 隔离构建 phase=%s\n' "${phase[0]:-full}"
  # 网络沿用宿主；挂载、PID、IPC 与宿主隔离。父进程不持有任何 staging 挂载。
  AGENT_DISTRO="$AGENT_DISTRO" AGENT_PROFILE="$profile" DEBIAN13_AGENT_DOCKER_SOURCE="$docker_source" unshare --mount --propagation private --pid --ipc --fork --kill-child \
    /bin/bash "$project/lib/base.sh" --namespace "$stage" "$inputs" "$project" "${phase[@]}" &
  child=$!
  wait "$child" || status=$?
  child=
  ((status == 0)) || die "隔离构建失败（退出码 $status）"
  printf '[debian13-agent-build] OK 隔离构建 phase=%s\n' "${phase[0]:-full}"
}

main() {
  unset AGENT_PROFILE
  local base expected actual inputs output leaf parent project stage tool docker_source cache_mode=off
  local -A options=()
  local -a tools=(unshare mount umount chroot mknod tar sha256sum)
  local -a phase=()
  local AGENT_DISTRO=debian-13 product=debian13-agent
  local profile=full baseline='' baseline_sha='' profile_set=no
  local locked_base=${DEFAULT_BASE##*/} locked_sha=$DEFAULT_BASE_SHA256 noble
  if [[ ${1:-} == --distro ]]; then
    AGENT_DISTRO=${2:-}
    case "$AGENT_DISTRO" in
      debian-13) ;;
      ubuntu-24.04)
        product=ubuntu2404-agent
        ;;
      *) die "未知发行版：$AGENT_DISTRO" ;;
    esac
    shift 2
  fi
  if [[ $# == 1 && ( "$1" == --help || "$1" == -h ) ]]; then
    usage
    return
  fi
  project="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
  local -a audit=(python3 -I -B "$project/lib/targets.py")
  local -a layer=(python3 -IB "$project/lib/baseline.py" "$AGENT_DISTRO")
  if [[ ${1:-} == --verify-baseline ]]; then
    [[ $# == 4 && -n $2 && $3 == --baseline-sha256 ]] || die '需要 --verify-baseline DIR --baseline-sha256 HASH'
    "${layer[@]}" verify "$2" "$4"
    return
  fi
  if [[ ${1:-} == --profile ]]; then
    profile=${2:-}
    case $profile in core|agent|full) ;; *) die '需要 --profile core|agent|full' ;; esac
    profile_set=yes
    shift 2
  fi
  if [[ ${1:-} == --baseline ]]; then
    [[ $# -ge 5 && -n $2 && $2 != --* && $3 == --baseline-sha256 && $4 =~ ^[[:xdigit:]]{64}$ ]] ||
      die '需要 --baseline DIR --baseline-sha256 HASH'
    baseline_sha=${4,,}
    baseline=$("${layer[@]}" path "$2" "$baseline_sha")
    shift 4
    [[ $1 == --reproduce || $1 == --reproduce-full || $1 == --locked-system ]] || die '基线仅用于锁定复现'
  fi
  if [[ $profile_set == yes ]]; then
    case ${1:-} in
      --check-target|--reproduce|--reproduce-full|--locked-system) ;;
      --base)
        [[ ${3:-} == --base-sha256 && ${5:-} == --locked-system ]] ||
          die '--profile 与基础归档仅用于 --locked-system'
        ;;
      *) die '--profile 仅用于检查或锁定复现' ;;
    esac
  fi
  if [[ ${1:-} == --verify-cache ]]; then
    [[ $AGENT_DISTRO == ubuntu-24.04 && $# == 2 && -n $2 ]] || die '仅支持 --distro ubuntu-24.04 --verify-cache PATH'
    python3 -I -B "$project/lib/noble_cache.py" "$2"
    return
  fi
  if [[ ${1:-} == --check-target ]]; then
    [[ $# == 1 || ( $# == 2 && $2 == --full ) ]] || die '仅允许追加 --full'
    "${audit[@]}" check --distro "$AGENT_DISTRO" "${@:2}"
    if [[ $profile != full || -f $project/lib/profiles.py ]]; then
      python3 -IB "$project/lib/profiles.py" "$profile"
    fi
    return
  fi
  if [[ ${1:-} == --inspect-base ]]; then
    [[ $# == 5 && $2 == --base && $4 == --base-sha256 ]] || die '需要 --base PATH --base-sha256 SHA256'
    "${audit[@]}" base "$3" --distro "$AGENT_DISTRO" --sha256 "$5"
    return
  fi
  # 缺少发布输入的目标在触碰 Docker、宿主缓存或提权路径前退出，不能回落到 Debian 默认值。
  if [[ $AGENT_DISTRO == ubuntu-24.04 ]]; then
    if [[ ${1:-} == --reproduce-full ]]; then phase=(--full); fi
    "${audit[@]}" preflight --distro "$AGENT_DISTRO" "${phase[@]}" || return 1
    noble=$("${audit[@]}" noble-base --distro "$AGENT_DISTRO")
    read -r locked_base locked_sha <<< "$noble"
  fi
  if [[ ${1:-} == --reproduce || ${1:-} == --reproduce-full || ${1:-} == --build-baseline ]]; then
    if [[ $1 != --reproduce-full ]]; then
      [[ $# == 2 && -n $2 && $2 != --* ]] || { usage >&2; exit 2; }
    else
      [[ -n ${2:-} && $2 != --* && ( $# == 2 || ( $# == 3 && $3 == --windows-offline ) ) ]] ||
        { usage >&2; exit 2; }
      if [[ $AGENT_DISTRO == debian-13 ]]; then
        "${audit[@]}" preflight --distro "$AGENT_DISTRO" --full || return 1
      fi
    fi
    # shellcheck source=lib/reproduce.sh
    source "$project/lib/reproduce.sh"
    output=${2//\{product\}/$product}
    if [[ -n $baseline ]]; then
      parent=$(realpath -e -- "$(dirname -- "$output")")
      [[ $parent != "$baseline" && $parent != "$baseline/"* ]] || die '输出不得写入基线'
    fi
    reproduce "$project" "$output" "$1" "${3:-}" "$AGENT_DISTRO" "$product" "$locked_base" "$locked_sha" \
      "$profile" "$baseline" "$baseline_sha"
    return
  fi
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM

  while (( $# )); do
    case "$1" in
      --locked-system|--locked-baseline)
        (( ${#phase[@]} == 0 )) || die '锁定阶段不能重复'
        if [[ $1 == --locked-baseline ]]; then phase=(baseline)
        elif [[ -n $baseline ]]; then phase=(restore)
        else phase=(locked); fi
        shift; continue ;;
      --base|--base-sha256|--inputs|--rootfs|--system-cache|--system-cache-mode) ;;
      *) die "未知选项: $1" ;;
    esac
    [[ -z "${options[$1]+seen}" && $# -ge 2 && -n "$2" && "$2" != --* ]] ||
      die "选项重复或缺少值: $1"
    options[$1]=$2
    shift 2
  done
  [[ -n "${options[--inputs]:-}" && -n "${options[--rootfs]:-}" ]] ||
    { usage >&2; die '缺少构建参数：必须指定 --inputs 和 --rootfs'; }
  [[ "${options[--base]+seen}" == "${options[--base-sha256]+seen}" ]] ||
    die '--base 和 --base-sha256 必须同时指定或同时省略'
  if [[ -n "${options[--system-cache]:-}" ]]; then
    tools+=(flock gzip cmp)
    cache_mode=${options[--system-cache-mode]:-auto}
    case "$cache_mode" in
      auto|only|refresh) ;;
      *) die '--system-cache-mode 必须为 auto、only 或 refresh' ;;
    esac
  elif [[ -n "${options[--system-cache-mode]:-}" ]]; then
    die '--system-cache-mode 需要 --system-cache'
  fi
  docker_source=${DEBIAN13_AGENT_DOCKER_SOURCE:-aliyun}
  [[ "$docker_source" == aliyun || "$docker_source" == official ]] ||
    die 'DEBIAN13_AGENT_DOCKER_SOURCE 必须是 aliyun 或 official'
  if [[ -n $baseline ]]; then
    [[ -z ${options[--base]:-} ]] || die '消费基线不能同时指定基础归档'
  elif [[ $AGENT_DISTRO == ubuntu-24.04 || ${phase[0]:-} == baseline ]]; then
    [[ ${#phase[@]} != 0 && -n ${options[--base]:-} ]] ||
      die '此模式仅允许锁定构建，请使用 --reproduce；内部阶段必须明确指定基础归档和摘要'
  fi
  if [[ ${#phase[@]} -gt 0 ]]; then
    [[ $cache_mode == off ]] || die '锁定构建不能混用滚动系统缓存'
    docker_source=official
  fi
  base=${options[--base]:-$project/$DEFAULT_BASE}
  expected=${options[--base-sha256]:-$locked_sha}
  [[ ${#phase[@]} == 0 || "$expected" == "$locked_sha" ]] || die "锁定构建要求原版 $AGENT_DISTRO 基础归档"
  require_host
  [[ "$base" == *.tar || "$base" == *.tar.gz || "$base" == *.wsl ]] || die '--base 必须为 .tar、.tar.gz 或 .wsl'
  [[ "$expected" =~ ^[0-9A-Fa-f]{64}$ ]] || die '--base-sha256 必须是 64 位十六进制'
  if [[ -z $baseline ]]; then
    [[ -f "$base" ]] || die "基础镜像不存在或不是普通文件: $base"
    IFS= read -r -d '' base < <(realpath -ez -- "$base")
  else
    base=$baseline
  fi
  [[ -d "${options[--inputs]}" ]] || die '--inputs 不是目录'
  IFS= read -r -d '' inputs < <(realpath -ez -- "${options[--inputs]}")

  # 只解析父目录，不跟随输出本身的符号链接；staging 与输出位于同一文件系统。
  output=${options[--rootfs]}
  while [[ "$output" == */ && "$output" != / ]]; do output=${output%/}; done
  leaf=${output##*/}
  [[ -n "$leaf" && "$leaf" != . && "$leaf" != .. ]] || die '--rootfs 必须指定新目录'
  IFS= read -r -d '' parent < <(dirname -z -- "$output")
  IFS= read -r -d '' parent < <(realpath -ez -- "$parent") || die '--rootfs 的父目录不存在'
  [[ -d "$parent" ]] || die '--rootfs 的父路径不是目录'
  output=${parent%/}/$leaf
  [[ -z $baseline || $output != "$baseline/"* ]] || die '输出不得写入基线'
  [[ ! -e "$output" && ! -L "$output" ]] || die "--rootfs 已存在: $output"

  [[ ${phase[0]:-} == baseline || ( -f "$project/lib/provision-apps.sh" && -d "$project/assets/apps" ) ]] || die '缺少应用构建子步骤或 assets/apps'
  for tool in "${tools[@]}"; do
    command -v "$tool" >/dev/null || die "宿主缺少命令: $tool"
  done
  printf '[debian13-agent-build] mode=build base=%q sha256=%s inputs=%q rootfs=%q docker-source=%s system-cache=%q cache-mode=%s\n' \
    "$base" "${expected,,}" "$inputs" "$output" "$docker_source" "${options[--system-cache]:-无}" "$cache_mode"
  workspace=$(mktemp -d -- "${parent%/}/.debian13-agent-build.XXXXXXXX")
  exec {workspace_fd}<"$workspace"
  stage=$workspace/rootfs
  mkdir -- "$stage"
  if [[ -n $baseline ]]; then
    "${layer[@]}" snapshot "$baseline" "$baseline_sha" "$workspace/system.tar.gz"
    extract_rootfs "$workspace/system.tar.gz" "$stage" --xattrs --xattrs-include='*' --acls
    rm -- "$workspace/system.tar.gz"
    run_phase "$project" "$stage" "$inputs" "$docker_source" restore
  else
    printf '[debian13-agent-build] START 校验官方 RootFS\n'
    # 复制后校验并解包同一份私有快照，不重新打开原始输入。
    cp --reflink=auto -- "$base" "$workspace/base.tar"
    actual=$(sha256sum < "$workspace/base.tar")
    [[ "${actual%% *}" == "${expected,,}" ]] || die '官方 RootFS 的 SHA-256 不匹配'
    printf '[debian13-agent-build] OK 校验官方 RootFS\n'
    if [[ "$cache_mode" == off ]]; then
      if [[ $AGENT_DISTRO == ubuntu-24.04 ]]; then
        extract_rootfs "$workspace/base.tar" "$stage" --xattrs --xattrs-include=security.capability
      else
        extract_rootfs "$workspace/base.tar" "$stage"
      fi
      rm -- "$workspace/base.tar"
      run_phase "$project" "$stage" "$inputs" "$docker_source" "${phase[@]}"
    else
      # shellcheck source=lib/system-cache.sh
      source "$project/lib/system-cache.sh"
      prepare_system "$project" "$stage" "${expected,,}" "$docker_source" \
        "${options[--system-cache]}" "$cache_mode" "$output"
      run_phase "$project" "$stage" "$inputs" "$docker_source" apps
    fi
  fi
  if [[ ${phase[0]:-} == baseline ]]; then
    local digest
    digest=$("${layer[@]}" create "$stage" "$workspace/baseline")
    stage=$workspace/baseline
  fi
  printf '[debian13-agent-build] START 发布产物\n'
  [[ ! -L $workspace && $workspace -ef /proc/self/fd/$workspace_fd && -d $stage && ! -L $stage ]] ||
    die '无法确认暂存目录身份，拒绝发布'
  mv --no-clobber --no-target-directory -- "$stage" "$output"
  [[ ! -e "$stage" ]] || die "--rootfs 已被占用: $output"
  if [[ ${phase[0]:-} == baseline ]]; then
    printf 'OK 发布锁定系统基线: %q\nBASELINE_SHA256=%s\n' "$output" "$digest"
  else
    printf '[debian13-agent-build] OK 发布 RootFS: %q\n' "$output"
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
