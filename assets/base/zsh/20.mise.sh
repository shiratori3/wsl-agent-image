# 挂载盘跳过目录钩子，仍可通过 shims 调用预装工具。
export MISE_NODE_MIRROR_URL=https://npmmirror.com/mirrors/node
if [ -x "$HOME/.local/bin/mise" ] && [[ "$PWD" != /mnt/* ]]; then
  if [ -n "${ZSH_VERSION:-}" ]; then
    eval "$("$HOME/.local/bin/mise" activate zsh)"
  elif [ -n "${BASH_VERSION:-}" ]; then
    eval "$("$HOME/.local/bin/mise" activate bash)"
  fi
fi
