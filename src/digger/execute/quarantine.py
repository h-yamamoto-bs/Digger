"""システム系ファイルの隔離（設計 7.5）。`対象/_Digger隔離/<元の相対パス>` へ移す。削除はしない。

既定は何もしない。利用者が実行を押したときだけ、操作ログを先に確定してから移す。取り消しは整理と同じ仕組み。
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any

from .. import platform_fs
from .runner import insert_execution
from .preflight import (QUARANTINE_NAME, OpWriter, abs_in, check_output_base, check_root, discard_planned, need_dirs,
                        parse_file_ids, src_state)


def _targets(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT id, rel_path, name, ext, size, mtime_ns, sha256, file_key FROM current_files "
                        "WHERE noise='system' AND COALESCE(reason,'') NOT IN ('reparse_point','cloud_placeholder') "
                        "ORDER BY rel_path").fetchall()


def preview(conn: sqlite3.Connection, root: str, offset: int, limit: int) -> dict[str, Any]:
    rows = _targets(conn)
    by_ext: dict[str, dict[str, int]] = {}
    for r in rows:
        e = by_ext.setdefault(r["ext"] or "", {"count": 0, "bytes": 0})
        e["count"] += 1
        e["bytes"] += int(r["size"] or 0)
    dest = os.path.join(root, QUARANTINE_NAME)
    return {"dest_root": dest, "count": len(rows), "bytes": sum(int(r["size"] or 0) for r in rows),
            "by_ext": [{"ext": k, **v} for k, v in sorted(by_ext.items(), key=lambda t: -t[1]["count"])],
            "total": len(rows), "offset": offset, "limit": limit,
            "items": [{"file_id": r["id"], "rel_path": r["rel_path"], "size": r["size"],
                       "dest_path": os.path.join(dest, *r["rel_path"].split("/"))} for r in rows[offset:offset + limit]],
            "notes": ["隔離は削除ではありません。対象フォルダの中の「_Digger隔離」へ元の階層のまま移し、取り消しで戻せます",
                      "隔離したファイルを必要とするアプリや手順があると、動かなくなることがあります（.bat や .dll など）",
                      "隔離フォルダは再走査の対象外になります。消すかどうかはエクスプローラーで判断してください"]}


def plan(conn: sqlite3.Connection, root: str, options: dict[str, Any], exclude_file_ids: Any = None,
         progress: Any = None) -> int:
    check_root(root)
    dest = os.path.join(root, QUARANTINE_NAME)
    check_output_base(root, "quarantine", dest)       # リンク・ジャンクションで外を指す隔離先は使わない（実行の直前にも確かめる）
    excluded = set(parse_file_ids(exclude_file_ids, "exclude_file_ids"))
    w = OpWriter()
    known: dict[str, bool] = {}
    dirs: set[str] = set()
    file_ops: list[tuple[str, str, str, str, str | None, dict[str, Any]]] = []
    for r in _targets(conn):
        if progress is not None:
            progress.check()
        src = abs_in(root, r["rel_path"])
        dst = abs_in(dest, r["rel_path"])
        args = dict(file_id=r["id"], size=r["size"], sha256=r["sha256"], src_mtime_ns=r["mtime_ns"],
                    src_ident=platform_fs.ident_from_key(r["file_key"]))
        if r["id"] in excluded:
            file_ops.append(("move", src, dst, "skipped", "excluded_by_user", args))
            continue
        reason = src_state(src, r["size"], r["mtime_ns"], args["src_ident"])
        if reason is None and os.path.lexists(platform_fs.long_path(dst)):
            reason = "dest_exists"
        if reason:
            file_ops.append(("move", src, dst, "skipped", reason, args))
            continue
        for d in need_dirs(dst, dest, known):
            dirs.add(d)
        file_ops.append(("move", src, dst, "planned", None, args))
    for d in sorted(dirs, key=lambda d: (d.count(os.sep), d)):
        w.add("mkdir", None, d)
    for op, src, dst, st, err, args in file_ops:
        w.add(op, src, dst, st, err, **args)
    discard_planned(conn, None, "quarantine")
    eid = insert_execution(conn, None, "quarantine", "move", dest, {**options, "root": root, "same_volume": True,
                                   "exclude_file_ids": sorted(excluded)})
    w.write(conn, eid)
    # 確定（commit）は呼ぶ側：確認の結果と同じ取引で確定する（Codex 第 27 回 中1）
    return eid
