# 统一使用镜像的解析器，网关和端口只在运行时计算。
wdi_apply_wsl_proxy() {
  local settings
  settings=$(/usr/bin/python3 -I -B /usr/local/lib/debian13-agent/proxy.py shell windows) || return 1
  eval "$settings"
}
