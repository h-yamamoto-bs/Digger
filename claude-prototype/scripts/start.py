"""取得したソースをそのまま起動する。開発用の環境とは別に実行用の環境を作る。"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys

APP = Path(__file__).resolve().parents[1]
ENV = APP.parent / ".venv" / f"digger-{sys.implementation.cache_tag}"
PY = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = APP / "requirements.txt"
STAMP = ENV / "digger-runtime"
CHECK = """
import olefile, pypdf, send2trash, webview, xlrd
from digger import __version__
from digger.analyze import jatext
from digger.api import Api
from digger.plan import compose
if jatext.backend() != 'sudachi':
    raise RuntimeError('日本語辞書が読み込めませんでした')
print('Digger', __version__, 'の起動準備ができました。')
"""


def main(args: list[str]) -> int:
    if sys.version_info < (3, 11):
        print("Python 3.11 以上をインストールしてください。", file=sys.stderr)
        return 2
    if not all((APP / path).is_file() for path in (
            "digger/web/index.html", "digger/web/assets/digger.js", "digger/ledger/schema.sql")):
        print("Digger のファイルが足りません。ZIP 全体を展開し直してください。", file=sys.stderr)
        return 2
    os.chdir(APP)
    os.environ.pop("PYTHONPATH", None)
    os.environ.pop("PYTHONHOME", None)
    os.environ["PYTHONUTF8"] = "1"
    stamp = hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()
    create = not PY.is_file()
    if create:
        print("Digger の実行環境を準備しています。", flush=True)
        subprocess.run([sys.executable, "-I", "-m", "venv", str(ENV)], check=True)
    install = create or not STAMP.is_file() or STAMP.read_text(encoding="ascii") != stamp
    if install:
        print("起動に必要なライブラリと日本語辞書をインストールしています。", flush=True)
        subprocess.run([str(PY), "-m", "pip", "--disable-pip-version-check", "--no-input",
                        "install", "-r", str(REQUIREMENTS)], check=True)
    if install or args == ["--check"]:
        subprocess.run([str(PY), "-c", CHECK], check=True)
        if install:
            STAMP.write_text(stamp, encoding="ascii")
    if args == ["--check"]:
        return 0
    return subprocess.call([str(PY), "-m", "digger", *(args or ["app"])])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"起動の準備に失敗しました。書き込み権限、Python、初回のネット接続を確認してください。\n{exc}",
              file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
