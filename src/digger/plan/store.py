"""整理案の保存（`plans` `plan_nodes` `plan_items` `plan_rules`）。台帳にだけ書き、対象にも整理先にも書かない。

- ノードは「値のたどり方」（`basis_json.key`）で同じフォルダを見分ける。作り直してもキーが同じなら id を保つ。
- 作り直したとき、承認済み（approved / skipped）のノードのうち中身（名前と配下のファイルの集合）が変わらなかった
  ものは状態を保ち、変わったものは pending に戻して `basis_json.changed` に理由を残す（設計 6.2）。
- 拒否（rejected）は、理由が「その他」（note）なら残す。それ以外は修正ルールを当てて作り直したので pending に戻す。
- 実行が始まった整理案（status = executed）は変えない（対応表と取り消しの根拠になるため）。変えたいときは複製する。
- 検査済みの外部案（["@external"]）は取り込んだ配置を元に直す。`levels` が軸の並び（["case", "fy"]）なら、どの階層も同じ軸で割る（propose）。
  `levels` が組み立て方 1 つ（["@work"] / ["@case"] / ["@year"]）なら、フォルダごとに分け方を決める（compose）。
  確認はいずれも「階層（深さ）ごと」に行う。
"""
from __future__ import annotations

import sqlite3
from typing import Any, Callable

from .. import defaults, personal, retention
from ..errors import ApiError
from ..ledger import dumps, get_meta, loads, utc_now
from . import compose, external, facets, materials, propose
from .facets import AXES, AXIS_LABELS

JOB_TEXT = {"plan_ai_export": "外部 AI 用の書き出し", "plan_ai_import": "外部 AI の案の検査",
            "scan": "走査", "analyze": "分析", "execute": "実行", "undo": "取り消し", "quarantine": "隔離", "preflight": "事前確認",
            "trash_dups": "重複の写しの削除", "plan_update_choices": "整理案の作り直し",
            "plan_move_branch": "フォルダの配置変更", "plan_propose": "整理案づくり", "plan_create": "整理案づくり",
            "plan_move_files": "ファイルの配置変更", "plan_rule_delete": "整理案の修正の取り消し", "naming_import": "名前の取り込み"}


def job_text(kind: str) -> str:
    return JOB_TEXT.get(kind, "別の処理")


REASONS = {
    "unclear_name": ("名前が分かりにくい", "rename_node"),
    "too_fine": ("細かく分けすぎ", "collapse_value"),
    "same_as_other": ("別のフォルダと同じもの", "merge_values"),
    "too_coarse": ("まとめすぎ（もっと分けたい）", "force_split"),
    "wrong_files": ("違うファイルが入っている", "move_file"),
    "other": ("その他", "note"),
}


def settings(conn: sqlite3.Connection) -> dict[str, Any]:
    return defaults.effective(conn)


# 整理案の概要にはファイルごとのタグ・理由・記録は不要。数 MB に及ぶ JSON を
# 一覧やフォルダの展開のたびに Python の辞書へ展開しない。編集は必ず元の行を使う。
BRIEF_SELECT = """SELECT id, name, levels_json, status, created_at, updated_at,
    CASE WHEN json_valid(options_json)
         THEN json_remove(options_json,'$.tags','$.why_here','$.unsure','$.records')
         ELSE '{}' END AS options_json FROM plans"""


def get_plan(conn: sqlite3.Connection, plan_id: int | None, *, brief: bool = False) -> sqlite3.Row:
    if plan_id is None:
        raise ApiError("bad_params", "plan_id を指定してください")
    query = BRIEF_SELECT if brief else "SELECT * FROM plans"
    row = conn.execute(query + " WHERE id=?", (plan_id,)).fetchone()
    if row is None:
        raise ApiError("not_found", f"整理案 {plan_id} はありません")
    return row


def selected_nodes(conn: sqlite3.Connection, pid: int, requested: Any) -> tuple[set[int], list[str]]:
    """親子を同時に選んでも各枝を一度だけ含める。名前の前方一致には頼らない。"""
    if not isinstance(requested, (list, tuple)) or any(type(i) is not int for i in requested):
        raise ApiError("bad_params", "出力するフォルダの番号を配列で指定してください")
    selected = set(requested)
    if not selected:
        raise ApiError("bad_params", "出力するフォルダを選んでください")
    included: set[int] = set()
    roots: list[str] = []
    for row in conn.execute("SELECT id, parent_id, rel_path FROM plan_nodes WHERE plan_id=? ORDER BY level,id", (pid,)):
        if row["parent_id"] in included:
            included.add(row["id"])
        elif row["id"] in selected:
            included.add(row["id"])
            roots.append(row["rel_path"])
    if not selected <= included:
        raise ApiError("plan_changed", "選んだフォルダがありません。整理案を開き直してください")
    return included, roots


def require_editable(conn: sqlite3.Connection, plan_id: int | None) -> sqlite3.Row:
    p = get_plan(conn, plan_id)
    if p["status"] == "executed":
        raise ApiError("plan_executed", "この整理案は実行済みのため変更できません。複製してから変更してください")
    if loads(p["levels_json"], []) == ["@external"]:
        require_fresh(conn, p)
    return p


def validate_levels(levels: Any) -> list[str]:
    if not isinstance(levels, list) or not levels:
        raise ApiError("bad_params", "levels は軸の名前の配列で指定してください（例：[\"case\", \"fy\"]）")
    if isinstance(levels[0], str) and levels[0].startswith(compose.STYLE_LEVEL):
        st = levels[0][len(compose.STYLE_LEVEL):]
        if len(levels) != 1 or st not in compose.STYLES:
            raise ApiError("bad_params", "組み立て方は [\"@work\"]・[\"@case\"]・[\"@year\"] のどれか 1 つで指定してください")
        return [levels[0]]
    out: list[str] = []
    for a in levels:
        if a not in AXES:
            raise ApiError("bad_params", f"知らない分け方です：{a}（使えるもの：{', '.join(AXES)}）")
        if a in out:
            raise ApiError("bad_params", f"同じ分け方を 2 回使えません：{AXIS_LABELS[a]}")
        out.append(a)
    mx = int(defaults.DEFAULTS["plan_max_levels_user"])
    if len(out) > mx:
        raise ApiError("bad_params", f"階層は {mx} 段までです")
    return out


def rules_of(conn: sqlite3.Connection, plan_id: int, *, brief: bool = False) -> list[dict]:
    rules = [{"id": r["id"], "kind": r["kind"], "payload": loads(r["payload_json"], {}) or {},
             "created_at": r["created_at"]}
            for r in conn.execute("SELECT * FROM plan_rules WHERE plan_id=? ORDER BY id", (plan_id,))]
    if brief:
        for rule in rules:
            if rule["kind"] == "move_branch":
                rule["payload"].pop("placements", None)
    return rules


def add_rule(conn: sqlite3.Connection, plan_id: int, kind: str, payload: dict) -> int:
    cur = conn.execute("INSERT INTO plan_rules(plan_id, kind, payload_json, created_at) VALUES(?,?,?,?)",
                       (plan_id, kind, dumps(payload), utc_now()))
    return int(cur.lastrowid or 0)


def _node_rows(conn: sqlite3.Connection, plan_id: int) -> dict[str, sqlite3.Row]:
    out: dict[str, sqlite3.Row] = {}
    for r in conn.execute("SELECT * FROM plan_nodes WHERE plan_id=?", (plan_id,)):
        b = loads(r["basis_json"], {}) or {}
        if b.get("key"):
            out[b["key"]] = r
    return out


_GONE = "（分け方の答えを変えた・ほかの直しを当てた・調査や分析をやり直したなどで、フォルダの道筋が変わったため）"


def unapplied_reasons(rules: list[dict], lay: propose.Layout) -> dict[str, str]:
    """当たらなかった直しの記録 → 理由（1 文）。黙って捨てず、画面の「直したこと」に出す。"""
    out: dict[str, str] = {}
    keys = set(lay.nodes)
    for r in rules:
        rid = int(r["id"])
        if rid not in set(lay.unapplied_rules):
            continue
        p = r.get("payload") or {}
        k = r["kind"]
        try:
            if k == "force_split":
                here = propose.key_from(p.get("key")) in keys
                out[str(rid)] = ("このフォルダの中を分ける手がかり（版違い・名前の共通の語・文書の種類・年度）が見つからず、"
                                 "分けられませんでした" if here else "分けるフォルダが今の構成にありません" + _GONE)
            elif k == "rename_node":
                out[str(rid)] = "名前を変えるフォルダが今の構成にありません" + _GONE
            elif k in ("merge_values", "collapse_value"):
                out[str(rid)] = "まとめるフォルダが今の構成にありません" + _GONE
            elif k in ("move_file", "move_branch"):
                out[str(rid)] = "移すファイルが今の調査にありません（走査し直して無くなったか、整理案に入れない種類です）"
        except (TypeError, ValueError):
            out[str(rid)] = "直しの記録の形が読めません"
    return out


def _carry(old: sqlite3.Row | None, sig: str, had_nodes: bool, known: bool = False,
           new_text: str | None = None) -> tuple[str, str | None, dict | None, dict | None]:
    """(status, reject_reason, changed, reject_info)。had_nodes：作り直す前に確かめたフォルダがあったか（無ければ
    「新しく出た」の印は付けない。まだ何も見ていないのに全部に付けない。N14）。known：前に同じ答えで作ったときに
    同じ鍵・同じ署名のフォルダがあった（答えを戻したときは新しくない）。"""
    if old is None:
        if known or not had_nodes:
            return "pending", None, None, None
        return "pending", None, {"reason": "new", "text": new_text or "新しく出たフォルダ"}, None
    ob = loads(old["basis_json"], {}) or {}
    st = old["status"]
    same = ob.get("signature") == sig
    if st == "rejected":
        if old["reject_reason"] == "other":
            return "rejected", "other", ob.get("changed"), ob.get("reject")
        return "pending", None, {"reason": "rule_applied", "prev": "rejected",
                                 "text": "拒否の理由を反映して作り直しました"}, None
    if st in ("approved", "skipped"):
        if same:
            return st, None, None, None
        return "pending", None, {"reason": "content", "prev": st,
                                 "text": "名前か配下のファイルが変わったため確認し直してください"}, None
    if same:
        return "pending", None, ob.get("changed"), None
    return "pending", None, {"reason": "content", "prev": "pending", "text": "名前か配下のファイルが変わりました"}, None


def rebuild(conn: sqlite3.Connection, plan_id: int, levels: list[str] | None = None,
            u: facets.Universe | None = None, mats: dict | None = None,
            check: Callable[[], None] | None = None, known: dict[str, str] | None = None,
            new_text: str | None = None) -> dict[str, Any]:
    """整理案の配置を作り直して保存する（確定は呼んだ側）。known（鍵 → 署名）にある同じフォルダには「新しく
    出た」の印を付けない。new_text はその印の文。
    整理案づくりはモジュールの共有の変数を使うので、プロセスの中で分析・ほかの整理案づくりと同時には動かさない。"""
    from ..jobs import compute_section
    with compute_section("整理案づくり"):
        return _rebuild(conn, plan_id, levels, u, mats, check, known, new_text)


def _rebuild(conn: sqlite3.Connection, plan_id: int, levels: list[str] | None,
             u: facets.Universe | None, mats: dict | None,
             check: Callable[[], None] | None, known: dict[str, str] | None,
             new_text: str | None) -> dict[str, Any]:
    p = get_plan(conn, plan_id)
    saved = loads(p["levels_json"], [])
    if saved == ["@external"]:
        require_fresh(conn, p)
        if levels is not None and levels != saved:
            raise ApiError("bad_params", "外部 AI の案と違う分け方は「新しい案」で作成してください。")
    levels = levels if levels is not None else saved
    u = u or facets.load(conn, settings(conn))
    rules = rules_of(conn, plan_id)
    notes: list[str] | None = None
    unsure: dict[str, str] | None = None
    why_here: dict[str, Any] | None = None
    records: dict[str, Any] | None = None
    tags: dict[str, Any] | None = None
    if compose.is_style(levels):
        opts = loads(p["options_json"], {}) or {}
        mats = mats if mats is not None else materials.load(conn, u)
        if levels == ["@external"]:
            lay, cplan = external.build_layout(u, mats, opts["external"]["folders"], rules)
        else:
            lay, cplan = compose.build_layout(u, mats, compose.style_of(levels), rules, opts.get("choices") or {})
        notes = cplan.notes
        unsure = {str(fid): why for fid, why in cplan.unsure.items()}
        # ファイルごとの「なぜここに置いたか」。同じ文が多いので、文の一覧と番号で持つ
        texts: dict[str, int] = {}
        of: dict[str, int] = {}
        for fid, text in cplan.why_here.items():
            of[str(fid)] = texts.setdefault(text, len(texts))
        why_here = {"texts": list(texts), "of": of}
        # 定期の記録：資料 → [群の番号, 回]、群の番号 → {name, count, split}。プレビューはこれを読む（低 2）
        # 見せるタグ（第 12 回）：同じタグが多いので、タグの一覧と番号で持つ
        tix: dict[str, int] = {}
        ftags = {str(fid): [tix.setdefault(t, len(tix)) for t in ts] for fid, ts in cplan.tags.items()}
        tags = {"texts": list(tix), "of": ftags}
        records = {"of": {str(fid): [gid, order] for gid, g in cplan.records.items() for fid, order in g["files"].items()},
                   "groups": {str(gid): {k: g[k] for k in ("name", "count", "places", "split") if k in g}
                              for gid, g in cplan.records.items()}}
    else:
        lay = propose.build_layout(u, levels, rules)
    if check is not None:
        check()             # 取り消しはここまで（台帳に書く前）
    old = _node_rows(conn, plan_id)
    # 確かめたフォルダ（承認・省略・拒否）が 1 つでもあったときだけ、新しく出たフォルダに印を付ける
    had = any(r["status"] != "pending" for r in old.values())
    seen: set[int] = set()
    ids: dict[propose.Key, int] = {}
    for order, (k, n) in enumerate(lay.nodes.items()):
        ks = propose.key_str(k)
        o = old.get(ks)
        status, rreason, changed, rinfo = _carry(o, n.signature, had,
                                                 bool(known) and (known or {}).get(ks) == n.signature, new_text)
        basis = dict(n.basis)
        basis["key"] = ks
        basis["order"] = order
        basis["over_cap"] = len(n.files) > int(u.settings["folder_cap"])   # じかに並ぶ数で見る（N4）
        basis["dup_copies"] = n.desc_dups
        if changed:
            basis["changed"] = changed
        if rinfo:
            basis["reject"] = rinfo
        parent_id = ids.get(k[:-1]) if len(k) > 1 else None
        vals = (plan_id, parent_id, n.level, n.axis, n.value, n.name, None, n.rel_path, status, rreason,
                len(n.files), n.desc, dumps(basis))
        if o is not None:
            conn.execute("""UPDATE plan_nodes SET plan_id=?, parent_id=?, level=?, axis=?, value=?, name=?, user_name=?,
                            rel_path=?, status=?, reject_reason=?, direct_files=?, desc_files=?, basis_json=?
                            WHERE id=?""", vals + (o["id"],))
            nid = int(o["id"])
        else:
            cur = conn.execute("""INSERT INTO plan_nodes(plan_id, parent_id, level, axis, value, name, user_name, rel_path,
                                  status, reject_reason, direct_files, desc_files, basis_json)
                                  VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", vals)
            nid = int(cur.lastrowid or 0)
        ids[k] = nid
        seen.add(nid)
    stale = [int(r["id"]) for r in old.values() if int(r["id"]) not in seen]
    for i in range(0, len(stale), 500):
        chunk = stale[i:i + 500]
        conn.execute(f"DELETE FROM plan_nodes WHERE id IN ({','.join('?' * len(chunk))})", chunk)
    # 鍵の無い古い行（作り直しの途中で落ちた等）も消す
    conn.execute("DELETE FROM plan_nodes WHERE plan_id=? AND (basis_json IS NULL OR json_extract(basis_json,'$.key') IS NULL)",
                 (plan_id,))
    conn.execute("DELETE FROM plan_items WHERE plan_id=?", (plan_id,))
    conn.executemany("INSERT INTO plan_items(plan_id, file_id, node_id, dest_name, action, source) VALUES(?,?,?,?,?,?)",
                     [(plan_id, fid, ids.get(it["node_key"]) if it["node_key"] else None, it["dest_name"],
                       it["action"], it["source"]) for fid, it in lay.items.items()])
    opts = loads(p["options_json"], {}) or {}
    opts["built"] = {"generation": u.generation, "analysis_run": u.analysis_run,
                     "output_revision": retention.revision(conn), "at": utc_now()}
    opts["unapplied_rules"] = lay.unapplied_rules
    opts["unapplied_reasons"] = unapplied_reasons(rules, lay)
    opts["unapplied_overrides"] = u.unapplied_overrides
    if notes is not None:
        opts["compose_notes"] = notes
    if unsure is not None:
        opts["unsure"] = unsure          # 要確認（source = check）の理由。ファイル → 1 文
    else:
        opts.pop("unsure", None)
    if why_here is not None:
        opts["why_here"] = why_here      # place のファイル → なぜここに置いたか（1 文）
    else:
        opts.pop("why_here", None)
    if tags is not None:
        opts["tags"] = tags              # place のファイル → 見せるタグ（{texts, of: {file_id: [番号]}}）
    else:
        opts.pop("tags", None)
    if records is not None:
        opts["records"] = records        # 定期の記録の割り当て（プレビューの群・回の順・全件数）
    else:
        opts.pop("records", None)
    conn.execute("UPDATE plans SET levels_json=?, options_json=?, updated_at=? WHERE id=?",
                 (dumps(levels), dumps(opts), utc_now(), plan_id))
    refresh_status(conn, plan_id)
    return {"nodes": len(lay.nodes), "files": sum(1 for it in lay.items.values() if it["action"] == "place"),
            "unapplied_rules": lay.unapplied_rules, "unapplied_reasons": opts["unapplied_reasons"]}


def refresh_status(conn: sqlite3.Connection, plan_id: int) -> str:
    p = get_plan(conn, plan_id)
    if p["status"] == "executed":
        return "executed"
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM plan_nodes WHERE plan_id=? GROUP BY status",
                               (plan_id,)).fetchall())
    total = sum(counts.values())
    done = counts.get("approved", 0) + counts.get("skipped", 0)
    if total and done == total:
        st = "approved"
    elif done or counts.get("rejected", 0) or p["status"] in ("reviewing", "approved"):
        st = "reviewing"
    else:
        st = "draft"
    if st != p["status"]:
        conn.execute("UPDATE plans SET status=?, updated_at=? WHERE id=?", (st, utc_now(), plan_id))
    return st


def create(conn: sqlite3.Connection, levels: list[str], name: str | None, auto: bool = False,
           reasons: list[str] | None = None, u: facets.Universe | None = None, mats: dict | None = None,
           choices: dict[str, str] | None = None, check: Callable[[], None] | None = None,
           *, imported: dict | None = None) -> int:
    # @external は plan_create から直接指定できない。検査済みの配置だけを保存する。
    levels = ["@external"] if imported is not None else validate_levels(levels)
    choices = validate_choices(choices)
    if not name:
        n = conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0] + 1
        name = f"外部 AI 案 {n}" if imported is not None else f"整理案 {n}"
    options: dict[str, Any] = {"auto": auto, "reasons": reasons or [], "choices": choices}
    if imported is not None:
        options["external"] = imported
    now = utc_now()
    cur = conn.execute("INSERT INTO plans(name, levels_json, options_json, status, created_at, updated_at) "
                       "VALUES(?,?,?,?,?,?)",
                       (name, dumps(levels), dumps(options),
                        "draft", now, now))
    pid = int(cur.lastrowid or 0)
    rebuild(conn, pid, levels, u, mats if u is not None else None, check=check)
    return pid


def validate_choices(choices: Any) -> dict[str, str]:
    """利用者に聞く判断（compose.CHOICES）の値を確かめる。知らない id・選択肢はエラー。"""
    if choices is None:
        return {}
    if not isinstance(choices, dict):
        raise ApiError("bad_params", "choices は {id: 選んだ値} の形で指定してください")
    out: dict[str, str] = {}
    for k, v in choices.items():
        q = compose.CHOICES.get(str(k))
        if q is None:
            raise ApiError("bad_params", f"知らない質問です：{k}（使えるもの：{', '.join(compose.CHOICES)}）")
        vals = [c[0] for c in q["choices"]]
        if v not in vals:
            raise ApiError("bad_params", f"{k} の値は {' / '.join(vals)} のどれかで指定してください")
        out[str(k)] = str(v)
    return out


# 答えの組み合わせごとに覚えておく確認の状態の数（古いものから捨てる）
CHOICE_STATES_MAX = 8
_KEPT = ("approved", "skipped", "rejected")


def _choices_key(style: str, choices: dict[str, str]) -> str:
    return dumps(compose.resolve_choices(style, choices))


def _state_snapshot(conn: sqlite3.Connection, plan_id: int, built: dict | None) -> dict[str, Any]:
    """今のフォルダの確認の状態（承認・確認の省略・その他の理由の拒否）を、フォルダの鍵と署名つきで写す。"""
    nodes: dict[str, Any] = {}
    for r in conn.execute("SELECT status, reject_reason, basis_json FROM plan_nodes WHERE plan_id=? AND status IN "
                          "('approved','skipped','rejected')", (plan_id,)):
        b = loads(r["basis_json"], {}) or {}
        if not b.get("key"):
            continue
        if r["status"] == "rejected" and r["reject_reason"] != "other":
            continue        # ほかの理由の拒否は直しの記録（plan_rules）として残り、作り直しで反映される
        nodes[b["key"]] = {"status": r["status"], "reject_reason": r["reject_reason"],
                           "signature": b.get("signature"), "reject": b.get("reject")}
    # すべてのフォルダの鍵と署名（この答えに戻したとき、前と同じフォルダに「新しく出た」の印を付けないため）
    sigs = {}
    for r in conn.execute("SELECT basis_json FROM plan_nodes WHERE plan_id=?", (plan_id,)):
        b = loads(r["basis_json"], {}) or {}
        if b.get("key"):
            sigs[b["key"]] = b.get("signature")
    return {"built": dict(built or {}),
            "nodes": nodes, "sigs": sigs, "at": utc_now()}


def _same_inputs(a: dict, b: dict) -> bool:
    return (a.get("generation") == b.get("generation") and a.get("analysis_run") == b.get("analysis_run")
            and a.get("output_revision", 0) == b.get("output_revision", 0))


def _restore_states(conn: sqlite3.Connection, plan_id: int, snap: dict[str, Any], built: dict) -> dict[str, Any]:
    """覚えておいた確認の状態を戻す：同じ鍵・同じ署名（名前と中のファイルが同じ）のフォルダだけ。"""
    sb = snap.get("built") or {}
    if not _same_inputs(sb, built):
        n = len(snap.get("nodes") or {})
        return {"restored": 0, "not_restored": n,
                "reasons": ([f"前にこの答えで確認した {n} 個のフォルダは、そのあと調査か分析をやり直したため、"
                             "確認の結果を戻していません"] if n else [])}
    rows = {(loads(r["basis_json"], {}) or {}).get("key"): r
            for r in conn.execute("SELECT id, status, basis_json FROM plan_nodes WHERE plan_id=?", (plan_id,))}
    restored = gone = changed = 0
    for key, st in (snap.get("nodes") or {}).items():
        r = rows.get(key)
        if r is None:
            gone += 1
            continue
        b = loads(r["basis_json"], {}) or {}
        if b.get("signature") != st.get("signature"):
            changed += 1
            continue
        if r["status"] == st["status"]:
            continue
        b.pop("changed", None)
        if st.get("reject"):
            b["reject"] = st["reject"]
        conn.execute("UPDATE plan_nodes SET status=?, reject_reason=?, basis_json=? WHERE id=?",
                     (st["status"], st.get("reject_reason"), dumps(b), r["id"]))
        restored += 1
    reasons = []
    if gone:
        reasons.append(f"{gone} 個のフォルダは、そのあとの直しで無くなったため戻していません")
    if changed:
        reasons.append(f"{changed} 個のフォルダは、そのあとの直しで名前か中のファイルが変わったため戻していません")
    return {"restored": restored, "not_restored": gone + changed, "reasons": reasons}


def set_choices(conn: sqlite3.Connection, plan_id: int, choices: dict[str, str],
                check: Callable[[], None] | None = None) -> dict[str, Any]:
    """整理案の判断を変えて作り直す（変えた id だけ上書き。値に null を渡すとその判断は既定に戻す）。
    変える前の確認の状態（承認・確認の省略・その他の理由の拒否）を答えの組み合わせごとに覚えておき、
    前に使った答えに戻したら、同じフォルダ（鍵と署名が同じ）の状態を戻す。調査か分析がその間に
    変わっていたら戻さない。結果の carry に、引き継いだ数・戻した数・戻せなかった数と理由を返す。"""
    p = get_plan(conn, plan_id)
    if p["status"] == "executed":
        raise ApiError("plan_executed", "実行に使った整理案は変えられません。複製してから変えてください")
    levels = loads(p["levels_json"], [])
    if not compose.is_style(levels) or levels == ["@external"]:
        raise ApiError("bad_params", "この判断は、組み立て方（@work など）の整理案だけで使えます")
    style = compose.style_of(levels)
    opts = loads(p["options_json"], {}) or {}
    before_ch = dict(opts.get("choices") or {})
    cur = dict(before_ch)
    for k, v in (choices or {}).items():
        if v is None:
            cur.pop(str(k), None)
    cur.update(validate_choices({k: v for k, v in (choices or {}).items() if v is not None}))
    states = dict(opts.get("choice_states") or {})
    old_key, new_key = _choices_key(style, before_ch), _choices_key(style, cur)
    snap = _state_snapshot(conn, plan_id, opts.get("built"))
    before_n = len(snap["nodes"])
    states.pop(old_key, None)
    if snap["nodes"] or snap["sigs"]:
        states[old_key] = snap
    while len(states) > CHOICE_STATES_MAX:
        states.pop(next(iter(states)))
    opts["choices"] = cur
    opts["choice_states"] = states
    conn.execute("UPDATE plans SET options_json=? WHERE id=?", (dumps(opts), plan_id))
    back = states.get(new_key) if new_key != old_key else None
    built_now = opts.get("built") or {}
    known = None
    if back is not None and _same_inputs(back.get("built") or {}, built_now):
        known = back.get("sigs") or {}
    res = rebuild(conn, plan_id, check=check, known=known,
                  new_text="分け方の答えを変えてできたフォルダです。確かめてください")
    kept = sum(1 for r in conn.execute("SELECT status, reject_reason FROM plan_nodes WHERE plan_id=? AND status IN "
                                       "('approved','skipped','rejected')", (plan_id,))
               if r["status"] != "rejected" or r["reject_reason"] == "other")
    carry: dict[str, Any] = {"before": before_n, "kept": kept, "restored": 0, "not_restored": 0, "reasons": []}
    if new_key != old_key and new_key in states:
        built = (loads(get_plan(conn, plan_id)["options_json"], {}) or {}).get("built") or {}
        r = _restore_states(conn, plan_id, states[new_key], built)
        carry.update(r)
        carry["kept"] = kept + r["restored"]
        refresh_status(conn, plan_id)
    lost = max(0, before_n - carry["kept"])
    if lost:
        carry["reasons"].insert(0, f"変える前に確認した {before_n} 個のフォルダのうち {lost} 個は、名前か中のファイルが"
                                   "変わったため「まだ見ていない」に戻りました。前の答えに戻すと元の確認の結果に戻ります")
    res["carry"] = carry
    return res


def duplicate(conn: sqlite3.Connection, plan_id: int, name: str | None) -> int:
    p = get_plan(conn, plan_id)
    now = utc_now()
    opts = loads(p["options_json"], {}) or {}
    opts["copied_from"] = plan_id
    cur = conn.execute("INSERT INTO plans(name, levels_json, options_json, status, created_at, updated_at) "
                       "VALUES(?,?,?,?,?,?)",
                       (name or f"{p['name']} のコピー", p["levels_json"], dumps(opts), "draft", now, now))
    pid = int(cur.lastrowid or 0)
    for r in rules_of(conn, plan_id):
        conn.execute("INSERT INTO plan_rules(plan_id, kind, payload_json, created_at) VALUES(?,?,?,?)",
                     (pid, r["kind"], dumps(r["payload"]), r["created_at"]))
    # ノードと配置はそのまま写す（状態も写す）。親の id は付け替える
    idmap: dict[int, int] = {}
    for r in conn.execute("SELECT * FROM plan_nodes WHERE plan_id=? ORDER BY level, id", (plan_id,)).fetchall():
        c2 = conn.execute("""INSERT INTO plan_nodes(plan_id, parent_id, level, axis, value, name, user_name, rel_path,
                             status, reject_reason, direct_files, desc_files, basis_json)
                             VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (pid, idmap.get(r["parent_id"]) if r["parent_id"] else None, r["level"], r["axis"],
                           r["value"], r["name"], r["user_name"], r["rel_path"], r["status"], r["reject_reason"],
                           r["direct_files"], r["desc_files"], r["basis_json"]))
        idmap[int(r["id"])] = int(c2.lastrowid or 0)
    conn.executemany("INSERT INTO plan_items(plan_id, file_id, node_id, dest_name, action, source) VALUES(?,?,?,?,?,?)",
                     [(pid, r["file_id"], idmap.get(r["node_id"]) if r["node_id"] else None, r["dest_name"],
                       r["action"], r["source"])
                      for r in conn.execute("SELECT * FROM plan_items WHERE plan_id=?", (plan_id,))])
    st = p["status"] if p["status"] != "executed" else "approved"
    conn.execute("UPDATE plans SET status=? WHERE id=?", (st, pid))
    refresh_status(conn, pid)
    return pid


def delete(conn: sqlite3.Connection, plan_id: int) -> None:
    get_plan(conn, plan_id)
    ex = conn.execute("SELECT COUNT(*) FROM executions WHERE plan_id=? AND status != 'planned'",
                      (plan_id,)).fetchone()[0]
    if ex:
        raise ApiError("plan_executed", "この整理案は実行に使われたため消せません（対応表と取り消しに必要です）")
    for eid, in conn.execute("SELECT id FROM executions WHERE plan_id=? AND status='planned'", (plan_id,)).fetchall():
        conn.execute("DELETE FROM ops WHERE execution_id=?", (eid,))
        conn.execute("DELETE FROM executions WHERE id=?", (eid,))
    for t in ("plan_items", "plan_nodes", "plan_rules"):
        conn.execute(f"DELETE FROM {t} WHERE plan_id=?", (plan_id,))
    conn.execute("DELETE FROM plans WHERE id=?", (plan_id,))


STALE_TEXT = {
    "output_changed": "整理案を作った後に、まとまりで出力する版を変更しました",
    "rescanned": "整理案を作った後に、フォルダの読み取りをやり直しました",
    "reanalyzed": "整理案を作った後に、分析をやり直しました",
}


def stale_reason(conn: sqlite3.Connection, p: sqlite3.Row) -> str | None:
    """整理案を作ったときの走査の世代・分析の回が、今の台帳と違えばその理由（rescanned / reanalyzed）。
    作ったときの記録が無い（古い版の）案は判定しない。"""
    built = (loads(p["options_json"], {}) or {}).get("built") or {}
    return _stale_from(conn, built)


def _stale_from(conn: sqlite3.Connection, built: dict) -> str | None:
    if not built:
        return None
    gen = conn.execute("SELECT value FROM meta WHERE key='scan_generation'").fetchone()
    if str(built.get("generation")) != str(gen[0] if gen else None):
        return "rescanned"
    run = conn.execute("SELECT MAX(id) FROM analysis_runs").fetchone()[0]
    if built.get("analysis_run") != run:
        return "reanalyzed"
    if built.get("output_revision", 0) != retention.revision(conn):
        return "output_changed"
    return None


def require_fresh(conn: sqlite3.Connection, p: sqlite3.Row) -> None:
    """古い整理案（作った後に読み取り・分析をやり直した）では、事前確認・実行を始めない。"""
    why = stale_reason(conn, p)
    if why and loads(p["levels_json"], []) == ["@external"]:
        raise ApiError("plan_stale", f"{STALE_TEXT[why]}。最新の資料を書き出し直し、外部 AI の案を新しく取り込んでください。")
    if why:
        raise ApiError("plan_stale", f"{STALE_TEXT[why]}。調査結果が更新されたので、整理案を作り直してください"
                                     "（整理案の画面で作り直すか、新しく作ってください）。古い整理案のままでは、今のファイルの状態と合わない置き方になることがあります")


def plan_brief(conn: sqlite3.Connection, p: sqlite3.Row) -> dict[str, Any]:
    pid = p["id"]
    counts = dict(conn.execute("SELECT status, COUNT(*) FROM plan_nodes WHERE plan_id=? GROUP BY status",
                               (pid,)).fetchall())
    acts = dict(conn.execute("SELECT action, COUNT(*) FROM plan_items WHERE plan_id=? GROUP BY action",
                             (pid,)).fetchall())
    opts = loads(p["options_json"], {}) or {}
    built = opts.get("built") or {}
    why_stale = _stale_from(conn, built)
    stale = why_stale is not None
    levels = loads(p["levels_json"], [])
    style = compose.style_of(levels) if compose.is_style(levels) else None
    if style:
        rows = conn.execute("SELECT level, axis FROM plan_nodes WHERE plan_id=? GROUP BY level, axis", (pid,)).fetchall()
        level_labels = compose.depth_labels((int(r["level"]), str(r["axis"])) for r in rows) or ["（フォルダなし）"]
    else:
        level_labels = [AXIS_LABELS.get(a, a) for a in levels]
    return {
        "id": pid, "name": p["name"], "levels": levels, "style": style,
        "style_label": compose.STYLE_LABELS.get(style or "", None),
        "review_levels": len(level_labels),
        "level_labels": level_labels, "status": p["status"],
        "created_at": p["created_at"], "updated_at": p["updated_at"], "auto": bool(opts.get("auto")),
        "reasons": opts.get("reasons") or [], "notes": opts.get("notes") or [],
        "nodes": {s: counts.get(s, 0) for s in ("pending", "approved", "rejected", "skipped")},
        "node_total": sum(counts.values()),
        "items": {a: acts.get(a, 0) for a in ("place", "dup_copy", "leave")},
        "unapplied_rules": opts.get("unapplied_rules") or [],
        "unapplied_overrides": opts.get("unapplied_overrides") or 0,
        "stale": stale, "stale_reason": why_stale, "stale_text": STALE_TEXT.get(why_stale or ""),
        "built": built, "copied_from": opts.get("copied_from"),
        # 利用者に聞く判断の今の値（組み立て方の既定を含む。軸を並べる案は null）
        "choices": compose.resolve_choices(style, opts.get("choices")) if style in compose.STYLES else None,
        # 調査の対象そのものが個人の置き場（digger.personal.root_prefix が空でない）：中の資料はすべて実行の前の確認の
        # 対象になる。置き方は変えず、画面が案の説明に注意を 1 つ出すための項目（文言は画面の側。第 25 回）
        # sensitive_files の root_personal（真偽）と同じ意味。place は置き場の見出し（「デスクトップ」など）
        "root_personal": (rp := root_personal(conn)) is not None,
        "root_personal_place": rp["place"] if rp else None,
    }


def root_personal(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """調査の対象が個人の置き場なら {place: 置き場の見出し, path: 置き場から対象までのフォルダ名の並び}、違えば None。"""
    try:
        prefix = personal.root_prefix(get_meta(conn, "root"))
    except sqlite3.Error:
        return None
    if not prefix:
        return None
    return {"place": personal.place_name(prefix[0]), "path": list(prefix)}
