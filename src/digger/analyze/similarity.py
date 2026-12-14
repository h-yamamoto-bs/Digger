"""内容の類似（設計 4 章・旧 8.7）と完全連結（設計 4.1・旧 D3）。

- 本文は行ごとに正規化（NFKC、小文字化、空白除去）し、定型の行を除いてからつなぎ、k 文字の shingle 集合にする。
- shingle と行のハッシュは crc32（台帳に保存するスケッチが実行ごとに変わらないように、組み込みの hash は使わない）。
- 類似は shingle 集合の Jaccard（resemblance）。候補は bottom-k スケッチの共有数で絞ってから実集合で確かめる。
- 完全連結：群に加えるには、群内の全ファイルとの組が条件を満たすこと（1 本の組で群がつながらない）。
"""
from __future__ import annotations

import heapq
import re
import struct
import zlib
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict, defaultdict
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

from .normalize import nfkc

_WS = re.compile(r"\s+")


def norm_line(line: str) -> str:
    return _WS.sub("", nfkc(line).lower())


def line_hash(normed: str) -> int:
    return zlib.crc32(normed.encode("utf-8"))


def normalized_lines(text: str) -> Iterator[str]:
    for raw in (text or "").splitlines():
        n = norm_line(raw)
        if n:
            yield n


def body_string(text: str, boiler: set[int] | frozenset[int] = frozenset(), min_line_chars: int = 12) -> str:
    """定型の行を除いて正規化した本文（行はつなげる。PDF の改行位置の違いを吸収するため）。"""
    parts = []
    for n in normalized_lines(text):
        if boiler and len(n) >= min_line_chars and line_hash(n) in boiler:
            continue
        parts.append(n)
    return "".join(parts)


def shingles(body: str, k: int) -> set[int]:
    if len(body) < k:
        return set()
    enc = body
    return {zlib.crc32(enc[i:i + k].encode("utf-8")) for i in range(len(enc) - k + 1)}


def sketch_of(sh: Iterable[int], k: int) -> list[int]:
    return sorted(heapq.nsmallest(k, sh))


def pack_sketch(sk: Sequence[int]) -> bytes:
    return struct.pack(f"<{len(sk)}I", *sk)


def unpack_sketch(b: bytes | None) -> list[int]:
    if not b:
        return []
    return list(struct.unpack(f"<{len(b) // 4}I", b))


def jaccard(a: set[int] | frozenset[int], b: set[int] | frozenset[int]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b) if len(a) < len(b) else len(b & a)
    return inter / (len(a) + len(b) - inter)


def containment(a: set[int] | frozenset[int], b: set[int] | frozenset[int]) -> float:
    """小さい方の集合のうち、もう一方にもある割合。"""
    if not a or not b:
        return 0.0
    inter = len(a & b) if len(a) < len(b) else len(b & a)
    return inter / min(len(a), len(b))


def sketch_jaccard(a: Sequence[int], b: Sequence[int], k: int) -> float:
    """bottom-k スケッチによる Jaccard の推定。"""
    if not a or not b:
        return 0.0
    sa, sb = set(a), set(b)
    union_k = sorted(sa | sb)[:k]
    if not union_k:
        return 0.0
    both = sa & sb
    hit = sum(1 for x in union_k if x in both)
    return hit / len(union_k)


def sketch_candidates(sketches: Mapping[int, Sequence[int]], min_shared: int, max_posting: int = 300
                      ) -> dict[tuple[int, int], int]:
    """スケッチの値を共有する数が min_shared 以上の組（id の小さい方が先）。

    多数のファイルに出る値（max_posting 超）は候補作りに使わない（共通の短い表現で組が爆発するのを防ぐ）。
    索引は (値, ファイル) を値の順に並べた 2 本の整数の配列（値ごとの辞書と list は 10 万件で数百 MB になるため）。
    """
    return {(a, b): n for a, b, n in _sketch_counts(sketches, min_shared, max_posting)}


def sketch_pairs(sketches: Mapping[int, Sequence[int]], min_shared: int, max_posting: int = 300
                 ) -> Iterator[tuple[int, int, int]]:
    """sketch_candidates と同じ組を (a, b, 共有する数) で 1 つずつ返す（組の辞書を作らない。15 章のメモリ）。"""
    return _sketch_counts(sketches, min_shared, max_posting)


def _sketch_counts(sketches: Mapping[int, Sequence[int]], min_shared: int, max_posting: int
                   ) -> Iterator[tuple[int, int, int]]:
    # 値の上位 8 ビットで 256 個に分けてから、それぞれを並べてつなぐ（一度に大きな list を作らない）
    buckets =[array("Q") for _ in range(256)]
    for fid in sketches:
        for v in sketches[fid]:
            buckets[(int(v) >> 24) & 0xFF].append((int(v) << 32) | fid)
    vals, fids = array("I"), array("I")
    for i in range(256):
        part = sorted(buckets[i])
        buckets[i] = array("Q")
        vals.extend(x >> 32 for x in part)
        fids.extend(x & 0xFFFFFFFF for x in part)
    # ファイルごとに数える（全部の組の数を同時に持たない。15 章のメモリ）
    for a in sorted(sketches):
        cnt: dict[int, int] = defaultdict(int)
        for v in sketches[a]:
            lo = bisect_left(vals, v)
            hi = bisect_right(vals, v, lo)
            if hi - lo < 2 or hi - lo > max_posting:
                continue
            for i in range(lo, hi):
                b = fids[i]
                if b > a:
                    cnt[b] += 1
        for b, n in cnt.items():
            if n >= min_shared:
                yield a, b, n


class ShingleCache:
    """必要なファイルの shingle 集合だけを作って持つ（LRU）。全件を同時に持たない（設計 4.5・旧 15 章）。

    上限はファイル数（capacity）と shingle の総数（max_shingles。1 個およそ 70 バイト）の両方。"""

    def __init__(self, loader: Callable[[int], set[int]], capacity: int = 1024, max_shingles: int = 0):
        self.loader = loader
        self.capacity = max(16, capacity)
        self.max_shingles = max_shingles
        self.total = 0
        self.loads = 0
        self._d: OrderedDict[int, frozenset[int]] = OrderedDict()

    def get(self, fid: int) -> frozenset[int]:
        v = self._d.get(fid)
        if v is not None:
            self._d.move_to_end(fid)
            return v
        v = frozenset(self.loader(fid))
        self.loads += 1
        self._d[fid] = v
        self.total += len(v)
        while len(self._d) > 2 and (len(self._d) > self.capacity or
                                    (self.max_shingles and self.total > self.max_shingles)):
            _k, old = self._d.popitem(last=False)
            self.total -= len(old)
        return v


MAX_LINK_CHECKS = 4000      # 2 つの群を確かめる組の数の上限（大きな群どうしで件数の二乗にならないように）
MAX_LINK_MEMO = 2_000_000   # 確かめた結果を覚える数の上限（超えたら忘れる）


def _spread(xs: list[int], k: int) -> list[int]:
    """群の構成員から、並びに沿って等間隔に k 件（決まった選び方）。"""
    if len(xs) <= k:
        return xs
    step = len(xs) / k
    return [xs[int(i * step)] for i in range(k)]


def complete_linkage(nodes: Iterable[int], edges: Iterable[tuple[float, int, int]],
                     linked: Callable[[int, int], bool], max_checks: int = MAX_LINK_CHECKS, *,
                     equivalent: dict[int, tuple] | None = None) -> list[list[int]]:
    """完全連結の貪欲なまとめ。edges は (優先度, a, b)。優先度の高い組から、2 つの群のすべての組が
    linked を満たすときだけまとめる。戻り値は 2 件以上の群（構成員は id 順）。

    2 つの群の組の数が max_checks を超えるときは、小さい群の全員と、大きい群から等間隔に選んだ構成員との組だけを
    確かめる（大きい群の中は既に互いに条件を満たしているので、代表との組で足りるとみなす。10 万件の上限。
    Codex 第 2 回 上位 10）。"""
    cluster_of: dict[int, int] = {}
    members: dict[int, list[int]] = {}
    # 同じ鍵の全組が必ず linked になる場合だけ、既知の一致を再検査しない。
    # 違う鍵のものを含む時点でその群は通常の検査に戻す。
    exact = dict(equivalent or {})
    for n in nodes:
        cluster_of[n] = n
        members[n] = [n]
    memo: dict[tuple[int, int], bool] = {}

    def ok(a: int, b: int) -> bool:
        k = (a, b) if a < b else (b, a)
        v = memo.get(k)
        if v is None:
            v = linked(k[0], k[1])
            if len(memo) >= MAX_LINK_MEMO:
                memo.clear()
            memo[k] = v
        return v

    for _prio, a, b in sorted(edges, key=lambda e: (-e[0], e[1], e[2])):
        if a not in cluster_of or b not in cluster_of:
            continue
        ca, cb = cluster_of[a], cluster_of[b]
        if ca == cb:
            continue
        ma, mb = members[ca], members[cb]
        same = ca in exact and exact[ca] == exact.get(cb)
        small, big = (ma, mb) if len(ma) <= len(mb) else (mb, ma)
        if not same and len(small) * len(big) > max_checks:
            big = _spread(sorted(big), max(8, max_checks // max(1, len(small))))
        if same or all(ok(x, y) for x in small for y in big):
            if len(ma) < len(mb):
                ca, cb, ma, mb = cb, ca, mb, ma
            if not same:
                exact.pop(ca, None)
            exact.pop(cb, None)
            ma.extend(mb)
            for y in mb:
                cluster_of[y] = ca
            del members[cb]
    return [sorted(m) for m in members.values() if len(m) >= 2]


def capped_pairs(ids: list[int], cap: int, window: int, order_key: Callable[[int], Any] | None = None,
                 split_key: Callable[[int], Any] | None = None) -> Iterator[tuple[int, int]]:
    """同じ鍵を持つファイルの組。件数が cap 以下なら全部の組。多ければ split_key（フォルダなど）で細かく分け、
    それでも多い部分は order_key の順に並べて前後 window 件との組だけにする（組の数が件数の二乗で増えないように）。"""
    if len(ids) < 2:
        return
    if len(ids) <= cap:
        for i in range(len(ids)):
            for j in range(i + 1, len(ids)):
                a, b = ids[i], ids[j]
                yield (a, b) if a < b else (b, a)
        return
    parts: list[list[int]] = [list(ids)]
    if split_key is not None:
        sub: dict[Any, list[int]] = {}
        for x in ids:
            sub.setdefault(split_key(x), []).append(x)
        if len(sub) > 1:
            parts = list(sub.values())
    for part in parts:
        if len(part) <= cap:
            yield from capped_pairs(part, cap, window)
            continue
        seq = sorted(part, key=order_key) if order_key is not None else sorted(part)
        for i in range(len(seq)):
            for j in range(i + 1, min(len(seq), i + 1 + window)):
                a, b = seq[i], seq[j]
                yield (a, b) if a < b else (b, a)
