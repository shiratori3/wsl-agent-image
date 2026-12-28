[[ ${_agent_zsh_phase-} == early ]] || return 0

autoload -Uz compinit
compinit -i -d "${HISTFILE:h}/zcompdump"
bindkey -e
