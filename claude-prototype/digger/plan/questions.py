"""利用者に聞く判断（compose.CHOICES）の質問を、調査の中身に合わせて作る。

答えごとに整理案を実際に組み立てて比べ、
- 答えを変えても構成（ファイルごとの置き場所）がほとんど変わらない質問は出さない（skipped に理由つき）
- 選択肢ごとに「この調査ではこうなる」の具体例（その答えでだけできるフォルダの名前を 2〜3 個）と、
  今の答えと比べて置き場所の変わるファイルの数を付ける
既定（default）は整理案の組み立て方（@work・@year・@dept など）の既定。
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from typing import Any

from ..errors import ApiError
from ..ledger import current_generation
from . import compose, facets, materials, store

# 例に出さないいちばん上のフォルダ（行き場の無い資料・個人の資料・システム・保留）
_NOT_EXAMPLE = {"unsorted", "personal", "system", "sysdir", "hold"}
# 置き場所の変わるファイルがこの割合より少なければ「構成が変わらない」とみなす
SAME_SHARE = 0.02
EXAMPLES = 3
TOP_LIST = 4
# 利用者が見て分かる違い：いちばん上か 2 段目のフォルダ（この件数以上のもの）の顔ぶれが変わること（N13）
VISIBLE_MIN_FILES = 3

# いちばん上の分野が元の部署・業務のフォルダから作られている調査での言い方（N1・N13）。どちらの答えでも
# いちばん上は元のフォルダの名前になり、違いは「置き場所の違う資料を動かすか」なので、その違いを聞く
ORG_TEXT: dict[str, dict[str, Any]] = {
    "top": {
        "question": "元のフォルダにある資料を、中身に合わせて置き直しますか",
        "description": ("この調査のいちばん上のフォルダは、どちらの答えでも元の部署・業務のフォルダ（{tops}など）を"
                        "もとにします。違うのは、別のフォルダや置き場（ダウンロード・個人のフォルダなど）にある資料を、"
                        "中身の近いフォルダへ動かすかどうかです。"),
        "choices": {"function": ("中身に合わせて置き直す",
                                 "ほかの部署のフォルダや置き場にあった資料も、中身の近いフォルダへ移します"),
                    "dept": ("元のフォルダのまま",
                             "元の部署・業務のフォルダにある資料は動かさず、その中を整えます。置き場の資料だけ戻します")},
    },
}
# 元のフォルダから作った分野の調査では「仕事の種類」を「いちばん上のフォルダ」と言い換える
_ORG_WORDS = (("仕事の種類（部署）のフォルダ", "いちばん上のフォルダ"), ("仕事の種類や部署の中に置く", "いちばん上のフォルダの中に置く"),
              ("仕事の種類や部署", "いちばん上のフォルダ"), ("仕事の種類（部署）", "いちばん上のフォルダ"),
              ("仕事の種類のフォルダ", "いちばん上のフォルダ"), ("仕事の種類", "いちばん上のフォルダ"))

# 組み立てた結果の使い回し（同じ調査・同じ分析・同じ直し・同じ答えなら同じ構成になる）
_CACHE: dict[tuple, dict[str, Any]] = {}
_CACHE_MAX = 8

LPath = tuple[tuple[str, str], ...]   # (軸, 表示名) の並び


def _static_skips(conn: sqlite3.Connection) -> dict[str, str]:
    """組み立てる前に分かる「聞く意味が無い」もの（数えるだけで分かる）。"""
    run = conn.execute("SELECT MAX(run_id) FROM file_facets").fetchone()[0]

    def count(sql: str) -> int:
        return int(conn.execute(sql.replace("{run}", "?"), (run,)).fetchone()[0] or 0)
    files = count("SELECT COUNT(DISTINCT file_id) FROM file_facets WHERE run_id={run}") or 1
    funcs = count("SELECT COUNT(DISTINCT value) FROM file_facets WHERE run_id={run} AND facet='function'")
    tops = int(conn.execute("""SELECT COUNT(DISTINCT CASE WHEN instr(rel_path,'/')>0
                                 THEN substr(rel_path,1,instr(rel_path,'/')-1) END) FROM files""").fetchone()[0] or 0)
    cases = count("""SELECT COUNT(*) FROM (SELECT value FROM file_facets WHERE run_id={run} AND facet='project'
                     AND value NOT LIKE 'e:%' GROUP BY value HAVING COUNT(DISTINCT file_id) >= 2)""")
    dated = count("SELECT COUNT(DISTINCT file_id) FROM file_facets WHERE run_id={run} AND facet='period'")
    years = count("SELECT COUNT(DISTINCT value) FROM file_facets WHERE run_id={run} AND facet='period'")
    subs = count("SELECT COUNT(DISTINCT value) FROM file_facets WHERE run_id={run} AND facet='subject'")
    why_not: dict[str, str] = {}
    if funcs < 2 or tops < 2:
        why_not["top"] = "仕事の種類か、元の部署のフォルダが 1 つしかないため、分け方に違いが出ません"
    if cases == 0:
        why_not["cases"] = "番号のある案件が見つからないため"
    if years < 2 or dated * 5 < files:
        why_not["year"] = "日付の分かる資料が少ないか、年度が 1 つだけのため"
    if subs == 0:
        why_not["grain"] = "仕事の種類の中を分ける手がかりが無いため"
    if not conn.execute("""SELECT 1 FROM groups WHERE kind='record'
                           AND COALESCE(status,'auto') NOT IN ('dismissed','candidate') LIMIT 1""").fetchone():
        why_not["records"] = "定期の記録が見つからないため"
    return why_not


def _label(plan: compose.Plan, paths: dict[int, compose.Path]) -> dict[int, LPath]:
    return {fid: tuple((a, plan.labels.get((a, v), v)) for a, v in p) for fid, p in paths.items()}


def _paths(u: facets.Universe, mats: dict, style: str, rules: list[dict],
           ch: dict[str, str]) -> tuple[dict[int, LPath], compose.Plan, compose.Composer]:
    plan, c = compose.compose(u, mats, style, rules, ch)
    return _label(plan, plan.paths), plan, c


def _year_variant(plan: compose.Plan, c: compose.Composer, value: str) -> tuple[dict[int, LPath], Counter[str]]:
    """年度の段だけを変えた構成を、組み立て直さずに作る（年度の段は組み立ての最後に足すだけなので、
    今の構成から年度の段を外して付け直す）。返すのは構成と、年度のフォルダに入るファイルの根拠の数。"""
    tree = {fid: tuple(x for x in p if x[0] != "fy") for fid, p in plan.paths.items()}
    c.year_src = {}
    if value == "top":
        tree = c._by_year(tree)
    elif value == "second":
        tree = c._by_year(tree, depth=1)
    return _label(plan, tree), Counter(c.year_src.values())


_FOLDERS_MEMO: dict[tuple[int, int], tuple[dict, Counter]] = {}


def _folders(paths: dict[int, LPath], depth: int) -> Counter[tuple[str, ...]]:
    """深さ depth のフォルダ（表示名の並び）→ 下にあるファイルの数。行き場の無い資料などは数えない。
    同じ構成について何度も数えるので、組み立ての 1 回分だけ覚えておく（_build の終わりで消す）。"""
    hit = _FOLDERS_MEMO.get((id(paths), depth))
    if hit is not None and hit[0] is paths:
        return hit[1]
    c: Counter[tuple[str, ...]] = Counter()
    for p in paths.values():
        if len(p) >= depth and p[0][0] not in _NOT_EXAMPLE:
            c[tuple(lab for _, lab in p[:depth])] += 1
    _FOLDERS_MEMO[(id(paths), depth)] = (paths, c)
    return c


def _moved(a: dict[int, LPath], b: dict[int, LPath]) -> int:
    def labels(p: LPath | None) -> tuple[str, ...] | None:
        return tuple(lab for _, lab in p) if p is not None else None
    return sum(1 for f in set(a) | set(b) if labels(a.get(f)) != labels(b.get(f)))


def _shown(name: str) -> bool:
    """例に出してよいいちばん上の名前か（置き場・個人のフォルダの名前は出さない。年度は出す）。"""
    return materials.classify(name) in ("meaningful", "time")


def _plain(name: str, places: set[str]) -> bool:
    """例に出してよい名前か：置き場・個人のフォルダの名前（「OneDrive - …」「個人」「ダウンロード」）や、
    元のいちばん上のフォルダの名前がほかのフォルダの中に出てきたもの（「総務部／開発部」）は例にしない（N13）。"""
    return materials.classify(name) == "meaningful" and materials.fold(name) not in places


def _examples(mine: dict[int, LPath], others: list[dict[int, LPath]],
              places: set[str] = frozenset()) -> tuple[list[str], list[str]]:  # type: ignore[assignment]
    """この答えでだけできるフォルダを、いちばん上（ファイルの多い順）から 3 個まで、足りなければ 2 段目で補う。
    2 段目は親と同じ名前のもの・置き場の名前を例にしない。返すのは（いちばん上の例, 2 段目の例）。"""
    out: list[list[str]] = []
    for depth in (1, 2):
        seen: set[tuple[str, ...]] = set()
        for o in others:
            seen |= set(_folders(o, depth))
        room = EXAMPLES - sum(len(x) for x in out)
        own = [k for k, _ in _folders(mine, depth).most_common()
               if k not in seen and (depth == 1 or k[-1] != k[-2])
               and _shown(k[0])
               and (depth == 1 or _plain(k[-1], places))]
        out.append(["／".join(k) for k in own[:max(0, room)]])
    return out[0], out[1]


def _tops(paths: dict[int, LPath], n: int = EXAMPLES) -> list[str]:
    return ["／".join(k) for k, _ in _folders(paths, 1).most_common(n)]


def _roster(paths: dict[int, LPath]) -> set[tuple[str, ...]]:
    """利用者に見える顔ぶれ：いちばん上と 2 段目のフォルダのうち、VISIBLE_MIN_FILES 件以上のもの。"""
    return {k for d in (1, 2) for k, n in _folders(paths, d).items() if n >= VISIBLE_MIN_FILES}


def _visible_change(a: dict[int, LPath], b: dict[int, LPath]) -> int:
    """顔ぶれの違い（いちばん上の違いは 2 つ分に数える）。"""
    ra, rb = _roster(a), _roster(b)
    return sum(2 if len(k) == 1 else 1 for k in ra ^ rb)


def _quote(xs: list[str]) -> str:
    return "「" + "」「".join(xs) + "」"


def _example_text(top: list[str], sub: list[str], tops: list[str], moved: int, total: int, is_current: bool) -> str:
    """例の文：実際のいちばん上のフォルダを並べ、この答えでだけできるフォルダと、置き場所の変わる件数（割合）を書く。"""
    if top and not is_current:
        head = f"いちばん上に{_quote(top)}" + (f"、中に{_quote(sub)}" if sub else "") + "などができます"
    else:
        parts = [f"いちばん上は{_quote(tops)}など"] if tops else []
        if sub and not is_current:
            parts.append(f"中に{_quote(sub)}などができます")
        head = "。".join(parts)
    if is_current:
        tail = "（今の答え）"
    else:
        pct = round(moved * 100 / total) if total else 0
        tail = f"（置き場所が変わるのは {moved} 件、全体の {pct}%）"
    return f"この調査では、{head}{tail}" if head else f"この調査では、{tail.strip('（）')}"


def _cache_key(conn: sqlite3.Connection, style: str, current: dict[str, str], rules: list[dict]) -> tuple:
    """使い回しの鍵：調査（台帳のパス）・走査の世代と今あるファイル・分析の回・設定・分析の直し（overrides）・
    組み立て方・答え・整理案の直し。どれかが変われば作り直す。"""
    db = next((str(r[2]) for r in conn.execute("PRAGMA database_list") if r[1] == "main"), "")
    run = conn.execute("SELECT MAX(run_id) FROM file_facets").fetchone()[0]
    gen = current_generation(conn)
    nf = conn.execute("SELECT COUNT(*), MAX(id), SUM(id) FROM files WHERE seen_gen=?", (gen,)).fetchone()
    ov = conn.execute("SELECT COUNT(*), MAX(id) FROM overrides WHERE active=1").fetchone()
    st = json.dumps(store.settings(conn), sort_keys=True, ensure_ascii=False, default=str)
    return (db, run, gen, tuple(nf), tuple(ov), st, style, json.dumps(current, sort_keys=True),
            json.dumps([(r["id"], r["kind"], r["payload"]) for r in rules], sort_keys=True, ensure_ascii=False))


def cache_key(conn: sqlite3.Connection, style: str, choices: dict[str, str] | None,
              rules: list[dict] | None) -> tuple:
    return _cache_key(conn, style, compose.resolve_choices(style, choices), rules or [])


def cached(conn: sqlite3.Connection, style: str, choices: dict[str, str] | None, rules: list[dict] | None,
           current_given: bool = False) -> dict[str, Any] | None:
    """作ってある結果があれば返す（無ければ None）。"""
    out = _CACHE.get(cache_key(conn, style, choices, rules))
    return _finish(out, current_given) if out is not None else None


def _finish(out: dict[str, Any], current_given: bool) -> dict[str, Any]:
    res = json.loads(json.dumps(out))
    if not current_given:
        for it in res["items"]:
            it["current"] = None
    return res


def questions(conn: sqlite3.Connection, style: str = "work", choices: dict[str, str] | None = None,
              rules: list[dict] | None = None, current_given: bool = False,
              progress: Any = None) -> dict[str, Any]:
    """質問の一覧。style は整理案の組み立て方（既定はその組み立て方のもの）、choices は今の答え（未指定は既定）。
    progress（ジョブの進み具合）を渡すと、組み立てるたびに進み具合を書き、取り消しを見る。"""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='file_facets'").fetchone():
        raise ApiError("not_analyzed", "まとまりの分析が終わると、整理の分け方の質問を出せます")
    if style not in compose.STYLE_LABELS:
        raise ApiError("bad_params", "組み立て方が正しくありません")
    default = compose.default_choices(style)
    current = compose.resolve_choices(style, choices)
    rules = rules or []
    key = _cache_key(conn, style, current, rules)
    if key in _CACHE:
        out = _CACHE[key]
    else:
        try:
            out = _build(conn, style, current, default, rules, progress)
        finally:
            _FOLDERS_MEMO.clear()
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = out
    return _finish(out, current_given)


def _year_caution(src: Counter[str], total: int) -> str | None:
    """年度のフォルダに入るファイルの根拠が、更新日時だけのものが半分を超えるときの注意。"""
    n = sum(v for k, v in src.items() if k != "none")
    m = src.get("mtime", 0)
    bad = src.get("mtime_bad", 0)
    if bad and bad * 2 >= max(1, n):
        return (f"日付の分からない資料 {bad} 件の更新日時が同じ時期にそろっていて（複製や移行の疑い）、年度の"
                "手がかりになりません。年度で分けると「年度不明」に多く入るので、おすすめしません")
    if m * 2 > max(1, n):
        return (f"年度のフォルダに入る {n} 件のうち {m} 件は、名前や本文に日付が無く、ファイルの更新日時から年度を"
                "推すことになります。更新日時は保存し直しや複製で変わるので、年度で分けることはおすすめしません")
    return None


def _build(conn: sqlite3.Connection, style: str, current: dict[str, str], default: dict[str, str],
           rules: list[dict], progress: Any = None) -> dict[str, Any]:
    why_not = _static_skips(conn)
    todo = 1 + sum(len(q["choices"]) - 1 for qid, q in compose.CHOICES.items()
                   if qid not in why_not and qid != "year")
    step = [0]

    def tick(label: str) -> None:
        if progress is not None:
            progress.check()
            progress.update(phase="plan_questions", done=step[0], total=todo, label="分け方の質問の下調べ",
                            current=label)
        step[0] += 1
    tick("材料を読む")
    u = facets.load(conn, store.settings(conn))
    mats = materials.load(conn, u)
    base, bplan, bcomp = _paths(u, mats, style, rules, current)
    total = len(base)
    same_at = max(1, int(total * SAME_SHARE + 0.999))
    org = bcomp.top_origin == "folder"
    # 元のいちばん上のフォルダの名前（ほかのフォルダの中に出てきたら例にしない）
    places = {materials.fold(f.rel_path.split("/")[0]) for f in u.files.values() if "/" in f.rel_path}
    items: list[dict[str, Any]] = []
    for qid, q0 in compose.CHOICES.items():
        calendar = False
        if qid in why_not:
            continue
        q = _worded(q0, qid, org, base, bplan)
        variants: dict[str, dict[int, LPath]] = {}
        moved: dict[str, int] = {}
        year_src: dict[str, Counter[str]] = {}
        for value, lab, _d in q["choices"]:
            if value == current[qid] and qid != "year":
                variants[value] = base
            elif qid == "year":
                derived, year_src[value] = _year_variant(bplan, bcomp, value)
                variants[value] = base if value == current[qid] else derived
            else:
                tick(f"{q['question']}：{lab}")
                variants[value] = _paths(u, mats, style, rules, {**current, qid: value})[0]
            moved[value] = _moved(base, variants[value])
        if qid == "records":
            if not any(moved.values()):      # 記録は案件・相手先と重なる回が 1 件でもあれば聞く
                why_not[qid] = "この調査では、案件や相手先のフォルダに入る定期の記録の回が無いため"
                continue
        elif all(n < same_at for n in moved.values()) or \
                all(_visible_change(base, p) < 2 for p in variants.values()):
            why_not[qid] = "この調査では、どの答えを選んでも、いちばん上と 2 段目のフォルダの顔ぶれがほとんど変わらないため"
            continue
        if qid == "year":
            # 年度でなく暦年で分ける調査（4 月始まりの資料が少ない）では、言い方を「年」にする
            yl = [lab for p in variants.get("top", {}).values() for a, lab in p[:1] if a == "fy"]
            calendar = bool(yl) and not any(x.endswith("年度") for x in yl)
            if calendar:
                q = _calendar(q)
        top_sets = [set(_folders(p, 1)) for p in variants.values()]
        shared = set.intersection(*top_sets)
        union = set.union(*top_sets)
        out_choices = []
        for value, lab, desc in q["choices"]:
            same = moved[value] < same_at and value != current[qid]
            others = [p for v, p in variants.items() if v != value]
            top, sub = _examples(variants[value], others, places) if not same else ([], [])
            tops_now = [t for t in _tops(variants[value], TOP_LIST + 2) if _shown(t)][:TOP_LIST]
            text = ("この調査では、今の答えとほとんど同じ構成になります" if same else
                    _example_text(top, sub, tops_now, moved[value], total, value == current[qid]))
            ch: dict[str, Any] = {"value": value, "label": lab, "description": desc, "example": text,
                                  "example_top_folders": top, "example_sub_folders": sub, "top_folders": tops_now,
                                  "moved_files": moved[value],
                                  "moved_share": round(moved[value] / total, 3) if total else 0.0,
                                  "same_as_current": same}
            src = year_src.get(value)
            if src is not None and value != "none":
                n = sum(v for k, v in src.items() if k != "none")
                ch["year_files"] = n
                ch["year_from_mtime"] = src.get("mtime", 0)
                ch["year_unknown"] = src.get("none", 0) + src.get("mtime_bad", 0)
                if src.get("mtime"):
                    ch["example"] = text + f"。年度のフォルダに入る {n} 件のうち {src['mtime']} 件は、ファイルの更新日時から年度を推します"
                if src.get("mtime_bad"):
                    ch["example"] += (f"。{src['mtime_bad']} 件は更新日時が同じ時期にそろっていて（複製や移行の疑い）、"
                                      "「年度不明」に入ります")
            out_choices.append(ch)
        # どの答えでもいちばん上の名前が同じなら、その 1 文を出す（違いは中の分け方）。いちばん上の分け方の質問では
        # 言い方で違いを説明しているので出さない
        note = ("この調査では、どの答えでもいちばん上のフォルダはほぼ同じです。違うのは中の分け方です"
                if qid != "top" and union and len(shared) * 3 >= len(union) * 2 else None)
        item = {"id": qid, "question": q["question"], "description": q["description"],
                "note": note, "choices": out_choices, "default": default[qid], "current": current[qid],
                "files": total, "caution": None, "recommended": default[qid]}
        if qid == "year":
            caution = _year_caution(year_src.get("top") or Counter(), total)
            if caution:
                item["caution"] = caution
                item["description"] = caution + "。" + q["description"]
                item["recommended"] = "none"
        if qid == "year" and calendar:
            item["description"] = item["description"].replace("年度", "年")
            item["caution"] = item["caution"].replace("年度", "年") if item["caution"] else None
            for ch in out_choices:
                ch["example"] = ch["example"].replace("年度", "年")
        items.append(item)
    if progress is not None:
        progress.update(done=todo, total=todo)
    return {"style": style, "top_origin": bcomp.top_origin or None, "items": items,
            "skipped": [{"id": k, "reason": v} for k, v in why_not.items()]}


def _worded(q: dict[str, Any], qid: str, org: bool, base: dict[int, LPath], plan: compose.Plan) -> dict[str, Any]:
    """質問の言い方を、この調査で実際にできる構成に合わせる。choices は (値, 名前, 説明) の並び。"""
    out = {"question": q["question"], "description": q["description"], "choices": list(q["choices"])}
    if org:
        ot = ORG_TEXT.get(qid)
        if ot is not None:
            tops = [t for t in _tops(base, TOP_LIST + 2) if _shown(t)][:TOP_LIST]
            out["question"] = ot["question"]
            out["description"] = ot["description"].format(tops=_quote(tops) if tops else "")
            out["choices"] = [(v, *ot["choices"].get(v, (lab, d))) for v, lab, d in q["choices"]]
        else:
            def sub(s: str) -> str:
                for a, b in _ORG_WORDS:
                    s = s.replace(a, b)
                return s
            out["question"] = sub(out["question"])
            out["description"] = sub(out["description"])
            out["choices"] = [(v, sub(lab), sub(d)) for v, lab, d in out["choices"]]
    if qid == "grain":
        # 説明の例は、この調査の 2 段目のフォルダから取る（無い名前を例にしない）
        ex = [k for k, _n in _folders(base, 2).most_common()
              if k[0] != k[1] and materials.classify(k[0]) == "meaningful" and materials.classify(k[1]) == "meaningful"]
        if ex:
            out["description"] = re.sub(r"「[^」]*」のように", f"「{'／'.join(ex[0])}」のように", out["description"])
    return out


def _calendar(q: dict[str, Any]) -> dict[str, Any]:
    def sub(s: str) -> str:
        return s.replace("年度", "年")
    return {"question": sub(q["question"]), "description": sub(q["description"]),
            "choices": [(v, sub(lab), sub(d)) for v, lab, d in q["choices"]]}
