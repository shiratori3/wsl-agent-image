[[ ${_agent_zsh_phase-} == early ]] || return 0

HISTFILE=${XDG_STATE_HOME:-$HOME/.local/state}/zsh/history
mkdir -p -- "${HISTFILE:h}"
HISTSIZE=2000
SAVEHIST=1000
setopt HIST_IGNORE_ALL_DUPS HIST_IGNORE_SPACE SHARE_HISTORY
