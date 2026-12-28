[[ ${_agent_zsh_phase-} == late ]] || return 0

if [[ $_agent_mode == mihomo ]]; then
  eval "$(/usr/bin/python3 -I -B "$_agent_proxy" shell mihomo)"
fi
# 所有模式都在通用片段和代理加载完成后去重。
typeset -U path PATH
