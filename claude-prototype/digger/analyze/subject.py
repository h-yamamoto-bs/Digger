"""業務の分野（ファセット function）と主題（ファセット subject）。

1. 辞書：taxonomy.py の主題ごとの手がかりの語を、題名・本文の冒頭・表の列見出し・名前・フォルダ名と照合する。
   - 場所の重み：題名 1.5、表の列見出し 1.5、本文 1.0（同じ語の繰り返しは 1+log）、名前 1.2（本文を読めたときは 0.8。
     名前は使い回しや付け間違いがあるので、本文を優先する）、フォルダ名 0.6。
   - 語の重み：多くのファイルに出る語は下げる（全体の 5% を超えたら対数で 0.2 まで）。2 文字の語は 0.7。
     複数の主題に出る語は主題の数で割る。文書の種類（見積書 → 見積 など）も手がかりにする。
   - 本文を読めないファイルは名前とフォルダ名だけで決め、確からしさを 0.7 倍にする（source=name／path）。
2. 意味の近さ（任意）：embed.py の部品があれば、文書（題名＋冒頭＋タグ）と主題の説明文の近さを足す。無ければ 1 だけ。
3. 近いファイルでならす：同じ版違い・案件・様式の群（0.6）と同じフォルダ（0.3）の点の平均を足す。
4. 決めきれないもの：話題のまとまり（topics.py）の中で過半が同じ主題ならそれを弱く付け（source=cluster）、
   そうでなければ話題の名前を辞書に無い主題として付ける（value は "t:" ＋ キー、function は付けない）。

value は主題の id（"hr_training" など）。label は名前（利用者が rules で改名できる）。
"""
from __future__ import annotations

import heapq
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator

from . import taxonomy, textkit
from .facets import Facet

_KATA = re.compile(r"[ァ-ヺー]")
_ALNUM = re.compile(r"[a-z0-9]")

MIN_SCORE = 1.0          # 主題を付ける点の下限
FUNC_MIN_SCORE = 1.0
MAX_FACETS = 2           # 1 ファイルに付ける主題の数（2 つ目は 1 つ目の 6 割以上のときだけ）
COMMON_RATIO = 0.05
# 場所の重み。本文は冒頭（BODY_LEAD 文字）とそれ以降で分ける。表の列見出しは表のときだけ強い
W_SOURCE = {"title": 1.5, "lead": 1.0, "body": 0.5, "label": 1.0, "sheet_label": 1.5, "name": 1.2,
            "name_weak": 1.0, "path": 0.6}
SATURATE = 1.5           # 1 つの場所から 1 つの主題に入る点の飽和（多くの一般語が並ぶ本文で主題が決まらないように）
BODY_LEAD = 300
W_GROUP, W_FOLDER = 0.6, 0.3
W_DEPT = 0.4             # フォルダの部署名 → 分野（その分野の主題にも少し）
UNREAD_FACTOR = 0.7
UNREAD_MIN_SCORE = 0.5   # 本文を読めないファイルで、名前の語から主題を付ける点の下限（確からしさは低いまま）
# 文書の形を表すだけの主題（ほかの主題と並んだら後ろに回す）
GENERIC_SUBJECTS = {"gen_meeting": 0.4, "pub_application": 0.5, "mkt_survey": 0.7, "gen_documents": 0.7}
# 部署名に含まれる語 → 分野
DEPT_FUNCTION: dict[str, str] = {
    "人事": "hr", "労務": "hr", "総務": "general", "庶務": "general", "経理": "finance", "財務": "finance",
    "会計": "finance", "営業": "sales", "販売": "sales", "経営企画": "planning", "企画": "planning", "経営": "planning",
    "開発": "rnd", "技術": "rnd", "研究": "rnd", "情報システム": "it", "情シス": "it", "システム": "it",
    "品質": "quality", "安全": "quality", "製造": "production", "生産": "production", "工場": "production",
    "法務": "legal", "広報": "marketing", "購買": "purchasing", "調達": "purchasing", "資材": "purchasing",
    "物流": "logistics", "工務": "construction", "工事": "construction", "施設": "facility", "設備": "facility",
}

# 文書の種類 → 主題（文書の種類だけで主題が決まるもの）
DOCTYPE_SUBJECT: dict[str, str] = {
    "見積書": "sales_quote", "請求書": "fin_billing", "納品書": "sales_delivery", "領収書": "fin_expense",
    "発注書": "pur_orders", "注文請書": "sales_orders", "契約書": "legal_contracts", "覚書": "legal_contracts",
    "議事録": "gen_meeting", "規程": "gen_rules", "手順書": "gen_rules", "稟議書": "gen_documents",
    "履歴書": "hr_recruit", "要件定義書": "rnd_development", "設計書": "rnd_development", "精算書": "fin_expense",
    "勤務表": "hr_attendance", "評価表": "hr_evaluation", "予算書": "fin_budget", "決算書": "fin_accounting",
    "企画書": "plan_newbiz", "提案書": "sales_proposal", "課題管理表": "rnd_development",
}
W_DOCTYPE = 1.0


@dataclass
class Subject:
    id: str
    function: str
    name: str
    description: str
    cues: list[str]


@dataclass
class Taxonomy:
    functions: dict[str, str]
    subjects: dict[str, Subject]
    merged: dict[str, str] = field(default_factory=dict)   # 統合された id → 統合先

    def resolve(self, sid: str) -> str | None:
        seen = set()
        while sid in self.merged and sid not in seen:
            seen.add(sid)
            sid = self.merged[sid]
        return sid if sid in self.subjects else None


def load_taxonomy(raw_rules: dict[str, Any] | None = None) -> Taxonomy:
    """同梱の辞書に、台帳の rules の `taxonomy` の直しを当てる。

    {"add": [{"id", "function", "name", "cues": [...], "description"}], "cues": {id: [語, ...]},
     "rename": {id: 名前}, "rename_function": {id: 名前}, "merge": {id: 統合先 id}, "disable": [id, ...]}
    """
    funcs = dict(taxonomy.FUNCTIONS)
    subs = {sid: Subject(sid, fn, name, desc, list(cues)) for sid, fn, name, desc, cues in taxonomy.SUBJECTS}
    tx = Taxonomy(funcs, subs)
    conf = (raw_rules or {}).get("taxonomy")
    if not isinstance(conf, dict):
        return tx
    for a in conf.get("add") or []:
        if not isinstance(a, dict) or not a.get("id") or not a.get("name"):
            continue
        fn = str(a.get("function") or "")
        if fn and fn not in funcs:
            funcs[fn] = str(a.get("function_name") or fn)
        sid = str(a["id"])
        subs[sid] = Subject(sid, fn or (subs[sid].function if sid in subs else ""), str(a["name"]),
                            str(a.get("description") or a["name"]),
                            [str(c) for c in (a.get("cues") or [])] or [str(a["name"])])
    for sid, extra in (conf.get("cues") or {}).items():
        if sid in subs and isinstance(extra, list):
            subs[sid].cues.extend(str(c) for c in extra)
    for sid, name in (conf.get("rename") or {}).items():
        if sid in subs and name:
            subs[sid].name = str(name)
    for fn, name in (conf.get("rename_function") or {}).items():
        if fn in funcs and name:
            funcs[fn] = str(name)
    for src, dst in (conf.get("merge") or {}).items():
        if src in subs and dst in subs and src != dst:
            subs[dst].cues.extend(subs[src].cues)
            del subs[src]
            tx.merged[src] = dst
    for sid in conf.get("disable") or []:
        subs.pop(str(sid), None)
    return tx


class Matcher:
    """手がかりの語の照合（比較用のキーで、長い語を先に）。"""

    def __init__(self, tx: Taxonomy):
        self.cue_subjects: dict[str, list[str]] = defaultdict(list)
        for s in tx.subjects.values():
            for c in s.cues:
                k = textkit.fold(c)
                if len(k) >= 3 and k.endswith("ー") and _KATA.match(k[-2]):
                    k = k[:-1]   # 長音の有無は同じ語（「サーバー」「サーバ」）。照合の側で後ろの長音を許す
                if len(k) >= 2 and s.id not in self.cue_subjects[k]:
                    self.cue_subjects[k].append(s.id)
        # 頭の 2 文字 → その 2 文字で始まる語（長い順）。正規表現の大きな選択より速い（10 万件で効く）
        self.by_head: dict[str, list[str]] = defaultdict(list)
        for k in sorted(self.cue_subjects, key=lambda x: (-len(x), x)):
            self.by_head[k[:2]].append(k)

    def _ok(self, t: str, i: int, j: int, k: str) -> int:
        """t[i:j] が語 k に当たってよいか。よければ消費する終わりの位置、だめなら -1。"""
        prev = t[i - 1] if i > 0 else ""
        if k.isascii():
            # 英字の語は語の切れ目でだけ（「pc」が「pcb」に当たらない）
            if (prev and _ALNUM.match(prev)) or (j < len(t) and _ALNUM.match(t[j])):
                return -1
            return j
        # カタカナの端は語の切れ目でだけ（「ライン」が「オンライン」に、「テスト」が「コンテスト」に当たらない）
        if _KATA.match(k[0]) and prev and _KATA.match(prev):
            return -1
        if _KATA.match(k[-1]):
            if j < len(t) and t[j] == "ー":
                j += 1
            if j < len(t) and _KATA.match(t[j]):
                return -1
        return j

    def find(self, text: str) -> Counter[str]:
        out: Counter[str] = Counter()
        if not text or not self.by_head:
            return out
        t = textkit.fold(text)
        i, n = 0, len(t)
        heads = self.by_head
        while i < n - 1:
            cands = heads.get(t[i:i + 2])
            if cands:
                hit = -1
                for k in cands:
                    if t.startswith(k, i):
                        hit = self._ok(t, i, i + len(k), k)
                        if hit >= 0:
                            out[k] += 1
                            break
                if hit >= 0:
                    i = hit
                    continue
            i += 1
        return out


@dataclass
class _Ev:
    hits: dict[str, Counter[str]]   # 場所 → 語 → 回数
    doctype: str | None
    read: bool
    dept: str | None = None


# 採用済み（旧 MASK_PARTIES）：相手先の名前の中の語を主題の手がかりに数えない
TOP_KEEP = 8   # ファイルごとに持つ主題の点の数（10 万件のメモリ）


def _evidence(m: Matcher, files: dict[int, Any], names: dict[int, str], heads: dict[int, str],
              desc: dict[int, Any]) -> Iterator[tuple[int, _Ev]]:
    """ファイルごとの照合の結果を 1 件ずつ（全ファイル分を同時に持たない）。"""
    for fid, f in files.items():
        hits: dict[str, Counter[str]] = {}
        read = fid in heads
        d = desc.get(fid)
        # 相手先・自分の組織として読み取った名前の範囲は、主題の語を数えない（「○○看護ステーション」「○○保健所」の
        # 「看護」「保健」で分野を決めない。独立レビュー perturb_check 2 回目）
        orgs = sorted({x.label for x in getattr(d, "facets", ()) if x.facet == "party" and x.label and len(x.label) >= 2},
                      key=len, reverse=True)

        def find(t: str) -> Counter[str]:
            for nm in orgs:
                if nm in t:
                    t = t.replace(nm, " ")
            return m.find(t)
        if f.title and textkit.fold(f.title) != textkit.fold(names[fid]):
            hits["title"] = find(f.title)
        if read:
            hits["lead"] = find(heads[fid][:BODY_LEAD])
            hits["body"] = find(heads[fid][BODY_LEAD:])
        if getattr(f, "label_display", None):
            hits["sheet_label" if f.family == "sheet" else "label"] = find(" ".join(f.label_display.values()))
        hits["name"] = find(names[fid])
        parent = f.parent
        hits["path"] = find(parent.replace("/", " ")) if parent else Counter()
        dept = None
        for x in getattr(d, "facets", ()):
            if x.facet == "dept":
                dept = next((fn for w, fn in sorted(DEPT_FUNCTION.items(), key=lambda kv: -len(kv[0]))
                             if w in x.label), None)
                if dept:
                    break
        yield fid, _Ev({k: v for k, v in hits.items() if v}, getattr(d, "doctype", None), read, dept)


def _scores(tx: Taxonomy, m: Matcher, ev: Callable[[], Iterator[tuple[int, _Ev]]]
            ) -> tuple[dict[int, dict[str, float]], dict[int, str], dict[int, str], dict[int, set[str]]]:
    """2 回なめる（1 回目で語の文書頻度、2 回目で点）。戻り値は (点, 主な根拠の場所, 部署名からの分野,
    どの業務でも作る種類の文書で根拠の弱い主題)。"""
    n = 0
    df: Counter[str] = Counter()
    for _fid, e in ev():
        n += 1
        seen: set[str] = set()
        for c in e.hits.values():
            seen.update(c)
        df.update(seen)
    n = max(1, n)
    lim = max(3.0, COMMON_RATIO * n)

    def cue_w(k: str) -> float:
        w = 1.0
        if df[k] > lim:
            w = max(0.2, 1.0 - math.log(df[k] / lim) / math.log(20))
        if len(k) <= 2 or (k.isascii() and len(k) <= 3):
            w *= 0.7
        return w / len(m.cue_subjects[k])

    scores: dict[int, dict[str, float]] = {}
    main_src: dict[int, str] = {}
    depts: dict[int, str] = {}
    weak: dict[int, set[str]] = {}
    for fid, e in ev():
        if e.dept:
            depts[fid] = e.dept
        sc: dict[str, float] = defaultdict(float)
        by_src: dict[str, float] = defaultdict(float)
        for where, cnt in e.hits.items():
            sw = W_SOURCE["name_weak" if where == "name" and e.read else where]
            per: dict[str, float] = defaultdict(float)
            for k, tf in cnt.items():
                if where == "path" and k in (e.hits.get("name") or {}):
                    continue   # 名前にもある語をフォルダ名で二度数えない
                w = cue_w(k) * (1.0 + math.log(tf) if where in ("lead", "body") else 1.0)
                for sid in m.cue_subjects[k]:
                    per[sid] += w
            for sid, raw in per.items():
                v = sw * SATURATE * (1.0 - math.exp(-raw / SATURATE))
                sc[sid] += v
                by_src[where] += v
        for sid in list(sc):
            if sid in GENERIC_SUBJECTS:
                sc[sid] *= GENERIC_SUBJECTS[sid]
        if e.dept:
            for sid in list(sc):
                if tx.subjects[sid].function == e.dept:
                    sc[sid] += 0.25 * W_DEPT
        if e.doctype and e.doctype in DOCTYPE_SUBJECT:
            dsid = tx.resolve(DOCTYPE_SUBJECT[e.doctype])
            if dsid:
                sc[dsid] += W_DOCTYPE
        if e.doctype in GENERAL_DOCTYPES:
            # どの業務でも作る種類（アンケート・お知らせ・依頼）：名前・題名に手がかりが無く、本文の語 1 つだけで
            # 決まる主題は信用しない（社員旅行のアンケートが本文の 1 語で「研究・開発」になる。Q5）
            named: set[str] = set()
            words: dict[str, set[str]] = defaultdict(set)
            for where, cnt in e.hits.items():
                for k in cnt:
                    for sid in m.cue_subjects[k]:
                        if where in ("name", "title", "name_weak"):
                            named.add(sid)
                        else:
                            words[sid].add(k)
            weak[fid] = {sid for sid in sc if sid not in named and len(words.get(sid, ())) < 2}
        if not e.read:
            for sid in sc:
                sc[sid] *= UNREAD_FACTOR
        if sc:
            scores[fid] = dict(heapq.nlargest(TOP_KEEP, sc.items(), key=lambda kv: kv[1]))
            src = max(by_src.items(), key=lambda kv: kv[1])[0] if by_src else "name"
            main_src[fid] = {"label": "body", "sheet_label": "body", "lead": "body"}.get(src, src)
    return scores, main_src, depts, weak


def _smooth(scores: dict[int, dict[str, float]], files: dict[int, Any],
            groups: Iterable[Any]) -> dict[int, dict[str, float]]:
    """同じ群・同じフォルダのファイルの点の平均を足す（1 回だけ。自分の点は数えない）。"""
    def capped(v: dict[str, float]) -> dict[str, float]:
        tot = sum(v.values())
        f = min(1.0, 4.0 / tot) if tot > 0 else 0.0
        return {k: x * f for k, x in v.items()}
    cap = {fid: capped(v) for fid, v in scores.items()}
    mates: dict[int, set[int]] = defaultdict(set)
    for g in groups:
        if getattr(g, "status", "") == "candidate" or getattr(g, "kind", "") == "term":
            continue
        mem = [x for x in g.members if x in files]
        if 2 <= len(mem) <= 200:
            for x in mem:
                mates[x].update(mem)
    by_dir: dict[str, list[int]] = defaultdict(list)
    for fid, f in files.items():
        by_dir[f.parent].append(fid)
    dir_sum: dict[str, dict[str, float]] = {}
    for d, ids in by_dir.items():
        acc: dict[str, float] = defaultdict(float)
        for x in ids:
            for k, v in cap.get(x, {}).items():
                acc[k] += v
        dir_sum[d] = acc
    out: dict[int, dict[str, float]] = {}
    for fid, f in files.items():
        sc = dict(scores.get(fid, {}))
        ms = [x for x in mates.get(fid, ()) if x != fid]
        if ms:
            macc: dict[str, float] = defaultdict(float)
            for x in ms:
                for k, v in cap.get(x, {}).items():
                    macc[k] += v
            for k, v in macc.items():
                sc[k] = sc.get(k, 0.0) + W_GROUP * v / len(ms)
        ids = by_dir[f.parent]
        if len(ids) >= 2 and f.parent:
            own = cap.get(fid, {})
            for k, v in dir_sum[f.parent].items():
                rest = v - own.get(k, 0.0)
                if rest > 0:
                    sc[k] = sc.get(k, 0.0) + W_FOLDER * rest / (len(ids) - 1)
        if sc:
            out[fid] = dict(heapq.nlargest(TOP_KEEP, sc.items(), key=lambda kv: kv[1]))
    return out


GENERAL_DOCTYPES = {"アンケート", "通知", "依頼書"}   # どの業務でも作る文書の種類


def _decide(sc: dict[str, float], min_score: float) -> list[tuple[str, float]]:
    ranked = sorted(sc.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked or ranked[0][1] < min_score:
        return []
    s1 = ranked[0][1]
    s2 = ranked[1][1] if len(ranked) > 1 else 0.0
    out = [(ranked[0][0], s1 / (s1 + s2 + 0.8))]
    if len(ranked) > 1 and MAX_FACETS > 1 and s2 >= 0.6 * s1 and s2 >= min_score:
        s3 = ranked[2][1] if len(ranked) > 2 else 0.0
        out.append((ranked[1][0], s2 / (s1 + s2 + s3 + 0.8)))
    return out


def classify(files: dict[int, Any], names: dict[int, str], heads: dict[int, str], desc: dict[int, Any],
             groups: Iterable[Any] = (), raw_rules: dict[str, Any] | None = None,
             topic_of: dict[int, Facet] | None = None,
             semantic: Callable[[dict[int, str], Taxonomy], dict[int, dict[str, float]]] | None = None) -> dict[int, list[Facet]]:
    """file_id → [function と subject のファセット]。"""
    tx = load_taxonomy(raw_rules)
    m = Matcher(tx)
    raw, main_src, depts, weak = _scores(tx, m, lambda: _evidence(m, files, names, heads, desc))
    if semantic is not None:
        texts = {fid: " ".join(x for x in (getattr(files[fid], "title", "") or "", names[fid],
                                            heads.get(fid, "")[:400]) if x) for fid in files}
        for fid, extra in semantic(texts, tx).items():
            d = raw.setdefault(fid, {})
            for sid, v in extra.items():
                d[sid] = d.get(sid, 0.0) + v
            main_src.setdefault(fid, "model")
    groups = list(groups)
    smooth = _smooth(raw, files, groups)
    out: dict[int, list[Facet]] = defaultdict(list)
    for fid, sc in smooth.items():
        own = raw.get(fid, {})
        # 本文を読めないファイル（パスワード付き・破損）は名前だけが手がかり：名前の語（「人事評価」「給与」）で決める（Q10）
        unread = getattr(files[fid], "x_status", None) in ("encrypted", "corrupted", "error") \
            and main_src.get(fid) == "name"
        if unread:
            top2 = heapq.nlargest(2, sc.values())
            unread = len(top2) < 2 or top2[1] < 0.5 * top2[0]   # 名前の語が 1 つの主題だけを指すとき
        picks = _decide(sc, UNREAD_MIN_SCORE if unread else MIN_SCORE)
        if picks and picks[0][0] in weak.get(fid, ()) and own.get(picks[0][0], 0.0) >= 0.5 * sc[picks[0][0]]:
            continue   # 決めない（近いファイルからも決まらないもの。話題のまとまりで埋まることはある）
        for sid, conf in picks:
            src = main_src.get(fid, "name") if own.get(sid, 0.0) >= 0.5 * sc[sid] else "neighbor"
            s = tx.subjects[sid]
            out[fid].append(Facet("subject", sid, s.name, round(min(0.95, conf), 3), src))
        fsc: dict[str, float] = defaultdict(float)
        for sid, v in sc.items():
            if sid in tx.subjects and tx.subjects[sid].function:
                fsc[tx.subjects[sid].function] += v
        dept = depts.get(fid)
        if dept and fsc:
            fsc[dept] += W_DEPT
        fp = _decide(fsc, FUNC_MIN_SCORE)[:1]
        if picks and tx.subjects[picks[0][0]].function:
            # 主題が決まれば分野はその親（弱い主題を足し合わせた別の分野にしない。分類の親子を崩さない）
            fn = tx.subjects[picks[0][0]].function
            other = max((v for k, v in fsc.items() if k != fn), default=0.0)
            fp = [(fn, fsc[fn] / (fsc[fn] + other + 0.8))]
        for fn, conf in fp:
            src = main_src.get(fid, "name") if picks else "neighbor"
            out[fid].append(Facet("function", fn, tx.functions.get(fn, fn), round(min(0.95, conf), 3), src))
    # 決めきれないもの：話題のまとまり
    if topic_of:
        members: dict[str, list[int]] = defaultdict(list)
        for fid, t in topic_of.items():
            if fid in files:
                members[t.value].append(fid)
        for tv, ids in members.items():
            have = Counter(next((x.value for x in out[i] if x.facet == "subject"), None) for i in ids if out.get(i))
            have.pop(None, None)
            missing = [i for i in ids if not any(x.facet == "subject" for x in out.get(i, ()))]
            if not missing:
                continue
            best = have.most_common(1)[0] if have else None
            if best and best[1] >= max(2, 0.5 * (len(ids) - len(missing))) and best[1] >= 0.34 * len(ids):
                s = tx.subjects[str(best[0])]
                for i in missing:
                    out[i].append(Facet("subject", s.id, s.name, 0.3, "cluster"))
                    if s.function:
                        out[i].append(Facet("function", s.function, tx.functions.get(s.function, s.function),
                                            0.3, "cluster"))
            else:
                lab = topic_of[missing[0]].label
                for i in missing:
                    out[i].append(Facet("subject", tv, lab, round(0.5 * topic_of[i].score, 3), "cluster"))
    return dict(out)


def explicit_work(files: dict[int, Any], names: dict[int, str], by: dict[int, list[Facet]],
                  raw_rules: dict[str, Any] | None) -> set[int]:
    """代表的な業務の語がタイトル・名前と分類の両方で一致した文書。汎用の様式名だけでは決めない。"""
    matcher = Matcher(load_taxonomy(raw_rules))
    result: set[int] = set()
    reliable: set[tuple[str, str]] = set()
    possible: list[tuple[int, tuple[str, str]]] = []
    for fid, fs in by.items():
        labels = [x for x in fs if x.facet == "subject" and not x.value.startswith("t:")]
        if not labels:
            continue
        label = max(labels, key=lambda x: x.score)
        if label.score < .45 or label.source == "neighbor" or label.value in GENERIC_SUBJECTS:
            continue
        cues = matcher.find(names.get(fid, "")) | matcher.find(files[fid].title or "")
        for term in cues:
            if len(term) < 3 or term in DOCTYPE_SUBJECT or matcher.cue_subjects[term] != [label.value]:
                continue
            if label.score >= .53:
                reliable.add((label.value, term))
                result.add(fid)
            elif len(term) >= 4:
                possible.append((fid, (label.value, term)))
    # 本文が短いものは、同じ具体的な表題語で別の資料も強く支持する場合だけ補う。
    result.update(fid for fid, key in possible if key in reliable)
    return result
