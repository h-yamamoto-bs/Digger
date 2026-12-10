"""配布版（PyInstaller）の入口。引数が無ければ画面（app）を開く。

抽出のワーカーは spawn で起動するので、freeze_support() を最初に呼ぶ（固めた exe がワーカーとして
起動されたときは、ここでワーカーの処理に入って戻らない）。
"""
from __future__ import annotations

import multiprocessing
import sys


def _run() -> int:
    from digger.__main__ import main
    return main(sys.argv[1:] or ["app"])


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(_run())
