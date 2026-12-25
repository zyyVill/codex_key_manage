#!/bin/zsh
cd "${0:A:h}" || exit 1
/bin/sh ./plugins/project-keys/python.sh ./install.py
result=$?
echo "按回车关闭窗口。"
read -r
exit "$result"
