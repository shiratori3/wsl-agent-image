[[ ${_agent_zsh_phase-} == late ]] || return 0

_debian13_agent_login() {
  local password_state account password_flag changed rest
  password_state="$(LC_ALL=C command passwd -S agent 2>/dev/null)" || password_state=''
  read -r account password_flag changed rest <<< "$password_state"
  if [[ -f /etc/debian13-agent-initialized &&
        "$account" == agent && "$password_flag" == P && -n "$changed" &&
        "$changed" != 1970-01-01 && "$changed" != 01/01/1970 &&
        " $(command id -nG) " == *' sudo '* ]]; then
    print -r -- '查看凭据：just -g passwd paseo show  或  just -g passwd magpie show'
    command debian13-agent-help --login
  fi
}
if [[ -o interactive && -o login && -z ${ZSH_EXECUTION_STRING+x} && -z ${_debian13_agent_setup_session-} &&
      -t 0 && -t 1 && -t 2 ]] && (( EUID == 1000 )); then
  _debian13_agent_login
fi
unset _debian13_agent_setup_session
