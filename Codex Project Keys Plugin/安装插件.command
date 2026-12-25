#!/bin/zsh
cd "$(dirname "$0")"
runtime="$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3"
"$runtime" install.py
echo "按回车关闭窗口。"
read
