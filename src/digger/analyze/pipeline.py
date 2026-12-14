"""分析の通し（設計 4 章・4.5・旧 8 章・9.3）：台帳だけを読み、特徴 → 4 つの判定と頻出語 → 命名 → 修正の適用 → 差分。

- 原本は読まない（入力は files・extracts・rules・overrides）。ルールか修正が変わったら、これをもう一度動かす。
- 書き込みは最後に 1 つの確定でまとめて行う（画面が途中の結果を見ない。中止されたら何も書かない）。
- 実行のたびに analysis_runs に件数・未解析・未分類・前回との差（種類ごとに件数と最大 50 件の例）を残す。
"""
from __future__ import annotations

import sqlite3
import time
from collections import Counter, defaultdict
from typing import Any

from .. import defaults, inventory, logs, retention
from ..ledger import current_generation, dumps, get_meta, loads, set_meta, utc_now
from ..personal import OWNER_FACET_VERSION
from . import affinity, case, describe, facet_sync, facets, features, naming, nonbusiness, overrides, similarity, terms
from .common import Group, ev, release_memory
from .pairs import PairContext
from .series import SeriesDetector
from .template import TemplateDetector

KIND_LABEL = {"dup": "完全重複", "series": "版違い・系列", "case": "同じ番号・名称を持つ資料", "template": "同一様式", "term": "名前の語",
              "record": "定期の記録"}


class _NullProgress:
    def update(self, **kw: Any) -> None:
        pass

    def check(self) -> None:
        pass


def detect(conn: sqlite3.Connection, settings: dict[str, Any], progress: Any = None, save_features: bool = False
           ) -> tuple[dict[int, features.FileFeat], list[Group], dict[str, Any]]:
    """判定だけ（台帳には書かない）。試験からも使う。save_features（_run から）：まとまりの判定の後、describe の前に
    特徴を台帳に書き、まとまりの判定だけが使う欄（labels・sketch・term_words）を放す（10 万件の最大メモリ。第 31 回）。
    書き込みは呼ぶ側と同じ取引の中（分析は成功したときだけ確定する）。"""
    p = progress or _NullProgress()
    rules = features.Rules.load(conn)
    t0 = time.monotonic()
    system: dict[int, nonbusiness.Verdict] = {}
    if settings.get("exclude_dev_files", True):
        system = nonbusiness.classify(features.current_files(conn))
    files = features.load_files(conn, rules, set(system))
    n = len(files)
    p.update(phase="analyze_features", done=0, total=n, current="", label="分析：特徴の計算（1/2）")

    def tick(i: int) -> None:
        if i % 200 == 0:
            p.update(done=i)
            p.check()
    lines = features.first_pass(conn, files, rules, settings, tick)
    boiler = features.boilerplate_lines(lines, n, settings)
    del lines
    p.update(phase="analyze_sketch", done=0, total=n, label="分析：特徴の計算（2/2）")
    cap, budget = int(settings["similarity_cache_files"]), int(settings["similarity_cache_shingles"])
    cache = similarity.ShingleCache(features.shingle_loader(conn, boiler, settings), cap, budget)
    features.second_pass(conn, files, boiler, settings, tick, cache=cache)
    t1 = time.monotonic()
    p.update(phase="analyze_groups", done=0, total=4, label="分析：まとまりの判定")
    ctx = PairContext(files, settings, cache)
    ctx.text = lambda fid: features.load_text(conn, fid)   # 記入欄だけが違う記録の見分け（series の T1）
    sd = SeriesDetector(ctx)
    # 完全重複だけの組は「版違い」「同一様式」で判断を求めない。
    def distinct(g: Group) -> bool:
        return len({files[i].sha256 or f"#{i}" for i in g.members if i in files}) >= 2

    series_groups = [g for g in sd.detect(p) if distinct(g)]
    p.update(done=1)
    p.check()
    series_of: dict[int, set[str]] = defaultdict(set)
    for g in series_groups:
        if g.status == "candidate" or g.kind != "series":
            continue   # 定期の記録（kind=record）は同一様式の判定を妨げない
        for fid in g.members:
            series_of[fid].add(g.gkey)
    template_groups = [g for g in TemplateDetector(ctx).detect(series_of, sd.pairs) if distinct(g)]
    del series_of
    p.update(done=2)
    p.check()
    term_groups = terms.detect(files, settings, rules.term_stoplist)
    p.update(done=3)
    records = {m for g in series_groups if g.kind == "record" and g.status != "candidate" for m in g.members}
    case_groups = case.detect(files, settings, {g.gkey for g in term_groups}, records)
    case_groups.extend(case.title_groups(files, case_groups, records))
    p.update(done=4)
    p.check()
    for g in series_groups + case_groups + template_groups + term_groups:
        if isinstance(g.evidence, dict) and g.evidence.get("text"):
            g.evidence["count"] = len(g.members)   # 文に埋めた件数（修正・写しの追加の後に文を合わせるため）
    propagate_dups(series_groups + case_groups + template_groups, files)
    # 同じファイルの写しだけでできた番号・名称の群は出さない（完全重複で分かる。Q18）
    case_groups = [g for g in case_groups if distinct(g)]
    # 組の判定で使った shingle の置き場（上限で約 200MB）と組の記録は、この後使わないので放してから次へ進む（設計 4.5・旧 15 章のメモリ）
    del ctx, sd, cache, records, term_groups
    if save_features:
        features.save(conn, files, rules.digest(settings))
        empty_labels: frozenset[str] = frozenset()
        for f in files.values():   # この後の段（describe・case・affinity・orgtopics・naming）は読まない
            f.labels, f.sketch, f.term_words = empty_labels, (), []
    release_memory()
    t2 = time.monotonic()
    p.update(phase="analyze_describe", done=0, total=n, label="分析：文書の種類・相手先・タグ")
    fy = int(settings.get("fiscal_year_start_month", 4) or 4)
    body_links: dict[str, list[int]] = {}
    desc = describe.describe(conn, files, series_groups + case_groups + template_groups, settings, fy, boiler,
                             system, tick, rules.raw, p.check, body_links)
    if body_links:
        case_groups = case_groups + case.body_key_groups(files, case_groups, body_links)
    if case.EVENT_CASES:
        case_groups = case_groups + case.event_groups(files, case_groups, desc)
    term_groups = terms.from_tags(files, desc)
    groups = series_groups + case_groups + template_groups + term_groups
    naming.apply(groups, files, desc)
    groups = link_candidates(groups, files)
    info = {"files": n, "boilerplate_lines": len(boiler), "rule_hash": rules.digest(settings),
            "model": {"series": "rules", "template": "rules"},   # 学習済みの判定は外した（第 21 回）。API の形は保つ
            "excluded_dev_files": len(system), "features_saved": save_features,
            "seconds": {"features": round(t1 - t0, 2), "groups": round(t2 - t1, 2),
                        "describe": round(time.monotonic() - t2, 2)}}
    info["desc"] = desc
    return files, groups, info


def diagnostics() -> list[dict[str, str]]:
    """分析の縮退の理由（結果が少ないのが、資料のせいか環境のせいかを分けるため。Codex 第 26 回 低 5）。"""
    out: list[dict[str, str]] = []
    if affinity.BODY_KEYS and not describe.body_keys_usable():
        out.append({"code": "body_keys_off", "text": "形態素の辞書を開けないため固有名詞が採れず、件の固有の鍵（名前・題名・本文の語の組）による"
                    "候補は作っていません"})
    return out


def link_candidates(groups: list[Group], files: dict[int, features.FileFeat]) -> list[Group]:
    """候補が既存のまとまり（同じ種類）を広げたものなら、そのまとまりに足す候補として書き直す（B4・Q17）。
    名前はまとまりと同じにし、根拠の文は「まとまり『X』に N 件を足す候補」と、足すファイルの根拠にする。
    採用すると既存のまとまりに合流する（overrides.materialize）。足すファイルの無い候補は出さない。"""
    autos: dict[str, list[Group]] = defaultdict(list)
    for g in groups:
        if g.status != "candidate" and g.kind in ("series", "case", "template"):
            autos[g.kind].append(g)
    # 構成員 → まとまり（種類ごと）の逆引き。候補ごとに全部のまとまりと比べない（Codex 第 26 回 重い箇所）
    where: dict[str, dict[int, list[int]]] = {k: defaultdict(list) for k in autos}
    for k, gs in autos.items():
        for j, a in enumerate(gs):
            for m in set(a.members):
                where[k][m].append(j)
    out: list[Group] = []
    for g in groups:
        if g.status != "candidate" or not autos.get(g.kind):
            out.append(g)
            continue
        hits: Counter[int] = Counter(j for m in set(g.members) for j in where[g.kind].get(m, ()))
        if not hits:
            out.append(g)
            continue
        gs = autos[g.kind]
        # 重なりの多いもの、同じなら小さいもの、それも同じなら先のもの（以前の max と同じ選び方）
        jb = max(hits, key=lambda j: (hits[j], -len(gs[j].members), -j))
        # 元の核（根拠の core）のある候補は、その核を広げる（重なりの多い別の件に寄せない。Codex 第 28 回 中 7）
        core = g.evidence.get("core") if isinstance(g.evidence, dict) else None
        jc = next((j for j in hits if gs[j].gkey == core), None) if core else None
        jb = jb if jc is None else jc
        best, ov = gs[jb], hits[jb]
        if ov < max(2, 0.5 * len(best.members)):
            out.append(g)
            continue
        bset = set(best.members)
        added = [i for i in g.members if i not in bset]
        if not added:
            continue   # まとまりと同じか、その一部だけの候補は出さない
        g.auto_name = best.auto_name
        names = "、".join(files[i].name for i in added[:3] if i in files) + (" ほか" if len(added) > 3 else "")
        why = [str(g.member_evidence[i].get("text")) for i in added[:2]
               if isinstance(g.member_evidence.get(i), dict) and g.member_evidence[i].get("text")]
        text = (f"まとまり「{best.auto_name}」（{len(best.members)} 件）に {len(added)} 件（{names}）を足す候補です。"
                + ("".join(f"{w}。" for w in why) if why else "") + "入れるかどうか確かめてください")
        base = g.evidence if isinstance(g.evidence, dict) else {}
        g.evidence = dict(base, text=text, extends=best.gkey, extends_name=best.auto_name, added=len(added),
                          add=added, count=len(g.members))   # add：採用で足す資料（overrides はこれだけを足す）
        out.append(g)
    return out


DUP_PROPAGATE_MAX = 50   # 1 つの群に 1 つの内容から広げる写しの数の上限（白紙の様式・共通の画像を大量に置いたもの。完全重複の群には全部出る）。
                         # 1 万件の写しを、それを 1 件含む群ごとに 1 万件ずつ足すと、10 万件で 1200 万件の構成員になる（第 27 回）


def propagate_dups(groups: list[Group], files: dict[int, features.FileFeat]) -> int:
    """完全重複の写しを、元が入った版違い・案件・様式の群にも入れる（内容が同じなので同じ群に属する）。
    版違いと様式は 1 ファイル 1 群なので、写しが既に同じ種類の別の群に入っていれば入れない。戻り値は加えた件数。"""
    by_hash: dict[str, list[int]] = defaultdict(list)
    for fid, f in files.items():
        if f.sha256:
            by_hash[f.sha256].append(fid)
    # ハッシュごとに構成員のリストを 1 つだけ持つ（ファイルごとに「自分以外の写し」の表を作ると、写し n 件で n² の参照になる。
    # Codex 第 26 回 高 3）。群ごとに、同じハッシュは最初の構成員の所で 1 回だけ処理する
    if not any(len(ids) >= 2 for ids in by_hash.values()):
        return 0
    taken: dict[str, set[int]] = defaultdict(set)
    for g in groups:
        if g.kind in ("series", "template") and g.status != "candidate":
            taken[g.kind].update(g.members)
    added = 0
    for g in groups:
        present = set(g.members)
        one_each = g.kind in ("series", "template") and g.status != "candidate"
        done: set[str] = set()
        out: list[int] = []
        for fid in g.members:
            out.append(fid)
            ff = files.get(fid)
            h = ff.sha256 if ff is not None else None
            if not h or h in done or len(by_hash.get(h, ())) < 2:
                continue
            done.add(h)
            new: list[int] = []
            for d in by_hash[h]:
                if d == fid or d in present or (one_each and d in taken[g.kind]):
                    continue
                if len(new) >= DUP_PROPAGATE_MAX:
                    # 写しが多すぎる組は、先頭（ID の順）から上限の数だけ広げ、総数を根拠に残す
                    # （上限の前後で、それまで広げていた分が消えない。Codex 第 27 回・第 28 回 低 2）
                    g.evidence.setdefault("dup_copies_skipped", []).append(
                        {"file_id": fid, "copies": len(by_hash[h]) - 1, "added": len(new)})
                    break
                present.add(d)
                if one_each:
                    taken[g.kind].add(d)
                g.member_evidence[d] = ev("sha256", "weak" if g.status == "candidate" else "certain",
                                          f"中身が「{files[fid].name}」と完全に同じ（中身の照合値が一致する写し）",
                                          copy_of=fid)
                new.append(d)
            out.extend(reversed(new))   # 以前と同じ並び（元の直後に、後の写しから先に）
            added += len(new)
        if len(out) != len(g.members):
            g.members[:] = out
    return added


def _snapshot(conn: sqlite3.Connection) -> dict[tuple[str, str], tuple[str, set[int]]]:
    snap: dict[tuple[str, str], tuple[str, set[int]]] = {}
    by_id: dict[int, tuple[str, str]] = {}
    for gid, kind, gkey, uname, aname, status in conn.execute(
            "SELECT id, kind, gkey, user_name, auto_name, status FROM groups"):
        if status == "dismissed":
            continue
        snap[(kind, gkey)] = (uname or aname or gkey, set())
        by_id[gid] = (kind, gkey)
    for gid, fid in conn.execute("SELECT group_id, file_id FROM group_members"):
        k = by_id.get(gid)
        if k is not None:
            snap[k][1].add(fid)
    return snap


def diff(before: dict[tuple[str, str], tuple[str, set[int]]], after: dict[tuple[str, str], tuple[str, set[int]]],
         paths: dict[int, str], max_examples: int) -> dict[str, Any]:
    """種類ごとに 加わった所属／外れた所属／新しい群／消えた群 の件数と例。"""
    out: dict[str, Any] = {}
    for kind in overrides.ALL_KINDS:
        b = {k: v for k, v in before.items() if k[0] == kind}
        a = {k: v for k, v in after.items() if k[0] == kind}
        added = removed = 0
        examples: list[dict[str, Any]] = []

        def ex(change: str, label: str, key: tuple[str, str], name: str, fid: int | None = None) -> None:
            if len(examples) < max_examples:
                d: dict[str, Any] = {"change": change, "change_label": label, "gkey": key[1], "group": name}
                if fid is not None:
                    d["file_id"] = fid
                    d["path"] = paths.get(fid)
                examples.append(d)
        new_groups = [k for k in a if k not in b]
        gone_groups = [k for k in b if k not in a]
        for k in sorted(new_groups):
            ex("new_group", "新しい群", k, a[k][0])
        for k in sorted(gone_groups):
            ex("removed_group", "消えた群", k, b[k][0])
        for k in sorted(set(a) | set(b)):
            ma = a[k][1] if k in a else set()
            mb = b[k][1] if k in b else set()
            name = (a.get(k) or b.get(k) or ("", set()))[0]
            for fid in sorted(ma - mb):
                added += 1
                if k in b:
                    ex("added_member", "加わったファイル", k, name, fid)
            for fid in sorted(mb - ma):
                removed += 1
                if k in a:
                    ex("removed_member", "外れたファイル", k, name, fid)
        out[kind] = {"label": KIND_LABEL[kind], "added_members": added, "removed_members": removed,
                     "new_groups": len(new_groups), "removed_groups": len(gone_groups), "examples": examples}
    out["changed"] = any(v["added_members"] or v["removed_members"] or v["new_groups"] or v["removed_groups"]
                         for k, v in out.items() if isinstance(v, dict))
    return out


def write_auto(conn: sqlite3.Connection, groups: list[Group]) -> None:
    overrides.ensure_tables(conn)
    conn.execute("DELETE FROM analysis_auto_groups")
    conn.execute("DELETE FROM analysis_auto_members")
    gr = [(g.kind, g.gkey, g.auto_name, dumps(g.evidence), gi, g.status) for gi, g in enumerate(groups)]

    def members() -> Any:   # 所属は 1 行ずつ渡す（10 万件で数十万行を一度に持たない）
        for g in groups:
            reps = set(g.reps[:3])
            for oi, fid in enumerate(g.members):
                yield (g.kind, g.gkey, fid, "rep" if fid in reps else "member", dumps(g.member_evidence.get(fid)), oi)
    conn.executemany("""INSERT INTO analysis_auto_groups(kind, gkey, auto_name, evidence_json, ord, status)
                        VALUES(?,?,?,?,?,?)""", gr)
    conn.executemany("""INSERT INTO analysis_auto_members(kind, gkey, file_id, role, evidence_json, ord)
                        VALUES(?,?,?,?,?,?)""", members())


def run(conn: sqlite3.Connection, progress: Any = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """分析ジョブの本体。戻り値は analysis_runs の要約。
    分類はモジュールの共有の変数を使うので、プロセスの中で整理案づくり・ほかの分析と同時には動かさない
    （ジョブの管理を通らない CLI でも同じ。jobs.compute_section）。"""
    from ..jobs import Progress, compute_section
    p = progress or _NullProgress()
    with compute_section("分析"):
        conn.execute("SAVEPOINT analysis_write")
        try:
            result = _run(conn, p, params)
            if isinstance(p, Progress):
                p.begin_commit()
            else:
                p.check()
            conn.commit()
        except BaseException:
            conn.execute("ROLLBACK TO analysis_write")
            conn.execute("RELEASE analysis_write")
            raise
        p.update(done=1)
        return result


def _run(conn: sqlite3.Connection, progress: Any = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
    p = progress or _NullProgress()
    log = logs.get("analyze")
    settings = defaults.effective(conn)
    for k in settings.get("_retired", ()):
        log.warning("設定 %s は使いません（読み捨て）：%s", k, defaults.RETIRED[k])
    started = utc_now()
    t0 = time.monotonic()
    files, groups, info = detect(conn, settings, p, save_features=True)
    p.update(phase="analyze_write", done=0, total=1, label="分析：結果の書き込み")
    p.check()
    paths = {fid: f.rel_path for fid, f in files.items()}
    before = _snapshot(conn)
    if info.get("features_saved"):
        features.save_terms(conn, files)   # 名前の語（terms.from_tags が describe の後に決める）だけ書き直す
    else:
        features.save(conn, files, info["rule_hash"])
    run_id = conn.execute("INSERT INTO analysis_runs(started_at, rule_hash) VALUES(?, ?)",
                          (started, info["rule_hash"])).lastrowid
    n_facets = facets.write(conn, describe.facets_by_file(info["desc"]), run_id)
    # ファイルごとの特徴と性質は書き終えたので放す（群の書き込みと修正の当て直しと同時に持たない。15 章のメモリ）
    del info["desc"], files
    write_auto(conn, groups)
    del groups
    p.check()
    applied = overrides.materialize(conn, run_id)
    retention.reconcile(conn)
    facet_sync.save_auto(conn)
    facet_sync.sync(conn)   # 修正で群の所属が変わったファイルの案件・主題
    after = _snapshot(conn)
    d = diff(before, after, paths, int(settings["analysis_diff_max_examples"]))
    conn.execute("UPDATE analysis_runs SET finished_at=? WHERE id=?", (utc_now(), run_id))
    s = inventory.summary(conn)
    summary = {
        "run_id": run_id,
        "files": info["files"],
        "groups": s["groups"],
        "unanalyzed": s["unanalyzed"],
        "unclassified_count": s["totals"]["unclassified_count"],
        "term_only_count": s["totals"]["term_only_count"],
        "unapplied_overrides": applied["unapplied"],
        "applied_overrides": applied["applied"],
        "boilerplate_lines": info["boilerplate_lines"],
        "excluded_dev_files": info["excluded_dev_files"],
        "facets": n_facets,
        "model": info["model"],
        "scan_generation": current_generation(conn),
        "seconds": dict(info["seconds"], total=round(time.monotonic() - t0, 2)),
        "diagnostics": diagnostics(),
    }
    conn.execute("UPDATE analysis_runs SET summary_json=?, diff_json=? WHERE id=?", (dumps(summary), dumps(d), run_id))
    set_meta(conn, "analyzed_at", utc_now())
    set_meta(conn, "analysis_scan_generation", current_generation(conn))
    set_meta(conn, "analysis_rule_hash", info["rule_hash"])
    set_meta(conn, "owner_facet_version", OWNER_FACET_VERSION)   # 持ち主（facet owner）を付ける版の分析か（Codex 第 26 回 中10）
    if get_meta(conn, "phase") in ("scanned", "analyzed"):
        set_meta(conn, "phase", "analyzed")
    log.info("分析を終了：run %s、%s 件、群 %s、%.1f 秒", run_id, info["files"],
             {k: v.get("groups") for k, v in s["groups"].items()}, time.monotonic() - t0)
    return dict(summary, diff={k: ({kk: vv for kk, vv in v.items() if kk != "examples"} if isinstance(v, dict) else v)
                               for k, v in d.items()})


def reapply(conn: sqlite3.Connection) -> dict[str, Any]:
    """修正だけを当て直す（分析はやり直さない）。group_edit / override_undo から呼ぶ。確定は呼んだ側。
    最後の分析の要約にある「適用できなかった修正」も今の状態に書き換える。"""
    res = overrides.materialize(conn, None)
    retention.reconcile(conn)
    res["facets"] = facet_sync.sync(conn)
    last = conn.execute("SELECT id, summary_json FROM analysis_runs WHERE finished_at IS NOT NULL "
                        "ORDER BY id DESC LIMIT 1").fetchone()
    if last is not None:
        s = loads(last[1], {}) or {}
        s["unapplied_overrides"] = res["unapplied"]
        s["applied_overrides"] = res["applied"]
        conn.execute("UPDATE analysis_runs SET summary_json=? WHERE id=?", (dumps(s), last[0]))
    return res


def stale_reason(conn: sqlite3.Connection) -> str | None:
    """前回の分析の後に走査かルールが変わっていれば、その理由。"""
    if get_meta(conn, "analyzed_at") is None:
        return "not_analyzed"
    if str(get_meta(conn, "analysis_scan_generation")) != str(current_generation(conn)):
        return "rescanned"
    settings = defaults.effective(conn)
    if features.Rules.load(conn).digest(settings) != get_meta(conn, "analysis_rule_hash"):
        return "rules_changed"
    return None
