[private]
default:
    @exec /usr/local/bin/debian13-agent-help

alias help := list

list:
    @exec /usr/local/bin/debian13-agent-help

init:
    @exec /usr/local/bin/debian13-agent-terminal {{if justfile() == "/usr/local/share/debian13-agent/instance.just" { "" } else { "--manual" } }}

[positional-arguments]
setup *args:
    @exec /usr/local/bin/debian13-agent-setup "$@"

wslg-check:
    @exec /usr/local/bin/wslg-restart

[positional-arguments]
doctor *args:
    @exec /usr/local/bin/debian13-agent-help doctor "$@"

status:
    @exec /usr/local/bin/debian13-agent-help status

version:
    @exec /usr/local/bin/debian13-agent-help version

network:
    @exec /usr/local/bin/debian13-agent-help network

plugins:
    @exec /usr/local/bin/debian13-agent-help plugins

services:
    @exec /usr/local/bin/debian13-agent-help services

upgrade-check:
    @exec /usr/local/bin/debian13-agent-help upgrade-check
