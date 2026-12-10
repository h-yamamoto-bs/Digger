"""ログ（設計 9 章）：DIGGER_HOME/logs/digger.log、日ごとに回転、既定 14 日分。

ログにファイルの本文を書かない（パス・理由コード・例外の型と追跡は書く）。抽出した本文や題名を
ログへ渡さないこと。
"""
from __future__ import annotations

import logging
import logging.handlers
import sys
import threading
from pathlib import Path
from types import TracebackType

from . import paths
from .defaults import DEFAULTS

LOGGER_NAME = "digger"
_lock = threading.Lock()
_configured: Path | None = None


def log_dir() -> Path:
    d = paths.digger_home() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def setup(console: bool = False, level: int = logging.INFO) -> Path:
    """ログの出力先を設定する（何度呼んでもよい。DIGGER_HOME が変わったら付け替える）。"""
    global _configured
    with _lock:
        d = log_dir()
        target = d / "digger.log"
        logger = logging.getLogger(LOGGER_NAME)
        if _configured != target:
            for h in list(logger.handlers):
                if getattr(h, "_digger", False):
                    logger.removeHandler(h)
                    h.close()
            fh = logging.handlers.TimedRotatingFileHandler(
                target, when="midnight", backupCount=int(DEFAULTS["log_backup_days"]), encoding="utf-8",
                delay=True)
            fh.setFormatter(logging.Formatter(
                "%(asctime)s %(levelname)s [%(process)d %(threadName)s] %(name)s: %(message)s"))
            fh._digger = True  # type: ignore[attr-defined]
            logger.addHandler(fh)
            _configured = target
        # 窓だけの配布版（console=False で固めたもの）では sys.stderr が None になる
        if console and sys.stderr is not None and not any(getattr(h, "_digger_console", False) for h in logger.handlers):
            ch = logging.StreamHandler(sys.stderr)
            ch.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
            ch.setLevel(logging.WARNING)
            ch._digger_console = True  # type: ignore[attr-defined]
            logger.addHandler(ch)
        logger.setLevel(level)
        logger.propagate = False
        return target


def get(name: str = "") -> logging.Logger:
    return logging.getLogger(f"{LOGGER_NAME}.{name}" if name else LOGGER_NAME)


def install_excepthooks() -> None:
    """未処理の例外をログへ書く（アプリを黙って落とさないための最後の受け皿）。"""
    log = get("unhandled")

    def _sys_hook(tp: type[BaseException], val: BaseException, tb: TracebackType | None) -> None:
        log.critical("未処理の例外", exc_info=(tp, val, tb))
        sys.__excepthook__(tp, val, tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is None:
            return
        log.critical("スレッド %s で未処理の例外", getattr(args.thread, "name", "?"), exc_info=args.exc_value)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
