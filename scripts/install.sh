#!/usr/bin/env bash
# 创建 .venv 并安装依赖（需要 Python 3.10+）。
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${SHINKU_PYTHON:-python3}"
"$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
echo "安装完成。运行 bash scripts/start.sh 启动。"
