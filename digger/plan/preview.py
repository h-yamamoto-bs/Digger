"""仮想プレビューと確認表の読み出し（設計 6.2・6.3）。台帳を読むだけ。"""
from __future__ import annotations

import sqlite3
from typing import Any

from ..errors import ApiError
from ..inventory import unanalyzed_reason
from ..ledger import loads, ns_to_iso
from . import compose, store
from .facets import AXIS_LABELS, LEAVE_LABELS, leave_code


def _axis_label(axis: str) -> str:
    return AXIS_LABELS.get(axis) or compose.AXIS_LABELS.get(axis, axis)

_NODE_SORTS = {"tree": "json_extract(basis_json,'$.order')", "rel_path": "rel_path", "path": "rel_path", "desc_files": "desc_files", "files": "desc_files",
               "direct_files": "direct_files", "status": "status", "name": "name", "id": "id"}


def node_out(r: sqlite3.Row, cap: int | None = None) -> dict[str, Any]:
    b = loads(r["basis_json"], {}) or {}
    out = {
        "id": r["id"], "plan_id": r["plan_id"], "parent_id": r["parent_id"], "level": r["level"],
        "axis": r["axis"], "axis_label": _axis_label(r["axis"]), "value": r["value"],
        "value_label": b.get("value_label"), "name": r["name"], "rel_path": r["rel_path"],
        "status": r["status"], "reject_reason": r["reject_reason"], "reject": b.get("reject"),
        "direct_files": r["direct_files"], "desc_files": r["desc_files"], "dup_copies": b.get("dup_copies", 0),
        "basis": {k: b.get(k) for k in ("text", "path_text", "strength", "group", "sources", "date_sources", "exts", "rules",
                                         "unanalyzed_files", "user_moved_files")},
        "changed": b.get("changed"), "over_cap": bool(b.get("over_cap")),
    }
    if cap is not None:
        # 上限は、このフォルダにじかに並ぶファイルの数で見る（下のフォルダの分は含めない。N4）
        out["over_cap"] = (r["direct_files"] or 0) > cap
    if out["over_cap"] and cap is not None:
        out["over_cap_text"] = (f"このフォルダにじかに並ぶファイルが {r['direct_files']} 件で、1 フォルダの目安（{cap} 件）"
                                "より多くなっています")
    else:
        out["over_cap_text"] = None
    return out


def plan_level(conn: sqlite3.Connection, plan_id: int, level: int, offset: int, limit: int,
               sort: str | None, order: str | None, status: Any = None) -> dict[str, Any]:
    from .review import level_state
    p = store.get_plan(conn, plan_id)
    brief = store.plan_brief(conn, p)
    depth = int(brief["review_levels"])
    if level == 0 and brief["style"]:
        pass        # すべての階層（フォルダごとに組み立てる案で、ファイルの移し先を選ぶとき）
    elif level < 1 or level > depth:
        raise ApiError("bad_params", f"階層は 1〜{depth} で指定してください")
    cap = int(store.settings(conn)["folder_cap"])
    col = _NODE_SORTS.get(sort or "rel_path")
    if col is None:
        raise ApiError("bad_params", f"並べ替えに使えない列です：{sort}")
    od = "DESC" if str(order or "asc").lower() == "desc" else "ASC"
    where, args = ("plan_id=? AND level=?", [plan_id, level]) if level else ("plan_id=?", [plan_id])
    sts = status if isinstance(status, list) else ([status] if status else [])
    if sts:
        where += f" AND status IN ({','.join('?' * len(sts))})"
        args += sts
    total = conn.execute(f"SELECT COUNT(*) FROM plan_nodes WHERE {where}", args).fetchone()[0]
    rows = conn.execute(f"SELECT * FROM plan_nodes WHERE {where} ORDER BY {col} {od}, rel_path, id LIMIT ? OFFSET ?",
                        args + [limit, offset]).fetchall()
    levels = brief["levels"]
    axis = levels[level - 1] if not brief["style"] else "mixed"
    checks = check_counts(conn, plan_id)
    items = []
    for r in rows:
        d = node_out(r, cap)
        _add_checks(d, str(r["rel_path"]), checks)
        items.append(d)
    return {"plan_id": plan_id, "level": level, "levels": depth, "axis": axis,
            "axis_label": (brief["level_labels"][level - 1] if level else "すべての階層") if brief["style"]
            else _axis_label(axis),
            "state": level_state(conn, plan_id, max(1, level), cap),
            "total": total, "offset": offset, "limit": limit, "items": items}


def _add_checks(d: dict[str, Any], rel_path: str, checks: dict[str, int]) -> None:
    """フォルダに要確認の件数を付ける：check_files（じかに置く）、check_files_desc（下のフォルダの分も含む）。"""
    d["check_files"] = checks.get(rel_path, 0)
    pre = rel_path + "/"
    d["check_files_desc"] = d["check_files"] + sum(n for k, n in checks.items() if k.startswith(pre))


def check_counts(conn: sqlite3.Connection, plan_id: int) -> dict[str, int]:
    """フォルダ（rel_path）→ じかに置く要確認のファイルの数。"""
    return {str(r[0]): int(r[1]) for r in conn.execute(
        """SELECT n.rel_path, COUNT(*) FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id
           WHERE i.plan_id=? AND i.source='check' AND i.action='place' GROUP BY n.rel_path""", (plan_id,))}


def plan_check_files(conn: sqlite3.Connection, plan_id: int, level: int | None, last_level: int | None,
                     node_id: int | None, offset: int, limit: int) -> dict[str, Any]:
    """要確認（置き場所の確からしさが低い）のファイルの一覧。level を渡すとその階層のフォルダにじかに置くもの
    （last_level 以上なら、それより深いものも）。node_id を渡すとそのフォルダの下のもの。理由は why_here
    （最後の置き場所について書いた 1 文）と check_reason。"""
    p = store.get_plan(conn, plan_id)
    unsure = (loads(p["options_json"], {}) or {}).get("unsure", {}) or {}
    why = _why_lookup(conn, plan_id)
    by_level = {int(lv): int(n) for lv, n in conn.execute(
        """SELECT n.level, COUNT(*) FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id
           WHERE i.plan_id=? AND i.source='check' AND i.action='place' GROUP BY n.level""", (plan_id,))}
    where, args = "i.plan_id=? AND i.source='check' AND i.action='place'", [plan_id]
    if node_id is not None:
        nr = conn.execute("SELECT rel_path FROM plan_nodes WHERE id=? AND plan_id=?", (node_id, plan_id)).fetchone()
        if nr is None:
            raise ApiError("not_found", "フォルダが見つかりません。整理案が作り直された可能性があります")
        where += " AND (n.rel_path=? OR substr(n.rel_path,1,?)=?)"
        args += [nr[0], len(nr[0]) + 1, nr[0] + "/"]
    if level is not None:
        where += " AND n.level>=?" if last_level is not None and level >= last_level else " AND n.level=?"
        args.append(level)
    total = conn.execute(f"SELECT COUNT(*) FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id WHERE {where}",
                         args).fetchone()[0]
    rows = conn.execute(f"""SELECT i.*, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.state, f.reason, f.noise,
                                   e.status AS xs, n.rel_path AS node_path, n.level
                            FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id JOIN files f ON f.id=i.file_id
                            LEFT JOIN extracts e ON e.file_id=f.id
                            WHERE {where} ORDER BY n.rel_path, f.name LIMIT ? OFFSET ?""",
                        args + [limit, offset]).fetchall()
    items = []
    for r in rows:
        d = _item_out(r, why)
        d["node_path"] = r["node_path"]
        d["level"] = r["level"]
        u = unsure.get(str(r["file_id"]))
        d["check_reason"] = f"要確認：{u}、確からしさの低い置き方です" if u else \
            "要確認：置き場所の手がかりが弱い、確からしさの低い置き方です"
        d["why"] = d["why_here"] or u          # 基盤の review_check_files と同じ名前の欄も残す
        items.append(d)
    return {"plan_id": plan_id, "total": total, "items": items, "by_level": by_level, "offset": offset,
            "limit": limit}


def plan_tree(conn: sqlite3.Connection, plan_id: int, node_id: int | None, offset: int, limit: int) -> dict[str, Any]:
    p = store.get_plan(conn, plan_id)
    cap = int(store.settings(conn)["folder_cap"])
    node = None
    if node_id is not None:
        r = conn.execute("SELECT * FROM plan_nodes WHERE id=? AND plan_id=?", (node_id, plan_id)).fetchone()
        if r is None:
            raise ApiError("not_found", "フォルダが見つかりません。整理案が作り直された可能性があります")
        node = node_out(r, cap)
        q, args = "parent_id=?", [node_id]
    else:
        q, args = "parent_id IS NULL", []
    total = conn.execute(f"SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND {q}", [plan_id] + args).fetchone()[0]
    rows = conn.execute(f"""SELECT n.*, (SELECT COUNT(*) FROM plan_nodes c WHERE c.parent_id=n.id) AS child_count
                            FROM plan_nodes n WHERE n.plan_id=? AND {q}
                            ORDER BY json_extract(n.basis_json,'$.order'), n.id LIMIT ? OFFSET ?""",
                        [plan_id] + args + [limit, offset]).fetchall()
    checks = check_counts(conn, plan_id)
    children = []
    for r in rows:
        d = node_out(r, cap)
        d["child_count"] = r["child_count"]
        _add_checks(d, str(r["rel_path"]), checks)
        children.append(d)
    if node is not None:
        _add_checks(node, str(node["rel_path"]), checks)
    acts = dict(conn.execute("SELECT action, COUNT(*) FROM plan_items WHERE plan_id=? GROUP BY action",
                             (plan_id,)).fetchall())
    return {"plan": store.plan_brief(conn, p), "node": node, "children": children, "total": total,
            "offset": offset, "limit": limit,
            "totals": {"place": acts.get("place", 0), "dup_copy": acts.get("dup_copy", 0),
                       "leave": acts.get("leave", 0)}}


# 定期の記録（kind=record）の群と回の順は、整理案を作ったときの割り当て（options_json.records.of：資料 →
# [群の番号, 回]）を読む。置き場所と同じ規則（群の番号の小さい方・ほかの群に取られた資料を除いて 2 件以上）で
# 決めたもので、ページの資料ごとに台帳を引き直さない（Codex 第 5 回 低 2）
_REC_SORT_JOIN = ("LEFT JOIN (SELECT CAST(key AS INTEGER) AS rfid, json_extract(value,'$[0]') AS rgid, "
                  "json_extract(value,'$[1]') AS rord FROM json_each(COALESCE((SELECT json_extract(options_json,"
                  "'$.records.of') FROM plans WHERE id=?),'{}'))) rec ON rec.rfid=f.id")
_ITEM_SORTS = {"rel_path": "f.rel_path", "path": "f.rel_path", "dest_name": "i.dest_name", "name": "f.name",
               "size": "f.size", "mtime": "f.mtime_ns", "id": "f.id",
               # 定期の記録を群ごとに回の順で並べ、ほかのファイルは名前の順で後ろに
               "record": "(rec.rgid IS NULL), rec.rgid, rec.rord, i.dest_name"}


def _why_lookup(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    """整理案に保存した「なぜここに置いたか」（文の一覧と、ファイル → 文の番号）。"""
    p = conn.execute("SELECT options_json FROM plans WHERE id=?", (plan_id,)).fetchone()
    w = ((loads(p["options_json"], {}) or {}).get("why_here") if p is not None else None) or {}
    return {"texts": w.get("texts") or [], "of": w.get("of") or {}}


def _why_text(r: sqlite3.Row, why: dict[str, Any] | None) -> str | None:
    if r["action"] != "place":
        return None
    if r["source"] == "user":
        return "あなたが指定した置き場所です"
    if not why:
        return None
    i = why["of"].get(str(r["file_id"]))
    return why["texts"][i] if isinstance(i, int) and 0 <= i < len(why["texts"]) else None


def _item_out(r: sqlite3.Row, why: dict[str, Any] | None = None) -> dict[str, Any]:
    unan = unanalyzed_reason(r["state"], r["reason"], r["xs"]) if not r["noise"] else None
    return {
        "file_id": r["file_id"], "rel_path": r["rel_path"], "name": r["name"], "ext": r["ext"], "size": r["size"],
        "mtime": ns_to_iso(r["mtime_ns"]), "dest_name": r["dest_name"],
        "dest_path": (f"{r['node_path']}/{r['dest_name']}" if r["node_path"] else None),
        "node_id": r["node_id"], "action": r["action"], "source": r["source"],
        "renamed": r["dest_name"] != r["name"], "unanalyzed_reason": unan,
        "needs_check": r["source"] == "check",
        "placed_without_text": unan is not None,
        "leave_reason": r["leave_reason"] if "leave_reason" in r.keys() else None,
        "why_here": _why_text(r, why),
    }


def plan_node_files(conn: sqlite3.Connection, node_id: int, offset: int, limit: int, sort: str | None,
                    order: str | None, recursive: bool) -> dict[str, Any]:
    n = conn.execute("SELECT * FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    if n is None:
        raise ApiError("not_found", "フォルダが見つかりません。整理案が作り直された可能性があります")
    col = _ITEM_SORTS.get(sort or "dest_name")
    if col is None:
        raise ApiError("bad_params", f"並べ替えに使えない列です：{sort}")
    od = "DESC" if str(order or "asc").lower() == "desc" else "ASC"
    if recursive:
        cond = "i.node_id IN (SELECT id FROM plan_nodes WHERE plan_id=? AND (rel_path=? OR substr(rel_path,1,?)=?))"
        args: list[Any] = [n["plan_id"], n["rel_path"], len(n["rel_path"]) + 1, n["rel_path"] + "/"]
    else:
        cond, args = "i.node_id=?", [node_id]
    base = f"""FROM plan_items i JOIN files f ON f.id=i.file_id LEFT JOIN plan_nodes n ON n.id=i.node_id
               LEFT JOIN extracts e ON e.file_id=f.id WHERE i.plan_id=? AND {cond}"""
    total = conn.execute(f"SELECT COUNT(*) {base}", [n["plan_id"]] + args).fetchone()[0]
    rjoin, rargs = (_REC_SORT_JOIN, [n["plan_id"]]) if sort == "record" else ("", [])
    rows = conn.execute(f"""SELECT i.*, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.state, f.reason, f.noise,
                                   e.status AS xs, n.rel_path AS node_path
                            FROM plan_items i JOIN files f ON f.id=i.file_id LEFT JOIN plan_nodes n ON n.id=i.node_id
                            LEFT JOIN extracts e ON e.file_id=f.id {rjoin} WHERE i.plan_id=? AND {cond}
                            ORDER BY i.action DESC, {col} {od}, f.id LIMIT ? OFFSET ?""",
                        rargs + [n["plan_id"]] + args + [limit, offset]).fetchall()
    why = _why_lookup(conn, int(n["plan_id"]))
    items = [_item_out(r, why) for r in rows]
    _attach_dup_reps(conn, items)
    _attach_records(conn, int(n["plan_id"]), items)
    _attach_tags(conn, int(n["plan_id"]), items)
    return {"node": node_out(n), "recursive": recursive, "total": total, "offset": offset, "limit": limit,
            "items": items}


def _attach_records(conn: sqlite3.Connection, plan_id: int, items: list[dict]) -> None:
    """定期の記録（kind=record）の資料に、群と回の順を付ける：`record` = {group_id, name, order, count, text, split}。
    版違いと違い、最新の印は無く、古い回も片付ける対象にしない。群・回・全件数は整理案を作ったときの割り当て
    （options_json.records）をページごとに 1 度だけ読む。回が別々の場所に分かれたときは split にその理由。"""
    p = conn.execute("SELECT options_json FROM plans WHERE id=?", (plan_id,)).fetchone()
    rec = ((loads(p["options_json"], {}) or {}).get("records") if p is not None else None) or {}
    of, groups = rec.get("of") or {}, rec.get("groups") or {}
    for it in items:
        it["record"] = None
        a = of.get(str(it["file_id"]))
        if not isinstance(a, list) or len(a) < 2:
            continue
        gid, order = a[0], a[1]
        g = groups.get(str(gid)) or {}
        name, n = g.get("name") or "", g.get("count") or 0
        text = (f"定期の記録「{name}」の{order}回目（全 {n} 回）。古い回も残します" if order else
                f"定期の記録「{name}」（全 {n} 回）。古い回も残します")
        if g.get("split"):
            text += "。" + g["split"]
        it["record"] = {"group_id": gid, "name": name, "order": order, "count": n, "text": text,
                        "split": g.get("split")}


def _attach_tags(conn: sqlite3.Connection, plan_id: int, items: list[dict]) -> None:
    """見せるタグ（整理案に保存した options_json.tags。第 12 回）。保存の無い案・place 以外は空の並び。"""
    from .export_csv import plan_tags
    saved = plan_tags(conn, plan_id) or {}
    for it in items:
        it["tags"] = saved.get(int(it["file_id"]), []) if it["action"] == "place" else []


def _attach_dup_reps(conn: sqlite3.Connection, items: list[dict]) -> None:
    for it in items:
        if it["action"] != "dup_copy":
            continue
        r = conn.execute("""SELECT f.id, f.rel_path FROM group_members m JOIN groups g ON g.id=m.group_id AND g.kind='dup'
                            JOIN group_members m2 ON m2.group_id=g.id AND m2.role='rep'
                            JOIN files f ON f.id=m2.file_id WHERE m.file_id=? LIMIT 1""", (it["file_id"],)).fetchone()
        it["dup_rep"] = {"file_id": r["id"], "rel_path": r["rel_path"]} if r else None


def plan_unplaced(conn: sqlite3.Connection, plan_id: int, action: str, offset: int, limit: int) -> dict[str, Any]:
    """整理案のフォルダに入らないファイル（leave：元の場所に残す、dup_copy：完全重複の写し）の一覧。"""
    store.get_plan(conn, plan_id)
    if action not in ("leave", "dup_copy"):
        raise ApiError("bad_params", "action は leave か dup_copy で指定してください")
    base = """FROM plan_items i JOIN files f ON f.id=i.file_id LEFT JOIN plan_nodes n ON n.id=i.node_id
              LEFT JOIN extracts e ON e.file_id=f.id WHERE i.plan_id=? AND i.action=?"""
    total = conn.execute(f"SELECT COUNT(*) {base}", (plan_id, action)).fetchone()[0]
    rows = conn.execute(f"""SELECT i.*, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.state, f.reason, f.noise,
                                   e.status AS xs, n.rel_path AS node_path {base} ORDER BY f.rel_path LIMIT ? OFFSET ?""",
                        (plan_id, action, limit, offset)).fetchall()
    items = []
    for r in rows:
        d = _item_out(r)
        if action == "leave":
            code = leave_code(r["noise"], r["reason"], r["source"] != "personal")
            d["leave_reason"] = code
            d["leave_reason_text"] = LEAVE_LABELS.get(code, code)
        items.append(d)
    _attach_dup_reps(conn, items)
    return {"plan_id": plan_id, "action": action, "total": total, "offset": offset, "limit": limit, "items": items}


def plan_file(conn: sqlite3.Connection, plan_id: int, file_id: int) -> dict[str, Any]:
    """1 ファイルの配置と根拠（設計 6.3。本文は file_detail で取る）。"""
    store.get_plan(conn, plan_id)
    r = conn.execute("""SELECT i.*, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.state, f.reason, f.noise,
                               e.status AS xs, e.reason AS x_reason, n.rel_path AS node_path
                        FROM plan_items i JOIN files f ON f.id=i.file_id LEFT JOIN plan_nodes n ON n.id=i.node_id
                        LEFT JOIN extracts e ON e.file_id=f.id WHERE i.plan_id=? AND i.file_id=?""",
                     (plan_id, file_id)).fetchone()
    if r is None:
        raise ApiError("not_found", f"ファイル {file_id} はこの整理案にありません")
    d = _item_out(r, _why_lookup(conn, plan_id))
    d["extract_reason"] = r["x_reason"]
    if d["needs_check"]:
        p = store.get_plan(conn, plan_id)
        why = (loads(p["options_json"], {}) or {}).get("unsure", {}).get(str(file_id))
        d["check_reason"] = (f"要確認：{why}、確からしさの低い置き方です" if why else
                             "要確認：置き場所の手がかりが弱い、確からしさの低い置き方です")
    chain = []
    nid = r["node_id"]
    while nid:
        n = conn.execute("SELECT * FROM plan_nodes WHERE id=?", (nid,)).fetchone()
        if n is None:
            break
        chain.append(node_out(n))
        nid = n["parent_id"]
    d["path_nodes"] = list(reversed(chain))
    d["groups"] = [{"group_id": g["id"], "kind": g["kind"], "name": g["user_name"] or g["auto_name"],
                    "status": g["status"], "role": g["role"], "evidence": loads(g["ev"])}
                   for g in conn.execute("""SELECT g.id, g.kind, g.user_name, g.auto_name, g.status, m.role,
                                                   m.evidence_json AS ev
                                            FROM group_members m JOIN groups g ON g.id=m.group_id
                                            WHERE m.file_id=? ORDER BY g.kind, g.id""", (file_id,))]
    rules = [x for x in store.rules_of(conn, plan_id) if x["kind"] == "move_file" and
             x["payload"].get("file_id") == file_id]
    d["user_moves"] = rules
    _attach_dup_reps(conn, [d])
    return d
