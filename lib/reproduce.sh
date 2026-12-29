#!/usr/bin/env bash
# 由 build.sh 加载。联网阶段只能写缓存和本轮输入；装配阶段不联网、不挂载个人目录。
same_reproduction_dir() {
  # 持有创建时打开的目录，防止删除后重建复用 inode；-ef 比较设备号和 inode。
  [[ -n $2 && ! -L $1 && -d $1 && $1 -ef /proc/self/fd/$2 ]]
}

prepare_reproduction_cache() {
  local path=$1 builder=$2
  if [[ ! -e $path && ! -L $path ]]; then
    mkdir -m 0700 -- "$path"
    if (( EUID == 0 )); then chown -h "$builder" "$path"; fi
  fi
  [[ ! -L $path && -d $path && $(stat -c %u -- "$path") == "${builder%:*}" ]] ||
    die "构建缓存类型或属主不符：$path"
}

record_reproduction_child() {
  local path=$1 fd
  repro_children[$path]=''
  if [[ -L $path || ! -d $path ]] || ! exec {fd}<"$path"; then
    die "无法记录工作子目录身份：$path"
  fi
  repro_children[$path]=$fd
}

same_reproduction_work() {
  local path
  same_reproduction_dir "$repro_work" "$repro_work_fd" || return 1
  for path in "${!repro_children[@]}"; do
    same_reproduction_dir "$path" "${repro_children[$path]}" || return 1
  done
}

finish_reproduction() {
  local rc=$? status=成功 cleaned=已清理 dir
  local -a retained=()
  trap - EXIT
  trap '' HUP INT TERM
  for dir in "$repro_work" "$repro_stage"; do
    [[ -n $dir ]] || continue
    if [[ $dir == "$repro_work" ]] && ! same_reproduction_work; then
      retained+=("目录身份无法确认，未清理：$dir")
    elif [[ $dir == "$repro_stage" ]] && ! same_reproduction_dir "$dir" "$repro_stage_fd"; then
      retained+=("目录身份无法确认，未清理：$dir")
    elif ! rm -rf --one-file-system -- "$dir"; then
      retained+=("清理失败，请检查：$dir")
    fi
  done
  if (( ${#retained[@]} )); then
    cleaned="${retained[*]}"
    if (( rc == 0 )); then rc=1; fi
  fi
  if (( rc != 0 )); then status=失败; fi
  printf 'RESULT %s；临时目录：%s；保留下载缓存：%s%s\n' "$status" "$cleaned" "$repro_cache" "${repro_windows_cache:+、$repro_windows_cache}"
  exit "$rc"
}

source_mounts() {
  local -n mounts=$1
  local project=$2 source
  shift 2
  for source in "$@"; do
    case $source in
      assets|docs|files|lib) [[ -d $project/$source ]] || die "缺少源码目录：$source" ;;
      *) [[ -f $project/$source ]] || die "缺少源码文件：$source" ;;
    esac
    [[ $(realpath -e -- "$project/$source") == "$project/$source" ]] ||
      die "缺少源码或挂载路径指向链接：$source"
    mounts+=(--mount "type=bind,src=$project/$source,dst=/repo/$source,readonly")
  done
}

reproduce() {
  set -euo pipefail
  local project=$1 output=$2 mode=$3 windows=${4:-}
  # 与已验双发行版构建机上的 Python 3.13.18 镜像一致，不随标签漂移。
  local image=python:3.13.18-trixie@sha256:4ca8423dfe2f83e052f303093f7276642b5a493bec8dbb9bf57df3630ef4e115
  local distro=$5 product=$6 base_name=$7 base_sha=$8
  local profile=${9:-full} baseline=${10:-} baseline_sha=${11:-} inputs_mode=all
  local -a baseline_mount=()
  if [[ $mode == --build-baseline ]]; then
    inputs_mode=system
  elif [[ -n $baseline ]]; then
    # 不向联网容器提供基线。装配时再次按外部摘要校验私有快照。
    [[ -d $baseline && $baseline != *,* && $baseline == "$(realpath -e -- "$baseline")" &&
       $baseline_sha =~ ^[0-9a-f]{64}$ ]] || die '需要普通基线目录和独立的 SHA-256'
    baseline_mount=(--mount "type=bind,src=$baseline,dst=/baseline,readonly")
    inputs_mode=apps
  fi
  # 带编译器的完整镜像只供无特权应用构建；断网装配使用已核对的精简镜像。
  local assembly=mirror.gcr.io/library/python@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
  local tmp uid gid parent label
  # errexit 可能在 EXIT 之前退出函数作用域；收尾所需的路径必须保留到进程结束。
  repro_work=''
  repro_stage=''
  repro_work_fd=''
  repro_stage_fd=''
  repro_windows_cache=''
  declare -gA repro_children=()
  tmp=$project/.tmp
  repro_cache=$tmp/$product-reproduce
  uid=$(id -u)
  gid=$(id -g)
  local builder=$uid:$gid
  if (( uid == 0 )); then
    builder=65534:65534
    repro_cache=$tmp/$product-reproduce-root
  fi
  # 在入口进程接收信号；前台容器退出后才清理挂载源，不在子 Shell 中继续发布。
  trap finish_reproduction EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  parent=$(realpath -e -- "$(dirname -- "$output")")
  output=$parent/$(basename -- "$output")
  # 即使没有显式挂载 /baseline，也不能让联网容器从任一缓存路径看到基线。
  local layer_path=$baseline cache_root
  if [[ $mode == --build-baseline ]]; then layer_path=$output; fi
  if [[ -n $layer_path ]]; then
    for cache_root in "$tmp"/{debian13,ubuntu2404}-agent-reproduce{,-root}{,-windows}; do
      cache_root=$(realpath -m -- "$cache_root")
      [[ $layer_path != "$cache_root" && $layer_path != "$cache_root/"* &&
         $cache_root != "$layer_path/"* ]] || die '锁定基线与可写下载缓存必须隔离'
    done
  fi
  [[ ! -e "$output" && ! -L "$output" ]] || die "不覆盖已有输出：$output"
  command -v docker >/dev/null || die '需要本地 Linux amd64 Docker'
  mkdir -p -- "$tmp"
  prepare_reproduction_cache "$repro_cache" "$builder"
  exec 9<"$repro_cache"
  flock -n 9 || die '另一次构建正在使用此缓存'
  same_reproduction_dir "$repro_cache" 9 || die "构建缓存与锁身份不符：$repro_cache"
  local windows_cache_fd
  if [[ $mode == --reproduce-full ]]; then
    repro_windows_cache=${repro_cache}-windows
    prepare_reproduction_cache "$repro_windows_cache" "$builder"
    exec {windows_cache_fd}<"$repro_windows_cache"
    [[ ! $repro_cache -ef $repro_windows_cache ]] || die 'Windows 与 Linux 缓存必须独立'
  fi
  repro_work=$(mktemp -d -- "$tmp/agent-reproduce.XXXXXXXX")
  if [[ -L $repro_work || ! -d $repro_work ]] || ! exec {repro_work_fd}<"$repro_work"; then
    die "无法记录工作目录身份：$repro_work"
  fi
  label="agent-reproduce-${repro_work##*.}"
  repro_stage=$(mktemp -d -- "$parent/.agent-output.XXXXXXXX")
  if [[ -L $repro_stage || ! -d $repro_stage ]] || ! exec {repro_stage_fd}<"$repro_stage"; then
    die "无法记录暂存目录身份：$repro_stage"
  fi
  # 只挂载构建源码；整根挂载会让联网容器经 /repo/.tmp 读到其他阶段和产品的缓存。
  local -a common=(--rm --label "project=$label" --platform linux/amd64 --workdir /repo)
  # 运行上游代码的阶段逐文件挂载，不能把源码目录内临时放置的附件一并暴露。
  local -a plugin_sources=() linux_sources=() windows_sources=()
  source_mounts plugin_sources "$project" lib/app_inputs.py assets/apps/{provision.py,magpie-plugins.lock.json}
  linux_sources=("${plugin_sources[@]}")
  if [[ $profile != full && $inputs_mode != system ]]; then
    source_mounts linux_sources "$project" lib/profiles.py
  fi
  source_mounts linux_sources "$project" components.lock.json prepare_components.py prepare_skills.py \
    assets/apps/magpie-skills.lock.json lib/{reproduce.py,targets.py,noble_tools.py,system.lock,system.ubuntu-24.04.lock} \
    lib/app-locks/{dsh,paseo}/{package.json,package-lock.json}
  if [[ $mode == --reproduce-full ]]; then
    source_mounts windows_sources "$project" Prepare-WSL.ps1 update_packages.py files/{packages,zed.ubuntu-24.04}.json \
      assets/{zed/settings.json,setup/managed.py,apps/magpie-skills.lock.json} \
      lib/{windows_assets,delivery_docs,upgrade_payload,targets,team,official_history}.py
  fi
  local -a proxy=()
  local key
  for key in HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY http_proxy https_proxy all_proxy no_proxy; do
    if [[ -v $key ]]; then proxy+=(-e "$key"); fi
  done
  local linux_work=$repro_work assets=$repro_work/assets
  local -a assets_mount=()
  if [[ $mode == --reproduce-full ]]; then
    linux_work=$repro_work/linux
    mkdir -m 0700 -- "$linux_work"
    record_reproduction_child "$linux_work"
    mkdir -m 0700 -- "$assets"
    record_reproduction_child "$assets"
    if (( uid == 0 )); then chown -h "$builder" "$linux_work" "$assets"; fi
  elif (( uid == 0 )); then
    chown -h "$builder" "$repro_work"
  fi
  local -a offline=(--network none --cap-add SYS_ADMIN --cap-add MKNOD --security-opt seccomp=unconfined)
  source_mounts offline "$project" assets docs files lib build.sh components.lock.json image.py \
    prepare_components.py prepare_skills.py update_packages.py Prepare-WSL.bat Prepare-WSL.ps1
  printf '模式=版本复现 参数=%s 输出=%s 构建环境=%s 装配环境=%s 容器标签=%s\n' "$mode" "$output" "$image" "$assembly" "$label"
  printf '输入阶段=%s 应用配置=%s\n' "$inputs_mode" "$profile"
  printf '工作目录=%s 暂存目录=%s 下载缓存=%s\n' "$repro_work" "$repro_stage" "$repro_cache"
  printf 'START 1/3 检查断网容器挂载权限和源码\n'
  # 容器真正启动后才记录命名空间探测，区分镜像拉取、容器启动与挂载失败。
  docker run "${common[@]}" "${offline[@]}" \
    "$assembly" bash -ec 'echo SEED_PREFLIGHT_STEP=namespace; exec "$@"' probe \
    unshare --mount --propagation private --pid --ipc --fork --kill-child bash -ec '
      echo SEED_PREFLIGHT_STEP=assets
      if [[ "$1" == ubuntu-24.04 ]]; then
        bash build.sh --distro "$1" --check-target >/dev/null
      fi
      source lib/base.sh
      if [[ "$2" != system ]]; then check_local_assets assets; fi
      echo SEED_PREFLIGHT_STEP=tmpfs
      mount -t tmpfs tmpfs /tmp
      mkdir /tmp/proc
      echo SEED_PREFLIGHT_STEP=proc
      mount -t proc proc /tmp/proc
      echo SEED_PREFLIGHT_STEP=mknod
      mknod /tmp/null c 1 3
    ' preflight "$distro" "$inputs_mode" || {
      printf 'SEED_PREFLIGHT_EXIT=%d\n' "$?" >&2
      die '预检失败：请检查装配镜像、源码、Docker 挂载权限及 AppArmor 策略'
    }
  printf 'OK 1/3 容器与源码\nSTART 2/3 获取锁定输入并构建应用\n'
  local -a restricted=("${common[@]}" --user "$builder" --cap-drop ALL --security-opt no-new-privileges
    -e HOME=/tmp "${proxy[@]}")
  if [[ $mode == --reproduce-full ]]; then
    local -a network=() windows_args=()
    if [[ $windows == --windows-offline ]]; then
      network=(--network none)
      windows_args=(--offline)
    fi
    printf 'START Windows 附件准备（%s；RootFS 仍可联网）缓存=%s\n' "${windows:-允许联网}" "$repro_windows_cache"
    same_reproduction_work || die "工作目录身份不符：$repro_work"
    same_reproduction_dir "$repro_cache" 9 || die "构建缓存与锁身份不符：$repro_cache"
    same_reproduction_dir "$repro_windows_cache" "$windows_cache_fd" || die "附件缓存身份不符：$repro_windows_cache"
    docker run "${restricted[@]}" "${network[@]}" "${windows_sources[@]}" \
      --mount "type=bind,src=$repro_windows_cache,dst=/cache/windows" --mount "type=bind,src=$assets,dst=/work" \
      "$image" python3 -I -B lib/windows_assets.py \
      prepare --distro "$distro" --cache /cache/windows --output /work/windows "${windows_args[@]}"
    same_reproduction_work || die "工作目录身份不符：$repro_work"
    record_reproduction_child "$assets/windows"
    assets_mount=(--mount "type=bind,src=$assets/windows,dst=/windows,readonly")
    printf 'OK Windows 附件准备\n'
  fi
  same_reproduction_work || die "工作目录身份不符：$repro_work"
  same_reproduction_dir "$repro_cache" 9 || die "构建缓存与锁身份不符：$repro_cache"
  docker run "${restricted[@]}" "${linux_sources[@]}" \
    --mount "type=bind,src=$repro_cache,dst=/cache" --mount "type=bind,src=$linux_work,dst=/work" \
    "$image" python3 -I -B lib/reproduce.py \
    "$base_name" "$base_sha" "$distro" "$profile" "$inputs_mode"
  same_reproduction_work || die "工作目录身份不符：$repro_work"
  if [[ $inputs_mode != system && $profile == full ]]; then
    printf 'START 断网构建 Better Paseo 并核验运行时\n'
    record_reproduction_child "$linux_work/better-paseo"
    local -a isolated=("${common[@]}" --user "$builder" --cap-drop ALL --security-opt no-new-privileges --network none
      "${plugin_sources[@]}")
    docker run "${isolated[@]}" --mount "type=bind,src=$linux_work/better-paseo,dst=/work" \
      "$image" python3 -I -B lib/app_inputs.py compile-plugin
    same_reproduction_work || die "工作目录身份不符：$repro_work"
    docker run "${isolated[@]}" --mount "type=bind,src=$linux_work,dst=/work" \
      "$image" python3 -I -B lib/app_inputs.py finish
    printf 'OK Better Paseo 运行时与应用清单\n'
  fi
  printf 'OK 2/3 锁定输入\nSTART 3/3 断网装配、封包与验收\n'
  same_reproduction_work || die "工作目录身份不符：$repro_work"
  same_reproduction_dir "$repro_stage" "$repro_stage_fd" || die "暂存目录身份不符：$repro_stage"
  docker run "${common[@]}" "${offline[@]}" "${baseline_mount[@]}" \
    --mount "type=bind,src=$linux_work,dst=/work,readonly" "${assets_mount[@]}" \
    --mount "type=bind,src=$repro_stage,dst=/out" \
    "$assembly" bash -ec '
      delivery=/out/$7
      cleanup_output() { rm -rf --one-file-system -- "$delivery"; }
      trap cleanup_output EXIT
      trap "exit 129" HUP
      trap "exit 130" INT
      trap "exit 143" TERM
      base=(--base /work/base.wsl --base-sha256 "$1")
      if [[ $5 == --build-baseline ]]; then
        bash build.sh --distro "$6" --locked-baseline "${base[@]}" --inputs /work/inputs --rootfs "$delivery"
      else
        if [[ -n "$4" ]]; then base=(--baseline /baseline --baseline-sha256 "$4"); fi
        target=(--distro "$6" --profile "$3")
        bash build.sh "${target[@]}" "${base[@]}" --locked-system --inputs /work/inputs --rootfs /tmp/rootfs
        python3 -I -B image.py pack "${target[@]}" --rootfs /tmp/rootfs --output "$delivery" --version 1.1
        if [[ $5 == --reproduce-full ]]; then
          echo "START Windows 附件装配"
          python3 -I -B lib/windows_assets.py attach --source /windows --delivery "$delivery" "${target[@]}"
          echo "OK Windows 附件装配"
        fi
        python3 -I -B image.py verify "${target[@]}" "$delivery/files/$7.tar.gz"
      fi
      chown -R "$2" "$delivery"
      trap - EXIT
    ' build "$base_sha" "$uid:$gid" "$profile" "$baseline_sha" "$mode" "$distro" "$product"
  same_reproduction_work || die "工作目录身份不符，未发布：$repro_work"
  same_reproduction_dir "$repro_stage" "$repro_stage_fd" || die "暂存目录身份不符，未发布：$repro_stage"
  mv -nT -- "$repro_stage/$product" "$output"
  [[ ! -e "$repro_stage/$product" ]] || die "输出已被占用，未覆盖：$output"
  if [[ $mode == --build-baseline ]]; then
    printf 'OK 3/3 已生成独立系统基线：%s\n' "$output"
  else
    printf 'OK 3/3 %s/files/%s.tar.gz\n' "$output" "$product"
  fi
}
