"""まとまりの API（設計 9.3・旧 13 章「まとまり」）と分析ジョブ。基盤の拡張点（docs/API.md 4 章）に登録する。

メソッド：group_summary / group_list / group_detail / group_edit / override_list / override_undo /
rules_get / rules_set / analysis_diff / analysis_runs / export_pred。ジョブ：analyze。
"""
from __future__ import annotations

import os
import re
import sqlite3
from typing import Any

from .. import defaults, inventory, logs, paths, platform_fs, retention
from ..api import _bool, _ensure_no_job, _int, _page, _str
from ..context import Context
from ..errors import ApiError
from ..export import pred_csv
from ..ledger import current_generation, dumps, get_meta, loads, ns_to_iso
from . import overrides, pipeline
from .common import STRENGTH_LABEL

KINDS = overrides.ALL_KINDS
KIND_LABEL = pipeline.KIND_LABEL
STATUS_LABEL = {"auto": "自動", "confirmed": "確定", "dismissed": "無効", "candidate": "候補（確認が要ります）"}
# 設計 4.1・旧 8.11：候補の採用・却下（confirm / dismiss の別名）
ACTION_ALIASES = {"adopt": "confirm", "reject": "dismiss"}
RULE_LIST_KEYS = ("identifier_exclude", "identifier_patterns", "generic_names", "term_stoplist")
RULE_KEYS = RULE_LIST_KEYS + ("thresholds", "fiscal_year_start_month", "folder_cap")
EXCERPT_CHARS = 200


# ------------------------------------------------------------------ 共通
def _kind(params: dict, required: bool = False) -> str | None:
    k = _str(params, "kind", required=required)
    if k is not None and k not in KINDS:
        raise ApiError("bad_params", f"kind は {' / '.join(KINDS)} のどれかで指定してください")
    return k


def _group_row(c: sqlite3.Connection, gid: int) -> sqlite3.Row:
    g = c.execute("SELECT * FROM groups WHERE id=?", (gid,)).fetchone()
    if g is None:
        raise ApiError("not_found", f"群 {gid} はありません。再分析で無くなった可能性があります")
    return g


def _strength(evd: Any) -> str | None:
    items = evd if isinstance(evd, list) else [evd]
    for it in items:
        if isinstance(it, dict) and it.get("strength") in STRENGTH_LABEL:
            return str(it["strength"])
    return None


def _strength_label(evd: Any, strength: str | None) -> str | None:
    """根拠に書いた強さの呼び方（「利用者が採用」）があればそれ、無ければ強さの呼び方。"""
    items = evd if isinstance(evd, list) else [evd]
    for it in items:
        if isinstance(it, dict) and it.get("strength") == strength and it.get("strength_label"):
            return str(it["strength_label"])
    return STRENGTH_LABEL.get(strength or "", None)


def _evidence_text(evd: Any) -> str:
    items = evd if isinstance(evd, list) else [evd]
    return " / ".join(str(it["text"]) for it in items if isinstance(it, dict) and it.get("text"))


def _rep_files(c: sqlite3.Connection, gid: int, limit: int = 3) -> list[dict]:
    rows = c.execute("""SELECT f.id, f.rel_path, f.name FROM group_members m JOIN files f ON f.id=m.file_id
                        WHERE m.group_id=? ORDER BY CASE m.role WHEN 'rep' THEN 0 ELSE 1 END, m.rowid LIMIT ?""",
                     (gid, limit)).fetchall()
    return [{"file_id": r["id"], "rel_path": r["rel_path"], "name": r["name"]} for r in rows]


def _group_brief(c: sqlite3.Connection, g: sqlite3.Row) -> dict:
    evd = loads(g["evidence_json"])
    strength = "certain" if g["kind"] == "dup" else _strength(evd)
    out = {"id": g["id"], "kind": g["kind"], "kind_label": KIND_LABEL.get(g["kind"], g["kind"]), "gkey": g["gkey"],
           "name": g["user_name"] or g["auto_name"] or g["gkey"], "auto_name": g["auto_name"],
           "user_name": g["user_name"], "status": g["status"] or "auto",
           "status_label": STATUS_LABEL.get(g["status"] or "auto", g["status"]),
           "layer": "candidate" if g["status"] == "candidate" else "group",
           "file_count": g["file_count"], "total_bytes": g["total_bytes"],
           "strength": strength, "strength_label": _strength_label(evd, strength),
           "evidence_text": _evidence_text(evd), "reps": _rep_files(c, g["id"])}
    if isinstance(evd, dict) and evd.get("extends") and g["status"] == "candidate":
        # 既存のまとまりに足す候補（採用するとそのまとまりに合流する）
        out["extends"] = {"gkey": evd["extends"], "name": evd.get("extends_name"), "added": evd.get("added")}
    if g["kind"] == "dup" and g["file_count"]:
        out["reclaimable_bytes"] = (g["total_bytes"] or 0) - (g["total_bytes"] or 0) // g["file_count"]
    return out


def _last_run(c: sqlite3.Connection) -> sqlite3.Row | None:
    return c.execute("SELECT * FROM analysis_runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()


# ------------------------------------------------------------------ 概要・一覧・詳細
def group_summary(ctx: Context, params: dict) -> dict:
    """種類別の群数・ファイル数と、未解析・未分類（画面の上部の帯とタブの見出しに使う）。"""
    ctx.require()
    c = ctx.conn
    s = inventory.summary(c)
    kinds = {}
    include_first = _bool(params, "include_first")
    for kind in KINDS:
        row = c.execute(
            """SELECT COUNT(*) AS n,
                      SUM(CASE WHEN status='confirmed' THEN 1 ELSE 0 END) AS confirmed,
                      SUM(CASE WHEN status='dismissed' THEN 1 ELSE 0 END) AS dismissed,
                      SUM(CASE WHEN status='candidate' THEN 1 ELSE 0 END) AS candidates
               FROM groups WHERE kind=?""", (kind,)).fetchone()
        files = s["groups"].get(kind, {}).get("files", 0)
        cfiles = c.execute("""SELECT COUNT(DISTINCT m.file_id) FROM group_members m JOIN groups g ON g.id=m.group_id
                              WHERE g.kind=? AND g.status='candidate'""", (kind,)).fetchone()[0]
        kinds[kind] = {"label": KIND_LABEL[kind],
                       "groups": (row["n"] or 0) - (row["dismissed"] or 0) - (row["candidates"] or 0),
                       "files": files, "confirmed": row["confirmed"] or 0, "dismissed": row["dismissed"] or 0,
                       "candidates": row["candidates"] or 0, "candidate_files": cfiles}
        if include_first:
            # 既定の一覧と同じ順。番号は詳細の先読み専用で、実際に表示する行は一覧で確かめる。
            first = c.execute("""SELECT id FROM groups WHERE kind=?
                                 AND COALESCE(status,'auto') NOT IN ('dismissed','candidate')
                                 ORDER BY file_count DESC, id LIMIT 1""", (kind,)).fetchone()
            kinds[kind]["first_id"] = first[0] if first else None
    last = _last_run(c)
    summary = loads(last["summary_json"], {}) if last else {}
    t = s["totals"]
    output = retention.summary(c)
    # 整理案の作成前。重複は代表 1 件、版は選択どおり。個人・開発資料や選択範囲は案の段階で反映する。
    eligible = c.execute("""SELECT COUNT(*) FROM current_files WHERE noise IS NULL
                            AND COALESCE(reason,'') NOT IN ('reparse_point','cloud_placeholder')""").fetchone()[0]
    extra = t["duplicate_file_count"] - t["duplicate_group_count"]
    return {
        **({"inventory": s} if _bool(params, "include_inventory") else {}),
        "kinds": kinds,
        "output": output,
        "output_estimate": max(0, eligible - extra - output["series"]["older_unique"]),
        "file_count": t["file_count"],
        "noise_count": t["noise_count"],
        "analyzable_count": t["file_count"] - t["noise_count"] - t["unanalyzed_count"],
        "unanalyzed": s["unanalyzed"],
        "unclassified_count": t["unclassified_count"],
        "term_only_count": t["term_only_count"],
        "analysis": {"run_id": last["id"] if last else None, "finished_at": last["finished_at"] if last else None,
                     "stale_reason": pipeline.stale_reason(c),
                     "unapplied_overrides": len((summary or {}).get("unapplied_overrides") or []),
                     "model": (summary or {}).get("model")},
    }


_GROUP_SORTS = {"file_count": "g.file_count", "name": "COALESCE(g.user_name, g.auto_name)", "id": "g.id",
                "total_bytes": "g.total_bytes", "status": "g.status"}


def group_list(ctx: Context, params: dict) -> dict:
    """filter：status（auto / confirmed / dismissed / candidate（候補。設計 4.1・旧 8.11）/ active（既定、無効と候補以外）/ any）,
    q（グループ名・構成員のパスの部分一致）,
    file_id（そのファイルを含む群）, min_files。sort：file_count（既定）/ name / total_bytes / id / status。"""
    ctx.require()
    c = ctx.conn
    raw = params.get("filter")
    flt: dict = raw if isinstance(raw, dict) else {}
    p = {**params, **flt}
    kind = _kind(p)
    offset, limit = _page(params)
    where: list[str] = []
    args: list[Any] = []
    if kind:
        where.append("g.kind=?")
        args.append(kind)
    status = _str(p, "status") or "active"
    if status == "active":
        where.append("COALESCE(g.status,'auto') NOT IN ('dismissed','candidate')")
    elif status != "any":
        if status not in STATUS_LABEL:
            raise ApiError("bad_params",
                           "status は auto / confirmed / dismissed / candidate / active / any のどれかです")
        where.append("COALESCE(g.status,'auto')=?")
        args.append(status)
    q = _str(p, "q")
    if q:
        where.append("""(instr(digger_fold(g.user_name),digger_fold(?)) OR instr(digger_fold(g.auto_name),digger_fold(?))
                     OR instr(digger_fold(g.gkey),digger_fold(?)) OR g.id IN (
                     SELECT m.group_id FROM group_members m JOIN files f ON f.id=m.file_id
                     WHERE instr(digger_fold(f.rel_path),digger_fold(?))))""")
        args += [q, q, q, q.replace("\\", "/")]
    if p.get("file_id") is not None:
        where.append("g.id IN (SELECT group_id FROM group_members WHERE file_id=?)")
        args.append(_int(p, "file_id"))
    if p.get("min_files") is not None:
        where.append("g.file_count>=?")
        args.append(_int(p, "min_files"))
    sort = _str(params, "sort") or "file_count"
    if sort not in _GROUP_SORTS:
        raise ApiError("bad_params", f"sort は {' / '.join(_GROUP_SORTS)} のどれかです")
    order = (_str(params, "order") or ("desc" if sort in ("file_count", "total_bytes") else "asc")).lower()
    if order not in ("asc", "desc"):
        raise ApiError("bad_params", "order は asc か desc です")
    w = ("WHERE " + " AND ".join(where)) if where else ""
    total = c.execute(f"SELECT COUNT(*) FROM groups g {w}", args).fetchone()[0]
    rows = c.execute(f"""SELECT g.*, d.mode, d.latest_path FROM groups g
                         LEFT JOIN group_decisions d ON d.kind=g.kind AND d.gkey=g.gkey
                         {w} ORDER BY {_GROUP_SORTS[sort]} {order}, g.id LIMIT ? OFFSET ?""",
                     args + [limit, offset]).fetchall()
    items = [_group_brief(c, g) for g in rows]
    for item, row in zip(items, rows):
        if row["mode"]:
            item["output_mode"] = row["mode"]
            if row["latest_path"]:
                item["latest_path"] = row["latest_path"]
    return {"total": total, "offset": offset, "limit": limit, "items": items}


def group_detail(ctx: Context, params: dict) -> dict:
    """群 1 件と構成員（ページ分割）。構成員ごとに根拠・役割・本文の冒頭（無ければ理由）を返す。"""
    ctx.require()
    c = ctx.conn
    gid = _int(params, "id", params.get("group_id"), required=True)
    assert gid is not None
    g = _group_row(c, gid)
    offset, limit = _page(params)
    total = c.execute("SELECT COUNT(*) FROM group_members WHERE group_id=?", (gid,)).fetchone()[0]
    rows = c.execute(
        """SELECT m.file_id, m.role, m.evidence_json, m.source, f.rel_path, f.name, f.ext, f.size, f.mtime_ns,
                  f.file_key, f.state, f.reason, f.noise, e.status AS xs, e.reason AS xr, e.warnings_json AS xw,
                  substr(e.text, 1, ?) AS excerpt
           FROM group_members m JOIN files f ON f.id=m.file_id LEFT JOIN extracts e ON e.file_id=f.id
           WHERE m.group_id=? ORDER BY m.rowid LIMIT ? OFFSET ?""", (EXCERPT_CHARS, gid, limit, offset)).fetchall()
    members = []
    for r in rows:
        evd = loads(r["evidence_json"])
        ur = None if r["noise"] else inventory.unanalyzed_reason(r["state"], r["reason"], r["xs"])
        members.append({
            "file_id": r["file_id"], "rel_path": r["rel_path"], "name": r["name"], "ext": r["ext"], "size": r["size"],
            "mtime": ns_to_iso(r["mtime_ns"]), "file_key": r["file_key"], "role": r["role"], "source": r["source"],
            "evidence": evd, "evidence_text": _evidence_text(evd), "strength": _strength(evd),
            "strength_label": _strength_label(evd, _strength(evd)),
            "extract_status": r["xs"], "warnings": loads(r["xw"], []) or [], "unanalyzed_reason": ur,
            "excerpt": r["excerpt"] if r["xs"] == "ok" else None,
            "excerpt_missing_reason": None if r["xs"] == "ok" else (r["xr"] or ur or "本文を抽出していません")})
    ovs = [o for o in overrides.listing(c, kind=g["kind"]) if
           o["gkey"] == g["gkey"] or (o["payload"] or {}).get("from") == g["gkey"]]
    out = _group_brief(c, g)
    if not offset:
        out["output"] = retention.detail(c, g["kind"], gid)
    out.update({"evidence": loads(g["evidence_json"]), "members": members, "member_total": total,
                "offset": offset, "limit": limit, "overrides": ovs,
                "allowed_actions": list(overrides.DUP_ACTIONS) if g["kind"] == "dup" else
                (["adopt", "reject"] + list(overrides.ACTIONS) if g["status"] == "candidate" else list(overrides.ACTIONS))})
    return out


def group_output_set(ctx: Context, params: dict) -> dict:
    """重複の保護または版の出力方針を保存する。選択しただけでは削除しない。"""
    ctx.require()
    _ensure_no_job(ctx)
    kind = _kind(params, required=True)
    token = _str(params, "token", required=True)
    mode = _str(params, "mode", required=True)
    assert kind and token and mode
    gid = _int(params, "group_id")
    if (gid is not None) == _bool(params, "all_groups", False):
        raise ApiError("bad_params", "組を一つ指定するか、全組を指定してください")
    c = ctx.conn
    with c:
        if kind == "series" and pipeline.stale_reason(c):
            raise ApiError("analysis_stale", "分析をやり直してから、残す版を選んでください")
        return retention.choose(c, kind, gid, mode, token)


# ------------------------------------------------------------------ 修正
def _file_key(c: sqlite3.Connection, fid: int) -> str:
    r = c.execute("SELECT file_key, seen_gen, noise FROM files WHERE id=?", (fid,)).fetchone()
    if r is None or r["seen_gen"] != current_generation(c):
        raise ApiError("not_found", f"ファイル {fid} は今の走査にありません")
    if r["noise"]:
        raise ApiError("bad_params", "一時ファイル・システム系のファイルは群に入れられません")
    return str(r["file_key"])


def _file_ids(params: dict) -> list[int]:
    v = params.get("file_ids")
    if v is None:
        fid = _int(params, "file_id", required=True)
        assert fid is not None
        return [fid]
    if not isinstance(v, list) or not v or not all(isinstance(x, int) and not isinstance(x, bool) for x in v):
        raise ApiError("bad_params", "file_ids は整数の配列で指定してください")
    if len(v) > 1000:
        raise ApiError("bad_params", "一度に指定できるファイルは 1000 件までです")
    return list(v)


def group_edit(ctx: Context, params: dict) -> dict:
    """action：exclude / include / merge / dismiss / confirm / rename（設計 4.5・旧 9.1）、adopt / reject（候補の採用・却下。設計 4.1・旧 8.11）。

    - exclude：group_id, file_id（または file_ids）
    - include：group_id（入れる先）, file_id（file_ids）, from_group_id（任意。元の群から外す）
    - merge：group_id（残す群）, other_group_id（まとめられる群）
    - dismiss / confirm：group_id
    - rename：group_id, name（空文字で利用者の名前を消す）
    修正を記録し、台帳だけで群を作り直す（分析はやり直さない）。"""
    ctx.require()
    c = ctx.conn
    action = _str(params, "action", required=True)
    if action in ACTION_ALIASES:
        action = ACTION_ALIASES[action]   # adopt（採用）＝confirm、reject（違う）＝dismiss
    if action not in overrides.ACTIONS:
        raise ApiError("bad_params", f"action は {' / '.join(overrides.ACTIONS + tuple(ACTION_ALIASES))} のどれかです")
    gid = _int(params, "group_id", params.get("id"), required=True)
    assert gid is not None
    g = _group_row(c, gid)
    kind, gkey = g["kind"], g["gkey"]
    if kind == "dup" and action not in overrides.DUP_ACTIONS:
        raise ApiError("bad_params", "完全重複は内容が一致するという事実なので、構成は変えられません（名前の変更と確定のみ）")
    if g["status"] == "dismissed" and action not in ("dismiss", "rename"):
        raise ApiError("bad_params", "無効にした群は変更できません。先に無効を取り消してください")
    ids: list[int] = []
    if action == "exclude":
        for fid in _file_ids(params):
            fk = _file_key(c, fid)
            if not c.execute("SELECT 1 FROM group_members WHERE group_id=? AND file_id=?", (gid, fid)).fetchone():
                raise ApiError("bad_params", f"ファイル {fid} はこの群に入っていません")
            ids.append(overrides.add(c, "exclude", kind, gkey, fk))
    elif action == "include":
        from_gid = _int(params, "from_group_id")
        src = _group_row(c, from_gid) if from_gid is not None else None
        if src is not None and src["kind"] == "dup":
            raise ApiError("bad_params", "完全重複の群からは外せません")
        for fid in _file_ids(params):
            fk = _file_key(c, fid)
            if src is not None:
                ids.append(overrides.add(c, "exclude", src["kind"], src["gkey"], fk, {"moved_to": gkey}))
            ids.append(overrides.add(c, "include", kind, gkey, fk,
                                     {"moved_from": src["gkey"] if src is not None else None}))
    elif action == "merge":
        oid = _int(params, "other_group_id", required=True)
        assert oid is not None
        other = _group_row(c, oid)
        if other["kind"] != kind or other["id"] == gid:
            raise ApiError("bad_params", "まとめられるのは同じ種類の別の群だけです")
        if other["status"] == "dismissed":
            raise ApiError("bad_params", "無効にした群はまとめられません")
        ids.append(overrides.add(c, "merge", kind, gkey, None, {"from": other["gkey"]}))
    elif action in ("dismiss", "confirm"):
        ids.append(overrides.add(c, action, kind, gkey, None, {"prev_status": g["status"] or "auto"}))
    else:
        name = params.get("name")
        if not isinstance(name, str) or len(name) > 200:
            raise ApiError("bad_params", "name は 200 文字以内の文字列で指定してください")
        ids.append(overrides.add(c, "rename", kind, gkey, None, {"name": name.strip(), "prev_name": g["user_name"]}))
    res = pipeline.reapply(c)
    c.commit()
    logs.get("analyze").info("修正：%s %s（群 %s、修正 %s）", action, kind, gid, ids)
    g2 = c.execute("SELECT * FROM groups WHERE kind=? AND gkey=?", (kind, gkey)).fetchone()
    mine = [u for u in res["unapplied"] if u["id"] in ids]
    return {"override_ids": ids, "unapplied": mine, "group": _group_brief(c, g2) if g2 else None}


def group_create(ctx: Context, params: dict) -> dict:
    """利用者が 2 件以上のファイルで新しいまとまりを作る（F8）。
    - kind：series（版違い）/ case（同じ案件）/ template（同じ様式）
    - file_ids：2〜1000 件。name：任意（200 文字以内）
    - overlap：move（同じ種類のほかのまとまりから外す。series・template の既定）/ keep（そのまま。case の既定。
      1 つのファイルは複数の案件に入ってよい）
    修正の記録（action=create）として残すので、分析をやり直しても作り直される。取り消しは override_undo。
    戻り値：override_ids（1 件）、group（作ったまとまり）、unapplied。"""
    ctx.require()
    c = ctx.conn
    kind = _str(params, "kind", required=True)
    if kind not in overrides.CREATE_KINDS:
        raise ApiError("bad_params", f"kind は {' / '.join(overrides.CREATE_KINDS)} のどれかです")
    fids = list(dict.fromkeys(_file_ids(params)))
    if len(fids) < 2:
        raise ApiError("bad_params", "まとまりには 2 件以上のファイルを指定してください")
    keys = [_file_key(c, fid) for fid in fids]
    name = params.get("name")
    if name is not None and (not isinstance(name, str) or len(name) > 200):
        raise ApiError("bad_params", "name は 200 文字以内の文字列で指定してください")
    overlap = params.get("overlap") or ("keep" if kind == "case" else "move")
    if overlap not in ("move", "keep"):
        raise ApiError("bad_params", "overlap は move / keep のどちらかです")
    import uuid
    gkey = "user:" + uuid.uuid4().hex[:12]
    oid = overrides.add(c, overrides.CREATE, kind, gkey, None,
                        {"file_keys": keys, "name": (name or "").strip(), "overlap": overlap})
    res = pipeline.reapply(c)
    c.commit()
    logs.get("analyze").info("修正：まとまりを作る %s（%s 件、修正 %s）", kind, len(fids), oid)
    g2 = c.execute("SELECT * FROM groups WHERE kind=? AND gkey=?", (kind, gkey)).fetchone()
    return {"override_ids": [oid], "unapplied": [u for u in res["unapplied"] if u["id"] == oid],
            "group": _group_brief(c, g2) if g2 else None}


def override_list(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    items = overrides.listing(c, include_inactive=not _bool(params, "active_only"))
    last = _last_run(c)
    unapplied = {u["id"]: u["reason"] for u in (loads(last["summary_json"], {}) or {}).get("unapplied_overrides", [])
                 } if last else {}
    for it in items:
        it["unapplied_reason"] = unapplied.get(it["id"]) if it["active"] else None
    offset, limit = _page(params)
    return {"total": len(items), "offset": offset, "limit": limit, "items": items[offset:offset + limit],
            "unapplied_count": sum(1 for it in items if it["unapplied_reason"])}


def override_undo(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    oid = _int(params, "id", required=True)
    assert oid is not None
    row = c.execute("SELECT active FROM overrides WHERE id=?", (oid,)).fetchone()
    if row is None:
        raise ApiError("not_found", f"修正 {oid} はありません")
    if not row["active"]:
        raise ApiError("bad_params", "この修正は既に取り消されています")
    overrides.undo(c, oid)
    res = pipeline.reapply(c)
    c.commit()
    logs.get("analyze").info("修正を取り消し：%s", oid)
    return {"undone": oid, "unapplied": res["unapplied"]}


# ------------------------------------------------------------------ ルール
def _rules(c: sqlite3.Connection) -> dict:
    return {k: loads(v) for k, v in c.execute("SELECT key, value_json FROM rules")}


def rules_get(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    eff = defaults.effective(c)
    return {"rules": _rules(c), "defaults": dict(defaults.DEFAULTS),
            "effective": {k: v for k, v in eff.items() if not k.startswith("_")},
            "ignored": eff.get("_ignored", []), "retired": eff.get("_retired", []), "stale_reason": pipeline.stale_reason(c)}


def _validate_rule(key: str, value: Any) -> Any:
    if key in RULE_LIST_KEYS:
        if not isinstance(value, list) or not all(isinstance(x, str) and 0 < len(x) <= 200 for x in value):
            raise ApiError("bad_params", f"{key} は文字列（1〜200 文字）の配列で指定してください")
        if len(value) > 2000:
            raise ApiError("bad_params", f"{key} は 2000 件までです")
        if key == "identifier_patterns":
            for x in value:
                try:
                    re.compile(x)
                except re.error as exc:
                    raise ApiError("bad_params", f"正規表現として読めません：{x}（{exc}）")
        return value
    if key == "thresholds":
        if not isinstance(value, dict):
            raise ApiError("bad_params", "thresholds はオブジェクトで指定してください")
        merged = defaults.merge(value)
        if merged["_ignored"]:
            raise ApiError("bad_params", f"thresholds に使えない値があります：{', '.join(merged['_ignored'])}")
        return value
    if key == "fiscal_year_start_month":
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 12:
            raise ApiError("bad_params", "fiscal_year_start_month は 1〜12 の整数です")
        return value
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 100000:
        raise ApiError("bad_params", "folder_cap は 1 以上の整数です")
    return value


def rules_set(ctx: Context, params: dict) -> dict:
    """rules：{キー: 値}。値に null を渡すとそのキーを消す（既定値に戻す）。反映には再分析（job analyze）が要る。"""
    ctx.require()
    c = ctx.conn
    rules = params.get("rules")
    if not isinstance(rules, dict) or not rules:
        raise ApiError("bad_params", "rules をオブジェクトで指定してください")
    unknown = [k for k in rules if k not in RULE_KEYS]
    if unknown:
        raise ApiError("bad_params", f"知らないルールです：{', '.join(unknown)}（使えるもの：{', '.join(RULE_KEYS)}）")
    checked = {k: (None if v is None else _validate_rule(k, v)) for k, v in rules.items()}
    for k, v in checked.items():
        if v is None:
            c.execute("DELETE FROM rules WHERE key=?", (k,))
        else:
            c.execute("INSERT INTO rules(key, value_json) VALUES(?, ?) "
                      "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json", (k, dumps(v)))
    c.commit()
    logs.get("analyze").info("ルールを変更：%s", sorted(checked))
    out = rules_get(ctx, {})
    out["needs_reanalysis"] = out["stale_reason"] is not None
    return out


# ------------------------------------------------------------------ 再分析の差分
def analysis_runs(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    offset, limit = _page(params)
    total = c.execute("SELECT COUNT(*) FROM analysis_runs").fetchone()[0]
    items = []
    for r in c.execute("SELECT * FROM analysis_runs ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset)):
        s = loads(r["summary_json"], {}) or {}
        items.append({"id": r["id"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                      "rule_hash": r["rule_hash"], "groups": s.get("groups"),
                      "unclassified_count": s.get("unclassified_count"), "unanalyzed": s.get("unanalyzed"),
                      "changed": (loads(r["diff_json"], {}) or {}).get("changed")})
    return {"total": total, "offset": offset, "limit": limit, "items": items}


def analysis_diff(ctx: Context, params: dict) -> dict:
    """run_id（省略で最後の分析）の要約と、前回との差（種類ごとの件数と例）。"""
    ctx.require()
    c = ctx.conn
    rid = _int(params, "run_id")
    r = (c.execute("SELECT * FROM analysis_runs WHERE id=?", (rid,)).fetchone() if rid is not None
         else _last_run(c))
    if r is None:
        if rid is not None:
            raise ApiError("not_found", f"分析 {rid} はありません")
        return {"run_id": None, "summary": None, "diff": None}
    return {"run_id": r["id"], "started_at": r["started_at"], "finished_at": r["finished_at"],
            "summary": loads(r["summary_json"]), "diff": loads(r["diff_json"])}


# ------------------------------------------------------------------ 出力
def export_pred(ctx: Context, params: dict) -> dict:
    """評価用の予測 CSV（設計 9.2・旧 12 章）。path を省くと DIGGER_HOME/exports/<調査ID>_pred.csv。対象フォルダの中は不可。"""
    ctx.require()
    path = _str(params, "path")
    if not path:
        d = paths.digger_home() / "exports"
        d.mkdir(parents=True, exist_ok=True)
        path = str(d / f"{ctx.session_id}_pred.csv")
    path = os.path.abspath(os.path.expanduser(path))
    if platform_fs.is_inside(ctx.root, path):
        raise ApiError("bad_params", "出力先を対象フォルダの中にはできません。別の場所を指定してください")
    if os.path.isdir(path):
        raise ApiError("bad_params", "出力先にはファイル名まで指定してください")
    try:
        return pred_csv.write(ctx.conn, path)
    except OSError as exc:
        raise ApiError("write_failed", f"書き出せませんでした（{exc.strerror or exc}）。"
                       "出力先のフォルダと空き容量を確かめてください")


# ------------------------------------------------------------------ ジョブ・状態
def _job_analyze(ctx: Context, params: dict, progress: Any) -> dict:
    c = ctx.conn
    if get_meta(c, "scan_completed") != "1":
        raise ApiError("bad_params", "走査が終わっていません。走査を完了してから分析してください")
    # 分析は 1 つの取引で確定する（結果の表と、途中で書く候補などの meta を、成功したときにまとめて確定する）。
    # 中止・例外のときは書きかけを明示的に取り消す（新しい候補と古い分析結果が混ざらない）。CLI のようにジョブの
    # 管理を通らずに動かしたときも同じ
    try:
        return pipeline.run(c, progress, params)
    except BaseException:
        c.rollback()
        raise


def _session_state(ctx: Context) -> dict:
    c = ctx.conn
    last = _last_run(c)
    s = loads(last["summary_json"], {}) if last else {}
    return {"analyzed": last is not None, "last_run_id": last["id"] if last else None,
            "finished_at": last["finished_at"] if last else None, "stale_reason": pipeline.stale_reason(c),
            "unapplied_overrides": len((s or {}).get("unapplied_overrides") or [])}


METHODS = {
    "group_summary": group_summary, "group_list": group_list, "group_detail": group_detail,
    "group_output_set": group_output_set,
    "group_edit": group_edit, "group_create": group_create, "override_list": override_list, "override_undo": override_undo,
    "rules_get": rules_get, "rules_set": rules_set, "analysis_diff": analysis_diff,
    "analysis_runs": analysis_runs, "export_pred": export_pred,
}
JOBS = {"analyze": _job_analyze}
SESSION_STATE = _session_state
