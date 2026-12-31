# 列出可用命令。
[private]
default:
    @just --list --unsorted

# 模拟 Windows 部署菜单（wsl）或 Linux 首次配置与实例操作（debian），后续参数原样传递。
[group('交互预览')]
[positional-arguments]
preview target *args:
    @case "$1" in \
      debian) shift; exec python3 -IB ./scripts/preview.py "$@" ;; \
      wsl) shift; export POWERSHELL_TELEMETRY_OPTOUT=1; exec pwsh -NoLogo -NoProfile -File ./scripts/preview.ps1 "$@" ;; \
      *) printf '%s\n' '用法：just preview wsl 或 just preview debian [参数…]' >&2; exit 2 ;; \
    esac
