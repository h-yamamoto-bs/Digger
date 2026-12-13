"""階層ごとの確認と承認（設計 6.2、12-07 合意）。

- 上の階層から順に確認する。ある階層を一括承認できるのは、それより上の階層に pending が無いとき。
- 拒否は理由を選び、理由ごとに修正ルールを作る（store.REASONS）。拒否しただけでは配置は変えない。
  「修正を反映して再提案」（reproposal）で作り直す。
- 確認の省略（設計 6.2）：ある階層までがすべて approved / skipped で、その階層の全フォルダの配下件数が上限以下、
  かつその階層までに「まとめすぎ」（force_split）の拒否が無いとき、以降の階層を skipped にできる。
"""
from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

from ..errors import ApiError
from ..ledger import dumps, loads, utc_now
from . import compose, facets, names, propose, store
from .facets import AXES, AXIS_LABELS, NONE


def _node(conn: sqlite3.Connection, node_id: int | None) -> sqlite3.Row:
    if node_id is None:
        raise ApiError("bad_params", "node_id を指定してください")
    r = conn.execute("SELECT * FROM plan_nodes WHERE id=?", (node_id,)).fetchone()
    if r is None:
        raise ApiError("not_found", f"フォルダ {node_id} はありません。整理案が作り直された可能性があります")
    return r


def _key(r: sqlite3.Row) -> propose.Key:
    return propose.key_from((loads(r["basis_json"], {}) or {}).get("key"))


def _max_level(conn: sqlite3.Connection, plan_id: int) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(level),0) FROM plan_nodes WHERE plan_id=?", (plan_id,)).fetchone()[0])


def _force_split_keys(conn: sqlite3.Connection, plan_id: int) -> set[str]:
    return {propose.key_str(propose.key_from(r["payload"].get("key")))
            for r in store.rules_of(conn, plan_id) if r["kind"] == "force_split" and r["payload"].get("key")}


def level_state(conn: sqlite3.Connection, plan_id: int, level: int, cap: int) -> dict[str, Any]:
    rows = conn.execute("SELECT status, COUNT(*) AS n, MAX(desc_files) AS mx FROM plan_nodes "
                        "WHERE plan_id=? AND level=? GROUP BY status", (plan_id, level)).fetchall()
    counts = {r["status"]: r["n"] for r in rows}
    mx = max([r["mx"] or 0 for r in rows], default=0)
    up = conn.execute("SELECT MIN(level), COUNT(*) FROM plan_nodes WHERE plan_id=? AND level<? AND status='pending'",
                      (plan_id, level)).fetchone()
    upper_pending, blocked_by = int(up[1] or 0), (int(up[0]) if up[1] else None)
    upto_open = conn.execute("SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND level<=? "
                             "AND status IN ('pending','rejected')", (plan_id, level)).fetchone()[0]
    fs = _force_split_keys(conn, plan_id)
    forced = 0
    if fs:
        for r in conn.execute("SELECT basis_json FROM plan_nodes WHERE plan_id=? AND level<=?", (plan_id, level)):
            if (loads(r["basis_json"], {}) or {}).get("key") in fs:
                forced += 1
    deepest = _max_level(conn, plan_id)
    # 1 フォルダの目安（cap）を超えるか：じかに並ぶ数で見る（N4）。下の段を省略できるか：下のフォルダの分も
    # 含めて多いフォルダがあれば、下の段も見る
    over = conn.execute("SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND level=? AND direct_files>?",
                        (plan_id, level, cap)).fetchone()[0]
    big = conn.execute("SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND level=? AND desc_files>?",
                       (plan_id, level, cap)).fetchone()[0]
    deeper_open = conn.execute("SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND level>? AND status='pending'",
                               (plan_id, level)).fetchone()[0]
    why = None
    if level >= deepest:
        why = "これより下の段はありません"
    elif upto_open:
        why = "この段までに、まだ見ていないフォルダか、直す予定のフォルダが残っています"
    elif big:
        why = (f"中のファイル（下のフォルダの分も含む）が {cap} 件を超えるフォルダが {big} 個あるので、"
               "下の段も見てください")
    elif forced:
        why = "「まとめすぎ（もっと分けたい）」と直す予定のフォルダがあるので、下の段も見てください"
    elif not deeper_open:
        why = "これより下の段に、まだ見ていないフォルダがありません"
    return {"level": level, "counts": {s: counts.get(s, 0) for s in ("pending", "approved", "rejected", "skipped")},
            "total": sum(counts.values()), "max_desc_files": mx, "over_cap": over, "big_folders": big, "cap": cap,
            "can_approve": upper_pending == 0 and counts.get("pending", 0) > 0,
            # 下の階層を先に承認しない理由（F24）：上の階層で拒否すると作り直しで下のフォルダが変わり、
            # 先に承認したものが確認し直しになるため。どの階層を先に見ればよいかを返す
            "approve_blocked_reason": (f"上から {blocked_by} 段目に、まだ見ていないフォルダが {upper_pending} 個あります。"
                                       "上の段を直すと、この段のフォルダが作り直されて見直しになるため、上の段から"
                                       "順に承認してください" if upper_pending else None),
            "approve_blocked_by_level": blocked_by,
            "can_skip_rest": why is None, "skip_blocked_reason": why}


def reject(conn: sqlite3.Connection, node_id: int, reason: str, payload: dict) -> dict[str, Any]:
    n = _node(conn, node_id)
    pid = int(n["plan_id"])
    store.require_editable(conn, pid)
    if reason not in store.REASONS:
        raise ApiError("bad_params", f"拒否の理由が正しくありません：{reason}（{', '.join(store.REASONS)}）")
    if n["status"] == "rejected":
        unreject(conn, node_id)
        n = _node(conn, node_id)
    payload = payload or {}
    if not isinstance(payload, dict):
        raise ApiError("bad_params", "payload はオブジェクトで指定してください")
    k = _key(n)
    parent = [list(p) for p in k[:-1]]
    axis, value = n["axis"], n["value"]
    rule_ids: list[int] = []
    info: dict[str, Any] = {"reason": reason, "label": store.REASONS[reason][0], "at": utc_now()}
    if reason == "unclear_name":
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ApiError("bad_params", "新しい名前を入力してください")
        rule_ids.append(store.add_rule(conn, pid, "rename_node", {"axis": axis, "value": value, "name": name.strip(),
                                                                   "node_key": propose.key_str(k)}))
        info["name"] = name.strip()
    elif reason == "too_fine":
        if value == facets.OTHER:
            raise ApiError("bad_params", "「その他」のフォルダはこれ以上まとめられません")
        rule_ids.append(store.add_rule(conn, pid, "collapse_value", {"parent": parent, "axis": axis, "value": value}))
    elif reason == "same_as_other":
        t = _node(conn, payload.get("target_node_id"))
        if int(t["plan_id"]) != pid or int(t["level"]) != int(n["level"]) or int(t["id"]) == int(n["id"]):
            raise ApiError("bad_params", "相手には同じ整理案・同じ階層の別のフォルダを選んでください")
        rule_ids.append(store.add_rule(conn, pid, "merge_values", {"parent": parent, "axis": axis, "value": value,
                                                                    "into": t["value"], "into_axis": t["axis"],
                                                                    "target_key": [list(x) for x in _key(t)],
                                                                    "target_node_id": t["id"]}))
        info["target"] = {"node_id": t["id"], "rel_path": t["rel_path"]}
    elif reason == "too_coarse":
        rule_ids.append(store.add_rule(conn, pid, "force_split", {"key": [list(p) for p in k]}))
    elif reason == "wrong_files":
        moves = payload.get("moves") or []
        excludes = payload.get("excludes") or []
        if not isinstance(moves, list) or not isinstance(excludes, list) or not (moves or excludes):
            raise ApiError("bad_params", "移すファイル（moves）か群から外すファイル（excludes）を 1 件以上指定してください")
        for m in moves:
            if not isinstance(m, dict):
                raise ApiError("bad_params", "moves の要素は {file_id, node_id} で指定してください")
            rule_ids.append(_move_rule(conn, pid, m.get("file_id"), m.get("node_id")))
        for e in excludes:
            if not isinstance(e, dict):
                raise ApiError("bad_params", "excludes の要素は {file_id, group_id} で指定してください")
            rule_ids.append(_exclude_member(conn, pid, e.get("file_id"), e.get("group_id")))
        info["moves"] = len(moves)
        info["excludes"] = len(excludes)
    else:
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError("bad_params", "理由を入力してください")
        rule_ids.append(store.add_rule(conn, pid, "note", {"key": [list(p) for p in k], "text": text.strip()}))
        info["text"] = text.strip()
    info["rule_ids"] = rule_ids
    b = loads(n["basis_json"], {}) or {}
    b["reject"] = info
    conn.execute("UPDATE plan_nodes SET status='rejected', reject_reason=?, basis_json=? WHERE id=?",
                 (reason, dumps(b), node_id))
    store.refresh_status(conn, pid)
    return {"node_id": node_id, "status": "rejected", "reason": reason, "rule_ids": rule_ids}


def unreject(conn: sqlite3.Connection, node_id: int) -> dict[str, Any]:
    """拒否を取り下げる（作った修正ルールも消す。第 1 段階の修正 exclude は無効にする）。"""
    n = _node(conn, node_id)
    pid = int(n["plan_id"])
    store.require_editable(conn, pid)
    if n["status"] != "rejected":
        raise ApiError("bad_params", "このフォルダは拒否されていません")
    b = loads(n["basis_json"], {}) or {}
    info = b.pop("reject", {}) or {}
    for rid in info.get("rule_ids") or []:
        r = conn.execute("SELECT * FROM plan_rules WHERE id=? AND plan_id=?", (rid, pid)).fetchone()
        if r is None:
            continue
        if r["kind"] == "exclude":
            oid = (loads(r["payload_json"], {}) or {}).get("override_id")
            if oid:
                conn.execute("UPDATE overrides SET active=0 WHERE id=?", (oid,))
        conn.execute("DELETE FROM plan_rules WHERE id=?", (rid,))
    conn.execute("UPDATE plan_nodes SET status='pending', reject_reason=NULL, basis_json=? WHERE id=?",
                 (dumps(b), node_id))
    store.refresh_status(conn, pid)
    return {"node_id": node_id, "status": "pending"}


def _move_rule(conn: sqlite3.Connection, plan_id: int, file_id: Any, node_id: Any) -> int:
    if not isinstance(file_id, int) or not isinstance(node_id, int):
        raise ApiError("bad_params", "file_id と node_id を整数で指定してください")
    t = _node(conn, node_id)
    if int(t["plan_id"]) != plan_id:
        raise ApiError("bad_params", "移し先のフォルダが別の整理案のものです")
    it = conn.execute("SELECT i.action, f.file_key, f.rel_path FROM plan_items i JOIN files f ON f.id=i.file_id "
                      "WHERE i.plan_id=? AND i.file_id=?", (plan_id, file_id)).fetchone()
    if it is None:
        raise ApiError("not_found", f"ファイル {file_id} はこの整理案にありません")
    if it["action"] == "leave":
        raise ApiError("bad_params", "このファイルは整理案に入れない種類のため移せません")
    p = store.get_plan(conn, plan_id)
    if not compose.is_style(loads(p["levels_json"], [])):
        # 同じ軸で割る案では、ファイルは最も深い階層にだけ置く。フォルダごとに組み立てる案はどの階層にも置ける
        deepest = _max_level(conn, plan_id)
        if int(t["level"]) != deepest:
            raise ApiError("bad_params", "ファイルは最も深い階層のフォルダへ移してください")
    return store.add_rule(conn, plan_id, "move_file", {"file_key": it["file_key"], "file_id": file_id,
                                                       "rel_path": it["rel_path"], "target": _key(t),
                                                       "target_path": t["rel_path"]})


def _exclude_member(conn: sqlite3.Connection, plan_id: int, file_id: Any, group_id: Any) -> int:
    """第 1 段階の修正「このファイルを群から外す」を記録する（overrides.exclude、設計 5 章）。"""
    if not isinstance(file_id, int) or not isinstance(group_id, int):
        raise ApiError("bad_params", "file_id と group_id を整数で指定してください")
    g = conn.execute("SELECT kind, gkey FROM groups WHERE id=?", (group_id,)).fetchone()
    f = conn.execute("SELECT file_key FROM files WHERE id=?", (file_id,)).fetchone()
    if g is None or f is None:
        raise ApiError("not_found", "まとまりかファイルが見つかりません")
    if g["kind"] == "dup":
        raise ApiError("bad_params", "中身が完全に同じファイルのまとまりからは外せません（中身が同じという事実のため）")
    cur = conn.execute("INSERT INTO overrides(action, kind, gkey, file_key, payload_json, created_at, active) "
                       "VALUES('exclude',?,?,?,?,?,1)",
                       (g["kind"], g["gkey"], f["file_key"], dumps({"by": "plan", "plan_id": plan_id}), utc_now()))
    return store.add_rule(conn, plan_id, "exclude", {"override_id": cur.lastrowid, "file_id": file_id,
                                                     "group_id": group_id, "kind": g["kind"], "gkey": g["gkey"]})


def approve_level(conn: sqlite3.Connection, plan_id: int, level: int) -> dict[str, Any]:
    store.require_editable(conn, plan_id)
    st = level_state(conn, plan_id, level, int(store.settings(conn)["folder_cap"]))
    if st["total"] == 0:
        raise ApiError("not_found", f"上から {level} 段目にフォルダがありません")
    if st["approve_blocked_reason"]:
        raise ApiError("level_order", f"上から {level} 段目はまだ承認できません。{st['approve_blocked_reason']}")
    cur = conn.execute("UPDATE plan_nodes SET status='approved' WHERE plan_id=? AND level=? AND status='pending'",
                       (plan_id, level))
    n = cur.rowcount
    # 承認したら「変わった」の印を外す
    for r in conn.execute("SELECT id, basis_json FROM plan_nodes WHERE plan_id=? AND level=? AND status='approved'",
                          (plan_id, level)).fetchall():
        b = loads(r["basis_json"], {}) or {}
        if "changed" in b:
            b.pop("changed")
            conn.execute("UPDATE plan_nodes SET basis_json=? WHERE id=?", (dumps(b), r["id"]))
    status = store.refresh_status(conn, plan_id)
    return {"plan_id": plan_id, "level": level, "approved": n, "rejected_left": st["counts"]["rejected"],
            "plan_status": status,
            "next": level_state(conn, plan_id, level, int(store.settings(conn)["folder_cap"]))}


def skip_rest(conn: sqlite3.Connection, plan_id: int, level: int) -> dict[str, Any]:
    store.require_editable(conn, plan_id)
    st = level_state(conn, plan_id, level, int(store.settings(conn)["folder_cap"]))
    if not st["can_skip_rest"]:
        raise ApiError("cannot_skip", f"これより下の段の確認は省略できません。{st['skip_blocked_reason']}")
    rej = conn.execute("SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND level>? AND status='rejected'",
                       (plan_id, level)).fetchone()[0]
    if rej:
        raise ApiError("cannot_skip", "これより下の段に、直す予定のフォルダがあります。直したとおりに作り直してから省略してください")
    cur = conn.execute("UPDATE plan_nodes SET status='skipped' WHERE plan_id=? AND level>? AND status='pending'",
                       (plan_id, level))
    p = store.get_plan(conn, plan_id)
    opts = loads(p["options_json"], {}) or {}
    opts.setdefault("skips", []).append({"after_level": level, "nodes": cur.rowcount, "at": utc_now(),
                                         "cap": st["cap"]})
    conn.execute("UPDATE plans SET options_json=? WHERE id=?", (dumps(opts), plan_id))
    status = store.refresh_status(conn, plan_id)
    return {"plan_id": plan_id, "level": level, "skipped": cur.rowcount, "plan_status": status}


def _add_level_for_force_split(conn: sqlite3.Connection, plan_id: int, levels: list[str],
                               u: facets.Universe) -> tuple[list[str], list[str]]:
    """最も深い階層のフォルダが「まとめすぎ」で拒否されていたら、それを最もよく分ける軸を 1 段足す。"""
    notes: list[str] = []
    deepest = len(levels)
    targets: list[propose.Key] = []
    for r in store.rules_of(conn, plan_id):
        if r["kind"] == "force_split":
            k = propose.key_from(r["payload"].get("key"))
            if len(k) == deepest:
                targets.append(k)
    if not targets:
        return levels, notes
    from ..defaults import DEFAULTS
    if len(levels) >= int(DEFAULTS["plan_max_levels_user"]):
        notes.append("「まとめすぎ」の拒否がありますが、階層の数が上限のため足せません")
        return levels, notes
    lay = propose.build_layout(u, levels, store.rules_of(conn, plan_id))
    files: list[facets.FileRec] = []
    for k in targets:
        n = lay.nodes.get(k)
        if n:
            files.extend(u.files[i] for i in n.files)
    best: tuple | None = None
    for a in AXES:
        if a in propose.MANUAL_ONLY_AXES or propose.redundant(a, levels):
            continue
        vals = {f.values.get(a, NONE) for f in files}
        if len(vals) < 2:
            continue
        cand = (-len(vals) if len(vals) <= 30 else len(vals), AXES.index(a), a)
        if best is None or cand < best:
            best = cand
    if best is None:
        notes.append("「まとめすぎ」の拒否がありますが、これ以上分けられる分け方がありません")
        return levels, notes
    notes.append(f"「まとめすぎ」の拒否を受けて、第 {deepest + 1} 階層に『{AXIS_LABELS[best[2]]}』を足しました")
    return levels + [best[2]], notes


def reproposal(conn: sqlite3.Connection, plan_id: int) -> dict[str, Any]:
    """修正ルールを反映して作り直す（設計 6.2）。"""
    p = store.require_editable(conn, plan_id)
    u = facets.load(conn, store.settings(conn))
    levels = loads(p["levels_json"], [])
    if compose.is_style(levels):
        notes: list[str] = []      # 「まとめすぎ」はそのフォルダだけを割る（compose が force_split を読む）
    else:
        levels, notes = _add_level_for_force_split(conn, plan_id, levels, u)
    before = dict(conn.execute("SELECT status, COUNT(*) FROM plan_nodes WHERE plan_id=? GROUP BY status",
                               (plan_id,)).fetchall())
    res = store.rebuild(conn, plan_id, levels, u)
    if notes:
        opts = loads(store.get_plan(conn, plan_id)["options_json"], {}) or {}
        opts["notes"] = (opts.get("notes") or []) + notes
        conn.execute("UPDATE plans SET options_json=? WHERE id=?", (dumps(opts), plan_id))
    after = dict(conn.execute("SELECT status, COUNT(*) FROM plan_nodes WHERE plan_id=? GROUP BY status",
                              (plan_id,)).fetchall())
    changed = conn.execute("SELECT COUNT(*) FROM plan_nodes WHERE plan_id=? AND json_extract(basis_json,'$.changed') "
                           "IS NOT NULL", (plan_id,)).fetchone()[0]
    return {"plan_id": plan_id, "levels": levels, "notes": notes, "before": before, "after": after,
            "changed_nodes": changed, **res}


def delete_rule(conn: sqlite3.Connection, plan_id: int, rule_id: int, check: Callable[[], None] | None = None) -> dict[str, Any]:
    """直したことの記録（plan_rules）を 1 件消して作り直す（F14）。拒否から作った記録なら、その拒否も取り下げる
    （同じ拒否から作ったほかの記録も消える）。フォルダの除外（exclude）は無効にする。"""
    store.require_editable(conn, plan_id)
    r = conn.execute("SELECT * FROM plan_rules WHERE id=? AND plan_id=?", (rule_id, plan_id)).fetchone()
    if r is None:
        raise ApiError("not_found", "直したことの記録が見つかりません。すでに消えたか、別の整理案のものです")
    for n in conn.execute("SELECT id, basis_json FROM plan_nodes WHERE plan_id=? AND status='rejected'",
                          (plan_id,)).fetchall():
        info = (loads(n["basis_json"], {}) or {}).get("reject") or {}
        if rule_id in (info.get("rule_ids") or []):
            unreject(conn, int(n["id"]))
    r = conn.execute("SELECT * FROM plan_rules WHERE id=?", (rule_id,)).fetchone()
    if r is not None:
        if r["kind"] == "exclude":
            oid = (loads(r["payload_json"], {}) or {}).get("override_id")
            if oid:
                conn.execute("UPDATE overrides SET active=0 WHERE id=?", (oid,))
        conn.execute("DELETE FROM plan_rules WHERE id=?", (rule_id,))
    res = store.rebuild(conn, plan_id, check=check)
    return {"plan_id": plan_id, "deleted": rule_id, **res}


def move_file(conn: sqlite3.Connection, plan_id: int, file_id: int, node_id: int) -> dict[str, Any]:
    """個別の移動（source = user）。すぐに作り直す。"""
    store.require_editable(conn, plan_id)
    rid = _move_rule(conn, plan_id, file_id, node_id)
    res = store.rebuild(conn, plan_id)
    it = conn.execute("SELECT node_id, dest_name, source FROM plan_items WHERE plan_id=? AND file_id=?",
                      (plan_id, file_id)).fetchone()
    return {"rule_id": rid, "file_id": file_id, "node_id": it["node_id"], "dest_name": it["dest_name"],
            "source": it["source"], **res}


def move_branch(conn: sqlite3.Connection, plan_id: int, node_id: int, parent_id: int | None,
                version: str, check: Callable[[], None] | None = None) -> dict[str, Any]:
    """案の中で、見えていた配下の配置をまとめて指定し直す。原本は操作しない。
    以後の再調査で同名の枝に追加された別の資料を、利用者が確認済みとして扱わない。"""
    p = store.require_editable(conn, plan_id)
    if not version or p["updated_at"] != version:
        raise ApiError("plan_changed", "整理案が変更されました。フォルダを選び直してください")
    if not compose.is_style(loads(p["levels_json"], [])):
        raise ApiError("bad_params", "フォルダごとの配置変更は業務・案件・年度・部署の構成で使えます")
    included, _ = store.selected_nodes(conn, plan_id, [node_id])
    node = _node(conn, node_id)
    if parent_id in included or parent_id == node["parent_id"]:
        raise ApiError("bad_params", "今の親やこのフォルダの配下は選べません")
    parent = _node(conn, parent_id) if parent_id is not None else None
    if parent and (parent["plan_id"] != plan_id or parent["status"] == "rejected"):
        raise ApiError("bad_params", "同じ整理案で、修正待ちではないフォルダを選んでください")
    before = node["rel_path"]
    prefix = parent["rel_path"] + "/" if parent else ""
    start = prefix + node["name"]
    if conn.execute("SELECT 1 FROM plan_nodes WHERE plan_id=? AND digger_fold(rel_path)=digger_fold(?)",
                    (plan_id, start)).fetchone():
        raise ApiError("bad_params", "移し先に同じ名前のフォルダがあります。先に名前を変えてください")
    if check:
        check()
    selected = dumps(sorted(included))
    if conn.execute("SELECT 1 FROM plan_nodes WHERE id IN (SELECT value FROM json_each(?)) AND status='rejected'",
                    (selected,)).fetchone():
        raise ApiError("bad_params", "直す予定のフォルダがあります。先に修正を反映してください")
    dest = _key(parent) if parent else ()
    # 1 つの配置先につき道筋は 1 回だけ保存。署名としてファイル番号と安定キーの両方を照合する。
    groups: dict[str, list[tuple[int, str]]] = {}
    count = 0
    for row in conn.execute("""SELECT n.rel_path, f.id, f.file_key FROM plan_items i
            JOIN plan_nodes n ON n.id=i.node_id JOIN files f ON f.id=i.file_id WHERE i.plan_id=?
            AND i.action='place' AND i.node_id IN (SELECT value FROM json_each(?)) ORDER BY f.id""",
                            (plan_id, selected)):
        relative = node["name"] + row["rel_path"][len(before):]
        groups.setdefault(relative, []).append((row["id"], row["file_key"]))
        count += 1
    if not count or count != node["desc_files"]:
        raise ApiError("plan_changed", "配下のファイルを確認できません。整理案を見直してください")
    payload = {"rel_path": before, "target_path": start, "count": count,
               "placements": [(dest + tuple(("user", part) for part in path.split("/")), members)
                              for path, members in groups.items()]}
    rid = store.add_rule(conn, plan_id, "move_branch", payload)
    res = store.rebuild(conn, plan_id, check=check)
    # 同名の衝突や再構成で範囲がずれたときは、途中の案ごと取り消す。
    moved = conn.execute("SELECT id, desc_files FROM plan_nodes WHERE plan_id=? AND rel_path=?",
                         (plan_id, start)).fetchone()
    if not moved or moved["desc_files"] != count:
        raise ApiError("plan_changed", "移し先の名前か件数が変わりました。配置は変更していません")
    # 同数の入れ替わりや子フォルダの意図しない変更も検出する。
    expected: dict[int, str] = {}
    for relative, members in groups.items():
        target = prefix + relative
        expected.update((fid, target) for fid, _ in members)
    moved_nodes, _ = store.selected_nodes(conn, plan_id, [moved["id"]])
    for row in conn.execute("""SELECT i.file_id, n.rel_path FROM plan_items i
            JOIN plan_nodes n ON n.id=i.node_id WHERE i.plan_id=? AND i.action='place'
            AND i.node_id IN (SELECT value FROM json_each(?))""", (plan_id, dumps(sorted(moved_nodes)))):
        if expected.pop(row["file_id"], None) != row["rel_path"]:
            raise ApiError("plan_changed", "配下の配置が変わりました。変更を取り消しました")
    if expected:
        raise ApiError("plan_changed", "移し先に見つからないファイルがあります。変更を取り消しました")
    if check:
        check()
    return {"rule_id": rid, "node_id": moved["id"], "target_path": start, "moved": count, **res}


# 1 回にまとめて移せるファイルの数
MOVE_FILES_MAX = 1000


def move_files(conn: sqlite3.Connection, plan_id: int, file_ids: Any, node_id: Any = None,
               new_folder: Any = None, check: Callable[[], None] | None = None) -> dict[str, Any]:
    """何件かのファイルを、今あるフォルダ（node_id）か、新しく作るフォルダ（new_folder：{name, parent_node_id?}。
    parent_node_id が無ければいちばん上）へまとめて移す（N23）。作り直しは最後に 1 回。"""
    store.require_editable(conn, plan_id)
    if not isinstance(file_ids, list) or not file_ids or not all(isinstance(x, int) for x in file_ids):
        raise ApiError("bad_params", "file_ids をファイルの番号（整数）の配列で指定してください")
    if len(file_ids) > MOVE_FILES_MAX:
        raise ApiError("bad_params", f"一度に移せるのは {MOVE_FILES_MAX} 件までです")
    if (node_id is None) == (new_folder is None):
        raise ApiError("bad_params", "移し先は node_id（今あるフォルダ）か new_folder（新しく作るフォルダ）のどちらか 1 つで"
                                     "指定してください")
    if node_id is not None:
        if not isinstance(node_id, int):
            raise ApiError("bad_params", "node_id を整数で指定してください")
        t = _node(conn, node_id)
        if int(t["plan_id"]) != plan_id:
            raise ApiError("bad_params", "移し先のフォルダが別の整理案のものです")
        target: Any = _key(t)
        target_path = t["rel_path"]
    else:
        if not isinstance(new_folder, dict):
            raise ApiError("bad_params", "new_folder は {name, parent_node_id?} の形で指定してください")
        p = store.get_plan(conn, plan_id)
        if not compose.is_style(loads(p["levels_json"], [])):
            raise ApiError("bad_params", "新しいフォルダへ移せるのは、組み立て方（@work など）の整理案だけです")
        raw = new_folder.get("name")
        if not isinstance(raw, str) or not raw.strip():
            raise ApiError("bad_params", "新しいフォルダの名前を入力してください")
        fmax = int(store.settings(conn).get("folder_name_max_chars", 60))
        name = names.safe_folder_name(raw.strip(), fmax)
        if name == "_":
            raise ApiError("bad_params", "フォルダの名前に使える文字を入れてください")
        par = new_folder.get("parent_node_id")
        parent: list[Any] = []
        parent_path = ""
        if par is not None:
            if not isinstance(par, int):
                raise ApiError("bad_params", "parent_node_id を整数で指定してください")
            pn = _node(conn, par)
            if int(pn["plan_id"]) != plan_id:
                raise ApiError("bad_params", "親のフォルダが別の整理案のものです")
            parent, parent_path = list(_key(pn)), pn["rel_path"]
        target = list(parent) + [["user", name]]
        target_path = f"{parent_path}/{name}" if parent_path else name
    rows = {int(r["file_id"]): r for r in conn.execute(
        f"SELECT i.file_id, i.action, f.file_key, f.rel_path FROM plan_items i JOIN files f ON f.id=i.file_id "
        f"WHERE i.plan_id=? AND i.file_id IN ({','.join('?' * len(file_ids))})", (plan_id, *file_ids))}
    missing = [x for x in file_ids if x not in rows]
    if missing:
        raise ApiError("not_found", f"この整理案に無いファイルがあります：{', '.join(map(str, missing[:5]))}")
    left = [x for x in file_ids if rows[x]["action"] == "leave"]
    if left:
        raise ApiError("bad_params", f"整理案に入れない種類のファイルは移せません：{', '.join(map(str, left[:5]))}")
    if node_id is not None:
        p = store.get_plan(conn, plan_id)
        if not compose.is_style(loads(p["levels_json"], [])) and int(t["level"]) != _max_level(conn, plan_id):
            raise ApiError("bad_params", "ファイルは最も深い階層のフォルダへ移してください")
    rids = []
    for fid in dict.fromkeys(file_ids):
        r = rows[fid]
        rids.append(store.add_rule(conn, plan_id, "move_file", {"file_key": r["file_key"], "file_id": fid,
                                                               "rel_path": r["rel_path"], "target": target,
                                                               "target_path": target_path}))
    res = store.rebuild(conn, plan_id, check=check)
    dest = conn.execute("SELECT node_id FROM plan_items WHERE plan_id=? AND file_id=?",
                        (plan_id, file_ids[0])).fetchone()
    return {"rule_ids": rids, "moved": len(rids), "node_id": dest["node_id"] if dest else None,
            "target_path": target_path, **res}


def update_levels(conn: sqlite3.Connection, plan_id: int, levels: list[str]) -> dict[str, Any]:
    store.require_editable(conn, plan_id)
    levels = store.validate_levels(levels)
    return store.rebuild(conn, plan_id, levels)
