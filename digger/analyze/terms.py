"""名前の頻出語 `term`（設計 4.2・旧 8.8）：分類軸に使う。辞書は使わない（設計 4.1・旧 D5）。

- 名前（拡張子・版・日付・識別子を除いた部分）と題名から語を取る：漢字 2 文字以上、カタカナ 3 文字以上、英字 3 文字以上。
- 漢字の連続は、全体と、他のファイル名にも現れる部分列（2 文字以上）を候補にする。
- 出現ファイル数が下限以上・対象の上限割合以下の語を残す。rules.term_stoplist と汎用語は使わない。
- 各ファイルの語は、持っている候補のうち最も長いもの、同じ長さなら出現数の多いもの（1 ファイル 1 語）。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from .common import Group, ev, shallow_order
from .features import FileFeat
from .normalize import GENERIC_WORDS

_KANJI = re.compile(r"^[一-鿿㐀-䶿々〆ヶ]+$")
_MAX_RUN = 16   # 部分列を作る漢字の連続の長さの上限（それより長い連続は全体だけ）


def _cands(words: list[str]) -> tuple[set[str], set[str]]:
    """（全体の語, 漢字の部分列）"""
    whole: set[str] = set()
    subs: set[str] = set()
    for w in words:
        whole.add(w)
        if _KANJI.match(w) and len(w) <= _MAX_RUN:
            for i in range(len(w)):
                for j in range(i + 2, len(w) + 1):
                    if j - i < len(w):
                        subs.add(w[i:j])
    return whole, subs


def detect(files: dict[int, FileFeat], settings: dict[str, Any], stoplist: set[str]) -> list[Group]:
    n = len(files)
    min_files = int(settings["term_min_files"])
    max_files = float(settings["term_max_file_ratio"]) * n
    stop = stoplist | GENERIC_WORDS
    per_file: dict[int, tuple[set[str], set[str]]] = {}
    count: Counter[str] = Counter()
    for fid, f in files.items():
        whole, subs = _cands(f.term_words)
        per_file[fid] = (whole, subs)
        count.update(whole | subs)
    members: dict[str, list[int]] = defaultdict(list)
    for fid, (whole, subs) in per_file.items():
        cands = {w for w in whole if w not in stop}
        cands |= {s for s in subs if s not in stop and count[s] >= 2}
        cands = {w for w in cands if min_files <= count[w] <= max_files}
        if not cands:
            files[fid].term = None
            continue
        best = sorted(cands, key=lambda w: (-len(w), -count[w], w))[0]
        files[fid].term = best
        members[best].append(fid)
    groups: list[Group] = []
    for term, ids in sorted(members.items()):
        if len(ids) < 2:
            continue
        mev = {i: ev("term", "weak", f"名前に「{term}」を含む（対象内に {count[term]} 件）", term=term) for i in ids}
        order = shallow_order(files, ids)
        gev = ev("term", "weak", f"名前に「{term}」を含む（対象内に {count[term]} 件、この語で分類されるのは {len(ids)} 件）",
                 reps=order[:3], term=term, occurrences=count[term])
        groups.append(Group("term", term, order, order[:3], mev, gev, term))
    return groups


def from_tags(files: dict[int, FileFeat], desc: dict[int, Any]) -> list[Group]:
    """名前の語の群を、タグ（describe.py：名前・題名・本文の冒頭の名詞のまとまり）から作り直す。
    各ファイルの最も確からしい話題のタグ（相手先・文書の種類・部署のタグは除く）を、そのファイルの語にする。"""
    count: Counter[str] = Counter()
    for d in desc.values():
        count.update({s for s, kind in d.tags if kind == "topic"})
    members: dict[str, list[int]] = defaultdict(list)
    for fid, f in files.items():
        d = desc.get(fid)
        best = next((s for s, kind in (d.tags if d else []) if kind == "topic" and count[s] >= 2), None)
        f.term = best
        if best:
            members[best].append(fid)
    groups: list[Group] = []
    for term, ids in sorted(members.items()):
        if len(ids) < 2:
            continue
        mev = {i: ev("term", "weak", f"名前・題名・本文の冒頭に「{term}」を含む", term=term) for i in ids}
        order = shallow_order(files, ids)
        gev = ev("term", "weak", f"名前・題名・本文の冒頭に「{term}」を含む（{count[term]} 件。この語で分類されるのは "
                 f"{len(ids)} 件）", reps=order[:3], term=term, occurrences=count[term])
        groups.append(Group("term", term, order, order[:3], mev, gev, term))
    return groups
