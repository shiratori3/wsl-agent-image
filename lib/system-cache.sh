#!/usr/bin/env bash
# 仅由 build.sh 加载。缓存保存未安装 agent 和应用的系统，不能作为交付归档。
: "${workspace:?需要 build.sh 提供私有工作区}"

case "${AGENT_DISTRO-debian-13}" in
  debian-13) cache_format=debian13-agent-system-v1 cache_sources=debian.sources ;;
  ubuntu-24.04) cache_format=ubuntu2404-agent-system-v1 cache_sources=ubuntu.sources ;;
  *) die "未知发行版：$AGENT_DISTRO" ;;
esac

system_key() {
  local recipe=$1 base_sha=$2 docker_source=$3 hash
  # 只对系统阶段实际使用的快照求摘要，路径、应用输入和代理环境不参与。
  hash=$(
    cd -- "$recipe" || exit 1
    {
      printf '%s\n%s\n%s\n' "$cache_format" "$base_sha" "$docker_source"
      sha256sum -- lib/base.sh "assets/base/$cache_sources" assets/base/policy-rc.d
    } | sha256sum
  ) || return 1
  printf '%s\n' "${hash%% *}"
}

check_system_tree() {
  local root=$1 path
  for path in home/agent etc/{debian13,ubuntu2404}-agent-{image,initialized} tmp/debian13-agent-{build,inputs}; do
    [[ ! -e "$root/$path" && ! -L "$root/$path" ]] || die "系统层含非预期路径：/$path"
  done
}

restore_system() {
  local entry=$1 key=$2 stage=$3 record digest archive actual
  [[ -d "$entry" && ! -L "$entry" && -f "$entry/current" && ! -L "$entry/current" ]] ||
    die "系统缓存缺少有效清单：$entry"
  record=$(<"$entry/current")
  [[ "$record" =~ ^$key:([0-9a-f]{64})$ ]] || die "系统缓存清单不匹配：$entry"
  digest=${BASH_REMATCH[1]}
  archive=$entry/$digest.tar.gz
  [[ -f "$archive" && ! -L "$archive" ]] || die "系统缓存缺少归档：$archive"
  # 先复制到私有工作区，摘要核对与解包始终使用同一份副本。
  cp --reflink=auto -- "$archive" "$workspace/system.tar.gz"
  actual=$(sha256sum < "$workspace/system.tar.gz")
  [[ "${actual%% *}" == "$digest" ]] || die "系统缓存 SHA-256 不匹配：$archive"
  extract_rootfs "$workspace/system.tar.gz" "$stage" --xattrs --xattrs-include='*' --acls
  rm -- "$workspace/system.tar.gz"
  check_system_tree "$stage"
  printf '[debian13-agent-build] 系统缓存命中，跳过 APT；sha256=%s\n' "$digest"
}

save_system() {
  local entry=$1 key=$2 stage=$3 digest archive
  check_system_tree "$stage"
  cache_stage=$(mktemp -d -- "${entry%/*}/.system-build.XXXXXXXX")
  # 私有命名空间已退出，不采集构建日志、临时文件及可再生的安装包。
  tar --one-file-system --numeric-owner --xattrs --xattrs-include='*' --acls \
    --exclude='./var/log/*' --exclude='./var/cache/apt/archives/*' \
    --exclude='./tmp/*' --exclude='./var/tmp/*' --exclude='./var/lib/systemd/random-seed' \
    -cf - -C "$stage" . | gzip -n -1 > "$cache_stage/system.tar.gz"
  digest=$(sha256sum < "$cache_stage/system.tar.gz")
  digest=${digest%% *}
  archive=$digest.tar.gz
  mv -T -- "$cache_stage/system.tar.gz" "$cache_stage/$archive"
  printf '%s:%s\n' "$key" "$digest" > "$cache_stage/current"
  if [[ -d "$entry" ]]; then
    # 刷新时先放置不可变归档，再原子切换清单；失败不删除旧版。
    if [[ -e "$entry/$archive" || -L "$entry/$archive" ]]; then
      if [[ ! -f "$entry/$archive" || -L "$entry/$archive" ]] ||
          ! cmp -s -- "$cache_stage/$archive" "$entry/$archive"; then
        die "同名缓存归档冲突：$archive"
      fi
      rm -- "$cache_stage/$archive"
    else
      mv -T -- "$cache_stage/$archive" "$entry/$archive"
    fi
    mv -T -- "$cache_stage/current" "$entry/current"
    rmdir -- "$cache_stage"
  else
    mv -T -- "$cache_stage" "$entry"
  fi
  cache_stage=
  printf '[debian13-agent-build] 已保存系统缓存：%q\n' "$entry/$archive"
}

prepare_system() {
  local project=$1 stage=$2 base_sha=$3 docker_source=$4 cache=$5 mode=$6 output=$7
  local recipe=$workspace/recipe key entry lock
  IFS= read -r -d '' cache < <(realpath -mz -- "$cache")
  [[ "$cache" != "$output" && "$cache" != "$output/"* ]] || die '系统缓存不能放在 RootFS 输出中'
  mkdir -p -- "$recipe/lib" "$recipe/assets/base"
  cp -- "$project/lib/base.sh" "$recipe/lib/"
  cp -- "$project/assets/base/$cache_sources" "$project/assets/base/policy-rc.d" "$recipe/assets/base/"
  key=$(system_key "$recipe" "$base_sha" "$docker_source") || die '系统层配方摘要计算失败'
  [[ "$key" =~ ^[0-9a-f]{64}$ ]] || die '系统层配方摘要格式异常'
  entry=$cache/$key
  [[ "$output" != "$entry" && "$output" != "$entry/"* ]] || die 'RootFS 输出与系统缓存条目冲突'
  printf '[debian13-agent-build] START 准备系统层 key=%s\n' "$key"
  if [[ "$mode" != only ]]; then
    (umask 077; mkdir -p -- "$cache")
  fi
  [[ -d "$cache" ]] || die "系统缓存未命中：$entry"
  # 同一缓存目录串行填充，锁随构建进程退出释放；只读命中无需创建锁文件。
  exec {lock}<"$cache"
  flock "$lock"
  [[ ! -L "$entry" && ( ! -e "$entry" || -d "$entry" ) ]] || die "系统缓存条目无效：$entry"
  if [[ "$mode" != refresh && -d "$entry" ]]; then
    restore_system "$entry" "$key" "$stage"
  else
    [[ "$mode" != only ]] || die "系统缓存未命中：$entry"
    printf '[debian13-agent-build] 使用官方归档联网构建系统层 mode=%s\n' "$mode"
    extract_rootfs "$workspace/base.tar" "$stage"
    run_phase "$recipe" "$stage" '' "$docker_source" system
    save_system "$entry" "$key" "$stage"
  fi
  exec {lock}<&-
  rm -- "$workspace/base.tar"
  printf '[debian13-agent-build] OK 准备系统层\n'
}
