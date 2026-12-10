"""利用者への少ない質問で分野・主題・自分の組織を直す（質問の生成と答えの適用）。

利用者に辞書を書かせない。Digger が質問の候補を出し、利用者は選ぶだけ（「どれでもない／分からない」は必ず選べ、
選べば何も変えない）。生成 AI・学習済みモデルは使わない。設定 `ask_questions`（既定 False）が偽なら何もしない
（分析の結果は今と同じ）。真でも答えが 0 件なら結果は同じ（質問の候補を台帳に書くだけ）。

質問の型（evalkit/simuser.py の JSON の形）：
- term_topic（level=leaf）。内部の種類 kind：
  - move：名前・題名・見出しの句 t が、今は 2 つ以上の主題（分野／主題の組）に分かれて付いている。「t の資料はどれに置きますか」。
    選択肢は今 t の資料がある主題（例のファイル付き）。答えの主題へ t の資料をそろえる。
  - split：句 t の資料がすべて 1 つの主題 C にあり、C のほかの資料と中身が離れている。「t の資料は C（ほかの資料の例）と
    同じ種類ですか」。選択肢は C のほかの資料と、近いほかの主題。「どれでもない」なら t の資料を C から分けて主題「t」にする。
- party：多く出る名前が自分の組織（発行元）か相手先か。答えで自分の組織の判定（describe の own）を上書きする。

答えは台帳の meta（ask_answers）に、質問の写しと一緒に残す（取り消しは revoked）。次の分析で、その時点の結果に当て直す
（句の資料・例のファイルのパスで解決するので、ファイルが増えても同じ答えが効く＝波及）。1 問の波及は SPREAD_MAX 件まで。
答えは分析の出口（orgtopics の結果・own の判定）だけを直す。利用者が直した値（修正 overrides）はこの後で当て直されるので動かない。

質問の順位：影響する件数 I × 迷い U × 例の一貫性 P × 句の特有さ（list_questions）。選んだ質問の影響と重なる分は引いて付け直す。
"""
from __future__ import annotations

import hashlib
import heapq
import math
import random
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any

from ..ledger import dumps, get_meta, loads, set_meta, utc_now
from . import _diag, orgtopics, taxonomy, textkit
from .facets import Facet

META_Q = "ask_questions"
META_A = "ask_answers"
META_T = "ask_trace"   # 答え（分類）ごとに動かした資料（答えの追跡。整理案のどの段で消えたかを照合する）

MIN_DF = 3            # 句の資料の数の下限
MAX_DF_SHARE = 0.2    # 全体のこの割合を超える資料に出る句は聞かない（一般の語）
MAX_TERMS = 3000      # 句の候補の上限（文書頻度の大きい順。10 万件のメモリ）
MAX_FILES = 2000      # 句ごとに持つファイルの上限
MAX_CANDS = 200       # 台帳に残す質問の候補の上限
KEEP_FIDS = 400       # 候補ごとに残す影響のファイルの上限（重なりの計算用）
N_EXAMPLES = 3        # 句の例のファイル
N_CHOICE_EX = 2       # 選択肢ごとの例のファイル
MAX_CHOICES = 4
SPREAD_MAX = 300      # 1 問の答えが動かすファイルの上限（超えたら当てない＝保留）
MOVE_MIN_SIM = 0.0    # 句の資料の重心との近さがこれ未満のファイルは動かさない（a〜c で決める）
SPLIT_MAX_SIM = 0.5   # split を聞くのは、句の資料とほかの資料の重心の近さがこれ未満のとき
SPLIT_MIN_REST = 3
LEVEL = "leaf"        # 選択肢の粒度：leaf＝分野の中の主題／top＝分野（最上位）だけ
# 採用済み（旧 ASK_SPLIT）：split の質問を出すか
# 採用済み（旧 ASK_NEW）：move の選択肢に「句の名前で 1 つのまとまりにする」を足すか
MIN_TERM_LEN = 3      # 聞く句の長さの下限（2 文字の語は意味が広い：年度・対応・管理）
P_MIN = 0.3           # 句の資料の一貫性（重心との近さの平均）の下限
PLACE_FIT = 0.3       # place：主題の重心との近さがこれ未満のファイルを「迷っている」とみる
PLACE_SIM = 0.2       # place：束に入れる近さの下限
PLACE_BUNDLE = 12     # place：束の大きさの上限
PLACE_MAX_FILES = 20000
# 採用済み（旧 PLACE_FOLDER_NAME）：place の選択肢に束の元の置き場の名前（新しいまとまり）を足す
ATTACH_SIM = 0.1      # 分野だけを選んだとき、その中の主題へ付ける近さの下限
USER_CONF = 0.9       # 答えで置いたファイルの分野・主題の点
PARTY_MIN_FILES = 5
PARTY_MAX = 64
SERVE_KINDS = ("keep_folder", "pick_categories", "pick_terms")   # 既定で出す種類（第 2 回。第 1 回は ("move", "place")：a〜c で決めた）
COST = {"move": 1.5, "split": 1.0, "party": 1.0, "place": 1.0}
TYPE_W = {"move": 1.0, "split": 1.0, "party": 0.5, "place": 1.0}   # 種類の重み（主題・最上位を先に。上流の第 9 回の見積もり）
_BAD = {"その他", "資料", "一覧", "メモ", "報告", "報告書", "お知らせ", "案内", "記録", "結果", "依頼", "確認", "申請", "連絡",
        "計画", "検討", "様式", "原本", "控え", "参考", "コピー", "写し", "新規", "修正", "最新", "確定", "版"}


def enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get("ask_questions", False))


# ------------------------------------------------------------------ 台帳
def load_answers(conn: Any, include_revoked: bool = False) -> list[dict[str, Any]]:
    a = loads(get_meta(conn, META_A), []) or []
    return [x for x in a if include_revoked or not x.get("revoked")]


def add_answers(conn: Any, answers: list[dict[str, Any]], questions: list[dict[str, Any]] | None = None) -> int:
    """答えを足す。questions（出した質問）を渡すと、id で引いた質問の写しを答えと一緒に残す（再分析で当て直すため）。"""
    # 出題時の内部の控え（台帳の候補）を ID で引く。渡された質問（画面に出した公開の形）は members・dest・anchor を
    # 持たないので、控えに無い ID のときだけ使う（Codex 診断 1 章の落とし穴）
    qs = {q["id"]: q for q in (questions or [])}
    qs.update({q["id"]: q for q in (loads(get_meta(conn, META_Q), []) or [])})
    cur = load_answers(conn, True)
    n = 0
    for a in answers:
        q = qs.get(a.get("id"))
        if q is None:
            continue
        rec = {"id": q["id"], "type": q["type"], "answer": a.get("answer"), "q": _public(q, keep_internal=True),
               "at": utc_now(), "revoked": False}
        if a.get("text"):
            rec["text"] = a["text"]
        cur.append(rec)
        n += 1
    set_meta(conn, META_A, dumps(cur))
    return n


def revoke(conn: Any, qid: str) -> bool:
    """答えを取り消す（記録は残す）。次の分析で、答える前の判定に戻る。"""
    cur = load_answers(conn, True)
    hit = False
    for x in cur:
        if x["id"] == qid and not x.get("revoked"):
            x["revoked"] = True
            hit = True
    set_meta(conn, META_A, dumps(cur))
    return hit


_INTERNAL = ("fids", "score", "impact", "u", "p", "spec", "home", "members")


def _public(q: dict[str, Any], keep_internal: bool = False) -> dict[str, Any]:
    """利用者（画面・利用者役）に渡す形。keep_internal なら答えの記録用（影響のファイルは KEEP_FIDS 件までのまま残す：
    次の順位付けで、答えた質問の影響と重なる分を引くため）。"""
    drop = () if keep_internal else _INTERNAL
    out = {k: v for k, v in q.items() if k not in drop}
    if not keep_internal and out.get("choices"):
        out["choices"] = [{k: v for k, v in c.items() if k not in ("dest", "anchor")} for c in out["choices"]]
    return out


def list_questions(conn: Any, n: int = 5, order: str = "score", types: tuple[str, ...] | None = None,
                   seed: int = 0) -> list[dict[str, Any]]:
    """次に聞く質問 n 問。order：score（推奨）／impact（影響件数だけ）／random（同じ候補からでたらめに）。
    答えた質問・同じ句・同じ名前は出さない。選んだ質問と影響が重なる分は引いて順位を付け直す。"""
    cands = loads(get_meta(conn, META_Q), []) or []
    types = SERVE_KINDS if types is None else types
    answers = load_answers(conn)   # 取り消した答えは、同じ問いの再提示を塞がない
    done = {(x["q"].get("kind"), x["q"].get("key")) for x in answers if x.get("answer") != "unknown"}
    held = Counter((x["q"].get("kind"), x["q"].get("key")) for x in answers if x.get("answer") == "unknown")
    cands = [q for q in cands if (q.get("kind"), q.get("key")) not in done and (types is None or q.get("kind") in types)]
    if order == "random":
        r = random.Random(seed)
        r.shuffle(cands)
        return [_public(q) for q in cands[:n]]
    if order == "impact":
        cands.sort(key=lambda q: (-q["impact"], q["id"]))
        return [_public(q) for q in cands[:n]]
    # 答えた質問の影響は最初から覆ったものとして引く（1 問ずつ取るときも重なりを引く。Codex 診断 1 章）
    covered: set[int] = {f for x in answers if x.get("answer") != "unknown" for f in x["q"].get("fids", ())}
    out: list[dict[str, Any]] = []
    pool = list(cands)
    while pool and len(out) < n:
        def val(q: dict[str, Any]) -> float:
            new = sum(1 for f in q.get("fids", ()) if f not in covered)
            extra = max(0, q["impact"] - len(q.get("fids", ())))   # 残していない分は重ならないとみなす
            hold = 0.5 ** held[(q.get("kind"), q.get("key"))]       # 保留した問いは後へ（塞がない）
            return math.log2(1 + new + extra) * q["u"] * q["p"] * q["spec"] * TYPE_W.get(q["kind"], 1.0) / COST[q["kind"]] \
                * hold
        best = max(pool, key=lambda q: (val(q), q["id"]))
        pool.remove(best)
        covered.update(best.get("fids", ()))
        out.append(_public(best))
    return out


# ------------------------------------------------------------------ 近さ
def _centroid(fids: list[int], vi: dict[int, array], vw: dict[int, array]) -> tuple[dict[int, float], float]:
    c: dict[int, float] = defaultdict(float)
    for f in fids:
        for t, x in zip(vi.get(f, ()), vw.get(f, ())):
            c[t] += x
    return c, math.sqrt(sum(x * x for x in c.values())) or 1.0


def _cos_c(f: int, c: dict[int, float], nr: float, vi: dict[int, array], vw: dict[int, array]) -> float:
    return sum(x * c.get(t, 0.0) for t, x in zip(vi.get(f, ()), vw.get(f, ()))) / nr


def _cos_cc(a: tuple[dict[int, float], float], b: tuple[dict[int, float], float]) -> float:
    x, y = (a, b) if len(a[0]) <= len(b[0]) else (b, a)
    return sum(v * y[0].get(t, 0.0) for t, v in x[0].items()) / (x[1] * y[1])


def _coherence(fids: list[int], vi: dict[int, array], vw: dict[int, array]) -> float:
    """構成員とその重心の近さの平均（例の一貫性。0〜1）。"""
    if not fids:
        return 0.0
    c, nr = _centroid(fids, vi, vw)
    return sum(max(0.0, _cos_c(f, c, nr, vi, vw)) for f in fids) / len(fids)


# ------------------------------------------------------------------ 分野・主題
def _assign(res: Any, f: int) -> tuple[str, str]:
    return (res.top.get(f, ""), res.sub.get(f, "")) if LEVEL == "leaf" else (res.top.get(f, ""), "")


def _label(res: Any, a: tuple[str, str]) -> str:
    top = res.top_name.get(a[0], a[0])
    return f"{top} の中の「{a[1]}」" if a[1] else top


def _term_ok(t: str, labels: set[str]) -> bool:
    """聞く句：3 文字以上、一般の語・今の分野や主題の名前・文書の種類だけの句でない。"""
    k = textkit.fold(t)
    if len(t) < MIN_TERM_LEN or t in _BAD or t in orgtopics.GENERIC_NAMES or k in labels:
        return False
    d = textkit.doctype_of(t)
    if d and len(k.replace(d[1], "")) < 2:
        return False
    return True


def _term_index(res: Any, phrases: dict[int, tuple[str, ...]], n: int) -> dict[str, list[int]]:
    """句 → その句が名前・題名・見出しに出るファイル（分野の付いたもの）。2 回に分けて数える（10 万件で全部の句を持たない）。"""
    hi = max(MIN_DF, int(MAX_DF_SHARE * n))
    labels = {textkit.fold(x) for x in res.top_name.values()} | {textkit.fold(x) for x in set(res.sub.values())}
    df: Counter[str] = Counter()
    for f, ph in phrases.items():
        if f in res.top:
            df.update(ph)
    keep = heapq.nlargest(MAX_TERMS, ((c, t) for t, c in df.items() if MIN_DF <= c <= hi and _term_ok(t, labels)))
    del df
    want = {t for _c, t in keep}
    idx: dict[str, list[int]] = defaultdict(list)
    for f, ph in phrases.items():
        if f in res.top:
            for t in ph:
                if t in want and len(idx[t]) < MAX_FILES:
                    idx[t].append(f)
    return idx


def _name_key(f: Any, rel: str) -> str:
    ni = getattr(f, "name_info", None)
    return getattr(ni, "key", "") or rel


def _examples(fids: list[int], k: int, vi: dict[int, array], vw: dict[int, array], res: Any,
              rel: dict[int, str], avoid: set[int] | None = None, files: dict[int, Any] | None = None) -> list[int]:
    """代表に近い例、別の主題（境目）の例、別のフォルダの例を 1 件ずつ（足りなければ近い順）。同じ文書の版・写しは 1 件。"""
    pool = [f for f in fids if not avoid or f not in avoid] or list(fids)
    c, nr = _centroid(pool, vi, vw)
    ranked = sorted(pool, key=lambda f: (-_cos_c(f, c, nr, vi, vw), rel.get(f, "")))
    out: list[int] = []
    seen: set[str] = set()

    def nk(f: int) -> str:
        return _name_key(files[f], rel.get(f, "")) if files is not None and f in files else rel.get(f, "")
    for pick in (lambda f: True,
                 lambda f: all(_assign(res, f) != _assign(res, o) for o in out),
                 lambda f: all(rel.get(f, "").rsplit("/", 1)[0] != rel.get(o, "").rsplit("/", 1)[0] for o in out)):
        if len(out) >= k:
            break
        for f in ranked:
            if f not in out and nk(f) not in seen and pick(f):
                out.append(f)
                seen.add(nk(f))
                break
    for f in ranked:
        if len(out) >= k:
            break
        if f not in out and nk(f) not in seen:
            out.append(f)
            seen.add(nk(f))
    return out


def _spread(fs: list[int], ex: list[int], vi: dict[int, array], vw: dict[int, array]) -> list[int]:
    """答えを広げる先：例のファイルと、例の重心に近い（同じ使い方の）句の資料。"""
    if MOVE_MIN_SIM <= 0 or not ex:
        return fs
    c, nr = _centroid(ex, vi, vw)
    exs = set(ex)
    return [f for f in fs if f in exs or _cos_c(f, c, nr, vi, vw) >= MOVE_MIN_SIM]


def _home_top(fs: list[int], files: dict[int, Any], res: Any) -> str:
    """新しい主題を置く分野：句の資料の元の置き場の分野（最上位の候補にあるもの）の多数。無ければ今の分野の多数。"""
    c: Counter[str] = Counter()
    for f in fs:
        keys = orgtopics.folder_path(files[f].rel_path).keys if f in files else ()
        if keys and keys[0] in res.top_name:
            c[keys[0]] += 1
    if not c:
        c = Counter(res.top[f] for f in fs if f in res.top)
    return c.most_common(1)[0][0]


def apply_topic_answers(answers: list[dict[str, Any]], res: Any, files: dict[int, Any],
                        phrases: dict[int, tuple[str, ...]], vi: dict[int, array], vw: dict[int, array]) -> dict[str, int]:
    """term_topic の答えを orgtopics の結果に当てる。戻り値は件数の記録。"""
    fid_of = {f.rel_path: fid for fid, f in files.items()}
    stat: Counter[str] = Counter()
    by_term: dict[str, list[int]] = {}
    want = {a["q"].get("term") for a in answers if a["type"] == "term_topic"}
    if want:
        for f, ph in phrases.items():
            for t in ph:
                if t in want:
                    by_term.setdefault(t, []).append(f)
    for a in answers:
        if a["q"].get("kind") == "place":
            _apply_place(a, res, fid_of, stat)
            continue
        if a["type"] != "term_topic":
            continue
        q, ans = a["q"], a.get("answer")
        if ans in (None, "unknown"):
            stat["skip"] += 1
            continue
        fs = [f for f in by_term.get(q.get("term"), []) if f in res.top]
        if not fs:
            continue
        ex = [fid_of[p] for p in q.get("paths") or [] if p in fid_of]
        fs = _spread(fs, ex, vi, vw)
        kind = q.get("kind")
        if ans == "none":
            if kind != "split":
                stat["none"] += 1
                continue
            # 分ける：句の資料のうち、聞いたときの主題にまだあるものを新しい主題に
            home = tuple(q.get("home") or ())
            if not home:
                continue
            mv = [f for f in fs if (res.top.get(f), res.sub.get(f, "")) == home]
            if not mv or len(mv) > SPREAD_MAX:
                stat["held"] += 1
                continue
            for f in mv:
                res.sub[f] = q.get("term")
                res.sub_conf[f], res.sub_src[f] = USER_CONF, "user"
            stat["split"] += 1
            stat["moved"] += len(mv)
            continue
        if ans == "new":
            top = _home_top(fs, files, res)
            mv = [f for f in fs if (res.top.get(f), res.sub.get(f, "")) != (top, q.get("term"))]
            if len(mv) > SPREAD_MAX:
                stat["held"] += 1
                continue
            for f in mv:
                res.top[f], res.top_conf[f], res.top_src[f] = top, USER_CONF, "user"
                res.sub[f], res.sub_conf[f], res.sub_src[f] = q.get("term"), USER_CONF, "user"
            stat["new"] += 1
            stat["moved"] += len(mv)
            continue
        ch = next((c for c in q.get("choices", []) if c.get("id") == ans), None)
        if ch is None:
            continue
        lv = q.get("level", "leaf")
        dest = tuple(ch.get("dest") or ())
        here = {(res.top[f], res.sub.get(f, "") if lv == "leaf" else "") for f in res.top} if dest else set()
        if not dest or dest not in here:
            fo = [fid_of[p] for p in (ch.get("anchor") or ch.get("paths") or []) if p in fid_of and fid_of[p] in res.top]
            cnt = Counter((res.top[f], res.sub.get(f, "") if lv == "leaf" else "") for f in fo)
            if not cnt:
                stat["unresolved"] += 1
                continue
            dest = cnt.most_common(1)[0][0]
        mv = [f for f in fs if (res.top.get(f), res.sub.get(f, "") if lv == "leaf" else "") != dest]
        if kind == "split" and lv == "leaf":
            mv = [f for f in mv]   # 近いほかの主題を選んだ：そこへ移す
        if len(mv) > SPREAD_MAX:
            stat["held"] += 1
            continue
        sub_cen: dict[str, tuple[dict[int, float], float]] = {}
        if lv != "leaf":
            mem: dict[str, list[int]] = defaultdict(list)
            for f, t in res.top.items():
                if t == dest[0] and f not in set(mv) and res.sub.get(f):
                    mem[res.sub[f]].append(f)
            sub_cen = {s_: _centroid(m[:MAX_FILES], vi, vw) for s_, m in mem.items() if len(m) >= 2}
        for f in mv:
            res.top[f] = dest[0]
            res.top_conf[f] = USER_CONF
            res.top_src[f] = "user"
            sub = dest[1]
            if lv != "leaf":
                best = max(sub_cen, key=lambda s_: _cos_c(f, *sub_cen[s_], vi, vw), default=None)
                sub = best if best is not None and _cos_c(f, *sub_cen[best], vi, vw) >= ATTACH_SIM else ""
            if sub:
                res.sub[f] = sub
                res.sub_conf[f] = USER_CONF
                res.sub_src[f] = "user" if lv == "leaf" else "cluster"   # 分野だけ聞いたときの主題は中身の近さで付けたもの
            else:
                res.sub.pop(f, None)
                res.sub_conf.pop(f, None)
                res.sub_src.pop(f, None)
        stat["move"] += 1
        stat["moved"] += len(mv)
    return dict(stat)


def topic_questions(res: Any, files: dict[int, Any], phrases: dict[int, tuple[str, ...]], vi: dict[int, array],
                    vw: dict[int, array]) -> list[dict[str, Any]]:
    """分野・主題の質問の候補（move／split）。"""
    n = len(res.top)
    if n < 2 * MIN_DF:
        return []
    rel = {fid: files[fid].rel_path for fid in res.top if fid in files}
    idx = _term_index(res, phrases, n)
    members: dict[tuple[str, str], list[int]] = defaultdict(list)
    for f in res.top:
        members[_assign(res, f)].append(f)
    cen_cache: dict[tuple[str, str], tuple[dict[int, float], float]] = {}

    def cen(a: tuple[str, str]) -> tuple[dict[int, float], float]:
        if a not in cen_cache:
            cen_cache[a] = _centroid(members[a][:MAX_FILES], vi, vw)
        return cen_cache[a]

    out: list[dict[str, Any]] = []
    logn = math.log(n + 1)
    for t, fs in idx.items():
        if len({_name_key(files[f], rel[f]) for f in fs}) < 2:
            continue   # 1 つの文書の版・写しだけの句は聞かない
        p = _coherence(fs, vi, vw)
        if p < P_MIN:
            continue   # 句の資料の中身がばらばら（使い方が混ざる）
        dist = Counter(_assign(res, f) for f in fs)
        spec = min(1.0, math.log((n + 1) / (len(fs) + 1)) / logn)
        sfs = set(fs)
        if len(dist) >= 2:
            (_a1, n1), (_a2, n2) = dist.most_common(2)
            u = 1.0 - (n1 - n2) / len(fs)
            opts = [a for a, _c in dist.most_common(MAX_CHOICES)]
            kind, home = "move", None
        elif LEVEL == "leaf":
            home = next(iter(dist))
            rest = [f for f in members[home] if f not in sfs]
            if len(rest) < SPLIT_MIN_REST or len(fs) * 2 > len(members[home]) + 1:
                continue
            ct = _centroid(fs, vi, vw)
            s = _cos_cc(ct, _centroid(rest[:MAX_FILES], vi, vw))
            if s >= SPLIT_MAX_SIM:
                continue
            u = 1.0 - s
            near = sorted((a for a in members if a != home and len(members[a]) >= 2),
                          key=lambda a: -_cos_cc(ct, cen(a)))[:MAX_CHOICES - 2]
            opts = [home] + near
            kind = "split"
        else:
            continue
        ex = _examples(fs, N_EXAMPLES, vi, vw, res, rel, None, files)
        # 選択肢は名前だけ（例の文書は 1 問 3 件までなので句の例に使う）。どの主題かは内部の dest（分野の鍵・主題の名前）と、
        # 名前が変わったときのための目印のファイル（anchor。利用者には見せない）で当て直す
        choices = []
        for i, a in enumerate(opts):
            pool = [f for f in members[a] if f not in sfs] or members[a]
            ce = _examples(pool[:MAX_FILES], N_CHOICE_EX, vi, vw, res, rel, None, files)
            choices.append({"id": f"c{i}", "label": a[1] or res.top_name.get(a[0], a[0]),
                            "parent": res.top_name.get(a[0], a[0]) if a[1] else "", "paths": [],
                            "dest": list(a), "anchor": [rel[f] for f in ce if f in rel]})
        if kind == "move" and LEVEL == "leaf" and all(c["label"] != t for c in choices):
            choices = choices[:MAX_CHOICES - 1]
            choices.append({"id": "new", "label": t, "parent": "", "paths": []})   # 「t」として 1 つのまとまりにする
        q = {"id": "t:" + hashlib.sha1(f"{kind}|{LEVEL}|{t}".encode()).hexdigest()[:12], "type": "term_topic",
             "level": LEVEL, "kind": kind, "key": t, "term": t,
             "text": f"この例のように「{t}」と書かれた資料は、どこに置きますか？",
             "paths": [rel[f] for f in ex if f in rel], "choices": choices,
             "impact": len(fs), "u": round(u, 4), "p": round(p, 4), "spec": round(spec, 4),
             "fids": sorted(fs)[:KEEP_FIDS]}
        if kind == "split":
            q["home"] = list(home or ())
        q["score"] = round(math.log2(1 + len(fs)) * u * p * spec / COST[kind], 5)
        out.append(q)
    out.sort(key=lambda q: (-q["score"], q["id"]))
    return out[:MAX_CANDS]


def _dest_of(ch: dict[str, Any], res: Any, fid_of: dict[str, int]) -> tuple[str, str] | None:
    dest = tuple(ch.get("dest") or ())
    if dest and dest[0] in res.top_name:   # 主題が無くなっていても同じ名前で作り直す（新しいまとまりの選択肢もこれ）
        return dest  # type: ignore[return-value]
    fo = [fid_of[p] for p in ch.get("anchor") or [] if p in fid_of and fid_of[p] in res.top]
    cnt = Counter((res.top[f], res.sub.get(f, "")) for f in fo)
    return cnt.most_common(1)[0][0] if cnt else None


def _apply_place(a: dict[str, Any], res: Any, fid_of: dict[str, int], stat: Counter[str]) -> None:
    """place：束（例と、例に近い迷っているファイル）を選んだ主題へ。"""
    q, ans = a["q"], a.get("answer")
    if ans in (None, "unknown", "none"):
        stat["skip"] += 1
        return
    ch = next((c for c in q.get("choices", []) if c.get("id") == ans), None)
    dest = _dest_of(ch, res, fid_of) if ch else None
    if dest is None:
        stat["unresolved"] += 1
        return
    mv = [fid_of[p] for p in q.get("members") or [] if p in fid_of and fid_of[p] in res.top]
    if len(mv) > SPREAD_MAX:
        stat["held"] += 1
        return
    for f in mv:
        res.top[f], res.top_conf[f], res.top_src[f] = dest[0], USER_CONF, "user"
        if dest[1]:
            res.sub[f], res.sub_conf[f], res.sub_src[f] = dest[1], USER_CONF, "user"
        else:
            res.sub.pop(f, None)
            res.sub_conf.pop(f, None)
            res.sub_src.pop(f, None)
    stat["place"] += 1
    stat["moved"] += len(mv)


def place_questions(res: Any, files: dict[int, Any], vi: dict[int, array], vw: dict[int, array],
                    dict_subject: dict[int, str] | None = None,
                    phrases: dict[int, tuple[str, ...]] | None = None) -> list[dict[str, Any]]:
    """place（group_name の形）：置き場所に迷っているファイルの束（中身の近いもの）を見せ、どの主題に置くかを名前から選んでもらう。
    迷っている：主題なし（分野の直下）、主題の点が低い、中身で別の分野へ動かした、主題の重心から遠い。"""
    n = len(res.top)
    if n < 2 * MIN_DF:
        return []
    rel = {fid: files[fid].rel_path for fid in res.top if fid in files}
    members: dict[tuple[str, str], list[int]] = defaultdict(list)
    for f in res.top:
        members[(res.top[f], res.sub.get(f, ""))].append(f)
    groups = [a for a, m in members.items() if a[1] and len(m) >= 2]
    cen = {a: _centroid(members[a][:MAX_FILES], vi, vw) for a in groups}
    # 迷い：自分の主題の重心との近さと、ほかで最も近い主題との差（ファイルが多いときは主題なし・点の低いものだけ）
    unsure: dict[int, float] = {}
    for f in res.top:
        a = (res.top[f], res.sub.get(f, ""))
        own = _cos_c(f, *cen[a], vi, vw) if a in cen else 0.0
        if a[1] and res.sub_conf.get(f, 1.0) >= 0.5 and own >= PLACE_FIT:
            continue
        unsure[f] = 1.0 - own
        if len(unsure) >= PLACE_MAX_FILES:
            break
    if not unsure:
        return []
    # 束：(1) 辞書の主題（Digger の語の辞書。語の重ならない同じ業務の資料をまとめる）が同じ迷っているファイル、
    # (2) 残りは迷いの大きい順に種を取り、種に近い（近さ PLACE_SIM 以上）迷っているファイル
    ds = dict_subject or {}
    phrases = phrases or {}
    left = set(unsure)
    bundles: list[tuple[list[int], str]] = []
    byd: dict[str, list[int]] = defaultdict(list)
    for f in sorted(unsure, key=lambda f: (-unsure[f], f)):
        if ds.get(f):
            byd[ds[f]].append(f)
    for lab, fs_ in byd.items():
        if len(fs_) >= 2:
            bundles.append((fs_[:PLACE_BUNDLE], lab))
            left -= set(fs_[:PLACE_BUNDLE])
    for seed in sorted(unsure, key=lambda f: (-unsure[f], f)):
        if seed not in left:
            continue
        sv = {t: x for t, x in zip(vi.get(seed, ()), vw.get(seed, ()))}
        near = sorted(((sum(x * sv.get(t, 0.0) for t, x in zip(vi.get(o, ()), vw.get(o, ()))), o) for o in left if o != seed),
                      reverse=True)
        b = [seed] + [o for s_, o in near[:PLACE_BUNDLE - 1] if s_ >= PLACE_SIM]
        left -= set(b)
        top_lab = Counter(ds[f] for f in b if ds.get(f)).most_common(1)
        bundles.append((b, top_lab[0][0] if top_lab and top_lab[0][1] * 2 >= len(b) else ""))
    out: list[dict[str, Any]] = []
    for b, dlab in bundles:
        bc = _centroid(b, vi, vw)
        ranked = sorted(groups, key=lambda a: -_cos_cc(bc, cen[a]))
        cur = Counter((res.top[f], res.sub.get(f, "")) for f in b).most_common(1)[0][0]
        opts: list[tuple[str, str]] = []
        seen_lab: set[str] = set()
        # 新しいまとまりの名前の候補：(1) 束の元の置き場の名前（過半に共通の、分野より下の意味のある段）、(2) 辞書の主題の名前。
        # 同じ名前の主題が同じ分野に既にあればそれ
        fl: Counter[str] = Counter()
        for f in b:
            sh = orgtopics.folder_path(rel[f]).shows
            for x in set(sh[1:]):
                fl[x] += 1
        flab = next((x for x, k in fl.most_common() if k * 2 > len(b) and x not in orgtopics.GENERIC_NAMES
                     and textkit.fold(x) != textkit.fold(res.top_name.get(cur[0], ""))), "")
        for lab_ in (flab, dlab):
            if lab_ and lab_ not in seen_lab:
                same = [a for a in groups if a[1] == lab_ and a[0] == cur[0]] or [a for a in groups if a[1] == lab_]
                opts.append(same[0] if same else (cur[0], lab_))
                seen_lab.add(lab_)
        for a in ranked:
            # 同じ名前でも親（分野）の違う主題は別の候補（以前は名前だけで除いていた。Codex 診断 1 章）
            if a not in opts:
                opts.append(a)
            if len(opts) >= MAX_CHOICES:
                break
        if len(opts) < 2:
            continue
        sims = [_cos_cc(bc, cen[a]) if a in cen else 0.0 for a in opts[:2]]
        u = 1.0 - max(0.0, sims[0] - sims[1]) if cur in opts[:1] else 1.0
        ex = _examples(b, N_EXAMPLES, vi, vw, res, rel, None, files)
        choices = []
        dup = Counter(a[1] for a in opts)
        for i, a in enumerate(opts):
            pool = [f for f in members.get(a, []) if f not in set(b)][:MAX_FILES] or members.get(a, []) or b
            ce = _examples(pool, N_CHOICE_EX, vi, vw, res, rel, None, files)
            lab = a[1] if dup[a[1]] < 2 else f"{res.top_name.get(a[0], a[0])}／{a[1]}"   # 同じ名前は親を添えて見分ける
            choices.append({"id": f"c{i}", "label": lab, "parent": res.top_name.get(a[0], a[0]), "paths": [],
                            "dest": list(a), "anchor": [rel[f] for f in ce if f in rel]})
        # 鍵は束の全パスにしない（利用者に渡る項目に見せない資料のパスを残さない。Codex 診断 3 章）
        key = hashlib.sha1("|".join(sorted(rel[f] for f in b)).encode()).hexdigest()[:16]
        # 語句：例の名前・題名・見出しに多く出る句（例に出ていること。無ければ例の名前の語）
        pc = Counter(t for f in ex for t in set(phrases.get(f, ())) if _term_ok(t, set()))
        term = pc.most_common(1)[0][0] if pc else ""
        if not term:
            continue
        q = {"id": "g:" + hashlib.sha1(key.encode()).hexdigest()[:12], "type": "term_topic", "level": "leaf",
             "kind": "place", "key": key, "term": term,
             "text": f"この例の資料（「{term}」など）は、どのまとまりに入れますか？", "paths": [rel[f] for f in ex if f in rel],
             "choices": choices, "members": [rel[f] for f in b], "impact": len(b), "u": round(u, 4),
             "p": (pb := round(_coherence(b, vi, vw) if len(b) > 1 else 1.0, 4)), "spec": 1.0, "fids": sorted(b)}
        q["score"] = round(math.log2(1 + len(b)) * u * pb / COST["place"], 5)
        out.append(q)
    out.sort(key=lambda q: (-q["score"], q["id"]))
    return out[:MAX_CANDS]


@dataclass
class Step:
    """topic_step の 1 回分の状態（呼び出しごとに作って引数で渡す。モジュールの共有の変数には置かない：
    別の調査の分析が同じプロセスで動いても混ざらない）。"""
    dsub: dict[int, str] = field(default_factory=dict)      # 資料 → 辞書の主題の名前（describe の d_sub）
    dsub_fn: dict[int, str] = field(default_factory=dict)   # 資料 → 辞書の主題の分野の名前
    diag: _diag.Diag = field(default_factory=_diag.Diag)    # 診断の入力（製品では空）
    case_files: set[int] = field(default_factory=set)       # 診断の case_names の資料
    trace: dict[str, dict[str, Any]] = field(default_factory=dict)   # 分類 → その答えで動かした資料（台帳 ask_trace）
    extra: dict[int, list[Any]] = field(default_factory=dict)        # 資料 → 足す属性（describe が分野・主題の後に足す）
    stat: dict[str, int] = field(default_factory=dict)

    @classmethod
    def of(cls, dict_subject: dict[int, str] | None = None, diag: _diag.Diag | None = None) -> "Step":
        sub2fn = _tax()[0]
        ds = dict(dict_subject or {})
        return cls(dsub=ds, dsub_fn={f: sub2fn[x] for f, x in ds.items() if x in sub2fn},
                   diag=diag if diag is not None else _diag.Diag())


# 種類ごとの質問の生成（出す種類 SERVE_KINDS に無い種類は作らない。答えは種類を問わず当てる）
_PICK_KINDS = frozenset({"scheme", "pick_categories", "pick_terms"})


def topic_step(conn: Any, files: dict[int, Any], res: Any, vecs: Any, dict_subject: dict[int, str] | None = None
               ) -> Step:
    """分析の中（orgtopics.run の直後）：答えを当ててから、次の質問の候補を作って台帳に残す。戻り値の extra は
    describe が分野・主題の後に足す属性。"""
    answers = load_answers(conn)
    diag = _diag.active()
    step = Step.of(dict_subject, diag)
    stat = apply_topic_answers(answers, res, files, vecs.phrases, vecs.ids, vecs.ws) if answers else {}
    parties = _party_set(conn)
    idx = _index(files, res, vecs.phrases, vecs.ids)   # 当て方と候補で使い回す（答えのたびに作り直さない）
    step.case_files = _diag.case_files(diag, conn)
    _diag.apply_moves(diag, files, res, _same_name, orgtopics.key_of, USER_CONF)
    step.extra = _diag.case_marks(diag, files, lambda key, label: Facet("project", "u:" + key, label, USER_CONF, "user"))
    if answers or diag.given_names:
        stat = {**stat, **apply_keep_answers(answers, res, files, vecs.phrases, vecs.ids, vecs.ws, idx, step)}
        stat = {**stat, **apply_dict_answers(answers, res, files, vecs.phrases, vecs.ids, vecs.ws, parties, idx, step)}
    kinds = frozenset(SERVE_KINDS)
    qs: list[dict[str, Any]] = []
    if kinds & _PICK_KINDS:
        qs += pick_questions(answers, res, files, vecs.phrases, vecs.ids, vecs.ws, parties, idx, step, kinds)
    if "keep_folder" in kinds:
        qs += keep_questions(answers, res, files, vecs.ids, vecs.ws, idx, step)
    if kinds & {"move", "split"}:
        qs += topic_questions(res, files, vecs.phrases, vecs.ids, vecs.ws)
    if "place" in kinds:
        qs += place_questions(res, files, vecs.ids, vecs.ws, dict_subject or {}, vecs.phrases)
    old = [q for q in (loads(get_meta(conn, META_Q), []) or []) if q.get("kind") == "party"]
    set_meta(conn, META_Q, dumps(old + qs))
    if answers:
        set_meta(conn, META_T, dumps({c: {**t, "moved": [files[f].rel_path for f in t["moved"] if f in files]}
                                      for c, t in step.trace.items()}))
    step.stat = stat
    return step


# ------------------------------------------------------------------ 自分の組織か相手先か
def party_step(conn: Any, own: set[str], files_of: dict[str, set[int]], party_disp: dict[str, Counter[str]],
               files: dict[int, Any] | None = None) -> set[str]:
    """describe の自分の組織の判定（own）に答えを当て、聞く名前の候補を台帳に残す。"""
    answers = [a for a in load_answers(conn) if a["type"] == "party"]
    own = set(own)
    for a in answers:
        k = a["q"].get("key")
        if a.get("answer") == "internal":
            own.add(k)
        elif a.get("answer") == "external":
            own.discard(k)
    cands = []
    for key, fids in sorted(files_of.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:PARTY_MAX]:
        if len(fids) < PARTY_MIN_FILES:
            break
        disp = party_disp[key].most_common(1)[0][0] if party_disp.get(key) else key
        u = 1.0 if key in own else 0.5   # 自分の組織と見たものは、誤りなら相手先のタグが全部落ちる
        # 例：その名前が名前・題名に出るファイルを優先（同じ文書の版・写しは 1 件）
        ex: list[str] = []
        seen: set[str] = set()
        for f in sorted(fids, key=lambda f: (key not in (files[f].name if files and f in files else ""), f)):
            if files is None or f not in files:
                continue
            nk = _name_key(files[f], files[f].rel_path)
            if nk not in seen:
                seen.add(nk)
                ex.append(files[f].rel_path)
            if len(ex) >= N_EXAMPLES:
                break
        name = textkit.party_key(disp) or disp
        cands.append({"id": "p:" + hashlib.sha1(key.encode()).hexdigest()[:12], "type": "party", "kind": "party",
                      "key": key, "name": name, "paths": ex,
                      "text": f"この資料で「{name}」は、どちらの名前ですか？", "current": "internal" if key in own else "external",
                      "impact": len(fids), "u": u, "p": 1.0, "spec": 1.0, "fids": sorted(fids)[:KEEP_FIDS],
                      "score": round(math.log2(1 + len(fids)) * u * TYPE_W["party"], 5)})
    old = [q for q in (loads(get_meta(conn, META_Q), []) or []) if q.get("kind") != "party"]
    set_meta(conn, META_Q, dumps(old + cands))
    return own



# ================================================================== 第 2 回：骨組み・分類の名前・語の辞書（選ぶだけで作る）
# 質問の形は evalkit/simuser.py の構造を聞く型に合わせる（例のパスは付けない）。
# - scheme：最上位の骨組みの案（今の案／元のフォルダの 1 段目の案）を選ぶ。選ばれた案で最上位を組み直す。
# - pick_categories：分類の名前の候補（今の分野・主題の名前、元のフォルダの段の名前、まとまりで目立つ句）に印を付ける。
#   印の付いた名前を「利用者の分類」として確定する。今の分野の名前か元のフォルダの 1 段目の名前なら分野、そうでなければ主題。
#   印が 1 つも無くても捨てない：次の頁の候補を出す。
# - pick_terms：確定した分類ごとに、その分類らしい句の候補（情報利得の順）に印を付ける。印の付いた句（と分類の名前）を種に、
#   共起で 1 段だけ広げた辞書を作り（ほかの分類の種と一緒に出る句・よく出る句は足さない）、全資料に辞書の句の出現で分類の点を
#   付け、今の分類と食い違い、点が十分で 2 位との差もある資料だけ動かす。
PICK_MAX = 12          # 1 問の候補の数（simuser の上限）
PICK_MIN_FILES = 3     # 名前の候補にする名前の資料の数の下限
DICT_EXPAND = 20       # 種から共起で足す句の数の上限（分類ごと）
EXP_MIN_REPS = 5       # 足す句：種の資料のうち、その句の出る独立した代表（版・写しは 1 件）の数の下限
EXP_MIN_FOLDERS = 2    # 足す句：その代表の元フォルダの数の下限
EXP_MAX_SHARE = 0.05   # 足す句：全体の資料のうち、その句の出る割合の上限
EXP_LIFT = 4.0         # 足す句：ならした比 P(句|種の資料)/P(句|全体) の下限
EXPAND_OTHER = 0.2     # 足す句：ほかの分類の種の資料と重なる割合の上限
SEED_W = 3.0           # 印の付いた句の点（Codex 診断 review/codex_diag_ask.md 2 章の初期案）
EXPAND_W = 1.0         # 共起で足した句の点
CATNAME_W = 1.0        # 分類の名前そのものが名前・題名・見出しに出る点
BODY_W = 1.0           # 句が本文にだけ出るときの点の上限（名前・題名・見出しに出れば句の点のまま）
NAME_W = 1.0           # 元のフォルダの段に分類の名前がある点（事前。単独では動かさない）
DICT_MIN = 4.0         # 動かす点の下限
DICT_MARGIN = 2.0      # 今の分類（無ければ 2 位）との点の差の下限
DICT_EVIDENCE = 2      # 独立した根拠（別の句・フォルダ名）の数の下限
DICT_MOVE_MAX = 0.5    # 1 つの分類で動かすのは全体のこの割合まで（超えたら保留）
# 採用済み（旧 DICT_TOP）：分野の分類で動かす
DICT_LEAF = False      # 分野でない名前を主題の分類にして動かす（偽なら、確定した名前は相手先を除いてすべて分野）
HEAD_MIN, HEAD_MAX = 2, 4   # 句の頭の語の長さ
HEAD_PHRASES = 2       # 頭の語にするのは、その語で始まる句がこの数以上
TERM_SIM_MIN = 0.1     # 句の資料の、分類の種の重心との近さの平均の下限
TAX_W = 1.0            # 辞書（taxonomy）の分野が分類と同じ資料の点（事前。単独では動かさない）
TERM_PAGES = 3         # 1 つの分類の句を聞く頁の上限（印の付いた句が増えるほど辞書が広がる）
NEW_CAT_W = 2.0        # 今の分野に無い分類の句を先に聞く重み
TAX_TERMS = 6          # 句の候補のうち、辞書（taxonomy）の手がかりの語から出す数の上限
# 採用済み（旧 DISSOLVE）：見せて印の付かなかった今の分野をたたむ
DISSOLVE_SIM = 0.05    # その資料を確定した分野の重心へ寄せる近さの下限
# 採用済み（旧 SUB_FROM_DICT）：辞書の分野に合う分類へ動かした資料は、辞書の主題を主題にする
DICT_SRC = "user:name"  # 名前の承認（pick_categories・pick_terms・scheme）で辞書が動かした資料の出どころ（整理案の第 11 回：案件の寄せに譲る）
SUB_DICT_SRC = DICT_SRC  # そのとき付けた辞書の主題の出どころ
CLUSTER_SHARE = 0.5    # 主題のまとまりの資料のこの割合以上が辞書で同じ分類なら、まとまりごと動かす
SCHEME_KINDS = ("folder", "content")   # 今の案と並べる案（"function"＝業務の種類で分ける案は a で −2.1 点だったので既定に入れない）
SCHEME_MIN_DIFF = 0.05     # 今の案と割り当てがこの割合以上違う案だけ出す
COST.update({"scheme": 1.0, "pick_categories": 1.0, "pick_terms": 1.0})
TYPE_W.update({"scheme": 4.0, "pick_categories": 3.0, "pick_terms": 2.0})


def _same_name(a: str, b: str) -> bool:
    """分類の名前の表記のゆれ（そろえて一致、または短い方で始まり残りが 2 文字以下：経理・経理部）。"""
    x, y = textkit.fold(a), textkit.fold(b)
    if not x or not y:
        return False
    if x == y:
        return True
    short, long_ = sorted((x, y), key=len)
    return len(short) >= 2 and long_.startswith(short) and len(long_) - len(short) <= 2


_TAX: tuple[dict[str, str], dict[str, list[str]]] | None = None   # 製品の辞書から作る不変の表（分析をまたいで同じ）


def _tax() -> tuple[dict[str, str], dict[str, list[str]]]:
    """製品の一般の辞書（taxonomy）：主題の名前 → 分野の名前、分野の名前 → 手がかりの語。"""
    global _TAX
    if _TAX is None:
        sub2fn = {name: taxonomy.FUNCTIONS[fn] for _i, fn, name, _d, _w in taxonomy.SUBJECTS if fn in taxonomy.FUNCTIONS}
        words: dict[str, list[str]] = defaultdict(list)
        for _i, fn, _n, _d, ws in taxonomy.SUBJECTS:
            if fn in taxonomy.FUNCTIONS:
                words[taxonomy.FUNCTIONS[fn]].extend(w for w in ws if w not in words[taxonomy.FUNCTIONS[fn]])
        _TAX = (sub2fn, dict(words))
    return _TAX


_UNIT = ("部", "課", "室", "係", "グループ", "チーム", "センター")


def _tax_fn(name: str) -> str | None:
    """分類の名前に合う辞書の分野（「人事」→「人事・労務」、「総務部」→「総務」）。名前（部・課などを除いたもの）が分野の名前か、
    その「・」で分けた語のどれかと同じときだけ（「顧客」を「顧客対応」に当てない）。"""
    k = textkit.fold(name)
    for u in _UNIT:
        if k.endswith(u) and len(k) > len(u) + 1:
            k = k[:-len(u)]
            break
    for fn in _tax()[1]:
        if k == textkit.fold(fn) or any(k == textkit.fold(x) for x in fn.split("・")):
            return fn
    return None


def _anchored(name: str, res: Any, first: Counter[str]) -> bool:
    """分野として扱える名前：今の分野の名前、元のフォルダの 1 段目の名前、辞書（taxonomy）の分野の名前のどれか。"""
    return _level(name, res, first) == "top" or _tax_fn(name) is not None


def _has(f: int, t: str, phrases: dict[int, tuple[str, ...]], vset: dict[int, set[int]]) -> bool:
    return t in phrases.get(f, ()) or orgtopics._term_id(t.lower()) in vset.get(f, ())


def _vset(vi: dict[int, array], fids: Any) -> dict[int, set[int]]:
    return {f: set(vi.get(f, ())) for f in fids}


def _cat_state(answers: list[dict[str, Any]], given_names: tuple[str, ...] = ()) -> dict[str, Any]:
    """答えから：選ばれた骨組みの案、確定した分類の名前（順）、見せた名前、分類ごとの印の付いた句と見せた句。
    given_names は診断の入力（_diag.Diag.given_names）。"""
    st: dict[str, Any] = {"scheme": None, "cats": [], "shown": set(), "terms": defaultdict(list),
                          "tshown": defaultdict(set), "pages": 0, "src": defaultdict(list)}
    for a in answers:
        q, ans = a["q"], a.get("answer")
        t = q.get("type")
        if t == "pick_categories":
            st["pages"] += 1
        if t not in ("scheme", "pick_categories", "pick_terms") or ans in (None, "unknown"):
            continue
        if t == "scheme":
            st["scheme"] = next((o for o in q.get("options", []) if o.get("id") == ans), None) if ans != "none" else None
            continue
        picked = [x for x in ans if isinstance(x, str)] if isinstance(ans, list) else []
        if t == "pick_categories":
            st["shown"].update(q.get("candidates", []))
            for x in picked:
                if x in q.get("candidates", []) and not any(_same_name(x, c) for c in st["cats"]):
                    st["cats"].append(x)
                    st["src"][x].append(a.get("id"))
        else:
            c = q.get("category", "")
            st["tshown"][c].update(q.get("terms", []))
            if picked:
                st["src"][c].append(a.get("id"))
            for x in picked:
                if x in q.get("terms", []) and x not in st["terms"][c]:
                    st["terms"][c].append(x)
    st["parent"] = {}
    for g in given_names:
        top, _, sub = g.partition("/")
        for x in (top, sub):
            if x and not any(_same_name(x, c) for c in st["cats"]):
                st["cats"].append(x)
        if sub:
            st["parent"][sub] = top
    return st


def _fpaths(files: dict[int, Any], fids: Any) -> dict[int, Any]:
    return {f: orgtopics.folder_path(files[f].rel_path) for f in fids if f in files}


def _first_tops(fps: dict[int, Any]) -> Counter[str]:
    """元のフォルダの 1 段目の名前（表示）の資料の数。"""
    return Counter(fp.shows[0] for fp in fps.values() if fp.shows)


def _level(name: str, res: Any, first: Counter[str]) -> str:
    """確定した名前の段：今の分野の名前か、元のフォルダの 1 段目の名前（資料 PICK_MIN_FILES 件以上）なら top。"""
    if any(_same_name(name, v) for v in res.top_name.values()):
        return "top"
    if any(_same_name(name, v) and c >= PICK_MIN_FILES for v, c in first.items()):
        return "top"
    return "leaf"


def _seed_files(name: str, lv: str, res: Any, fps: dict[int, Any], phrases: dict[int, tuple[str, ...]],
                dsub_fn: dict[int, str]) -> list[int]:
    """分類の名前の資料（種）：元のフォルダの段にその名前がある資料、今その名前の分野（top）・主題（leaf）にある資料、
    名前・題名・見出しにその名前が出る資料。"""
    out = set()
    for f in res.top:
        fp = fps.get(f)
        if fp is not None and any(_same_name(name, x) for x in fp.shows):
            out.add(f)
        elif lv == "top" and _same_name(name, res.top_name.get(res.top[f], "")):
            out.add(f)
        elif lv == "leaf" and res.sub.get(f) and _same_name(name, res.sub[f]):
            out.add(f)
        elif name in phrases.get(f, ()):
            out.add(f)
    fn = _tax_fn(name)
    if fn:
        out.update(f for f in res.top if dsub_fn.get(f) == fn)   # 辞書（taxonomy）の分野が同じ資料
    return sorted(out)


def _dictionary(cats: list[str], seeds_t: dict[str, list[str]], phrases: dict[int, tuple[str, ...]],
                vset: dict[int, set[int]], fids: list[int], df: Counter[str],
                files: dict[int, Any] | None = None) -> dict[str, dict[str, float]]:
    """分類ごとの辞書（句 → 点）。分類の名前（CATNAME_W）と印の付いた句（SEED_W）に、種の句が出る資料から共起で 1 段だけ
    広げた句（EXPAND_W）を足す（Codex 診断 2 章の入口：独立した代表 EXP_MIN_REPS 件以上・元フォルダ EXP_MIN_FOLDERS 個以上・
    全体頻度 EXP_MAX_SHARE 以下・ならした比 P(語|種)/P(語|全体) EXP_LIFT 以上。ほかの分類の種と一緒に出る句は足さない。
    広げた句の当たりは次の種にしない）。"""
    n = len(fids)
    seed_docs: dict[str, set[int]] = {}
    for c in cats:
        ts = seeds_t.get(c, [])
        seed_docs[c] = {f for f in fids if any(_has(f, t, phrases, vset) for t in ts)} if ts else set()
    labels = {textkit.fold(x) for x in cats}
    out: dict[str, dict[str, float]] = {}

    def rep(f: int) -> str:
        x = files.get(f) if files else None
        return _name_key(x, x.rel_path) if x is not None else str(f)

    def folder(f: int) -> str:
        x = files.get(f) if files else None
        return x.rel_path.rsplit("/", 1)[0] if x is not None and "/" in x.rel_path else ""
    for c in cats:
        d = {c: CATNAME_W, **{t: SEED_W for t in seeds_t.get(c, [])}}
        sd = seed_docs[c]
        if sd and DICT_EXPAND:
            other: set[int] = set()
            for o in cats:
                if o != c:
                    other |= seed_docs[o]
            reps: dict[str, set[str]] = defaultdict(set)
            fold_: dict[str, set[str]] = defaultdict(set)
            oc: Counter[str] = Counter()
            for f in sd:
                r, fo = rep(f), folder(f)
                for t in phrases.get(f, ()):
                    reps[t].add(r)
                    fold_[t].add(fo)
            for f in other:
                oc.update(phrases.get(f, ()))
            cand = []
            for t, rs in reps.items():
                k = len(rs)
                if t in d or k < EXP_MIN_REPS or len(fold_[t]) < EXP_MIN_FOLDERS or df[t] > max(1, EXP_MAX_SHARE * n):
                    continue
                if not _term_ok(t, labels) or oc[t] > EXPAND_OTHER * df[t]:
                    continue
                lift = ((k + 1) / (len(sd) + 2)) / ((df[t] + 1) / (n + 2))
                if lift < EXP_LIFT:
                    continue
                cand.append((k, lift, t))
            for _k, _l, t in sorted(cand, reverse=True)[:DICT_EXPAND]:
                d[t] = EXPAND_W
        out[c] = d
    return out


def _score(f: int, d: dict[str, float], name: str, phrases: dict[int, tuple[str, ...]], vset: dict[int, set[int]],
           fps: dict[int, Any], dsub_fn: dict[int, str]) -> tuple[float, int]:
    """(点, 独立した根拠の数)。入れ子の句（「安全衛生」と「安全衛生委員会」）は同じ根拠として大きい方だけ。"""
    ph = phrases.get(f, ())
    vs = vset.get(f, ())
    hits = sorted(((w if t in ph else min(w, BODY_W), t) for t, w in d.items()
                   if t in ph or orgtopics._term_id(t.lower()) in vs), key=lambda x: (-x[0], -len(x[1])))
    got: list[str] = []
    s = 0.0
    for w, t in hits:
        if any(t in o or o in t for o in got):
            continue
        got.append(t)
        s += w
    ev = len(got)
    fp = fps.get(f)
    if fp is not None and any(_same_name(name, x) for x in fp.shows):
        s += NAME_W
        ev += 1
    if TAX_W and dsub_fn.get(f) and dsub_fn[f] == _tax_fn(name):
        s += TAX_W
        ev += 1
    return s, ev


def _best_cat(fids: list[int], d: dict[str, dict[str, float]], phrases: dict[int, tuple[str, ...]],
              vset: dict[int, set[int]], fps: dict[int, Any], cur_of: Any, dsub_fn: dict[int, str]) -> dict[int, str]:
    """資料ごとの辞書の 1 位。点 DICT_MIN 以上、根拠 DICT_EVIDENCE 以上、今の分類（確定した分類のどれかなら）か 2 位との
    差 DICT_MARGIN 以上のものだけ。"""
    best: dict[int, str] = {}
    for f in fids:
        sc = {c: _score(f, d[c], c, phrases, vset, fps, dsub_fn) for c in d}
        top_c = max(sc, key=lambda c: (sc[c][0], c))
        s1, ev = sc[top_c]
        if s1 < DICT_MIN or ev < DICT_EVIDENCE:
            continue
        cur = cur_of(f)
        if cur is not None and cur in sc and cur != top_c:
            s2 = sc[cur][0]
        else:
            s2 = max((v[0] for c, v in sc.items() if c != top_c), default=0.0)
        if s1 - s2 < DICT_MARGIN:
            continue
        best[f] = top_c
    return best


def _spread_cluster(best: dict[int, str], res: Any, fids: list[int]) -> dict[int, str]:
    mem: dict[tuple[str, str], list[int]] = defaultdict(list)
    for f in fids:
        if res.sub.get(f):
            mem[(res.top[f], res.sub[f])].append(f)
    out = dict(best)
    for _k, ms in mem.items():
        if len(ms) < 2:
            continue
        cnt = Counter(best[f] for f in ms if f in best)
        if not cnt:
            continue
        c, k = cnt.most_common(1)[0]
        if k >= CLUSTER_SHARE * len(ms) and k == sum(cnt.values()):
            for f in ms:
                out.setdefault(f, c)
    return out


def _scheme_assign(kind: str, res: Any, fps: dict[int, Any], fids: list[int], vi: dict[int, array],
                   vw: dict[int, array], dsub_fn: dict[int, str]) -> dict[int, str]:
    """骨組みの案の割り当て（資料 → 分野の鍵）。current：今のまま。folder：元の最上位のフォルダが今の分野の名前なら、
    そのフォルダの分野へ戻す（置き場・個人のフォルダの資料は今のまま）。content：元のフォルダを問わず、分野の重心
    （元のフォルダがその分野の資料で作る）の近い方へ配り直す。"""
    cur = {f: res.top[f] for f in fids}
    if kind == "current":
        return cur
    if kind == "function":
        # 業務の種類で分ける：辞書（taxonomy）の分野が付いた資料はその分野へ（鍵は名前から。今の分野の名前と同じならその鍵）
        by_name = {textkit.fold(v): k for k, v in res.top_name.items()}
        out = dict(cur)
        for f in fids:
            fn = dsub_fn.get(f)
            if fn:
                out[f] = by_name.get(textkit.fold(fn), "fn:" + fn)
        return out
    by_name = {textkit.fold(v): k for k, v in res.top_name.items()}
    home = {}
    for f in fids:
        fp = fps.get(f)
        if fp is not None and fp.shows and not fp.weak:
            k = by_name.get(textkit.fold(fp.shows[0]))
            if k is not None:
                home[f] = k
    if kind == "folder":
        return {**cur, **home}
    mem: dict[str, list[int]] = defaultdict(list)
    for f, k in home.items():
        mem[k].append(f)
    cens = {k: _centroid(ms[:MAX_FILES], vi, vw) for k, ms in mem.items() if len(ms) >= MIN_DF}
    if len(cens) < 2:
        return cur
    out = dict(cur)
    for f in fids:
        if vi.get(f):
            out[f] = max(cens, key=lambda k: (_cos_c(f, *cens[k], vi, vw), k))
    return out


def _apply_scheme(opt: dict[str, Any], res: Any, fps: dict[int, Any], stat: Counter[str],
                  vi: dict[int, array], vw: dict[int, array], dsub_fn: dict[int, str]) -> None:
    """骨組みの案を当てる（今の案なら何もしない）。主題はそのまま。"""
    kind = opt.get("kind")
    if kind not in ("folder", "content", "function"):
        return
    fids = sorted(res.top)
    asg = _scheme_assign(kind, res, fps, fids, vi, vw, dsub_fn)
    for f, k in asg.items():
        if res.top[f] != k:
            if k.startswith("fn:"):
                res.top_name.setdefault(k, k[3:])
            res.top[f], res.top_conf[f], res.top_src[f] = k, USER_CONF, DICT_SRC
            stat["scheme_moved"] += 1


def _party_set(conn: Any) -> set[str]:
    """describe の相手先・自分の組織の名前（party_step が台帳に残した候補）。分類の名前が相手先なら、分野にも辞書にもしない
    （案件・相手先の軸は整理の側の集約が受け持つ）。"""
    return {textkit.fold(x) for q in (loads(get_meta(conn, META_Q), []) or []) if q.get("kind") == "party"
            for x in (q.get("key") or "", q.get("name") or "") if x}


def _is_party(name: str, parties: set[str]) -> bool:
    return bool(parties) and (textkit.fold(name) in parties or textkit.fold(textkit.party_key(name)) in parties)


TRACE_MAX = 2000   # 答えの追跡（Step.trace）に残す、動かした資料の上限


def _index(files: dict[int, Any], res: Any, phrases: dict[int, tuple[str, ...]], vi: dict[int, array]) -> dict[str, Any]:
    """答えの当て方と質問の候補で使い回す索引（元のフォルダの段・資料ごとの語の集合・句の文書頻度）。分析ごとに 1 回。"""
    fids = sorted(res.top)
    df: Counter[str] = Counter()
    for f in fids:
        df.update(phrases.get(f, ()))
    return {"fps": _fpaths(files, fids), "vset": _vset(vi, fids), "df": df}


def apply_dict_answers(answers: list[dict[str, Any]], res: Any, files: dict[int, Any],
                       phrases: dict[int, tuple[str, ...]], vi: dict[int, array], vw: dict[int, array],
                       parties: set[str] | None = None, idx: dict[str, Any] | None = None,
                       step: Step | None = None) -> dict[str, int]:
    """scheme・pick_categories・pick_terms の答えを当てる。idx は _index の索引（同じ分析の中で使い回す）。
    step は topic_step の 1 回分の状態（辞書の主題・診断の入力・答えの追跡）。"""
    step = step if step is not None else Step()
    dg, dsub_fn = step.diag, step.dsub_fn
    st = _cat_state(answers, dg.given_names)
    stat: Counter[str] = Counter()
    fids = sorted(res.top)
    if not fids:
        return {}
    idx = idx or _index(files, res, phrases, vi)
    fps = idx["fps"]
    if st["scheme"]:
        _apply_scheme(st["scheme"], res, fps, stat, vi, vw, dsub_fn)
    if not st["cats"]:
        return dict(stat)
    vset, df = idx["vset"], idx["df"]
    first = _first_tops(fps)
    given = set(dg.given_names) | {x for g in dg.given_names for x in g.split("/")}
    cats = [c for c in st["cats"] if c in given or (not _is_party(c, parties or set()) and _anchored(c, res, first))]
    parent = dict(st["parent"])
    if dg.level_by_contain and not parent:
        parent = _diag.contain_parents(cats, {c: set(_seed_files(c, "top", res, fps, phrases, dsub_fn)) for c in cats},
                                       dg.contain_share)
    if parent:
        tops = [c for c in cats if c not in parent]
    else:
        tops = [c for c in cats if not DICT_LEAF or _level(c, res, first) == "top"]
    leaves = [c for c in cats if c not in tops]
    dest = {}
    for nm in tops:
        ex = next((k for k, v in res.top_name.items() if _same_name(nm, v)), None)
        dest[nm] = ex or orgtopics.key_of(nm)
    if tops:
        name_of_key = {k: nm for nm, k in dest.items()}
        d_all = _dictionary(tops, st["terms"], phrases, vset, fids, df, files)
        best = _best_cat(fids, d_all, phrases, vset, fps,
                         lambda f: name_of_key.get(res.top.get(f)), dsub_fn)
        # 名前を見せて印の付かなかった今の分野：その資料を、辞書の点（1 位が DICT_MIN 未満でも）か、確定した分野の重心の
        # 近い方へ（印の無い名前の束は近い確定分類へ寄せる）
        gone = {k for k, v in res.top_name.items() if (dg.given_names or v in st["shown"])
                and not any(_same_name(v, c) for c in st["cats"])}
        if gone:
            live = {nm: [f for f in fids if res.top[f] == dest[nm]] for nm in tops}
            cens = {nm: _centroid(ms[:MAX_FILES], vi, vw) for nm, ms in live.items() if ms}
            for f in fids:
                if res.top[f] not in gone or f in best:
                    continue
                sc = {c: _score(f, d_all[c], c, phrases, vset, fps, dsub_fn)[0] for c in tops}
                c1 = max(sc, key=lambda c: (sc[c], c)) if sc else None
                if c1 is not None and sc[c1] > 0 and sorted(sc.values())[-2:][0] < sc[c1]:
                    best[f] = c1
                    continue
                if cens:
                    nm = max(cens, key=lambda c: _cos_c(f, *cens[c], vi, vw))
                    if _cos_c(f, *cens[nm], vi, vw) >= DISSOLVE_SIM:
                        best[f] = nm
        for f in step.case_files:   # 診断の case_names
            cs = [c for c in tops if any(_same_name(c, x) for x in dg.case_names)]
            if f in res.top and cs:
                best[f] = max(cs, key=lambda c: (_score(f, d_all[c], c, phrases, vset, fps, dsub_fn)[0], c)) \
                    if len(cs) > 1 else cs[0]
        if dg.assign_all:   # 診断：辞書で決まらない資料も、与えた最上位の種の重心の近い方へ
            mem_ = defaultdict(set)
            for c in tops:
                mem_[c].update(_seed_files(c, "top", res, fps, phrases, dsub_fn))
            for f, c in best.items():
                mem_[c].add(f)
            cens_ = {c: _centroid(sorted(ms)[:MAX_FILES], vi, vw) for c, ms in mem_.items() if ms}
            for f in fids:
                if f not in best and cens_ and vi.get(f):
                    c = max(cens_, key=lambda c: (_cos_c(f, *cens_[c], vi, vw), c))
                    if _cos_c(f, *cens_[c], vi, vw) >= DISSOLVE_SIM:
                        best[f] = c
        if CLUSTER_SHARE < 1:
            # まとまり（今の分野・主題）の資料の CLUSTER_SHARE 以上が辞書で同じ分類なら、残り（辞書で別の分類でないもの）も
            best = _spread_cluster(best, res, fids)
        by_c: dict[str, list[int]] = defaultdict(list)
        for f, c in best.items():
            if res.top.get(f) != dest[c]:
                by_c[c].append(f)
        for c, mv in sorted(by_c.items()):
            if len(mv) > max(SPREAD_MAX, DICT_MOVE_MAX * len(fids)):
                stat["held"] += 1
                continue
            res.top_name.setdefault(dest[c], c)
            fn = _tax_fn(c)
            step.trace[c] = {"answers": st["src"].get(c, []), "top": c, "moved": sorted(mv)[:TRACE_MAX]}
            for f in mv:
                res.top[f], res.top_conf[f], res.top_src[f] = dest[c], USER_CONF, DICT_SRC
                if fn and dsub_fn.get(f) == fn and step.dsub.get(f):
                    res.sub[f], res.sub_conf[f] = step.dsub[f], USER_CONF   # 辞書の主題（分類と同じ分野のもの）に置く
                    res.sub_src[f] = SUB_DICT_SRC
            stat["moved_top"] += len(mv)
    if leaves and (DICT_LEAF or parent):
        best = _best_cat(fids, _dictionary(leaves, st["terms"], phrases, vset, fids, df, files), phrases, vset, fps,
                         lambda f: next((c for c in leaves if res.sub.get(f) and _same_name(c, res.sub[f])), None), dsub_fn)
        home: dict[str, str] = {}
        for c in leaves:
            cnt = Counter(res.top[f] for f, cc in best.items() if cc == c)
            if cnt:
                home[c] = cnt.most_common(1)[0][0]
            if parent.get(c) in dest:
                home[c] = dest[parent[c]]
        by_c = defaultdict(list)
        for f, c in best.items():
            if c in home and (res.top.get(f) != home[c] or not res.sub.get(f) or not _same_name(c, res.sub[f])):
                by_c[c].append(f)
        for c, mv in sorted(by_c.items()):
            if len(mv) > max(SPREAD_MAX, DICT_MOVE_MAX * len(fids)):
                stat["held"] += 1
                continue
            for f in mv:
                res.top[f], res.top_conf[f], res.top_src[f] = home[c], USER_CONF, DICT_SRC
                res.sub[f], res.sub_conf[f], res.sub_src[f] = c, USER_CONF, DICT_SRC
            stat["moved_leaf"] += len(mv)
    return dict(stat)


def _ig(k: int, n_t: int, n_c: int, n: int) -> float:
    """句の有無と分類の情報利得（k＝句があり分類にもある資料、n_t＝句の資料、n_c＝分類の資料、n＝全体）。"""
    def h(p: float) -> float:
        return 0.0 if p <= 0 or p >= 1 else -(p * math.log2(p) + (1 - p) * math.log2(1 - p))
    if n_t == 0 or n_t >= n or n_c >= n:
        return 0.0
    return h(n_c / n) - (n_t / n) * h(k / n_t) - ((n - n_t) / n) * h((n_c - k) / (n - n_t))


def pick_questions(answers: list[dict[str, Any]], res: Any, files: dict[int, Any], phrases: dict[int, tuple[str, ...]],
                   vi: dict[int, array], vw: dict[int, array], parties: set[str] | None = None,
                   idx: dict[str, Any] | None = None, step: Step | None = None,
                   serve: frozenset[str] | tuple[str, ...] = tuple(_PICK_KINDS)) -> list[dict[str, Any]]:
    """第 2 回の質問の候補：骨組みの案（scheme）、分類の名前（pick_categories）、確定した分類の句（pick_terms）。
    serve（出す種類）に無い種類は作らない。"""
    step = step if step is not None else Step()
    dg, dsub_fn = step.diag, step.dsub_fn
    fids = sorted(res.top)
    n = len(fids)
    if n < 2 * MIN_DF:
        return []
    st = _cat_state(answers, dg.given_names)
    asked = {(a["q"].get("type"), a["q"].get("key")) for a in answers}
    idx = idx or _index(files, res, phrases, vi)
    fps = idx["fps"]
    first = _first_tops(fps)
    out: list[dict[str, Any]] = []
    df_ph = idx["df"]
    hi = max(MIN_DF, int(MAX_DF_SHARE * n))
    # --- 骨組みの案：今の案／元の最上位のフォルダを残す案／中身で配り直す案（割り当てが違うときだけ聞く）
    if "scheme" in serve and ("scheme", "scheme") not in asked:
        asg = {k: _scheme_assign(k, res, fps, fids, vi, vw, dsub_fn) for k in ("current",) + tuple(SCHEME_KINDS)}
        diff = {k: sum(1 for f in fids if asg[k].get(f) != asg["current"].get(f)) for k in asg}
        kinds = ["current"] + [k for k in SCHEME_KINDS if diff[k] >= max(PICK_MIN_FILES, SCHEME_MIN_DIFF * n)]
        kinds = kinds[:4]
        if len(kinds) >= 2:
            small = dg.scheme_assign and n <= dg.scheme_assign_max   # 診断：案に割り当てを付ける
            name = lambda k: res.top_name.get(k, k[3:] if k.startswith("fn:") else k)  # noqa: E731
            ops = []
            for i, k in enumerate(kinds):
                cnt = Counter(name(t) for t in asg[k].values())
                o: dict[str, Any] = {"id": f"s{i}", "kind": k,
                                     "tops": [{"name": x, "count": c} for x, c in cnt.most_common(PICK_MAX)]}
                if small:
                    keep = {t["name"] for t in o["tops"]}
                    o["assign"] = {files[f].rel_path: name(t) for f, t in asg[k].items() if f in files and name(t) in keep}
                ops.append(o)
            out.append({"id": "sc:0", "type": "scheme", "kind": "scheme", "key": "scheme",
                        "text": "資料の一番上の分け方として、どれが近いですか？（今の案／元の部署のフォルダのまま／中身で配り直す／業務の種類で分ける）",
                        "options": ops, "impact": max(diff.values()), "u": 1.0, "p": 1.0, "spec": 1.0, "fids": [],
                        "score": round(math.log2(1 + max(diff.values())) * TYPE_W["scheme"], 5)})
    # --- 分類の名前（次の頁は、見せていない名前から）。今の分野の名前、元のフォルダの 1 段目、句の頭の短い語（「人事評価」
    #     「人事異動」の「人事」：多くの句をまとめる語は分類の名前になりやすい）、元のフォルダの深い段・主題の名前の順
    taken = list(st["shown"]) + st["cats"]
    bad = lambda nm: (nm in orgtopics.GENERIC_NAMES or orgtopics.unreadable(nm) or nm.startswith("未整理")  # noqa: E731
                      or _is_party(nm, parties or set()) or any(_same_name(nm, x) for x in taken))
    tiers: list[Counter[str]] = [Counter(), Counter(), Counter(), Counter(), Counter()]
    tiers[4] = Counter(dsub_fn[f] for f in fids if f in dsub_fn)
    tiers = [tiers[0], tiers[1], tiers[4], tiers[2], tiers[3]]
    for f in fids:
        nm = res.top_name.get(res.top[f], "")
        if nm:
            tiers[0][nm] += 1
        fp = fps.get(f)
        if fp is not None and fp.shows:
            tiers[1][fp.shows[0]] += 1
            for x in fp.shows[1:]:
                tiers[4][x] += 1
        if res.sub.get(f):
            tiers[4][res.sub[f]] += 1
    heads: dict[str, set[str]] = defaultdict(set)
    for t, c in df_ph.items():
        if c >= 2 and len(t) >= 3:
            for L in range(HEAD_MIN, min(HEAD_MAX, len(t) - 1) + 1):
                heads[t[:L]].add(t)
    hd: Counter[str] = Counter()
    for h, ts in heads.items():
        if h in df_ph and len(ts) >= HEAD_PHRASES and h not in orgtopics.GENERIC_NAMES \
                and not orgtopics._NUMSYM.fullmatch(h):   # 頭の語は、それ自体も 1 つの句（語の切れ目）であるもの
            hd[h] = sum(df_ph[t] for t in ts)
    tiers[3].update({h: c for h, c in hd.items() if not textkit.doctype_of(h) and h not in _BAD})
    names: list[tuple[str, int]] = []
    for tier in tiers:
        for nm, c in tier.most_common():
            if len(names) >= PICK_MAX:
                break
            if c < PICK_MIN_FILES or bad(nm) or any(_same_name(nm, x) for x, _c in names) \
                    or any(nm != x and (nm in x or x in nm) for x, _c in names):
                continue
            names.append((nm, c))
    if names and "pick_categories" in serve:
        page = st["pages"]
        imp = sum(c for _nm, c in names)
        out.append({"id": f"pc:{page}", "type": "pick_categories", "kind": "pick_categories", "key": f"cat:{page}",
                    "text": "資料を分ける分類（一番上の分類か、その中の分類）として正しい名前に、すべて印を付けてください",
                    "candidates": [nm for nm, _c in names],
                    "impact": imp, "u": 1.0, "p": 1.0, "spec": 1.0 / (1 + page), "fids": [],
                    "score": round(math.log2(1 + imp) * TYPE_W["pick_categories"] / (1 + page), 5)})
    # --- 確定した分類の句：その分類の資料（種）の重心に近い資料に出る句（種の外も候補にする）
    labels = {textkit.fold(x) for x in st["cats"]}
    docs_of: dict[str, list[int]] | None = None
    tid_cnt: Counter[int] | None = None
    for c in (st["cats"] if "pick_terms" in serve else ()):
        tpage = sum(1 for a in answers if a["q"].get("type") == "pick_terms" and a["q"].get("category") == c)
        key = f"terms:{c}:{tpage}"
        if tpage >= TERM_PAGES or ("pick_terms", key) in asked or _is_party(c, parties or set()) \
                or not _anchored(c, res, first):
            continue
        lv = _level(c, res, first) if DICT_LEAF else "top"
        seeds = _seed_files(c, lv, res, fps, phrases, dsub_fn)
        if len(seeds) < 2:
            continue
        if docs_of is None:
            docs_of = defaultdict(list)
            for f in fids:
                for t in phrases.get(f, ()):
                    if 2 <= df_ph[t] <= hi and len(docs_of[t]) < MAX_FILES:
                        docs_of[t].append(f)
        cen = _centroid(seeds[:MAX_FILES], vi, vw)
        fsim = {f: _cos_c(f, *cen, vi, vw) for f in fids}   # 資料ごとに 1 回（句ごとに数え直さない。10 万件）
        cand = []
        for t, ds in docs_of.items():
            if not _term_ok(t, labels) or t in st["tshown"].get(c, set()):
                continue
            sim = sum(fsim[f] for f in ds) / len(ds)
            if sim < TERM_SIM_MIN:
                continue
            cand.append((sim * math.log2(1 + len(ds)), t))
        cand.sort(reverse=True)
        pick: list[str] = []
        fn = _tax_fn(c)
        if fn and TAX_TERMS:
            if tid_cnt is None:
                tid_cnt = Counter()
                for f in fids:
                    tid_cnt.update(vi.get(f, ()))
            tw = sorted(((max(df_ph[w], tid_cnt[orgtopics._term_id(w.lower())]), w) for w in _tax()[1][fn]
                         if w not in st["tshown"].get(c, set()) and not _same_name(w, c)), reverse=True)
            for k, w in tw:
                if k < 2 or k > hi or len([x for x in pick]) >= TAX_TERMS:
                    continue
                if any(w in o or o in w for o in pick):
                    continue
                pick.append(w)
        for _g, t in cand:
            if any(t in o or o in t for o in pick):
                continue   # 同じ句の部分（「安全衛生」と「安全衛生委員会」）は 1 つだけ
            pick.append(t)
            if len(pick) >= PICK_MAX:
                break
        if not pick:
            continue
        out.append({"id": f"pt:{hashlib.sha1(c.encode()).hexdigest()[:10]}:{tpage}", "type": "pick_terms", "kind": "pick_terms",
                    "category": c, "key": key, "text": f"「{c}」の資料らしい語句に、すべて印を付けてください",
                    "terms": pick, "impact": len(seeds), "u": 1.0, "p": 1.0,
                    "spec": 1.0 if any(_same_name(c, v) for v in res.top_name.values()) else NEW_CAT_W,
                    "fids": seeds[:KEEP_FIDS],
                    "score": round(math.log2(1 + len(seeds)) * TYPE_W["pick_terms"], 5)})
        out[-1]["score"] = round(out[-1]["score"] * out[-1]["spec"] / (1 + tpage), 5)
        out[-1]["spec"] = out[-1]["spec"] / (1 + tpage)
    return out


# ================================================================== 元の最上位のフォルダを残すか、中身で配り直すか（keep_folder）
# 第 13 回の分類の担当の結果：最上位の取り違えの最多は「元の最上位のまま」。元の部署のフォルダ X にあって今も分野 X に
# いる資料のうち、中身（辞書の分野・分野の重心）が別の分野 T を指すものを束にし、「X のまま残すか、例のように T へ
# 配り直すか」を聞く。例は残す 1 件・動かす 2 件まで。答え move なら束を T へ（束は例と同じ行き先の候補で、
# 辞書の分野と重心の両方が T を指す資料だけ。KEEP_SPREAD で例と同じ句・同じ元フォルダの資料に絞ることもできる）。
KEEP_MIN = 3           # 束の大きさの下限
KEEP_MARGIN = 0.05     # 今の分野にない分野へ：重心の近さが元の分野より、この差以上近いこと
KEEP_SPREAD = "bundle"  # bundle＝束の全部／shared＝例と句か元フォルダを共有する資料だけ
KEEP_DEST = "both"     # 行き先：tops＝今のほかの分野だけ／both＝辞書の分野の名前も（参照の最上位と名前が合わず答えが none になりやすい）
TYPE_W["keep_folder"] = 5.0
COST["keep_folder"] = 1.0


def _keep_bundles(res: Any, fps: dict[int, Any], fids: list[int], vi: dict[int, array], vw: dict[int, array],
                  dsub_fn: dict[int, str]) -> dict[tuple[str, str], list[int]]:
    """(元の分野の鍵 X, 行き先の名前 T) → 束。T は辞書（taxonomy）の分野の名前か、今のほかの分野の名前。"""
    by_name = {textkit.fold(v): k for k, v in res.top_name.items()}
    home: dict[int, str] = {}
    for f in fids:
        fp = fps.get(f)
        if fp is not None and fp.shows and not fp.weak:
            k = by_name.get(textkit.fold(fp.shows[0]))
            if k is not None and res.top.get(f) == k:
                home[f] = k
    mem: dict[str, list[int]] = defaultdict(list)
    for f, k in home.items():
        mem[k].append(f)
    cen = {k: _centroid(ms[:MAX_FILES], vi, vw) for k, ms in mem.items() if len(ms) >= MIN_DF}
    fmem: dict[str, list[int]] = defaultdict(list)
    for f in fids:
        if dsub_fn.get(f):
            fmem[dsub_fn[f]].append(f)
    fcen = {fn: _centroid(ms[:MAX_FILES], vi, vw) for fn, ms in fmem.items() if len(ms) >= MIN_DF}
    out: dict[tuple[str, str], list[int]] = defaultdict(list)
    for f, x in home.items():
        if x not in cen or not vi.get(f):
            continue
        xn = res.top_name.get(x, x)
        sx = _cos_c(f, *cen[x], vi, vw)
        fn = dsub_fn.get(f)
        if KEEP_DEST == "both" and fn and fn in fcen and not _similar_names(fn, xn) and _cos_c(f, *fcen[fn], vi, vw) >= sx:
            out[(x, fn)].append(f)
            continue
        oth = [(k, _cos_c(f, *c, vi, vw)) for k, c in cen.items() if k != x]
        if oth:
            k, s_ = max(oth, key=lambda kv: (kv[1], kv[0]))
            tn = res.top_name.get(k, k)
            if s_ >= sx + KEEP_MARGIN and not _similar_names(tn, xn):
                out[(x, tn)].append(f)
    return {k: v for k, v in out.items() if len(v) >= KEEP_MIN}


def _similar_names(a: str, b: str) -> bool:
    """行き先と元のフォルダが似た名前（「人事」と「人事部」、「総務」と「総務・人事」）なら聞かない（答えが割れる）。"""
    parts = lambda s: [s] + [x for x in s.split("・") if len(x) >= 2]  # noqa: E731
    return any(_same_name(x, y) for x in parts(a) for y in parts(b))


def keep_questions(answers: list[dict[str, Any]], res: Any, files: dict[int, Any], vi: dict[int, array],
                   vw: dict[int, array], idx: dict[str, Any], step: Step | None = None) -> list[dict[str, Any]]:
    fids = sorted(res.top)
    asked = {a["q"].get("key") for a in answers if a["q"].get("type") == "keep_folder" and a.get("answer") != "unknown"}
    rel = {f: files[f].rel_path for f in fids if f in files}
    out = []
    bundles = _keep_bundles(res, idx["fps"], fids, vi, vw, (step or Step()).dsub_fn)
    for (x, t), b in sorted(bundles.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        key = f"{x}|{t}"
        if key in asked:
            continue
        mv_ex = _examples(b, 2, vi, vw, res, rel, None, files)
        rest = [f for f in fids if res.top.get(f) == x and f not in set(b)]
        kp_ex = _examples(rest, 1, vi, vw, res, rel, None, files) if rest else []
        xn = res.top_name.get(x, x)
        q = {"id": "kf:" + hashlib.sha1(key.encode()).hexdigest()[:12], "type": "keep_folder", "kind": "keep_folder",
             "key": key, "folder": xn, "keep": [rel[f] for f in kp_ex if f in rel],
             "move": [{"path": rel[f], "to": t} for f in mv_ex if f in rel],
             "text": f"「{xn}」のフォルダの資料は、そのまま残しますか？ 例のように「{t}」へ配り直しますか？",
             "impact": len(b), "u": 1.0, "p": 1.0, "spec": 1.0, "fids": sorted(b)[:KEEP_FIDS],
             "score": round(math.log2(1 + len(b)) * TYPE_W["keep_folder"], 5)}
        if q["move"]:
            out.append(q)
    return out[:MAX_CANDS]


def apply_keep_answers(answers: list[dict[str, Any]], res: Any, files: dict[int, Any], phrases: dict[int, tuple[str, ...]],
                       vi: dict[int, array], vw: dict[int, array], idx: dict[str, Any],
                       step: Step | None = None) -> dict[str, int]:
    """keep_folder の答えを当てる。move：その時点の束（同じ X・同じ T）を T へ。keep・none・unknown は何も変えない。"""
    step = step if step is not None else Step()
    stat: Counter[str] = Counter()
    todo = [a for a in answers if a["q"].get("type") == "keep_folder" and a.get("answer") == "move"]
    if not todo:
        return {}
    fids = sorted(res.top)
    bundles = _keep_bundles(res, idx["fps"], fids, vi, vw, step.dsub_fn)
    fid_of = {files[f].rel_path: f for f in fids if f in files}
    by_name = {textkit.fold(v): k for k, v in res.top_name.items()}
    for a in todo:
        q = a["q"]
        x, t = q["key"].split("|", 1)
        b = list(bundles.get((x, t), []))
        ex = [fid_of[m["path"]] for m in q.get("move", []) if m.get("path") in fid_of]
        b = sorted(set(b) | {f for f in ex if res.top.get(f) == x})
        if KEEP_SPREAD == "shared" and ex:
            ph_ex = {p for f in ex for p in phrases.get(f, ())}
            fo_ex = {files[f].rel_path.rsplit("/", 1)[0] for f in ex}
            b = [f for f in b if f in ex or files[f].rel_path.rsplit("/", 1)[0] in fo_ex or ph_ex & set(phrases.get(f, ()))]
        if len(b) > SPREAD_MAX:
            stat["held"] += 1
            continue
        k = by_name.get(textkit.fold(t)) or "fn:" + t
        res.top_name.setdefault(k, t)
        sub_fn = _tax_fn(t)
        for f in b:
            res.top[f], res.top_conf[f], res.top_src[f] = k, USER_CONF, "user"
            if sub_fn and step.dsub_fn.get(f) == sub_fn and step.dsub.get(f):
                res.sub[f], res.sub_conf[f], res.sub_src[f] = step.dsub[f], USER_CONF, SUB_DICT_SRC
        step.trace[f"{res.top_name.get(x, x)}→{t}"] = {"answers": [a.get("id")], "top": t, "moved": sorted(b)[:TRACE_MAX]}
        stat["keep_moved"] += len(b)
    return dict(stat)
