"""開いている調査を API・ジョブ・拡張へ渡すオブジェクト（ctx）。

- `ctx.conn`        台帳の接続。ジョブのスレッドではジョブ専用の接続、それ以外は API 共用の接続。
- `ctx.root`        対象ルートの絶対パス（文字列）
- `ctx.session_id`  調査 ID
- `ctx.ledger`      digger.ledger.Ledger（`connect()` で別接続を作れる）
- `ctx.jobs`        digger.jobs.JobManager
- `ctx.require()`   調査が開かれていなければ ApiError('no_session') を投げる
- `ctx.abs_path(rel_path)`  相対パス → 絶対パス（Windows の長いパスにも対応）
"""
from __future__ import annotations

import os
import sqlite3
import threading
from typing import Any, Callable

from . import paths, platform_fs
from .errors import ApiError
from .jobs import JobManager
from .ledger import Ledger, LedgerLocked, LedgerMigrationError, LedgerTooNew, get_meta, set_meta

_tls = threading.local()

# 貼り付けで前後に付きやすい引用符（エクスプローラーの「パスのコピー」は "C:\…" の形）
_QUOTES = "\"'“”‘’「」『』`"
_PAIRS = {'"': '"', "'": "'", "“": "”", "”": "”", "‘": "’", "’": "’", "「": "」", "『": "』", "`": "`"}
_LONE_TAIL = "\"`”"


def normalize_folder_input(text: str) -> str:
    """利用者が入れた・貼り付けたフォルダの場所を整える（不具合 B1・B2）。

    - 前後の空白・改行・タブ、前後の引用符（"…"、'…'、「…」など）を取り除く（何重でも）。
    - 先頭の ~ はホームに直す。
    - 相対の場所（ドライブ名や / から始まらないもの）は受け付けない。アプリの作業フォルダを前に付けると、
      利用者に関係の無い場所が出てしまうため（「フォルダが見つかりません：/…/claude-prototype/相対/パス」）。
    """
    s = (text or "").replace("\r", "\n")
    # 複数行を貼ったときは、最初の空でない行だけを使う
    lines = [x for x in s.split("\n") if x.strip()]
    s = lines[0] if lines else ""
    prev = None
    while s != prev:
        prev = s
        s = s.strip().strip("\u3000")
        if not s:
            break
        # 対になった引用符だけ外す（L2：「D:\共有\「重要」」の末尾の 」 は名前の一部）
        if len(s) >= 2 and s[0] in _PAIRS and s[-1] == _PAIRS[s[0]]:
            s = s[1:-1]
        elif s[0] in _PAIRS and _PAIRS[s[0]] not in s[1:]:
            s = s[1:]                                     # 先頭だけの引用符（貼り付けの切れ端）
        elif s[-1] in _LONE_TAIL and s.count(s[-1]) == 1:
            s = s[:-1]                                    # 末尾だけの " ' `（名前に使わない文字）
    if s.lower().startswith("file:///"):
        from urllib.parse import unquote
        s = unquote(s[len("file:///"):] if os.name == "nt" else s[len("file://"):])
    if not s:
        raise ApiError("bad_params", "調べるフォルダの場所を入れてください")
    s = os.path.expanduser(s)
    if not os.path.isabs(s):
        raise ApiError("relative_root", f"「{s}」は場所の一部だけのようです。フォルダの場所を、ドライブ名から入れてください"
                       "（例：D:\\共有\\営業部）。エクスプローラーでフォルダを開き、上のアドレス欄をクリックするとコピーできます")
    return os.path.abspath(s)


def _open_ledger(fn: Callable[[], Ledger]) -> Ledger:
    """台帳を開き、開けない理由を利用者向けの一文にする。"""
    try:
        return fn()
    except LedgerLocked:
        raise ApiError("session_locked", "この調査は別のウィンドウ（または別の処理）で開かれています。"
                       "そちらを閉じてから開き直してください")
    except LedgerTooNew as exc:
        raise ApiError("ledger_too_new", f"この調査は新しい版の Digger で作られています（記録の版 {exc.found}）。"
                       "Digger を更新してから開いてください")
    except LedgerMigrationError as exc:
        raise ApiError("ledger_migration_failed", f"調査の記録ファイルを今の版に直せませんでした（{exc}）。"
                       "直す前の写しが同じフォルダにあります。ログを添えて担当者に連絡してください")
    except sqlite3.DatabaseError as exc:
        raise ApiError("ledger_broken", f"調査の記録ファイルを開けません（{exc}）。ファイルが壊れている可能性があります")


class Context:
    def __init__(self, jobs: JobManager | None = None):
        self.jobs = jobs or JobManager()
        self.ledger: Ledger | None = None
        self.session_id: str | None = None
        self.lock = threading.RLock()   # API の呼び出しを直列化する（api_conn を共有するため）
        self.api: Any = None            # digger.api.Api（Api が自分を入れる）
        self._sensitive_cache: Any = None   # sensitive_files の判定の使い回し（digger.api._sensitive_all）

    # --- 台帳 ---------------------------------------------------------
    def bind_thread_conn(self, conn: sqlite3.Connection | None) -> None:
        _tls.conn = conn

    @property
    def conn(self) -> sqlite3.Connection:
        c = getattr(_tls, "conn", None)
        if c is not None:
            return c
        self.require()
        return self.ledger.api_conn  # type: ignore[union-attr]

    def require(self) -> None:
        if self.ledger is None:
            raise ApiError("no_session", "調査が開かれていません。調査を作るか開いてください")

    @property
    def root(self) -> str:
        self.require()
        return get_meta(self.conn, "root")

    def meta(self, key: str, default: Any = None) -> Any:
        return get_meta(self.conn, key, default)

    def set_meta(self, key: str, value: Any) -> None:
        set_meta(self.conn, key, value)

    def abs_path(self, rel_path: str) -> str:
        """台帳の相対パス → 絶対パス。対象フォルダの外に出るもの（`..`、絶対パス、シンボリックリンク経由）は
        ApiError('outside_root')。"""
        root = self.root
        rel = (rel_path or "").replace("\\", "/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if os.path.isabs(rel) or os.path.splitdrive(rel)[0] or ".." in parts:
            raise ApiError("outside_root", "対象フォルダの外は指定できません")
        p = os.path.join(root, *parts) if parts else root
        if not platform_fs.is_inside(root, p):
            raise ApiError("outside_root", "対象フォルダの外を指しています（ショートカットやリンクを経由しています）")
        return platform_fs.long_path(p)

    def root_risks(self) -> list[dict[str, str]]:
        return platform_fs.root_risks(self.root, str(paths.digger_home()))

    # --- 調査の開閉 -----------------------------------------------------
    def open(self, session_id: str) -> None:
        path = paths.session_db_path(session_id)
        if not path.exists():
            raise ApiError("not_found", f"調査 {session_id} は見つかりません")
        if session_id == self.session_id and self.ledger is not None:
            return
        new = _open_ledger(lambda: Ledger(path))   # 開けてから今のものを閉じる（失敗しても今のまま）
        self.close()
        self.ledger = new
        self.session_id = session_id

    def create(self, root: str) -> str:
        root = normalize_folder_input(root)
        if not os.path.isdir(root):
            if os.path.exists(root):
                raise ApiError("not_a_folder", f"これはファイルです（{root}）。ファイルが入っているフォルダを選んでください")
            raise ApiError("invalid_root", f"フォルダが見つかりません：{root}。"
                           "場所の書き間違い、ドライブやネットワークの接続を確かめてください")
        st = platform_fs.lstat(root)
        sid = paths.new_session_id()
        while paths.session_db_path(sid).exists():
            sid = paths.new_session_id()
        new = _open_ledger(
            lambda: Ledger.create(paths.session_db_path(sid), root, sid, platform_fs.file_key(st, "")))
        self.close()
        self.ledger = new
        self.session_id = sid
        return sid

    def close(self) -> None:
        if self.ledger is not None:
            self.ledger.close()
        self.ledger = None
        self.session_id = None
        # 接続ごとの判定の結果（sensitive_files）は、接続を閉じたら捨てる（Codex 第 27 回 中2）
        self._sensitive_cache = None
