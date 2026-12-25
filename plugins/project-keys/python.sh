for runtime in "$HOME/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3" \
    /opt/homebrew/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3.1[1-9] \
    /usr/local/bin/python3.1[1-9] /Library/Frameworks/Python.framework/Versions/3.1[1-9]/bin/python3 \
    "$(command -v python3 || true)" /usr/bin/python3; do
    if [ -x "$runtime" ] && "$runtime" -I -B -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        exec "$runtime" -E -s -B "$@"
    fi
done
echo '项目 Key 管理需要 Python 3.11 或更高版本。请安装 Python 3.11+ 后重启 Codex。' >&2
exit 1
