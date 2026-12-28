if [[ -r "$ZINIT[PLUGINS_DIR]/romkatv---powerlevel10k/powerlevel10k.zsh-theme" && -x "$GITSTATUS_DAEMON" ]]; then
  zinit light romkatv/powerlevel10k
  [[ ! -r "$HOME/.p10k.zsh" ]] || source "$HOME/.p10k.zsh"
fi
