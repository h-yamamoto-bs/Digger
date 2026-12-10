#!/bin/sh
# 開発用の環境を作る（macOS / Linux）。このスクリプトのある場所から見た claude-prototype に .venv を作る。
set -eu
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' || { echo "Python 3.11 以上が要ります" >&2; exit 1; }
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements-dev.txt
echo "できました。起動：scripts/run.sh app（画面） / scripts/run.sh serve（開発用 HTTP） / scripts/run.sh --help"
