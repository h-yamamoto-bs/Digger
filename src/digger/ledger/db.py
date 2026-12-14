"""台帳（SQLite）の開閉と、まとめて確定する書き込み（設計 2.2）。"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .. import platform_fs
from ..defaults import DEFAULTS
from . import migrations
from .migrations import SCHEMA_VERSION, LedgerMigrationError, LedgerTooNew

__all__ = ["SCHEMA_VERSION", "LedgerMigrationError", "LedgerTooNew", "LedgerLocked", "Ledger", "BatchCommitter"]

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class LedgerLocked(Exception):
    """同じ調査を別のプロセス（または同じプロセスの別の場所）が開いている。"""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def ns_to_iso(ns: int | None) -> str | None:
    if ns is None:
        return None
    return datetime.fromtimestamp(ns / 1e9, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def search_key(text: str | None) -> str:
    """検索時の比較にのみ使う。保存名やパスの照合は実際の表記を使う。"""
    return unicodedata.normalize("NFKC", text or "").casefold()


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30.0, check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.create_function("digger_fold", 1, search_key, deterministic=True)
    except BaseException:
        conn.close()            # 初期化に失敗した接続は、持ち主がいないのでここで閉じる
        raise
    return conn


def get_meta(conn: sqlite3.Connection, key: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return default if row is None else row[0]


def set_meta(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, None if value is None else str(value)))


def all_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {r[0]: r[1] for r in conn.execute("SELECT key, value FROM meta")}


def current_generation(conn: sqlite3.Connection) -> int:
    return int(get_meta(conn, "scan_generation", 0) or 0)


def loads(s: str | None, default: Any = None) -> Any:
    if s is None or s == "":
        return default
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return default


def dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


class Ledger:
    """1 調査 = 1 SQLite ファイル。

    接続はスレッドごとに分ける：API の呼び出しは `api_conn`（呼び出し側でロックして直列化）、
    ジョブは自分の接続を `connect()` で作る。`close()` で作った接続を全部閉じる。

    開いている間は `<台帳>.lock` のロックを持つ（同じ調査を 2 つ開かない。設計 8.3）。
    開くときに版を確かめ、古ければ移行し、新しすぎれば LedgerTooNew を投げる。
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conns: list[sqlite3.Connection] = []
        self.file_lock = platform_fs.FileLock(str(self.path) + ".lock")
        if not self.file_lock.acquire():
            raise LedgerLocked(f"この調査は別の場所で開かれています（{self.file_lock.holder() or '不明'}）")
        try:
            self.api_conn = self.connect()
            self.migration = migrations.prepare(self.api_conn, self.path, SCHEMA_PATH.read_text(encoding="utf-8"))
        except BaseException:
            self.close()
            raise

    @classmethod
    def create(cls, path: str | Path, root: str, session_id: str, root_key: str = "") -> "Ledger":
        path = Path(path)
        if path.exists():
            raise FileExistsError(str(path))
        led = cls(path)
        c = led.api_conn
        set_meta(c, "schema_version", SCHEMA_VERSION)
        set_meta(c, "rule_version", "")
        set_meta(c, "session_id", session_id)
        set_meta(c, "root", root)
        set_meta(c, "root_key", root_key)
        set_meta(c, "created_at", utc_now())
        set_meta(c, "scan_generation", 0)
        set_meta(c, "phase", "created")
        set_meta(c, "scan_completed", 0)
        c.commit()
        return led

    def connect(self) -> sqlite3.Connection:
        conn = connect(self.path)
        with self._lock:
            self._conns.append(conn)
        return conn

    def release(self, conn: sqlite3.Connection) -> None:
        with self._lock:
            if conn in self._conns:
                self._conns.remove(conn)
        try:
            conn.close()
        except sqlite3.Error:
            pass

    def close(self) -> None:
        with self._lock:
            conns, self._conns = self._conns, []
        for c in conns:
            try:
                c.close()
            except sqlite3.Error:
                pass
        self.file_lock.release()


class BatchCommitter:
    """N 件または T 秒ごとに確定する（設計 2.2）。確定の直後に `on_commit` を呼ぶ（中止の確認に使う）。

    書き込みはすべて安定キーの upsert なので、確定前に落ちても最後のまとまりをやり直せば同じ結果になる。
    """

    def __init__(self, conn: sqlite3.Connection, rows: int | None = None, seconds: float | None = None,
                 on_commit: Callable[[], None] | None = None):
        self.conn = conn
        self.rows = int(rows if rows is not None else DEFAULTS["commit_every_rows"])
        self.seconds = float(seconds if seconds is not None else DEFAULTS["commit_every_seconds"])
        self.on_commit = on_commit
        self._n = 0
        self._t = time.monotonic()

    def tick(self, n: int = 1) -> bool:
        self._n += n
        if self._n >= self.rows or (time.monotonic() - self._t) >= self.seconds:
            self.flush()
            return True
        return False

    def flush(self) -> None:
        self.conn.commit()
        self._n = 0
        self._t = time.monotonic()
        if self.on_commit:
            self.on_commit()
