"""中身がまったく同じ写しをごみ箱へ／完全削除（設計 7.5）。既定 OFF。残す 1 件（rep）は送らない。
「最新だけ」にした版があれば保護する。ほかは浅い場所の 1 件を初期値とし、keep_file_ids で指定できる。

- ごみ箱：ごみ箱が使えない場所（ネットワーク・リムーバブル）では送らない。送る直前に、写しが読み取りのときのままで、
  残す 1 件が残っていて中身（SHA-256）が同じことを確かめる。
- 完全削除：対象の一覧を先に保存し、利用者が対象の件数を入力して一致したときだけ実行する。直前に
  写しと残す 1 件の SHA-256 を取り直し、一致しないものは消さない。残す 1 件が読めない・無い組は対象から外す。
- 写しごとに選べる（file_ids）。選ばなければ全部の写し。
"""
from __future__ import annotations

import hashlib
import heapq
import os
import sqlite3
import unicodedata
from collections.abc import Iterator
from itertools import groupby
from typing import Any

from .. import platform_fs
from ..errors import ApiError
from ..ledger import current_generation, ns_to_iso
from . import fsops
from .runner import insert_execution
from .preflight import OpWriter, abs_in, check_root, discard_planned, src_state

MODES = ("trash", "purge")


def _groups(conn: sqlite3.Connection, root: str, group_id: int | None = None) -> Iterator[dict[str, Any]]:
    """1 回の走査で同一内容の候補を列挙する。同じ読み取りの後に処理したものは再提示しない。"""
    gen = current_generation(conn)
    removed = set()
    pinned = {}
    for row in conn.execute("""SELECT o.file_id, o.sha256, o.dst FROM executions e JOIN ops o ON o.execution_id=e.id
                               WHERE e.kind='trash_dups' AND o.status='done'
                               AND json_extract(e.options_json,'$.generation')=? ORDER BY e.id""", (gen,)):
        removed.add(row["file_id"])
        pinned[row["sha256"]] = row["dst"]
    scope = " AND g.id=?" if group_id is not None else ""
    rows = conn.execute("""SELECT g.id gid, g.gkey, g.user_name, g.auto_name, f.id, f.rel_path, f.size, f.mtime_ns,
                                 f.sha256, f.hash_state, f.noise, f.reason, f.file_key, m.role,
                                 (SELECT v.latest_path FROM group_decisions v WHERE v.latest_sha=g.gkey
                                  AND v.kind='series' AND v.mode='latest' LIMIT 1) latest_path
                          FROM groups g JOIN group_members m ON m.group_id=g.id JOIN files f ON f.id=m.file_id
                          WHERE g.kind='dup' AND f.seen_gen=? AND NOT EXISTS(
                              SELECT 1 FROM group_decisions d WHERE d.kind=g.kind AND d.gkey=g.gkey AND d.mode='keep')
                          """ + scope + " ORDER BY g.id, f.rel_path", (gen, group_id) if scope else (gen,))
    for gid, members in groupby(rows, key=lambda r: r["gid"]):
        mem = list(members)
        rep = next((m for m in mem if m["role"] == "rep"), None)
        if rep is None or rep["sha256"] != rep["gkey"]:
            continue
        valid = [m for m in mem if m["id"] not in removed and m["sha256"] == rep["gkey"] and
                 m["hash_state"] == "full" and m["noise"] is None and
                 m["reason"] not in ("reparse_point", "cloud_placeholder")]
        if len(valid) < 2:
            continue
        path = pinned.get(rep["gkey"])
        if rep["latest_path"]:
            rep = next((m for m in valid if m["rel_path"] == rep["latest_path"]), rep)
            if rep["rel_path"] != rep["latest_path"]:
                continue  # 版の選択と実際に残せるファイルが一致しない場合は再読み取りまで保留。
        elif path:
            rep = next((m for m in valid if os.path.join(root, *m["rel_path"].split("/")) == path), rep)
        if rep not in valid:
            continue
        yield {"group_id": gid, "sha256": rep["gkey"], "name": rep["user_name"] or rep["auto_name"],
               "rep": rep, "copies": [c for c in valid if c["id"] != rep["id"]]}


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("\\", "/")


def preview(conn: sqlite3.Connection, root: str, offset: int, limit: int, q: str = "",
            sort: str = "id", group_id: int | None = None, sha256: str | None = None) -> dict[str, Any]:
    if sort not in ("id", "name", "bytes", "copies"):
        raise ApiError("bad_params", "重複の並べ方を選び直してください")
    ok, why = fsops.trash_support(root)
    term = _normalize(q.strip())
    total = n = b = 0

    def ranked() -> Iterator[tuple[Any, int, int, dict[str, Any]]]:
        nonlocal total, n, b
        for g in _groups(conn, root, group_id):
            if group_id is not None and sha256 != g["sha256"]:
                continue
            rep, copies = g["rep"], g["copies"]
            name = g["name"] or rep["rel_path"].rsplit("/", 1)[-1]
            if term and term not in _normalize(name) and not any(
                    term in _normalize(m["rel_path"]) for m in [rep, *copies]):
                continue
            size = sum(int(c["size"] or 0) for c in copies)
            total += 1
            n += len(copies)
            b += size
            key = (-size if sort == "bytes" else -len(copies) if sort == "copies"
                   else _normalize(name) if sort == "name" else g["group_id"])
            yield key, g["group_id"], size, g

    # 今回のページまでの候補だけ持つ。処理済みの写しを除いた後の件数・容量で全体を並べる。
    items = []
    for _, gid, size, group in heapq.nsmallest(offset + limit, ranked())[offset:]:
        rep, copies = group["rep"], group["copies"]
        items.append({"group_id": gid, "name": group["name"], "sha256": group["sha256"],
                      "latest_protected": bool(rep["latest_path"]),
                      "rep": rep["rel_path"], "rep_file_id": rep["id"], "rep_mtime": ns_to_iso(rep["mtime_ns"]),
                      "copies": [c["rel_path"] for c in copies],
                      "copy_items": [{"file_id": c["id"], "rel_path": c["rel_path"], "size": c["size"],
                                      "mtime": ns_to_iso(c["mtime_ns"])} for c in copies], "bytes": size})
    return {"groups": total, "copies": n, "bytes": b, "trash_available": ok, "trash_unavailable_reason": why or None,
            "total": total, "offset": offset, "limit": limit, "items": items, "generation": current_generation(conn),
            "notes": ["「最新だけ残す」で選んだ版を優先し、それ以外は浅い場所にある 1 件を保護します",
                      "ごみ箱へ送ったものは Digger の「取り消し」では戻せません。ごみ箱から元に戻してください",
                      "完全削除は取り消せません。対象の一覧を対応表として先に保存します"]}


def plan(conn: sqlite3.Connection, root: str, mode: str, verify: bool, file_ids: list[int] | None = None,
         keep_file_ids: list[int] | None = None) -> int:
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
    requested = set(file_ids) if file_ids is not None else None
    groups = [g for g in _groups(conn, root) if requested is None or
              any(m["id"] in requested for m in [g["rep"], *g["copies"]])]
    if keep_file_ids:
        if not file_ids:
            raise ApiError("bad_params", "残す場所を変えるときは片付ける写しを指定してください")
        keep = set(keep_file_ids)
        for g in groups:
            members = [g["rep"], *g["copies"]]
            pinned = [m for m in members if m["id"] in keep]
            if not pinned:
                continue
            if len(pinned) != 1:
                raise ApiError("bad_params", "各組の基準にするファイルは 1 件だけ選んでください")
            if g["rep"]["latest_path"] and pinned[0]["id"] != g["rep"]["id"]:
                raise ApiError("target_list_changed", "「最新だけ残す」で選んだ版は保護します。先に版の選択を変更してください")
            if any(m["noise"] or m["hash_state"] != "full" or m["reason"] in
                   ("reparse_point", "cloud_placeholder") for m in members):
                raise ApiError("bad_params", "この組では残す場所を変更できません")
            keep.remove(pinned[0]["id"])
            g["rep"] = pinned[0]
            g["copies"] = [m for m in members if m["id"] != pinned[0]["id"]]
        if keep:
            raise ApiError("bad_params", "残すファイルがありません。重複の一覧を開き直してください")
    chosen: set[int] | None = None
    if file_ids is not None:
        chosen = set(file_ids)
        if not chosen:
            raise ApiError("nothing_to_do", "片付ける写しが選ばれていません")
        copies_ids = {int(c["id"]) for g in groups for c in g["copies"]}
        reps = {int(g["rep"]["id"]) for g in groups}
        if chosen & reps:
            raise ApiError("bad_params", "残す 1 件は片付けの対象に選べません")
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
                           {"root": root, "generation": current_generation(conn), "verify": "sha256" if (verify or mode == "purge") else "size",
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

