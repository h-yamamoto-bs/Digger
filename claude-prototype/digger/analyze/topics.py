"""話題のまとまり（ファセット topic）：名詞のまとまりの TF-IDF と、近いファイルどうしの平均連結の併合。

- 材料は describe.py のタグの候補（1 ファイル最大 30 語、重み＝場所の重み×(1+log tf)×IDF）。相手先の語は半分の重みにする
  （同じ取引先の別の話題を混ぜないため）。L2 で正規化。
- 近いファイル：語の転置索引で内積を求め（文書頻度が全体の 5% を超える語は索引に使わない）、各ファイルの上位 k 件
  （cos ≥ 下限）だけを辺にする。全件の距離の表は作らない（10 万件で 40GB になるため。Codex 3 章）。
- 併合：平均連結（2 つの群の間の辺の重みの和 ÷ 群の大きさの積。辺の無い組は 0 とみなす）が下限以上の組を大きい順に
  併合する。完全な鎖つなぎにならず、大きな群ほど併合しにくい。群の大きさに上限を置く。
- 名前：群の中での文書頻度 × log(全体の平均 ÷ 全体での文書頻度)（c-TF-IDF）が最も高い語。群の半分以上が持つ語を優先。
  名前が汎用語・相手先だけになる群、3 件未満の群は話題にしない。
- value は "t:" ＋ 名前の比較用キー（同じ名前の別の群には ":2" などを付ける）。score はその群の重心との cos。
"""
from __future__ import annotations

import heapq
import math
from collections import Counter, defaultdict
from typing import Any, Callable

from . import textkit
from .facets import Facet

K_NEIGHBORS = 10
MIN_COS = 0.15
MERGE_MIN = 0.06
MIN_SIZE = 3
MAX_SIZE_RATIO = 0.08
MAX_DF_RATIO = 0.05
MAX_POSTING = 400        # 索引の 1 語あたりのファイル数の上限（10 万件で全組に近い走査にならないように）


def _normalize(v: dict[str, float]) -> dict[str, float]:
    n = math.sqrt(sum(x * x for x in v.values()))
    return {k: x / n for k, x in v.items()} if n > 0 else {}


def neighbors(vecs: dict[int, dict[str, float]], k: int = K_NEIGHBORS, min_cos: float = MIN_COS,
              check: Callable[[], None] | None = None) -> dict[tuple[int, int], float]:
    """各ファイルの上位 k 件の近いファイル（cos）。辺は (小さい id, 大きい id)。"""
    n = len(vecs)
    max_df = max(20, min(int(MAX_DF_RATIO * n), MAX_POSTING))   # 多くのファイルに出る語は近さの索引に使わない
    index: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for fid, v in vecs.items():
        for t, w in v.items():
            index[t].append((fid, w))
    index = {t: lst for t, lst in index.items() if 2 <= len(lst) <= max_df}
    edges: dict[tuple[int, int], float] = {}
    for i, (fid, v) in enumerate(vecs.items()):
        if check is not None and i % 500 == 0:
            check()
        acc: dict[int, float] = defaultdict(float)
        for t, w in v.items():
            for other, w2 in index.get(t, ()):
                if other != fid:
                    acc[other] += w * w2
        top = heapq.nlargest(k, ((s, o) for o, s in acc.items() if s >= min_cos))
        for s, o in top:
            key = (fid, o) if fid < o else (o, fid)
            if s > edges.get(key, 0.0):
                edges[key] = s
    return edges


def cluster(ids: list[int], edges: dict[tuple[int, int], float], merge_min: float = MERGE_MIN,
            max_size: int | None = None) -> list[list[int]]:
    """平均連結の併合（辺の無い組は 0）。"""
    parent = {i: i for i in ids}
    size = {i: 1 for i in ids}
    # 群どうしの辺の重みの和
    link: dict[int, dict[int, float]] = defaultdict(dict)
    for (a, b), s in edges.items():
        link[a][b] = link[a].get(b, 0.0) + s
        link[b][a] = link[b].get(a, 0.0) + s
    heap = [(-s, a, b) for (a, b), s in edges.items() if s >= merge_min]
    heapq.heapify(heap)
    alive = set(ids)
    cap = max_size or len(ids)
    while heap:
        negs, a, b = heapq.heappop(heap)
        if a not in alive or b not in alive:
            continue
        cur = link[a].get(b, 0.0) / (size[a] * size[b])
        if abs(cur + negs) > 1e-12:
            continue   # 古い値（併合で変わった）
        if size[a] + size[b] > cap:
            continue
        # b を a に併合
        if size[b] > size[a]:
            a, b = b, a
        alive.discard(b)
        parent[b] = a
        size[a] += size[b]
        for c, s in link.pop(b, {}).items():
            if c == a:
                continue
            link[c].pop(b, None)
            nv = link[a].get(c, 0.0) + s
            link[a][c] = nv
            link[c][a] = nv
        link[a].pop(b, None)
        for c, s in link[a].items():
            avg = s / (size[a] * size[c])
            if avg >= merge_min:
                x, y = (a, c) if a < c else (c, a)
                heapq.heappush(heap, (-avg, x, y))

    def root(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    groups: dict[int, list[int]] = defaultdict(list)
    for i in ids:
        groups[root(i)].append(i)
    return [sorted(g) for g in groups.values()]


def name_of(members: list[int], vecs: dict[int, dict[str, float]], df: Counter[str], n_docs: int,
            avoid: set[str]) -> str | None:
    """c-TF-IDF で群の名前の語を選ぶ。"""
    cnt: Counter[str] = Counter()
    for m in members:
        cnt.update(vecs.get(m, {}).keys())
    avg = n_docs / max(1, len(df))
    best: tuple[float, str] | None = None
    for t, c in cnt.items():
        if c < 2 or textkit.fold(t) in avoid:
            continue
        cover = c / len(members)
        score = cover * math.log(1.0 + avg * 50 / max(1, df[t])) * (1.5 if cover >= 0.5 else 1.0)
        if best is None or score > best[0]:
            best = (score, t)
    return best[1] if best else None


def detect(desc: dict[int, Any], check: Callable[[], None] | None = None) -> dict[int, list[Facet]]:
    """file_id → topic のファセット（1 ファイル 1 つ）。desc は describe.describe の結果。"""
    party_words: set[str] = set()
    vecs: dict[int, dict[str, float]] = {}
    for fid, d in desc.items():
        if not d.vector:
            continue
        for s, kind in d.tags:
            if kind == "party":
                party_words.add(s)
    for fid, d in desc.items():
        if not d.vector:
            continue
        v = {t: (w * 0.5 if textkit.party_key(t) in party_words else w) for t, w in d.vector.items()}
        vecs[fid] = _normalize(v)
    if len(vecs) < MIN_SIZE:
        return {}
    df: Counter[str] = Counter()
    for v in vecs.values():
        df.update(v.keys())
    edges = neighbors(vecs, K_NEIGHBORS, MIN_COS, check=check)
    ids = sorted(vecs)
    groups = cluster(ids, edges, MERGE_MIN, max_size=max(10, int(MAX_SIZE_RATIO * len(ids))))
    avoid = {textkit.fold(p) for p in party_words}
    from .describe import STOP_TAGS
    avoid |= STOP_TAGS
    out: dict[int, list[Facet]] = {}
    used: Counter[str] = Counter()
    for g in sorted(groups, key=lambda g: (-len(g), g[0])):
        if len(g) < MIN_SIZE:
            continue
        label = name_of(g, vecs, df, len(vecs), avoid)
        if not label:
            continue
        key = textkit.fold(label)
        used[key] += 1
        value = f"t:{key}" if used[key] == 1 else f"t:{key}:{used[key]}"
        cen: dict[str, float] = defaultdict(float)
        for m in g:
            for t, w in vecs[m].items():
                cen[t] += w
        cn = _normalize(cen)
        for m in g:
            cos = sum(w * cn.get(t, 0.0) for t, w in vecs[m].items())
            out[m] = [Facet("topic", value, label, round(max(0.05, min(1.0, cos)), 3), "cluster")]
    return out
