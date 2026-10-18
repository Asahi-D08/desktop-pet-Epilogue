#!/usr/bin/env bash
# 启动桌宠。优先使用项目内 .venv，其次使用 SHINKU_PYTHON 指定的解释器，最后退回系统 python3。
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -n "${SHINKU_PYTHON:-}" ]]; then
  PY="$SHINKU_PYTHON"
elif [[ -x ".venv/bin/python" ]]; then
  PY=".venv/bin/python"
elif [[ -x "/opt/anaconda3/envs/sakura/bin/python" ]]; then
  PY="/opt/anaconda3/envs/sakura/bin/python"
else
  PY="python3"
fi

exec "$PY" main.py "$@"
