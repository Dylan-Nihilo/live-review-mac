#!/bin/zsh
set -eu
cd -- "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python || ! -e 直播任务.xlsx ]]; then
    /bin/zsh setup.command
    open 直播任务.xlsx
    exit
fi
.venv/bin/python live.py sheet --background --open
