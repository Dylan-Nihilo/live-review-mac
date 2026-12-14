#!/bin/zsh
set -eu
cd -- "$(dirname "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
export UV_NATIVE_TLS=true
print '正在检查本机代看环境。已有任务、回放和原表会保留。'
if ! command -v uv >/dev/null; then
    mkdir -p data/bin
    export PATH="$PWD/data/bin:$PATH"
    if ! command -v uv >/dev/null; then
        installer="$(mktemp)"
        trap 'rm -f "$installer"' EXIT
        curl --proto '=https' --tlsv1.2 -fsSL https://astral.sh/uv/install.sh -o "$installer"
        UV_UNMANAGED_INSTALL="$PWD/data/bin" sh "$installer"
    fi
fi
if [[ ! -x .venv/bin/python ]]; then
    uv venv --python 3.12 .venv
fi
uv pip install --python .venv/bin/python -r requirements-live.txt
.venv/bin/python live_setup.py
