#!/bin/sh
# Finder から開いても、起動した場所に依存しない。
set -eu
cd "$(dirname "$0")"
if [ -n "${PYTHON:-}" ]; then
  exec "$PYTHON" -I -X utf8 claude-prototype/scripts/start.py "$@"
fi
# Finder からは Homebrew や python.org のパスが通っていない場合がある。
for python in /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
              /opt/homebrew/bin/python3 /usr/local/bin/python3 python3
do
  if "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    exec "$python" -I -X utf8 claude-prototype/scripts/start.py "$@"
  fi
done
echo "Python 3.11 以上をインストールしてから Digger.command を開いてください。" >&2
exit 2
