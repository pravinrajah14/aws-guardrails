#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo 'Create .venv and install requirements.txt first; see README.md.' >&2
  exit 1
fi
PORT="${PORT:-8772}" exec .venv/bin/python server.py
