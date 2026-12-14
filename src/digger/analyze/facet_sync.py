"""利用者の群の修正をファイルの性質（file_facets）に反映する（Codex 第 2 回 上位 9）。

- 分析は群に関係する性質（project・subject・function・doctype）の自動の値を `analysis_auto_facets` にも残す
  （analysis_auto_groups と同じく分析の担当の表）。
- 修正の当て直し（overrides.materialize）のたびに `sync` を呼ぶ。自動の群と修正後の群で所属が違うファイル、
  前に直したファイル（meta `facet_sync_touched`）について、その種類の行を自動の値から作り直してから修正を当てる。
  - 案件（case）の群から外したファイル：その群の project を外す。
  - 事柄の件（ev:〈フォルダ〉）を却下したら、その project（e:〈フォルダ〉）を持つ資料すべてから外す（群に入らなかった資料も）。
  - 案件の群へ入れた・まとめで移ったファイル：その群の project を付ける（source=user、1.0）。
    名前だけの案件の群は、利用者の付けた名前を表示にする。
  - 版違い・案件・様式の群へ入れたファイルで、主題が近いファイルからの推定（neighbor／cluster）か無いものは、
    移った群の構成員の多数の主題・分野を付ける（source=user_group）。群から外したファイルの、群からの推定の主題は外す。
- 版違い・様式の群へ入れたファイルで、自分の根拠の文書の種類（doctype）が無いものは、その群の構成員の多数の種類を付ける
  （source=user_group）。群から外せば自動の値に戻る。
- 取り消せば自動の値に戻る（自動の値は消さないので）。
"""
from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from ..ledger import dumps, get_meta, loads, set_meta
from .common import CANDIDATE_PREFIX
from .facets import Facet, ensure_table

KINDS = ("project", "subject", "function", "doctype")
GROUP_KINDS = ("series", "case", "template")
_INFERRED = ("neighbor", "cluster", "user_group")


def ensure_aux(conn: sqlite3.Connection) -> None:
    ensure_table(conn)
    conn.execute("""CREATE TABLE IF NOT EXISTS analysis_auto_facets(
                      file_id INT, facet TEXT, value TEXT, label TEXT, score REAL, source TEXT, run_id INT,
                      PRIMARY KEY(file_id, facet, value))""")


def save_auto(conn: sqlite3.Connection) -> None:
    """分析の直後（file_facets を書いた後）に、群に関係する種類の自動の値を写す。"""
    ensure_aux(conn)
    conn.execute("DELETE FROM analysis_auto_facets")
    q = ",".join("?" * len(KINDS))
    conn.execute(f"INSERT INTO analysis_auto_facets SELECT file_id, facet, value, label, score, source, run_id "
                 f"FROM file_facets WHERE facet IN ({q})", KINDS)
    set_meta(conn, "facet_sync_touched", "[]")


def _membership(conn: sqlite3.Connection, auto: bool) -> dict[int, set[tuple[str, str]]]:
    out: dict[int, set[tuple[str, str]]] = defaultdict(set)
    q = ",".join("?" * len(GROUP_KINDS))
    if auto:
        rows = conn.execute(f"""SELECT m.file_id, m.kind, m.gkey FROM analysis_auto_members m
                                JOIN analysis_auto_groups g ON g.kind=m.kind AND g.gkey=m.gkey
                                WHERE m.kind IN ({q}) AND COALESCE(g.status, 'auto') != 'candidate'""", GROUP_KINDS)
    else:
        rows = conn.execute(f"""SELECT m.file_id, g.kind, g.gkey FROM group_members m JOIN groups g ON g.id=m.group_id
                                WHERE g.kind IN ({q}) AND g.status NOT IN ('dismissed', 'candidate')""", GROUP_KINDS)
    for fid, kind, gkey in rows:
        if not str(gkey).startswith(CANDIDATE_PREFIX):
            out[int(fid)].add((str(kind), str(gkey)))
    return out


def _project_value(gkey: str) -> str:
    """案件の群の鍵 → 資料の project の値。名前の件は「n:」を付け、事柄の件（ev:〈フォルダ〉）は「e:〈フォルダ〉」
    （対応は case.event_project_value だけで決める。Codex 第 27 回 中 11）。"""
    from .case import NAME_PREFIX, event_project_value
    return "n:" + gkey if gkey.startswith(NAME_PREFIX) else (event_project_value(gkey) or gkey)


def _dismissed_events(conn: sqlite3.Connection) -> tuple[set[str], dict[int, set[str]]]:
    """利用者が却下した事柄の件の project の値（e:〈フォルダ〉）。戻り値は（値を持つ資料すべてから外す値、資料 → その資料からだけ外す値）。
    - 確かな件（ev:）の却下、確かな件の無い事柄の候補（cand:ev:）の却下：その値を持つ資料すべてから外す（群に入らなかった資料も）
    - 確かな件のある事柄の候補だけの却下：広げる分の却下。候補の構成員のうち、確かな件に入っていない資料からだけ外す
    - 候補の採用で合流した候補（根拠 type adopted）・ほかの群にまとめた群（merged_into）は利用者の却下ではないので数えない
      （Codex 第 28 回 中 8。どちらも内部では status dismissed）"""
    from .case import event_project_value
    alive: set[str] = set()
    dismissed: list[tuple[int, str, str]] = []
    for gid, gkey, status, evj in conn.execute("SELECT id, gkey, status, evidence_json FROM groups WHERE kind='case'"):
        v = event_project_value(str(gkey))
        if not v:
            continue
        cand = str(gkey).startswith(CANDIDATE_PREFIX)
        if status != "dismissed":
            if not cand:
                alive.add(v)
            continue
        evd = loads(evj, {}) or {}
        if isinstance(evd, dict) and (evd.get("type") in ("adopted", "merged") or evd.get("merged_into")):
            continue
        dismissed.append((int(gid), str(gkey), v))
    drop_all: set[str] = set()
    drop_some: dict[int, set[str]] = defaultdict(set)
    whole = {v for _gid, gk, v in dismissed if not gk.startswith(CANDIDATE_PREFIX)}
    for gid, gkey, v in dismissed:
        if not gkey.startswith(CANDIDATE_PREFIX) or v not in alive:
            drop_all.add(v)
    body: dict[str, set[int]] = defaultdict(set)
    for gkey, fid in conn.execute("""SELECT g.gkey, m.file_id FROM groups g JOIN group_members m ON m.group_id=g.id
                                     WHERE g.kind='case' AND g.status != 'dismissed'"""):
        v = event_project_value(str(gkey))
        if v and not str(gkey).startswith(CANDIDATE_PREFIX):
            body[v].add(int(fid))
    for gid, gkey, v in dismissed:
        if gkey.startswith(CANDIDATE_PREFIX) and v in alive and v not in whole:
            for (fid,) in conn.execute("SELECT file_id FROM group_members WHERE group_id=?", (gid,)):
                if int(fid) not in body[v]:
                    drop_some[int(fid)].add(v)
    return drop_all, dict(drop_some)


def sync(conn: sqlite3.Connection) -> dict[str, int]:
    """修正後の群に合わせて、関係するファイルの project・subject・function・doctype を作り直す。戻り値は件数。"""
    ensure_aux(conn)
    if conn.execute("SELECT 1 FROM analysis_auto_facets LIMIT 1").fetchone() is None and \
            conn.execute("SELECT 1 FROM file_facets WHERE facet IN ('project','subject','function') LIMIT 1"
                         ).fetchone() is not None:
        return {"files": 0, "added": 0, "removed": 0}   # 自動の値の写しが無い古い台帳（次の分析で作られる）
    auto_m = _membership(conn, True)
    final_m = _membership(conn, False)
    touched_before = {int(x) for x in (loads(get_meta(conn, "facet_sync_touched") or "[]", []) or [])}
    changed = {fid for fid in set(auto_m) | set(final_m) if auto_m.get(fid, set()) != final_m.get(fid, set())}
    drop_ev, drop_some = _dismissed_events(conn)
    if drop_ev:
        q = ",".join("?" * len(drop_ev))
        changed |= {int(r[0]) for r in conn.execute(
            f"SELECT file_id FROM analysis_auto_facets WHERE facet='project' AND value IN ({q})", sorted(drop_ev))}
    changed |= set(drop_some)
    targets = changed | touched_before
    if not targets:
        return {"files": 0, "added": 0, "removed": 0}
    run_id = conn.execute("SELECT MAX(run_id) FROM analysis_auto_facets").fetchone()[0]
    # 群ごとの名前・構成員（案件の表示と、主題の多数決に使う）
    gname: dict[tuple[str, str], str] = {}
    for kind, gkey, uname, aname in conn.execute("SELECT kind, gkey, user_name, auto_name FROM groups"):
        gname[(str(kind), str(gkey))] = uname or aname or gkey
    members: dict[tuple[str, str], list[int]] = defaultdict(list)
    for fid, ks in final_m.items():
        for k in ks:
            members[k].append(fid)
    auto_rows: dict[int, list[Facet]] = defaultdict(list)
    proj_label: dict[str, str] = {}
    subj_of: dict[int, tuple[str, str]] = {}
    func_of: dict[int, tuple[str, str]] = {}
    doc_of: dict[int, tuple[str, str]] = {}
    for fid, facet, value, label, score, source in conn.execute(
            "SELECT file_id, facet, value, label, score, source FROM analysis_auto_facets"):
        if facet == "project":
            proj_label.setdefault(value, label)
        if fid in targets:
            auto_rows[fid].append(Facet(facet, value, label, score, source))
        if facet == "subject" and source not in _INFERRED and (fid not in subj_of):
            subj_of[fid] = (value, label)
        if facet == "function" and source not in _INFERRED and (fid not in func_of):
            func_of[fid] = (value, label)
        if facet == "doctype" and source not in _INFERRED and (fid not in doc_of):
            doc_of[fid] = (value, label)
    added = removed = 0
    rows: list[tuple] = []
    for fid in sorted(targets):
        fs = list(auto_rows.get(fid, []))
        a, f = auto_m.get(fid, set()), final_m.get(fid, set())
        gone, new = a - f, f - a
        drop = drop_ev | drop_some.get(fid, set())
        if drop:   # 却下した事柄の件の project は、構成員でなかった資料からも外す
            before = len(fs)
            fs = [x for x in fs if not (x.facet == "project" and x.value in drop)]
            removed += before - len(fs)
        # 案件
        for kind, gkey in gone:
            if kind == "case":
                v = _project_value(gkey)
                before = len(fs)
                fs = [x for x in fs if not (x.facet == "project" and x.value == v)]
                removed += before - len(fs)
        for kind, gkey in new:
            if kind == "case":
                v = _project_value(gkey)
                fs = [x for x in fs if not (x.facet == "project" and x.value == v)]
                lab = gname.get((kind, gkey)) if v.startswith("n:") else proj_label.get(v, gkey)
                fs.append(Facet("project", v, lab or v, 1.0, "user"))
                added += 1
        # 主題：群から外したら群からの推定を外し、群へ入れたら移った群の多数を付ける（自分の根拠があるものは変えない）
        own = any(x.facet == "subject" and x.source not in _INFERRED for x in fs)
        if gone and not own:
            before = len(fs)
            fs = [x for x in fs if not (x.facet in ("subject", "function") and x.source in _INFERRED)]
            removed += before - len(fs)
        if new and not own:
            votes: Counter[tuple[str, str]] = Counter()
            fvotes: Counter[tuple[str, str]] = Counter()
            for k in new:
                for m in members.get(k, []):
                    if m != fid and m in subj_of:
                        votes[subj_of[m]] += 1
                    if m != fid and m in func_of:
                        fvotes[func_of[m]] += 1
            if votes:
                (sv, sl), n = votes.most_common(1)[0]
                if n * 2 > sum(votes.values()):
                    fs = [x for x in fs if x.facet != "subject"]
                    fs.append(Facet("subject", sv, sl, 0.5, "user_group"))
                    added += 1
            if fvotes:
                (fv, fl), n = fvotes.most_common(1)[0]
                if n * 2 > sum(fvotes.values()):
                    fs = [x for x in fs if x.facet != "function"]
                    fs.append(Facet("function", fv, fl, 0.5, "user_group"))
        # 文書の種類：自分の根拠（名前・題名・本文）が無く、版違い・様式の群へ入れたら、その群の構成員の多数の種類
        if new and not any(x.facet == "doctype" for x in fs):
            dvotes: Counter[tuple[str, str]] = Counter()
            for k in new:
                if k[0] in ("series", "template"):
                    for m in members.get(k, []):
                        if m != fid and m in doc_of:
                            dvotes[doc_of[m]] += 1
            if dvotes:
                (dv, dl), n = dvotes.most_common(1)[0]
                if n * 2 > sum(dvotes.values()):
                    fs.append(Facet("doctype", dv, dl, 0.5, "user_group"))
                    added += 1
        seen: set[tuple[str, str]] = set()
        for x in fs:
            if (x.facet, x.value) in seen:
                continue
            seen.add((x.facet, x.value))
            rows.append((fid, x.facet, x.value, x.label, x.score, x.source, run_id))
    q = ",".join("?" * len(KINDS))
    ids = sorted(targets)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        conn.execute(f"DELETE FROM file_facets WHERE facet IN ({q}) AND file_id IN ({','.join('?' * len(chunk))})",
                     (*KINDS, *chunk))
    conn.executemany("INSERT OR REPLACE INTO file_facets(file_id, facet, value, label, score, source, run_id) "
                     "VALUES(?,?,?,?,?,?,?)", rows)
    set_meta(conn, "facet_sync_touched", dumps(sorted(changed)))
    return {"files": len(targets), "added": added, "removed": removed}
