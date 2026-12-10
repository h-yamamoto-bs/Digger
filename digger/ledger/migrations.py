"""台帳の版と移行（設計 2.2）。

- `SCHEMA_VERSION` が今の版。台帳の meta.schema_version と比べる。
- 古い台帳を開いたら、移行の前に同じフォルダへ複製（`<調査ID>.sqlite.v<旧版>.bak`）を作り、
  `MIGRATIONS[n]`（版 n → n+1）を順に当てる。1 段ごとに確定する。
- 新しすぎる台帳（このアプリより新しい版で作られた）は開かない（LedgerTooNew）。

版を上げるとき：schema.sql を新しい版の形に直し、`SCHEMA_VERSION` を上げ、`MIGRATIONS[旧版]` に
旧版の台帳を新しい版の形にする関数を足す（schema.sql は CREATE ... IF NOT EXISTS なので、
新しい表は移行の後に schema.sql が作る。既存の表への列の追加などは移行関数で ALTER する）。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

SCHEMA_VERSION = 4


def _v1_to_v2(conn: sqlite3.Connection) -> None:
    """版 2：ファイルごとの性質の表 file_facets（分析の担当）。"""
    conn.execute("""CREATE TABLE IF NOT EXISTS file_facets(
                      file_id INT, facet TEXT, value TEXT, label TEXT, score REAL, source TEXT, run_id INT,
                      PRIMARY KEY(file_id, facet, value))""")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_file_facets_facet ON file_facets(facet, value)")


OPS_V3_COLUMNS = ("phase", "tmp_token", "tmp_ident", "src_ident", "dst_ident")


def _v2_to_v3(conn: sqlite3.Connection) -> None:
    """版 3：実行の操作ログに段階と実体の識別（実行の担当。原本を守るため）。

    既にある操作は段階が無い（NULL）。中断したまま残った `doing` は、続きの実行で「版 2 までの記録」として
    慎重に扱う（元と整理先が両方あれば両方を残す。名前だけで一時ファイルを消さない）。"""
    have = {r[1] for r in conn.execute("PRAGMA table_info(ops)")}
    if not have:
        return
    for col in OPS_V3_COLUMNS:
        if col not in have:
            conn.execute(f"ALTER TABLE ops ADD COLUMN {col} TEXT")


SENSITIVE_ITEMS_SQL = """CREATE TABLE IF NOT EXISTS sensitive_items(
  execution_id INT, digest TEXT, ord INT, op_id INT, file_id INT,
  reasons TEXT, owner_key TEXT, owner_label TEXT, personal INT, sensitive INT,
  PRIMARY KEY(execution_id, digest, ord))"""


def _v3_to_v4(conn: sqlite3.Connection) -> None:
    """版 4：事前確認で確定した確認の明細（見られる人が限られていそうな資料）を、操作の順に並べた表（実行の担当。
    Codex 第 28 回 低3：明細のページを、全部の操作を読み直さずに範囲で読む）。前の版の実行は、初めて明細を読むときに作る。"""
    conn.execute(SENSITIVE_ITEMS_SQL)


# 版 n の台帳を版 n+1 にする関数。
MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {1: _v1_to_v2, 2: _v2_to_v3, 3: _v3_to_v4}


class LedgerTooNew(Exception):
    def __init__(self, found: int, supported: int):
        super().__init__(f"台帳の版 {found} はこのアプリ（版 {supported} まで）より新しいため開けません")
        self.found = found
        self.supported = supported


class LedgerMigrationError(Exception):
    pass


def _has_meta(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None


def stored_version(conn: sqlite3.Connection) -> int:
    if not _has_meta(conn):
        return 0
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    try:
        return int(row[0]) if row and row[0] is not None else 0
    except ValueError:
        return 0


def _backup(conn: sqlite3.Connection, path: Path, version: int) -> Path:
    dst = path.with_name(f"{path.name}.v{version}.bak")
    target = sqlite3.connect(str(dst))
    try:
        conn.backup(target)
    finally:
        target.close()
    return dst


def prepare(conn: sqlite3.Connection, path: Path, schema_sql: str) -> dict:
    """台帳を今の版にそろえる。戻り値：{"from": 旧版, "to": 新版, "backup": 複製のパスまたは None}"""
    ver = stored_version(conn)
    if ver > SCHEMA_VERSION:
        raise LedgerTooNew(ver, SCHEMA_VERSION)
    backup = None
    if 0 < ver < SCHEMA_VERSION:
        backup = str(_backup(conn, path, ver))
        for v in range(ver, SCHEMA_VERSION):
            fn = MIGRATIONS.get(v)
            if fn is None:
                raise LedgerMigrationError(f"版 {v} から {v + 1} への移行がありません")
            try:
                fn(conn)
                conn.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(v + 1),))
                conn.commit()
            except Exception as exc:
                conn.rollback()
                raise LedgerMigrationError(f"版 {v} から {v + 1} への移行に失敗しました（{exc}）") from exc
    conn.executescript(schema_sql)
    # 古い予定も破棄・再開できるよう、台帳を開くときに識別子を一度だけ補う。
    conn.execute("UPDATE executions SET options_json=json_set(COALESCE(options_json, '{}'), "
                 "'$.execution_token', lower(hex(randomblob(16)))) "
                 "WHERE kind IN ('organize','quarantine') "
                 "AND json_extract(options_json, '$.execution_token') IS NULL")
    if ver == 0:
        conn.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(SCHEMA_VERSION),))
    conn.commit()
    return {"from": ver, "to": SCHEMA_VERSION, "backup": backup}
