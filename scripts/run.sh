#!/bin/sh
# python -m digger を .venv で動かす。引数はそのまま渡す（既定は app）。
set -eu
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { echo "先に scripts/setup.sh を実行してください" >&2; exit 1; }
if [ "$#" -eq 0 ]; then set -- app; fi
exec .venv/bin/python -m digger "$@"
