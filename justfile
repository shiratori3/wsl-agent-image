# 从项目根目录启动内存预览，不依赖外层配方或当前工作目录。
[private]
default:
    @just --list

# wsl：Windows 部署菜单；debian：Linux 首次配置与实例操作演练。
[positional-arguments]
preview target *args:
    @case "$1" in \
      debian) shift; exec python3 -IB ./scripts/preview.py "$@" ;; \
      wsl) shift; export POWERSHELL_TELEMETRY_OPTOUT=1; exec pwsh -NoLogo -NoProfile -File ./scripts/preview.ps1 "$@" ;; \
      *) printf '%s\n' '用法：just preview wsl 或 just preview debian [参数…]' >&2; exit 2 ;; \
    esac
