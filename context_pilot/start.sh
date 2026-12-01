#!/bin/sh
set -eu
cd "$(dirname "$0")"
python=.venv/bin/python
if [ ! -x "$python" ] && [ -f ../pyproject.toml ] && [ -x ../.venv/bin/python ]; then
  python=../.venv/bin/python
fi
if [ ! -x "$python" ]; then
  echo 'Run uv sync at the repository root, or create .venv from requirements.txt; see README.md.' >&2
  exit 1
fi
PORT="${PORT:-8772}" exec "$python" server.py
