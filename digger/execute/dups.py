"""中身がまったく同じ写しをごみ箱へ／完全削除（設計 7.5）。既定 OFF。残す 1 件（コードでは rep。
いちばん浅い場所にあるもの）は送らない。

- ごみ箱：ごみ箱が使えない場所（ネットワーク・リムーバブル）では送らない。送る直前に、写しが読み取りのときのままで、
  残す 1 件が残っていて中身（SHA-256）が同じことを確かめる。
- 完全削除：対象の一覧を先に保存し、利用者が対象の件数を入力して一致したときだけ実行する。直前に
  写しと残す 1 件の SHA-256 を取り直し、一致しないものは消さない。残す 1 件が読めない・無い組は対象から外す。
- 写しごとに選べる（file_ids）。選ばなければ全部の写し。
"""
from __future__ import annotations

import hashlib
import sqlite3
from typing import Any

from .. import platform_fs
from ..errors import ApiError
from ..ledger import current_generation
from . import fsops
from .runner import insert_execution
from .preflight import OpWriter, abs_in, check_root, discard_planned, src_state

MODES = ("trash", "purge")


def _groups(conn: sqlite3.Connection, group_id: int | None = None) -> list[dict[str, Any]]:
    gen = current_generation(conn)
    out = []
    query = "SELECT id, gkey, user_name, auto_name, status FROM groups WHERE kind='dup'"
    args = () if group_id is None else (group_id,)
    if group_id is not None:
        query += " AND id=?"
    for g in conn.execute(query + " ORDER BY id", args):
        mem = conn.execute("""SELECT f.id, f.rel_path, f.size, f.mtime_ns, f.sha256, f.hash_state, f.noise, f.reason,
                                     f.file_key, m.role FROM group_members m JOIN files f ON f.id=m.file_id
                              WHERE m.group_id=? AND f.seen_gen=?""", (g["id"], gen)).fetchall()
        reps = [m for m in mem if m["role"] == "rep"]
        if len(mem) < 2 or not reps:
            continue
        rep = reps[0]
        copies = [m for m in mem if m["id"] != rep["id"] and m["sha256"] == g["gkey"] and m["hash_state"] == "full"
                  and m["noise"] is None and m["reason"] not in ("reparse_point", "cloud_placeholder")]
        if not copies or rep["sha256"] != g["gkey"]:
            continue
        out.append({"group_id": g["id"], "sha256": g["gkey"], "name": g["user_name"] or g["auto_name"],
                    "rep": dict(rep), "copies": [dict(c) for c in copies]})
    return out


def preview(conn: sqlite3.Connection, root: str, offset: int, limit: int,
            group_id: int | None = None) -> dict[str, Any]:
    gs = _groups(conn, group_id)
    ok, why = fsops.trash_support(root)
    n = sum(len(g["copies"]) for g in gs)
    b = sum(int(c["size"] or 0) for g in gs for c in g["copies"])
    return {"groups": len(gs), "copies": n, "bytes": b, "trash_available": ok, "trash_unavailable_reason": why or None,
            "total": len(gs), "offset": offset, "limit": limit,
            "items": [{"group_id": g["group_id"], "name": g["name"], "sha256": g["sha256"],
                       "rep": g["rep"]["rel_path"], "rep_file_id": g["rep"]["id"],
                       "copies": [c["rel_path"] for c in g["copies"]],
                       "copy_items": [{"file_id": c["id"], "rel_path": c["rel_path"], "size": c["size"]}
                                      for c in g["copies"]],
                       "bytes": sum(int(c["size"] or 0) for c in g["copies"])} for g in gs[offset:offset + limit]],
            "notes": ["中身がまったく同じファイルのうち、いちばん浅い場所にある 1 件を残し、それ以外の写しだけを対象にします",
                      "ごみ箱へ送ったものは Digger の「取り消し」では戻せません。ごみ箱から元に戻してください",
                      "完全削除は取り消せません。対象の一覧を対応表として先に保存します"]}


def plan(conn: sqlite3.Connection, root: str, mode: str, verify: bool, file_ids: list[int] | None = None) -> int:
    """file_ids を渡すと、その写しだけを対象にする（写しごとの選択。S9）。None なら全部の写し。
    残す 1 件（代表）や、片付けの対象でないファイルの番号が混ざっていれば断る（黙って外さない）。"""
    check_root(root)
    if mode not in MODES:
        raise ApiError("bad_params", "mode は trash（ごみ箱へ）か purge（完全削除）で指定してください")
    if mode == "trash":
        ok, why = fsops.trash_support(root)
        if not ok:
            raise ApiError("trash_unavailable", why + "。隔離か、エクスプローラーでの削除を使ってください")
    w = OpWriter()
    op = "trash" if mode == "trash" else "delete"
    groups = _groups(conn)
    chosen: set[int] | None = None
    if file_ids is not None:
        chosen = set(file_ids)
        if not chosen:
            raise ApiError("nothing_to_do", "片付ける写しが選ばれていません")
        copies_ids = {int(c["id"]) for g in groups for c in g["copies"]}
        reps = {int(g["rep"]["id"]) for g in groups}
        if chosen & reps:
            raise ApiError("bad_params", "残す 1 件は片付けの対象に選べません（中身がまったく同じファイルのうち、いちばん浅い場所にあるもの）")
        if chosen - copies_ids:
            raise ApiError("bad_params", "選んだファイルの中に、片付けの対象でないものがあります。一覧を開き直してください")
    for g in groups:
        rep_abs = abs_in(root, g["rep"]["rel_path"])
        rep_reason = src_state(rep_abs, g["rep"]["size"], g["rep"]["mtime_ns"])
        for c in g["copies"]:
            if chosen is not None and int(c["id"]) not in chosen:
                continue
            src = abs_in(root, c["rel_path"])
            args = dict(file_id=c["id"], size=c["size"], sha256=g["sha256"], src_mtime_ns=c["mtime_ns"],
                        src_ident=platform_fs.ident_from_key(c["file_key"]),
                        dst_ident=platform_fs.ident_from_key(g["rep"]["file_key"]))
            reason = "rep_missing" if rep_reason else src_state(src, c["size"], c["mtime_ns"], args["src_ident"])
            w.add(op, src, rep_abs, "skipped" if reason else "planned", reason, **args)
    if not w.rows:
        raise ApiError("nothing_to_do", "対象の写しがありません")
    discard_planned(conn, None, "trash_dups")
    eid = insert_execution(conn, None, "trash_dups", mode, None,
                           {"root": root, "verify": "sha256" if (verify or mode == "purge") else "size",
                            "selected_file_ids": sorted(chosen) if chosen is not None else None})
    w.write(conn, eid)
    conn.commit()
    return eid


def planned_count(conn: sqlite3.Connection, eid: int) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM ops WHERE execution_id=? AND status='planned'",
                            (eid,)).fetchone()[0])


def target_digest(conn: sqlite3.Connection, eid: int) -> str:
    """対象の一覧の照合値（連番・操作・写し・代表・大きさ・中身の照合値）。実行中に変わらない列だけで作る。
    利用者が件数を確かめた一覧と、実際に消す一覧が同じかを、始めるときと続きのときに確かめる。"""
    h = hashlib.sha256()
    for r in conn.execute("SELECT seq, op, src, dst, size, sha256, src_ident FROM ops WHERE execution_id=? "
                          "ORDER BY seq", (eid,)):
        h.update(("\x1f".join("" if v is None else str(v) for v in r) + "\x1e").encode("utf-8"))
    return h.hexdigest()

