"""保存場所（設計 9.1）。

- 既定：Windows は %LOCALAPPDATA%\\Digger、macOS は ~/Library/Application Support/Digger、
  その他は $XDG_DATA_HOME/Digger（無ければ ~/.local/share/Digger）。
- 環境変数 DIGGER_HOME があればそれを使う。
- 調査ごとに sessions/<調査ID>.sqlite を 1 つ作る。
"""
from __future__ import annotations

import os
import re
import secrets
import sys
from datetime import datetime
from pathlib import Path

SESSION_ID_RE = re.compile(r"^s-\d{8}-\d{6}-[0-9a-f]{4}$")


def digger_home() -> Path:
    env = os.environ.get("DIGGER_HOME")
    if env:
        p = Path(env).expanduser()
    elif sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        p = Path(base) / "Digger"
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / "Digger"
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        p = Path(base) / "Digger"
    p.mkdir(parents=True, exist_ok=True)
    return p


def sessions_dir() -> Path:
    d = digger_home() / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def temp_dir() -> Path:
    """「実物を開く」用の一時フォルダ。終了時に消す。"""
    d = digger_home() / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_session_id() -> str:
    return "s-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def valid_session_id(session_id: str) -> bool:
    return bool(SESSION_ID_RE.match(session_id or ""))


def session_db_path(session_id: str) -> Path:
    if not valid_session_id(session_id):
        raise ValueError(f"調査 ID の形式が正しくありません: {session_id!r}")
    return sessions_dir() / f"{session_id}.sqlite"
