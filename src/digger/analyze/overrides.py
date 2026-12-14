"""利用者による修正（設計 4.5・旧 9.1）と、群の書き出し（自動の結果＋修正 → groups / group_members）。

- 修正は安定キー（file_key）と gkey で持つので、再分析・再走査の後も当て直せる。当てられなかった修正は消さずに
  「適用できなかった修正」として返す。
- 自動の結果は analysis_auto_groups / analysis_auto_members（分析の担当が足した表）に持つ。修正の追加・取り消しの
  たびに、そこから groups / group_members を作り直す（台帳だけ。分析をやり直さない）。
- dup 群の構成は事実なので変えない。dup に許す修正は rename と confirm だけ。
- 群をまとめる（merge）と、まとめられた側は status='dismissed' で残す（一覧と分類軸から外れる。記録のため）。
- 利用者が付けた名前（user_name）と状態（confirmed / dismissed）は修正の記録から作るので、自動の判定で上書き
  されない。修正を取り消せば元に戻る（groups の列を直接書き換えるのではなく、記録を当て直す）。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any, Collection, Iterable, Mapping

from ..ledger import current_generation, dumps, loads, utc_now
from .common import ev

ANALYSIS_KINDS = ("series", "case", "template", "term", "record")
ALL_KINDS = ("dup",) + ANALYSIS_KINDS
ACTIONS = ("exclude", "include", "merge", "dismiss", "confirm", "rename")
DUP_ACTIONS = ("rename", "confirm")
# 利用者が新しいまとまりを作る（F8）。group_edit ではなく group_create から記録する
CREATE = "create"
CREATE_KINDS = ("series", "case", "template", "record")
KIND_LABEL = {"series": "版違い", "case": "同じ案件", "template": "同じ様式", "record": "定期の記録"}
ACTION_LABEL = {"create": "まとまりを作る", "exclude": "群から外す", "include": "群へ入れる", "merge": "群をまとめる", "dismiss": "群を無効にする",
                "confirm": "群を確定する", "rename": "名前を変える"}

AUX_SCHEMA = """
CREATE TABLE IF NOT EXISTS analysis_auto_groups(
  kind TEXT, gkey TEXT, auto_name TEXT, evidence_json TEXT, ord INT,
  PRIMARY KEY(kind, gkey));
CREATE TABLE IF NOT EXISTS analysis_auto_members(
  kind TEXT, gkey TEXT, file_id INT, role TEXT, evidence_json TEXT, ord INT,
  PRIMARY KEY(kind, gkey, file_id));
CREATE INDEX IF NOT EXISTS ix_analysis_auto_members_file ON analysis_auto_members(file_id);
"""


def ensure_tables(conn: sqlite3.Connection) -> None:
    """分析の担当が足した表（schema.sql の外。CREATE IF NOT EXISTS なので古い台帳でもそのまま作れる）。
    status 列（auto／candidate。設計 4.1・旧 8.11）は後から足したので、無い台帳には足す。"""
    # executescript は書きかけの取引を確定してしまう（分析を 1 つの取引で確定・取り消すため。Codex レビュー 3 節）。
    # 1 文ずつ流す（CREATE ... IF NOT EXISTS なので何度流しても同じ）
    for stmt in AUX_SCHEMA.split(";"):
        if stmt.strip():
            conn.execute(stmt)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(analysis_auto_groups)")}
    if "status" not in cols:
        conn.execute("ALTER TABLE analysis_auto_groups ADD COLUMN status TEXT DEFAULT 'auto'")


@dataclass
class FinalGroup:
    kind: str
    gkey: str
    auto_name: str
    evidence: Any
    members: dict[int, tuple[str, Any, str, int]] = field(default_factory=dict)   # fid → (role, ev, source, ord)
    user_name: str | None = None
    status: str = "auto"


def _file_maps(conn: sqlite3.Connection) -> tuple[dict[str, int], dict[int, tuple[int, str]]]:
    gen = current_generation(conn)
    key_to_id: dict[str, int] = {}
    info: dict[int, tuple[int, str]] = {}
    for fid, fkey, size, rel in conn.execute(
            "SELECT id, file_key, size, rel_path FROM files WHERE seen_gen=? AND noise IS NULL", (gen,)):
        if fkey:
            key_to_id[fkey] = fid
        info[fid] = (size or 0, rel)
    return key_to_id, info


def materialize(conn: sqlite3.Connection, run_id: int | None = None) -> dict[str, Any]:
    """自動の結果に修正を当てて groups / group_members を書き直す。確定は呼んだ側。
    戻り値：{"unapplied": [...], "applied": n}"""
    ensure_tables(conn)
    key_to_id, finfo = _file_maps(conn)
    final: dict[tuple[str, str], FinalGroup] = {}
    for kind, gkey, name, evj, st in conn.execute(
            "SELECT kind, gkey, auto_name, evidence_json, status FROM analysis_auto_groups ORDER BY kind, ord"):
        final[(kind, gkey)] = FinalGroup(kind, gkey, name, loads(evj), status=st or "auto")
    for kind, gkey, fid, role, evj, ordv in conn.execute(
            "SELECT kind, gkey, file_id, role, evidence_json, ord FROM analysis_auto_members"):
        g = final.get((kind, gkey))
        if g is not None and fid in finfo:
            g.members[fid] = (role, loads(evj), "auto", ordv or 0)
    existing: dict[tuple[str, str], tuple[int, str | None, str | None]] = {}
    for gid, kind, gkey, uname, status in conn.execute(
            "SELECT id, kind, gkey, user_name, status FROM groups"):
        existing[(kind, gkey)] = (gid, uname, status)
    # 名前と状態は修正の記録だけから作る（取り消し・まとめの取り消しで自然に元へ戻るように）
    dup_state: dict[str, list[Any]] = {gk: [None, "auto"]
                                       for (kind, gk), (_gid, _u, _s) in existing.items() if kind == "dup"}

    unapplied: list[dict[str, Any]] = []
    applied = 0
    excluded: dict[tuple[str, str], set[int]] = {}
    for o in conn.execute("SELECT * FROM overrides WHERE active=1 ORDER BY id").fetchall():
        act, kind, gkey = o["action"], o["kind"], o["gkey"]
        payload = loads(o["payload_json"], {}) or {}

        def fail(reason: str) -> None:
            unapplied.append({"id": o["id"], "action": act, "action_label": ACTION_LABEL.get(act, act),
                              "kind": kind, "gkey": gkey, "file_key": o["file_key"], "reason": reason})

        if act == CREATE:
            if (kind, gkey) in final:
                fail("同じ鍵のまとまりが既にあります")
                continue
            fids = [key_to_id[k] for k in (payload.get("file_keys") or []) if k in key_to_id]
            if len(fids) < 2:
                fail("まとまりのファイルが今の走査に 2 件以上ありません")
                continue
            n = len(fids)
            lab = KIND_LABEL.get(kind, kind)
            name = str(payload.get("name") or "") or f"利用者が作った{lab}のまとまり"
            g = FinalGroup(kind, gkey, name, ev("user", "strong", f"利用者が作った{lab}のまとまり（{n} 件）",
                                                count=n, user_created=True), status="confirmed")
            if payload.get("overlap", "move") == "move":
                # 同じ種類のほかのまとまりからは外す（1 つのファイルが 2 つの版違い・様式に入らないように）
                for other in final.values():
                    if other.kind == kind and other.status != "dismissed":
                        for fid in fids:
                            other.members.pop(fid, None)
            for i, fid in enumerate(fids):
                g.members[fid] = ("member", ev("user", "strong", "利用者がこのまとまりに入れたファイル"), "user", i)
            final[(kind, gkey)] = g
            applied += 1
            continue
        if kind == "dup":
            st = dup_state.get(gkey)
            if st is None:
                fail("対象の群が今の結果にありません")
            elif act == "rename":
                st[0] = str(payload.get("name") or "") or None
                applied += 1
            elif act == "confirm":
                st[1] = "confirmed"
                applied += 1
            else:
                fail("完全重複の群の構成は変えられません")
            continue
        g = final.get((kind, gkey))
        if g is None:
            fail("対象の群が今の結果にありません")
            continue
        if act in ("exclude", "include"):
            fid = key_to_id.get(o["file_key"] or "")
            if fid is None:
                fail("対象のファイルが今の走査にありません")
                continue
            if act == "exclude":
                g.members.pop(fid, None)
                excluded.setdefault((kind, gkey), set()).add(fid)
            else:
                if fid not in g.members:
                    g.members[fid] = ("member", ev("user", "strong", "利用者がこの群に入れたファイル"), "user",
                                      10 ** 6 + o["id"])
            applied += 1
        elif act == "merge":
            src = final.get((kind, str(payload.get("from") or "")))
            if src is None or src is g:
                fail("まとめる相手の群が今の結果にありません")
                continue
            src_name = src.user_name or src.auto_name
            for fid, (_role, mev, _source, ordv) in src.members.items():
                if fid not in g.members:
                    note = ev("user", "strong", f"利用者がまとめた群「{src_name}」から")
                    g.members[fid] = ("member", [note, mev] if mev else note, "user", 10 ** 6 + ordv)
            src.status = "dismissed"
            src.evidence = {"type": "merged", "strength": "strong", "strength_label": "強い",
                            "text": f"利用者が「{g.user_name or g.auto_name}」にまとめました", "merged_into": gkey,
                            "original": src.evidence}
            applied += 1
        elif act == "dismiss":
            g.status = "dismissed"
            applied += 1
        elif act == "confirm":
            # 候補の「採用」も confirm（設計 4.1・旧 8.11）。既存のまとまりを広げる候補なら、そのまとまりに合流する（B4）
            ext = g.evidence.get("extends") if g.status == "candidate" and isinstance(g.evidence, dict) else None
            tgt = final.get((kind, str(ext))) if ext else None
            if tgt is not None and tgt is not g and tgt.status != "dismissed":
                # 足すのは候補の根拠の「add」（足す資料）だけ。無い古い結果は、候補の構成員のうち広げる群に無いもの
                # （核の資料を足し直さない・利用者が外した資料を戻さない。Codex 第 28 回 中 7）
                add_ids = g.evidence.get("add")
                adds = set(add_ids) if isinstance(add_ids, list) else None
                # 足せる資料だけ：別の確かな件の資料・広げる件から利用者が明示して外した資料は足さない
                # （整理案の facets.body_key_targets と同じ split_additions。Codex 第 29 回 中5）
                member_of = _sure_member_of(final, kind, g)
                cand_ids = [fid for fid in g.members if fid not in tgt.members and (adds is None or fid in adds)]
                ok = set(split_additions(cand_ids, tgt.gkey, member_of, excluded.get((kind, tgt.gkey), set()))["add"])
                for fid, (_role, mev, _source, ordv) in g.members.items():
                    if fid in ok:
                        note = ev("user", "strong", "利用者が候補を採用して入れたファイル")
                        note["strength_label"] = ADOPTED_LABEL
                        tgt.members[fid] = ("member", [note, mev] if mev else note, "user", 10 ** 6 + ordv)
                tgt.status = "confirmed"
                g.status = "dismissed"
                g.evidence = {"type": "adopted", "strength": "strong", "strength_label": ADOPTED_LABEL,
                              "text": f"利用者が採用し、まとまり「{tgt.user_name or tgt.auto_name}」に合流しました",
                              "merged_into": tgt.gkey, "original": g.evidence}
            elif g.status != "dismissed":
                if g.status == "candidate":
                    if ext:
                        # 元の件が無い・却下された広げる候補の独立した採用：合流と同じ split_additions で、別の確かな件の
                        # 資料と、元の件から利用者が明示して外した資料を除く（Codex 第 30 回 中5）
                        drop = split_additions(list(g.members), g.gkey, _sure_member_of(final, kind, g),
                                               excluded.get((kind, str(ext)), set()))
                        for fid in drop["other"] + drop["excluded"]:
                            g.members.pop(fid, None)
                    _mark_adopted(g)
                g.status = "confirmed"
            applied += 1
        elif act == "rename":
            g.user_name = str(payload.get("name") or "") or None
            applied += 1
        else:
            fail("知らない修正です")

    for g in final.values():
        _refresh_text(g)
        _note_excluded(g, excluded.get((g.kind, g.gkey), ()), finfo)
    _write(conn, final, existing, finfo, run_id)
    for gk, (uname, status) in dup_state.items():
        conn.execute("UPDATE groups SET user_name=?, status=? WHERE kind='dup' AND gkey=?", (uname, status, gk))
    return {"unapplied": unapplied, "applied": applied}


def _sure_member_of(final: dict, kind: str, skip: Any) -> dict[int, set[str]]:
    """資料 → その資料が入る確かな群（候補・却下を除く。skip の群も除く）の gkey。"""
    member_of: dict[int, set[str]] = {}
    for (k2, gk2), g2 in final.items():
        if k2 == kind and g2 is not skip and g2.status not in ("candidate", "dismissed"):
            for x in g2.members:
                member_of.setdefault(x, set()).add(gk2)
    return member_of


def split_additions(fids: Iterable[int], target: str, member_of: Mapping[int, Collection[str]],
                    excluded: Collection[int]) -> dict[str, list[int]]:
    """件を広げる候補で足す資料を分ける（採用と整理案で同じ決まり。Codex 第 29 回 中5）：
    excluded＝広げる件から利用者が明示して外した資料（採用で戻さない）、other＝別の確かな件の資料（足さない）、add＝足せる資料。"""
    out: dict[str, list[int]] = {"add": [], "other": [], "excluded": []}
    for fid in fids:
        if fid in excluded:
            out["excluded"].append(fid)
        elif any(gk != target for gk in member_of.get(fid, ())):
            out["other"].append(fid)
        else:
            out["add"].append(fid)
    return out


def _note_excluded(g: FinalGroup, fids: Any, finfo: dict[int, tuple[int, str]]) -> None:
    """外したファイルの名前を挙げた構成員の根拠に「（利用者が外したファイル）」と書き添える（Q14。分析はやり直さない）。"""
    names = [finfo[f][1].rsplit("/", 1)[-1] for f in fids if f in finfo]
    if not names:
        return

    def fix(e: Any) -> Any:
        if isinstance(e, list):
            return [fix(x) for x in e]
        if not isinstance(e, dict) or not e.get("text"):
            return e
        t = str(e["text"])
        for n in names:
            t = t.replace(f"「{n}」", f"「{n}」（利用者が外したファイル）")
        return dict(e, text=t) if t != e["text"] else e
    for fid, (role, mev, source, ordv) in list(g.members.items()):
        g.members[fid] = (role, fix(mev), source, ordv)


ADOPTED_LABEL = "利用者が採用"


def _mark_adopted(g: FinalGroup) -> None:
    """採用した候補の根拠：「確認が要ります」を外し、強さを「利用者が採用」にする（B4）。"""
    import re

    def fix(e: Any) -> Any:
        if isinstance(e, list):
            return [fix(x) for x in e]
        if not isinstance(e, dict):
            return e
        text = re.sub(r"[。、]?\s*(?:確認が要ります|入れるかどうか確かめてください)。?$", "", str(e.get("text") or ""))
        return dict(e, strength="strong", strength_label=ADOPTED_LABEL, text=text, layer="group")
    if isinstance(g.evidence, dict):
        ev0 = fix(g.evidence)
        ev0["text"] = "利用者が採用しました。" + ev0["text"]
        g.evidence = ev0
    for fid, (role, mev, source, ordv) in list(g.members.items()):
        g.members[fid] = (role, fix(mev), source, ordv)


def _refresh_text(g: FinalGroup) -> None:
    """群の文に埋めた件数を今の構成員の数に合わせる（外す・入れる・まとめる、完全重複の写しの追加の後）。
    番号の群は番号のある場所の内訳も数え直す。"""
    evd = g.evidence
    if not isinstance(evd, dict) or not isinstance(evd.get("count"), int) or not evd.get("text"):
        return
    n_old, n = int(evd["count"]), len(g.members)
    text = str(evd["text"])
    if g.kind == "case" and "sources" in evd and evd.get("type") == "case":
        from . import case
        counts: dict[str, int] = {}
        for _role, mev, _src, _o in g.members.values():
            k = case.member_source(mev)
            counts[k] = counts.get(k, 0) + 1
        new_text = case.group_text(list(evd.get("identifiers") or []), counts, n)
    else:
        old, new = f"{n_old} 件", f"{n} 件"
        if n == n_old or old not in text:
            return
        if g.kind == "term":     # 「対象内に N 件、この語で分類されるのは M 件」：構成員の数は後ろ
            head, _sep, tail = text.rpartition(old)
            new_text = head + new + tail
        else:
            new_text = text.replace(old, new, 1)
    if new_text != text:
        g.evidence = dict(evd, text=new_text, count=n)


def _write(conn: sqlite3.Connection, final: dict[tuple[str, str], FinalGroup],
           existing: dict[tuple[str, str], tuple[int, str | None, str | None]],
           finfo: dict[int, tuple[int, str]], run_id: int | None) -> None:
    keep_ids: set[int] = set()
    for (kind, gkey), g in final.items():
        if len(g.members) < 2 and g.status != "dismissed":
            # 修正で 1 件以下になった群は出さない（群にならない）。記録（修正）は残る
            continue
        total = sum(finfo.get(fid, (0, ""))[0] for fid in g.members)
        if (kind, gkey) in existing:
            gid = existing[(kind, gkey)][0]
            conn.execute("""UPDATE groups SET auto_name=?, user_name=?, status=?, evidence_json=?, file_count=?,
                            total_bytes=?, run_id=COALESCE(?, run_id) WHERE id=?""",
                         (g.auto_name, g.user_name, g.status, dumps(g.evidence), len(g.members), total, run_id, gid))
            conn.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        else:
            new_id = conn.execute("""INSERT INTO groups(kind, gkey, auto_name, user_name, status, evidence_json,
                                    file_count, total_bytes, run_id) VALUES(?,?,?,?,?,?,?,?,?)""",
                                  (kind, gkey, g.auto_name, g.user_name, g.status, dumps(g.evidence), len(g.members),
                                   total, run_id)).lastrowid
            assert new_id is not None
            gid = new_id
        keep_ids.add(gid)
        rows = sorted(g.members.items(), key=lambda kv: kv[1][3])
        conn.executemany(
            "INSERT INTO group_members(group_id, file_id, role, evidence_json, source) VALUES(?,?,?,?,?)",
            [(gid, fid, role, dumps(mev), source) for fid, (role, mev, source, _o) in rows])
    for (kind, _gkey), (gid, _u, _s) in existing.items():
        if kind in ANALYSIS_KINDS and gid not in keep_ids:
            conn.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
            conn.execute("DELETE FROM groups WHERE id=?", (gid,))


# ------------------------------------------------------------------ 修正の記録
def add(conn: sqlite3.Connection, action: str, kind: str, gkey: str, file_key: str | None = None,
        payload: dict[str, Any] | None = None) -> int:
    oid = conn.execute("""INSERT INTO overrides(action, kind, gkey, file_key, payload_json, created_at, active)
                          VALUES(?,?,?,?,?,?,1)""",
                       (action, kind, gkey, file_key, dumps(payload or {}), utc_now())).lastrowid
    assert oid is not None
    return oid


def undo(conn: sqlite3.Connection, oid: int) -> dict[str, Any] | None:
    """修正を取り消す（active=0）。群への反映は materialize を呼んだ側で（残りの記録から作り直す）。
    利用者が作った群（create）を取り消すときは、その群に後から付けた修正（名前・足す・外すなど）も一緒に取り消す
    （群が無くなるので、残しても当てる先が無く、作り直したときに別の群へ当たることもない）。"""
    row = conn.execute("SELECT * FROM overrides WHERE id=?", (oid,)).fetchone()
    if row is None:
        return None
    conn.execute("UPDATE overrides SET active=0 WHERE id=?", (oid,))
    out = dict(row)
    if row["action"] == CREATE:
        cur = conn.execute("UPDATE overrides SET active=0 WHERE gkey=? AND kind=? AND id>? AND active=1",
                           (row["gkey"], row["kind"], oid))
        out["also_undone"] = cur.rowcount
    return out


def listing(conn: sqlite3.Connection, include_inactive: bool = True, *,
            kind: str | None = None) -> list[dict[str, Any]]:
    out = []
    # 履歴に現れる名前・場所だけを引く。同じファイルキーが複数ある場合は従来と同じく最後の行を使う。
    # seen_gen の索引を選ぶと、履歴 1 件につき調査全体を走査してしまう。
    q = """SELECT o.*, g.user_name, g.auto_name,
                  (SELECT f.rel_path FROM files f INDEXED BY ix_files_key
                   WHERE f.file_key=o.file_key AND f.seen_gen=? ORDER BY f.id DESC LIMIT 1) AS file_path
           FROM overrides o LEFT JOIN groups g ON g.kind=o.kind AND g.gkey=o.gkey WHERE 1"""
    args: list[Any] = [current_generation(conn)]
    if not include_inactive:
        q += " AND o.active=1"
    if kind is not None:
        q += " AND o.kind=?"
        args.append(kind)
    for o in conn.execute(q + " ORDER BY o.id DESC", args):
        payload = loads(o["payload_json"], {}) or {}
        out.append({"id": o["id"], "action": o["action"], "action_label": ACTION_LABEL.get(o["action"], o["action"]),
                    "kind": o["kind"], "gkey": o["gkey"], "group_name": o["user_name"] or o["auto_name"],
                    "file_key": o["file_key"], "file_path": o["file_path"] if o["file_key"] else None,
                    "payload": payload, "created_at": o["created_at"], "active": bool(o["active"])})
    return out
