#!/bin/zsh
set -eu
cd -- "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ ! -x .venv/bin/python || ! -e 直播任务.xlsx ]]; then
    /bin/zsh setup.command
fi
print '只看这一次。请保持 Mac 联网、开盖。'
read -r 'room?直播间或账号主页链接  '
read -r 'when_to_start?北京时间，例如 10:00，留空立即开始  '
read -r 'minutes?代看分钟数，默认 30  '
read -r 'focus?重点想知道什么？可留空  '
.venv/bin/python live.py add "$room" --minutes "${minutes:-30}" --start "$when_to_start" --focus "$focus" --background --open
