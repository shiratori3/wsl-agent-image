#!/bin/bash
# 仅供管理端调用。上游只负责订阅、编译和控制台，服务与事务由调用方管理。
set -euo pipefail
umask 077
bridge_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
root="$HOME/.local/share/debian13-agent/clash-for-linux"
secret_input="${CLASH_CONTROLLER_SECRET:-}"
unset CLASH_CONTROLLER_SECRET

# 固定 source 的位置参数，绝不把外部命令交给上游总分派器。
source "$root/scripts/core/clashctl.sh" help >/dev/null 2>&1
prepare() {
    init_project_context "$root"
    load_env_if_exists
    unset CLASH_CONTROLLER_SECRET
    export CLASH_INSTALL_HOME="$root"
    detect_install_scope user
}
prepare >/dev/null 2>&1

status_is_running() { systemctl --user is-active --quiet mihomo.service; }
controller_api_base() { echo http://127.0.0.1:9090; }
controller_secret() { echo placeholder; }

# 只传上游的请求形态，不传请求头。由管理端在同一条连接上验证归属和认证。
curl() {
    local url="${!#}"
    local -a args=()
    case "$url" in
        http://127.0.0.1:9090/proxies/*|http://127.0.0.1:9090/version|\
        http://127.0.0.1:9090/configs|http://127.0.0.1:9090/proxies) ;;
        *) return 1 ;;
    esac
    while (($#)); do
        case "$1" in
            -H) shift 2 ;;
            *) args+=("$1"); shift ;;
        esac
    done
    /usr/bin/python3 -I -B "$bridge_dir/proxy.py" controller "${args[@]}"
}

case "${1:-}" in
    mode) shift; cmd_mode "$@"; exit ;;
    select)
        shift
        if (($# == 1)); then proxy_select_interactive_guarded "$1"; else cmd_select "$@"; fi
        exit ;;
    list)
        [[ -s "$(subscriptions_file)" ]] || exit 0
        "$(yq_bin)" eval -r '
            .active as $active | .sources | to_entries | .[] | select(.value.url != "") |
            [(.key == $active), .key] | @tsv
        ' "$(subscriptions_file)" | sed -e 's/^true\t/* /' -e 's/^false\t/  /'
        exit ;;
    add|use|update|build) ;;
    *) exit 2 ;;
esac

# 编译日志可能含订阅原文。仅在调用期间重定向输出，不给后台进程留管道副本。
exec 2>/dev/null
[[ -n "$secret_input" ]]
TMPDIR="$(mktemp -d "$RUNTIME_DIR/.bridge.XXXXXXXX")"
export TMPDIR
config_tmp_dir() { echo "$TMPDIR"; }
subconverter_pid_file() { echo "$TMPDIR/subconverter.pid"; }
cleanup() {
    stop_subconverter
    rm -rf -- "$TMPDIR"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

# 上游默认动态换端口、写密钥到 .env，并在校验时下载 GEO。
# 这里仅校验单文档结构；完成安全标准化后再由管理端做内核校验。
resolve_runtime_ports() {
    printf '%s\n' MIXED_PORT_RESOLVED=7890 EXTERNAL_CONTROLLER_RESOLVED=127.0.0.1:9090 CLASH_DNS_PORT_RESOLVED=1053
}
ensure_controller_secret() { printf '%s\n' "$secret_input"; }
config_allow_lan() { echo false; }
tun_enabled() { echo false; }
test_runtime_config() {
    "$(yq_bin)" eval-all -e '[.] | map(kind) | join(",") == "map"' "$1"
}
write_subscription_invalid_debug_snapshot() { :; }

# 仅主动添加和更新时访问原始地址。切换与重建只读上游缓存。
curl_download() {
    local url="${!#}"
    [[ "$url" != *[$'\r\n']* ]] || return 1
    url="${url//\\/\\\\}"
    url="${url//\"/\\\"}"
    printf 'url = "%s"\n' "$url" |
        command curl -q -g --proto '=http,https' --proto-redir '=http,https' \
            "${@:1:$#-1}" --max-redirs 5 --max-time 60 --config -
}
valid_name() {
    [[ "$1" =~ ^[[:alnum:]_.\ -]+$ && "$1" =~ [[:alnum:]_-] ]]
}
# 上游的 .sources.NAME 会把点解释成路径分隔符，按原始键读取。
source_field() {
    KEY="$1" FIELD="$2" "$(yq_bin)" eval -r \
        '.sources[strenv(KEY)][strenv(FIELD)]' "$(subscriptions_file)"
}
subscription_enabled() { [[ "$(source_field "$1" enabled)" == true ]]; }
subscription_format_by_name() { source_field "$1" type; }
subscription_url_by_name() { source_field "$1" url; }

case "$1" in
    add)
        name="${2:-default}"
        valid_name "$name"
        IFS= read -r address || [[ -n "$address" ]]
        [[ "$address" != *[$'\r\n']* ]]
        case "$address" in http://*|https://*|file:///*) ;; *) exit 2 ;; esac
        # env(NAME) 使用 YAML 类型推断，显式引用，保留纯数字等字符串键。
        set_subscription "$address" clash "\"$name\"" false
        switch_active_subscription_silently "$name"
        [[ "$(subscription_url_by_name "$name")" == "$address" ]] ;;
    use)
        valid_name "$2"
        switch_active_subscription_silently "$2" ;;
esac >/dev/null
active="$(active_subscription_name)"
valid_name "$active"
[[ "$1" != use || "$active" == "$2" ]]
address="$(subscription_url_by_name "$active")"
refresh=false
case "$address" in
    http://*|https://*)
        if [[ "$1" == add || "$1" == update ]]; then
            # 不提前清空上一次可用的缓存；编译成功后再替换。
            refresh=true
            __CLASH_DOWNLOAD_UA="$(subconverter_subscription_user_agent)" \
                download_subscription_file "$address" "$TMPDIR/raw"
        else
            subscription_cache_restore "$address" clash "$TMPDIR/raw"
        fi
        # 让上游只转换已下载的内容，永不把订阅 URL 交给转换器。
        subscription_url_by_name() { printf 'file://%s/raw\n' "$TMPDIR"; } ;;
    file:///*) ;;
    *) exit 1 ;;
esac >/dev/null

# 上游只在原始内容不是 Clash YAML 且识别到分享链接时启动转换器。
# 隔离 PID、日志和配置，避免默认公网监听、远程规则和常驻进程。
subconverter_home() { echo "$TMPDIR"; }
subconverter_bin() { echo "$RUNTIME_DIR/subconverter/subconverter"; }
subconverter_log_file() { echo /dev/null; }
export SUBCONVERTER_PORT=25500
mkdir "$TMPDIR/base"
printf 'proxies: []\nproxy-groups: []\nrules: []\n' > "$TMPDIR/base/local.yml"
cat > "$TMPDIR/pref.ini" <<'EOF'
[common]
api_mode=true
clash_rule_base=base/local.yml
[node_pref]
clash_use_new_field_name=true
[rulesets]
enabled=false
[server]
listen=127.0.0.1
port=25500
EOF
curl() {
    local arg link pid payload=''
    local -a links args=()
    # 不把分享链接交给碰巧占用同一端口的其他进程。
    pid="$(cat "$(subconverter_pid_file)")" || return 1
    ss -H -lntp "sport = :$SUBCONVERTER_PORT" |
        grep -F "127.0.0.1:$SUBCONVERTER_PORT " | grep -Fq "pid=$pid," || return 1
    for arg in "$@"; do
        if [[ "$arg" == url=* ]]; then
            payload="${arg#url=}"
            [[ "$payload" != *[$'\r\n']* ]] || return 1
            IFS='|' read -ra links <<< "$payload"
            for link in "${links[@]}"; do
                [[ "$link" =~ ^(vmess|vless|trojan|tuic|hysteria2|hy2|anytls):// ]] || return 1
            done
            args+=('url@-')
        else
            args+=("$arg")
        fi
    done
    [[ -n "$payload" ]] || return 1
    printf '%s' "$payload" |
        command curl -q -g --noproxy '*' "${args[@]}" --no-location --max-time 30
}
generate_config >/dev/null
config="$(runtime_config_file)"
test_runtime_config "$config" >/dev/null
BRIDGE_SECRET="$secret_input" "$(yq_bin)" eval -i '
    .secret = strenv(BRIDGE_SECRET) |
    .["mixed-port"] = 7890 | .["external-controller"] = "127.0.0.1:9090" |
    .["allow-lan"] = false | .["bind-address"] = "127.0.0.1" |
    .dns.listen = "127.0.0.1:1053" | .tun = {"enable": false} |
    del(.["external-ui-url"], .["external-controller-tls"], .["external-controller-unix"],
        .["external-controller-pipe"], .listeners, .tunnels, .port, .["socks-port"],
        .["redir-port"], .["tproxy-port"])
' "$config"
if $refresh; then
    subscription_cache_store "$address" clash "$TMPDIR/raw" >/dev/null
fi
"$(yq_bin)" eval -o=json -I=0 'del(.secret)' "$config"
