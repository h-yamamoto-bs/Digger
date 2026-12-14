"""同一様式 `template`（設計 4.2・旧 8.6）：同じ書式で中身が違う文書。

- 骨組み（ラベルの集合）が下限個数以上のファイルだけを使う。本文が信用できないファイルは入れない。
- 同じ拡張子の系統で、骨組みの Jaccard が下限以上のものを完全連結でまとめる。
- 候補は prefix filtering（頻度の低いラベルから並べた先頭部分を共有する組だけ）で絞り、全組の総当たりはしない。
- 版違いの群と構成が同じ（全員が 1 つの series 群に入る）様式群は出さない。
"""
from __future__ import annotations

import difflib
import math
import re
from collections import Counter, defaultdict
from itertools import combinations
from typing import Any

from . import normalize, similarity
from .common import CANDIDATE_PREFIX, STRENGTH_LABEL, Group, ev, pct, quote_list, shallow_order
from .features import FileFeat, label_counts
from .pairs import (PairContext, label_jaccard, name_added, near_folders, number_conflict, title_key,
                    unique_word_conflict, unpk)

# 採用済み（旧 FEW_LABEL_CANDIDATES）：項目名が少ない（4〜7 個）様式で、骨組みが 0.7 以上一致し近いフォルダにある組を候補にする


def label_candidates(files: dict[int, FileFeat], ids: list[int], t: float, cap: int = 80,
                     window: int = 10) -> set[tuple[int, int]]:
    """骨組みの Jaccard が t 以上になりうる組（prefix filtering：頻度の低いラベルから並べた先頭部分を共有する組）。"""
    freq = label_counts({i: files[i] for i in ids})
    index: dict[str, list[int]] = defaultdict(list)
    for i in ids:
        labs = sorted(files[i].labels, key=lambda x: (freq[x], x))
        p = len(labs) - int(math.ceil(t * len(labs))) + 1
        for lab in labs[:max(1, p)]:
            index[lab].append(i)
    out: set[tuple[int, int]] = set()
    def order(x: int) -> tuple[str, str]:
        return (files[x].parent, files[x].name_info.norm)
    for lst in index.values():
        # 多くの様式に出る項目名で組を作りすぎない（同じフォルダで細分し、多ければ近いものだけ）
        out.update(similarity.capped_pairs(lst, cap, window, order, lambda x: files[x].parent))
    return out


def _title_seq_ratio(a: FileFeat, b: FileFeat) -> float:
    """発表資料のスライドの題の並びの一致の度合い（設計 4.1・旧 8.11：記入で本文が差し替わる発表資料）。"""
    ta = [normalize.nfkc(t).strip().lower() for t in a.slide_titles]
    tb = [normalize.nfkc(t).strip().lower() for t in b.slide_titles]
    if min(len(ta), len(tb)) < 3:
        return 0.0
    return difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio()


class TemplateDetector:
    def __init__(self, ctx: PairContext):
        self.ctx = ctx
        self.files = ctx.files
        self.s = ctx.settings
        self.th = float(self.s["template_min_jaccard"])
        self.min_labels = int(self.s["template_min_labels"])
        self.min_labels_exact = int(self.s["template_min_labels_exact"])
        self.th_slides = float(self.s["template_slide_title_min_ratio"])
        self.th_fill = float(self.s["template_fill_min_similarity"])
        self.fill: dict[tuple[int, int], str] = {}    # 空欄の様式と記入済みの組 → 足された語
        self.slides: dict[tuple[int, int], float] = {}
        self.exact: dict[int, tuple] = {}

    def eligible(self, f: FileFeat) -> bool:
        return f.layout_eligible(self.min_labels_exact)

    def skeleton_ok(self, a: int, b: int) -> bool:
        """項目名が少なければ全部一致を要求。3 項目は記入欄の並びも一致する必要がある。"""
        if self.th > 1.0:
            return False
        fa, fb = self.files[a], self.files[b]
        if fa.same_layout(fb) and self.eligible(fa) and self.eligible(fb):
            return True
        j = label_jaccard(fa, fb)
        if min(len(fa.labels), len(fb.labels)) < self.min_labels_exact:
            return False
        if min(len(fa.labels), len(fb.labels)) < self.min_labels:
            return j >= 1.0 and min(len(fa.labels), len(fb.labels)) >= self.min_labels_exact
        return j >= self.th

    def pair_ok(self, a: int, b: int) -> bool:
        if not self.ctx.family_ok(a, b):
            return False
        fa, fb = self.files[a], self.files[b]
        if fa.form_axis and fb.form_axis:
            if fa.form_axis != fb.form_axis:
                return False
            # 項目名が同じでも、見出しが逆順の表や用途の異なる帳票は分ける。
            if fa.form_fields != fb.form_fields and set(fa.form_fields) == set(fb.form_fields):
                return False
            if fa.family == fb.family == "doc":
                titles = [normalize.text_key(f.head_line) for f in (fa, fb)]
                if titles[0] != titles[1] and all(re.fullmatch(r"[一-龥ぁ-んァ-ヶー]{1,24}(?:書|票|届|台帳|明細|報告)", t)
                                                 for t in titles):
                    return False
        k = (min(a, b), max(a, b))
        if k in self.fill or k in self.slides:
            return True
        return self.skeleton_ok(a, b)

    def candidates(self, ids: list[int], t: float) -> set[tuple[int, int]]:
        if t > 1.0:
            return set()
        cap, window = int(self.s.get("pair_bucket_max", 80)), int(self.s.get("pair_window", 10))
        pairs = label_candidates(self.files, ids, t, cap, window)
        # シート名が取引先名などの場合、項目名と同列に数えると比較の手前で落ちる。
        layouts: dict[tuple[str, tuple[str, ...]], list[int]] = defaultdict(list)
        for i in ids:
            f = self.files[i]
            if f.form_fields:
                layouts[f.form_axis, f.form_fields].append(i)
        for bucket in layouts.values():
            pairs.update(similarity.capped_pairs(bucket, cap, window))
            if len(bucket) > cap:
                for i in bucket:
                    f = self.files[i]
                    self.exact[i] = (f.family, f.form_axis, f.form_fields, f.labels,
                                     normalize.text_key(f.head_line) if f.family == "doc" else "")
        return pairs

    def fill_pair(self, a: int, b: int) -> str | None:
        """空欄の様式と記入済み（設計 4.1・旧 8.11 の 4）：内容がほぼ同じか片方が他方を含み、片方の名前に相手先・番号・人名などが
        足されているもの。足された語を返す。"""
        fa, fb = self.files[a], self.files[b]
        if not self.ctx.family_ok(a, b) or fa.name_info.key == fb.name_info.key:
            return None
        na, nb = fa.name_info, fb.name_info
        if unique_word_conflict(na, nb) or number_conflict(na, nb):
            return None
        s = self.ctx.sim(a, b)
        if s is None:
            return None
        cont = self.ctx.containment(a, b) or 0.0
        th_cont = float(self.s["series_content_min_containment"])
        added = name_added(na, nb)
        if added is None:
            # 番号だけの名前（汎用名）と名前の付いたもの：題名（最初の行）が一致し、片方が他方をほぼ含む
            if (na.generic or nb.generic) and cont >= th_cont and s < float(self.s["series_content_min_similarity"]):
                ta, tb = title_key(fa), title_key(fb)
                if ta and len(ta) >= 4 and ta == tb:
                    return "題名が同じ"
            return None
        if s >= self.th_fill or cont >= th_cont:
            return added
        # 名前が番号・相手先の追加だけで同じ（記入で本文が差し替わる発表資料など）
        if na.residual_key and na.residual_key == nb.residual_key and (
                s >= float(self.s["template_fill_same_name_min_similarity"])
                or _title_seq_ratio(fa, fb) >= float(self.s["template_fill_same_name_min_slide_ratio"])):
            return added
        return None

    def detect(self, series_of: dict[int, set[str]], content_pairs: set[int] | None = None
               ) -> list[Group]:
        """content_pairs：本文が似ている組（版違いの判定で作ったもの。pk で詰めた整数）。空欄の様式と記入済みを探すのに使う。"""
        ids = sorted(i for i, f in self.files.items() if self.eligible(f))
        t = self.th
        edges = []
        for key in content_pairs or set():
            a, b = unpk(key)
            added = self.fill_pair(a, b)
            if added is not None:
                self.fill[(min(a, b), max(a, b))] = added
                edges.append((2.0, a, b))   # 名前と内容の 2 つの根拠があるので、骨組みだけの組より先に結ぶ
        slide_ids = [i for i, f in self.files.items() if f.text_ok and len(f.slide_titles) >= 3]
        by_first: dict[str, list[int]] = defaultdict(list)
        for i in slide_ids:
            for tt in {normalize.nfkc(x).strip().lower() for x in self.files[i].slide_titles}:
                by_first[tt].append(i)
        seen: set[tuple[int, int]] = set()
        for lst in by_first.values():
            if len(lst) > 200:
                continue
            for x in range(len(lst)):
                for y in range(x + 1, len(lst)):
                    k = (min(lst[x], lst[y]), max(lst[x], lst[y]))
                    if k in seen:
                        continue
                    seen.add(k)
                    r = _title_seq_ratio(self.files[k[0]], self.files[k[1]])
                    if r >= self.th_slides:
                        self.slides[k] = r
                        edges.append((r, k[0], k[1]))
        cand_edges: list[tuple[float, int, int]] = []
        for a, b in self.candidates(ids, t):
            fa, fb = self.files[a], self.files[b]
            j = 1.0 if fa.same_layout(fb) else label_jaccard(fa, fb)
            if j < t:
                continue
            if self.pair_ok(a, b):
                edges.append((j, a, b))
            elif self.few_label_pair(a, b):
                cand_edges.append((j, a, b))
        clusters = similarity.complete_linkage({x for _j, a, b in edges for x in (a, b)}, edges, self.pair_ok,
                                               equivalent=self.exact)
        groups: list[Group] = []
        used: set[str] = set()
        for c in clusters:
            common_series = set.intersection(*(series_of.get(i, set()) for i in c))
            if common_series:
                continue   # 全員が同じ版違いの群：版違いとして示している
            groups.append(self._build(c, used))
        if cand_edges:
            groups += self._candidates(groups, edges + cand_edges, series_of, used)
        return groups

    def few_label_pair(self, a: int, b: int) -> bool:
        """候補（設計 4.1・旧 8.11）：項目名が少ない様式（4〜7 個）で、骨組みが 0.7 以上一致し、同じか近いフォルダにある組。
        名前に頼らない手がかり（書式とフォルダ）。項目名が少ないと定型の見出しだけの一致もあるので、まとまりにはしない。"""
        fa, fb = self.files[a], self.files[b]
        if self.skeleton_ok(a, b):
            return False    # 配置や題名の不一致で外した組を候補で復活させない
        if not self.ctx.family_ok(a, b) or not near_folders(fa, fb):
            return False
        if min(len(fa.labels), len(fb.labels)) < self.min_labels_exact:
            return False
        return label_jaccard(fa, fb) >= self.th

    def _candidates(self, groups: list[Group], edges: list[tuple[float, int, int]], series_of: dict[int, set[str]],
                    used: set[str]) -> list[Group]:
        in_group = {i: gi for gi, g in enumerate(groups) for i in g.members}
        ok = {(min(a, b), max(a, b)) for _j, a, b in edges}
        clusters = similarity.complete_linkage({x for _j, a, b in edges for x in (a, b)}, edges,
                                               lambda a, b: (min(a, b), max(a, b)) in ok or self.pair_ok(a, b)
                                               or self.few_label_pair(a, b), equivalent=self.exact)
        out: list[Group] = []
        for c in clusters:
            if len({in_group.get(x, -1 - x) for x in c}) <= 1:
                continue   # まとまり 1 つに収まる
            if set.intersection(*(series_of.get(i, set()) for i in c)):
                continue
            g = self._build(c, used)
            g.gkey = CANDIDATE_PREFIX + g.gkey
            g.status = "candidate"
            g.evidence = ev("template", "weak",
                            f"同じ書式かもしれない {len(c)} 件（項目名が少ない様式で、項目名の多くが共通し、近いフォルダにあります）。"
                            "確認が要ります", reps=g.reps, layer="candidate", method="rules")
            for i in c:
                g.member_evidence[i].update(strength="weak", strength_label=STRENGTH_LABEL["weak"])
            out.append(g)
        return out

    def _build(self, c: list[int], used: set[str]) -> Group:
        first = self.files[c[0]]
        # 同じ見出しの表が何千件あっても、全組の一致率は 1。先頭の別ファイルだけで説明できる。
        identical = bool(first.labels) and all(self.files[i].labels == first.labels for i in c)

        def rank(i: int) -> tuple:
            avg = 1.0 if identical else sum(label_jaccard(self.files[i], self.files[j])
                                             for j in c if j != i) / (len(c) - 1)
            return (-avg, self.files[i].depth, self.files[i].rel_path)

        ranked = sorted(c, key=rank)
        reps = ranked[:3]
        gkey = self.files[reps[0]].file_key
        if gkey in used:
            gkey = f"{gkey}#{len(used)}"
        used.add(gkey)
        lc: Counter[str] = Counter()
        for i in c:
            lc.update(self.files[i].labels)
        common = [lab for lab, n in lc.most_common() if n == len(c)]
        disp = self._label_display(c)
        common_disp = [disp.get(x, x) for x in common if is_field_label(disp.get(x, x))]
        name = self._name(c, lc, disp)
        mev: dict[int, dict[str, Any]] = {}
        for i in c:
            others = [c[1] if i == c[0] else c[0]] if identical else [j for j in c if j != i]
            best = max(others, key=lambda j: label_jaccard(self.files[i], self.files[j]))
            jj = label_jaccard(self.files[i], self.files[best])
            shared = sorted(self.files[i].labels & self.files[best].labels, key=lambda x: (-lc[x], x))
            text = (f"項目名の {pct(jj)}% が「{self.files[best].name}」と共通"
                    + (f"（{quote_list(shown)} など）" if (shown := [disp.get(x, x) for x in shared
                                                                  if is_field_label(disp.get(x, x))]) else ""))
            fill_j = next((j for j in others if (min(i, j), max(i, j)) in self.fill), None)
            slide_j = next((j for j in others if (min(i, j), max(i, j)) in self.slides), None)
            if jj < self.th and fill_j is not None:
                added = self.fill[(min(i, fill_j), max(i, fill_j))]
                sim = self.ctx.sim(i, fill_j)
                what = f"「{added}」" if added not in ("番号", "取引先の名前") else added
                if added == "題名が同じ":
                    text = (f"「{self.files[fill_j].name}」と題名が同じで、片方の本文の多くが他方に含まれる"
                            f"（本文の共通 {pct(sim)}%。同じ様式の空欄と記入例・記入済みとみられる）")
                else:
                    text = (f"「{self.files[fill_j].name}」と本文の {pct(sim)}% が共通し、片方の名前に{what}が足されている"
                            "（同じ様式に記入したものとみられる）")
            elif jj < self.th and slide_j is not None:
                text = (f"スライドの題の並びの {pct(self.slides[(min(i, slide_j), max(i, slide_j))])}% が"
                        f"「{self.files[slide_j].name}」と一致")
            mev[i] = ev("skeleton", "medium", text, similarity=jj, shared_labels=len(shared))
        same_layout = all(first.same_layout(self.files[i]) for i in c)
        if len(c) ** 2 < len(self.fill):
            has_fill = any(pair in self.fill for pair in combinations(sorted(c), 2))
        else:
            members_set = set(c)
            has_fill = any(a in members_set and b in members_set for a, b in self.fill)
        gev = ev("template", "medium",
                 f"同じ書式とみられる {len(c)} 件。一致：項目名（共通 {len(common)} 個。{quote_list(common_disp)} など）"
                 + ("・空欄の様式と記入済みの名前" if has_fill else "")
                 + "。一致しないもの：記入された内容",
                 reps=reps, common_labels=common_disp[:20], same_layout=same_layout, method="rules")
        members = shallow_order(self.files, c)
        return Group("template", gkey, members, reps, mev, gev, name)

    def _label_display(self, c: list[int]) -> dict[str, str]:
        d: dict[str, str] = {}
        for i in c:
            for k, v in self.files[i].label_display.items():
                d.setdefault(k, v)
        return d

    def _name(self, c: list[int], lc: Counter[str], disp: dict[str, str]) -> str:
        """設計 4.4・旧 8.10：群内の名前の共通部分＋「（同じ様式）」。共通部分が 2 文字未満なら骨組みで最も多いラベル。"""
        common = longest_common_substring([self.files[i].name_info.display for i in c])
        common = common.strip(" _-~・.()[]【】「」")
        if len(common) < 2:
            labs = [x for x, _n in lc.most_common() if is_field_label(disp.get(x, x))] or [x for x, _n in lc.most_common(1)]
            common = disp.get(labs[0], labs[0]) if labs else ""
        return f"{common}（同じ様式）"


_VALUE_ENDINGS = ("部", "課", "室", "係", "班", "様", "殿", "御中", "株式会社", "有限会社", "支店", "営業所")


def is_field_label(label: str) -> bool:
    """根拠の文に出してよい項目名か（設計 4.2・旧 8.6 追補）。数字・空白を含むもの（電話番号・日付・「企画部 高橋」）、
    部署名・宛名の形、長いものは値とみなして出さない。"""
    t = label.strip()
    if not t or len(t) > 12 or re.search(r"[0-9０-９\s　@]", t):
        return False
    if re.search(r"株式会社|有限会社|合同会社|[（(][株有][)）]|㈱|㈲", t):
        return False
    return not t.endswith(_VALUE_ENDINGS)


def longest_common_substring(names: list[str]) -> str:
    names = [n for n in names if n]
    if not names:
        return ""
    base = min(names, key=len)
    for length in range(len(base), 0, -1):
        for st in range(0, len(base) - length + 1):
            sub = base[st:st + length]
            if all(sub in n for n in names):
                return sub
    return ""
