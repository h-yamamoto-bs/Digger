"""相手先の名前の別の書き方（略称・ローマ字・半角カナ・語の抜けた名前）を、分かっている相手先に寄せる（第 10 回）。

例（合成データの形）：「sp-kitakami」「SP北上」→「ショッピングプラザ北上」、「ﾏﾙﾔ」→「まるやストア」。
相手先のタグ（party）は書き換えない。寄せた結果は、置き場をまたぐ件の結び付き（affinity.link_cases）の「相手先が同じ」に
だけ使い、画面で候補として見せる形（facet＝party_hint）で残す。

一般の方法だけで決める（データに固有の語は持たない）：
- 名前を NFKC にし、法人格・敬称を除き（textkit.party_key）、文字の種類と辞書の語で区切った「部分」の並びにする。
- 部分どうしは、表記が同じか、読み（辞書の全ての見出しの読み、かなはそのまま）をローマ字にしたものが同じなら「全部合う」、
  英字の 1 文字ずつが相手先の部分の読みの頭文字と並びで合えば「頭文字で合う」とみる。
- 部分の重みは珍しさ：多くの相手先の名前に出る部分（業種の語）や、多くの名前・フォルダの区切りに出る部分は軽い。
  地名は半分に見る。地名だけ・業種の語だけで合うものは寄せない。
- 候補の書き方が 1 つの相手先にだけ十分に合い、2 位との差が大きいときだけ寄せる（ほぼ 1 対 1）。
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable

from . import jatext, textkit

ALIAS_COVER = 0.5      # 相手先の名前の重みのうち、合った部分の割合の下限
ALIAS_MARGIN = 0.2     # 1 位と 2 位の相手先の割合の差の下限
ALIAS_PLACE_W = 0.5    # 地名の部分の重み（地名だけでは寄せない）
ALIAS_INITIAL_W = 0.5  # 頭文字で合った部分の重み
ALIAS_GENERIC_W = 0.3  # 業種・施設の呼び方の部分の重み（それだけでは寄せない）
ALIAS_RARE_W = 0.6     # 「全部合う」に数える部分の重みの下限（多くの名前・区切りに出る語、多くの相手先に出る語は数えない）
ALIAS_CHUNK_DF = 5      # 名前・フォルダの区切りのうち、これ（か ALIAS_CHUNK_SHARE の割合）より多くに出る部分は軽く見る
ALIAS_CHUNK_SHARE = 0.005
ALIAS_MAX_PARTIES = 3000
ALIAS_POSTING_MAX = 50  # 候補を集める索引で、これより多くの相手先に出る部分（同業の共通の語）は使わない（Codex 第 5 回 中 11）
S_ALIAS = 0.4

_SPLIT = re.compile(r"[\s_/\\()（）【】\[\]「」『』・,、。.＿~〜+＋&＆#＃@＠=＝:：;；!！?？'\"]+|(?<![A-Za-z])\d+(?![A-Za-z])")
_RUN = re.compile(r"[一-鿿㐀-䶿々〆ヶ]+|[ァ-ヺー]+|[ぁ-ゖー]+|[A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*|\d+")
# 英字に付いた数字（「AX200」）は名前・番号の一部として残す（数字だけ違う別の主体「AX100」と同じにしない。Codex 第 5 回 中 4）

# カタカナ → ヘボン式に近いローマ字（比べるだけなので、長音・促音は後で寄せる）
_K1 = dict(zip("アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲンガギグゲゴ"
               "ザジズゼゾダヂヅデドバビブベボパピプペポヴ",
               "a i u e o ka ki ku ke ko sa shi su se so ta chi tsu te to na ni nu ne no ha hi fu he ho ma mi mu me mo "
               "ya yu yo ra ri ru re ro wa o n ga gi gu ge go za ji zu ze zo da ji zu de do ba bi bu be bo pa pi pu pe po "
               "vu".split()))
_SMALL = {"ャ": "ya", "ュ": "yu", "ョ": "yo", "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o"}


def romaji(kata: str) -> str:
    out: list[str] = []
    sokuon = False
    for c in kata:
        if c == "ッ":
            sokuon = True
            continue
        if c == "ー":
            continue
        if c in _SMALL and out:
            prev = out[-1]
            if _SMALL[c].startswith("y") and len(prev) >= 2 and prev.endswith("i"):
                base = prev[:-1]
                out[-1] = (base if base in ("sh", "ch", "j") else base + "y") + _SMALL[c][1:]
            else:
                out[-1] = prev[:-1] + _SMALL[c]
            continue
        r = _K1.get(c)
        if r is None:
            return ""
        if sokuon:
            r = r[0] + r
            sokuon = False
        out.append(r)
    return loose("".join(out))


def loose(s: str) -> str:
    """ローマ字の書き方の揺れを寄せる（長音・訓令式・撥音の m）。"""
    s = re.sub(r"[^a-z]", "", s.lower())
    # ヘボン式・訓令式のどちらでも同じ形になるように、訓令式に近い形へ寄せる
    for a, b in (("tch", "tt"), ("sh", "sy"), ("syi", "si"), ("ch", "ty"), ("tyi", "ti"), ("ts", "t"),
                 ("j", "zy"), ("zyi", "zi"), ("fu", "hu")):
        s = s.replace(a, b)
    s = re.sub(r"m(?=[bpm])", "n", s)
    s = re.sub(r"ou|oo", "o", s)
    s = re.sub(r"uu", "u", s)
    s = re.sub(r"ii", "i", s)
    s = re.sub(r"ei", "e", s)
    return s


@dataclass(frozen=True)
class _Part:
    text: str            # 表記（NFKC、英字は小文字、ひらがなはカタカナ）
    roma: frozenset[str]  # 読みのローマ字の候補
    latin: bool
    place: bool
    common: bool = False  # 辞書の普通名詞（漢字・カタカナ）。業種・施設の呼び方になりやすい


def _kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


_part_cache: dict[str, tuple[_Part, ...]] = {}


def parts(s: str) -> tuple[_Part, ...]:
    """名前・区切りを部分の並びにする（文字の種類で区切り、漢字・かなは辞書の語で分ける）。"""
    hit = _part_cache.get(s)
    if hit is not None:
        return hit
    t = unicodedata.normalize("NFKC", s)
    out: list[_Part] = []
    for m in _RUN.finditer(t):
        run = m.group(0)
        if run.isdigit():
            continue
        if run.isascii():
            # 数字を含む英数字は、読みの揺れを寄せず表記のまま比べる（loose は数字を落とす）
            out.append(_Part(run.lower(), frozenset({run.lower() if any(c.isdigit() for c in run) else loose(run)}),
                             True, False))
            continue
        kana = all("ぁ" <= c <= "ゖ" or "ァ" <= c <= "ヺ" or c == "ー" for c in run)
        tt = [(tk.surface, tk.pos == "名詞" and not tk.oov) for tk in jatext.tokens(run) if tk.surface.strip()]
        # かなだけの語は、辞書の分け方が切れ切れ（「いわ」「て」）になりやすいので、文字の種類のまとまりのままにする
        if kana and (len(tt) > 1 and min(len(x) for x, _c in tt) <= 1 or len(run) <= 4):
            tt = [(run, len(tt) == 1 and tt[0][1])]
        for w, common in tt:
            rd, place = jatext.readings(w)
            ro = {romaji(r) for r in rd} - {""}
            hira = all("ぁ" <= c <= "ゖ" or c == "ー" for c in w)
            out.append(_Part(_kata(w), frozenset(ro), False, place, common and not place and not hira))
    res = tuple(out)
    if len(_part_cache) < 200_000:
        _part_cache[s] = res
    return res


def chunks(text: str) -> list[str]:
    """フォルダ名・ファイル名を、区切り記号と数字（日付・番号）で分けたまとまり。"""
    t = unicodedata.normalize("NFKC", text)
    return [c for c in _SPLIT.split(t) if c and sum(ch.isalpha() for ch in c) >= 2]


@dataclass
class Alias:
    alias: str          # 別の書き方（見せる表記）
    party: str          # 寄せた先の相手先（party の value）
    score: float        # 合った割合（0〜1）
    second: float       # 2 位の相手先の割合


_FULL, _PLACE, _INIT = 1, 2, 4


def _match(cp: tuple[_Part, ...], pp: tuple[_Part, ...], w: list[float]) -> tuple[float, bool]:
    """候補の部分の並び cp を、相手先の部分の並び pp に順に当てる。返すのは (合った重みの和, 確かな合い方か)。
    確かな合い方：地名・業種の語でない珍しい部分が全部合う、または地名が全部合ったうえで頭文字も合う。
    cp の部分は全部どこかに当たらなければならない（当たらなければ 0）。pp の部分は抜けてよい。"""
    n, m = len(cp), len(pp)
    best: dict[tuple[int, int], tuple[float, int]] = {}

    def go(i: int, j: int) -> tuple[float, int]:
        if i == n:
            return 0.0, 0
        if j == m:
            return -1.0, 0
        key = (i, j)
        if key in best:
            return best[key]
        res = go(i, j + 1)   # 相手先の部分を抜かす
        c = cp[i]
        # 表記か読みが合う（候補の 1〜2 部分 ↔ 相手先の 1〜3 部分）
        for di in (1, 2):
            if i + di > n:
                break
            ctext = "".join(x.text for x in cp[i:i + di])
            croma = _concat([x.roma for x in cp[i:i + di]])
            for dj in (1, 2, 3):
                if j + dj > m:
                    break
                ptext = "".join(x.text for x in pp[j:j + dj])
                ok = ctext == ptext or bool(croma & _concat([x.roma for x in pp[j:j + dj]]))
                if not ok:
                    continue
                rest = go(i + di, j + dj)
                if rest[0] < 0:
                    continue
                gain = sum(w[k] * (ALIAS_PLACE_W if pp[k].place else 1.0) for k in range(j, j + dj))
                fl = 0
                for k in range(j, j + dj):
                    if pp[k].place:
                        fl |= _PLACE
                    elif w[k] >= 0.5 * max(w) and w[k] >= ALIAS_RARE_W:
                        fl |= _FULL
                cand = (gain + rest[0], fl | rest[1])
                if cand > res:
                    res = cand
        # 英字の頭文字が、相手先の部分の読みの頭文字に並びで合う（「sp」↔「ショッピング・プラザ」）
        if c.latin and 1 <= len(c.text) <= 4 and j + len(c.text) <= m:
            ok = all(any(r[:1] == c.text[k] for r in pp[j + k].roma) or pp[j + k].text[:1] == c.text[k]
                     for k in range(len(c.text)))
            if ok:
                rest = go(i + 1, j + len(c.text))
                if rest[0] >= 0:
                    gain = sum(w[k] * ALIAS_INITIAL_W for k in range(j, j + len(c.text)))
                    cand = (gain + rest[0], _INIT | rest[1])
                    if cand > res:
                        res = cand
        best[key] = res
        return res

    sc, fl = go(0, 0)
    return max(sc, 0.0), bool(fl & _FULL) or (bool(fl & _PLACE) and bool(fl & _INIT))


def _concat(sets: list[frozenset[str]]) -> set[str]:
    out = {""}
    for s in sets:
        if not s:
            return set()
        out = {a + b for a in out for b in s}
        if len(out) > 16:
            out = set(sorted(out, key=lambda x: (len(x), x))[:16])   # 決まった選び方（ハッシュの順に依らない。Codex 第 5 回 低 1）
    return out - {""}


def resolve(names: Iterable[str], party_files: dict[str, int], own: Iterable[str] = ()) -> dict[str, Alias]:
    """names（フォルダ名・ファイル名・相手先の名前）の中の、相手先の別の書き方を探す。party_files は相手先（party の
    value）→ ファイルの数。返すのは区切り（chunks の 1 つ。相手先の value のこともある）→ Alias。"""
    ownset = set(own)
    plist = sorted(party_files, key=lambda k: (-party_files[k], k))[:ALIAS_MAX_PARTIES]
    pparts = {p: parts(p) for p in plist}
    pparts = {p: x for p, x in pparts.items() if x}
    if not pparts:
        return {}
    # 部分の珍しさ：多くの相手先の名前に出る部分（業種の語）と、多くの区切りに出る部分は軽い
    in_parties: Counter[str] = Counter()
    for x in pparts.values():
        in_parties.update({q.text for q in x})
    keys = {q.text for x in pparts.values() for q in x if len(q.text) >= 2}
    keys |= {r for x in pparts.values() for q in x for r in q.roma if len(r) >= 3}
    if not keys:
        return {}
    # 鍵の当たり：左から、その位置で最も長い鍵を取って次へ（長い順の選択肢の正規表現と同じ当たり方）。数千の鍵の
    # 正規表現は 10 万件の名前で遅い（Codex 第 5 回 中 11）
    klens = sorted({len(k) for k in keys}, reverse=True)

    def hits(fc: str) -> list[str]:
        out_: list[str] = []
        i = 0
        while i < len(fc):
            for L in klens:
                if i + L <= len(fc) and fc[i:i + L] in keys:
                    out_.append(fc[i:i + L])
                    i += L
                    break
            else:
                i += 1
        return out_
    def fold_chunk(c: str) -> str:
        fc = _kata(unicodedata.normalize("NFKC", c).lower())
        return fc + " " + loose(fc) if fc.isascii() else fc

    # 区切りは一度だけ見て、鍵に当たるものだけ持つ（全部の区切りと畳んだ形を持つと、10 万件で数百 MB の一時の確保になり、
    # 放した後も最大メモリに残った。第 14 回）。数は区切りの種類の数（ハッシュで重複を除く）
    seen: set[int] = set()
    folded: dict[str, str] = {}
    in_chunks: Counter[str] = Counter()

    def see(c: str) -> None:
        h = hash(c)
        if h in seen:
            return
        seen.add(h)
        fc = fold_chunk(c)
        hs = set(hits(fc))
        if hs:
            folded[c] = fc
            for k in hs:
                in_chunks[k] += 1
    for s in names:
        for c in chunks(s):
            see(c)
    for p in pparts:
        see(p)
    n_ch = max(2, len(seen))
    seen.clear()   # この後は使わない（10 万件のメモリ）

    def weight(q: _Part) -> float:
        dfc = max((in_chunks.get(k, 0) for k in {q.text} | set(q.roma)), default=0)
        lim = max(ALIAS_CHUNK_DF, ALIAS_CHUNK_SHARE * n_ch)
        idf = 1.0 if dfc <= lim else max(0.05, 1.0 - math.log(dfc / lim) / math.log(1 + n_ch / lim))
        return idf / in_parties[q.text]

    def generic(x: tuple[_Part, ...], k: int) -> bool:
        """業種・施設の呼び方：名前の最後の普通名詞（「乳業」「ストア」）と、固有の部分（固有名詞・かな・地名・英字）に
        並んだ普通名詞（「生協」「ホテル」）。"""
        q = x[k]
        if not q.common or len(x) < 2:
            return False
        if k == len(x) - 1:
            return True
        return any(not y.common for y in x)

    pw = {p: [weight(q) * (ALIAS_GENERIC_W if generic(x, k) else 1.0) for k, q in enumerate(x)]
          for p, x in pparts.items()}
    # 候補を絞る索引：部分の表記・読み（と隣り合う 2〜3 部分を続けたもの）→ 相手先
    index: dict[str, set[str]] = defaultdict(set)
    for p, x in pparts.items():
        for j in range(len(x)):
            for dj in (1, 2, 3):
                if j + dj > len(x):
                    break
                index["".join(q.text for q in x[j:j + dj])].add(p)
                for r in _concat([q.roma for q in x[j:j + dj]]):
                    index["r:" + r].add(p)
    ptot = {p: sum(w * (ALIAS_PLACE_W if q.place else 1.0) for w, q in zip(pw[p], pparts[p])) for p in pparts}
    out: dict[str, Alias] = {}
    for c, fc in folded.items():
        if c in ownset or not hits(fc):
            continue
        cp = parts(c)
        if not cp:
            continue
        ck = textkit.party_key(c)
        best_for_chunk: Alias | None = None
        best_len = 0
        # 区切りの中の続いた部分（1〜4）を候補の書き方にする（「SP北上特売」の「SP北上」）
        for a in range(len(cp)):
            for b in range(a + 1, min(len(cp), a + 4) + 1):
                sub = cp[a:b]
                if all(q.common for q in sub):
                    continue   # 辞書の普通名詞だけの書き方（「現場」「検討」）は相手先の名前とみない
                cands: set[str] = set()
                for q in sub:
                    for key in [q.text] + ["r:" + r for r in q.roma]:
                        got = index.get(key)
                        if got and len(got) <= ALIAS_POSTING_MAX:
                            cands |= got   # 多くの相手先に出る部分だけでは候補を集めない（どれとも決められない）
                cands -= ownset
                cands.discard(ck)
                res: list[tuple[float, str]] = []
                for p in cands:
                    tot = ptot[p]
                    sc, strong = _match(sub, pparts[p], pw[p])
                    if tot > 0 and sc > 0:
                        # 名前の部分が全部合ったもの（「hokuto-shoji」）も確かな合い方
                        res.append((sc / tot if strong or sc >= 0.999 * tot else 0.0, p))
                # 自分の組織の名前とも比べる（2 位に数える）
                for p in ownset & pparts.keys():
                    tot = ptot[p]
                    sc, _strong = _match(sub, pparts[p], pw[p])
                    if tot > 0 and sc > 0:
                        res.append((sc / tot, "\0own"))
                if not res:
                    continue
                res.sort(reverse=True)
                top, p = res[0]
                second = res[1][0] if len(res) > 1 else 0.0
                if p == "\0own" or top < ALIAS_COVER or top - second < ALIAS_MARGIN:
                    continue
                text = "".join(q.text for q in sub)
                if len(text) < 2 or (len(text) < 3 and all("ァ" <= ch <= "ヺ" or ch == "ー" for ch in text)):
                    continue   # 1 文字・かな 2 文字は名前の書き方とみない
                if textkit.fold(text) == textkit.fold(p):
                    continue   # 同じ名前（別の書き方ではない）
                al = Alias(_display(c, sub), p, round(top, 3), round(second, 3))
                if best_for_chunk is None or (al.score, len(sub)) > (best_for_chunk.score, best_len):
                    best_for_chunk, best_len = al, len(sub)   # 同点なら長い部分列（低 1）
        if best_for_chunk is not None:
            out[c] = best_for_chunk
    _part_cache.clear()
    return out


def _display(chunk: str, sub: tuple[_Part, ...]) -> str:
    """候補の書き方を、元の区切りの表記のまま取り出す（「SP北上特売」→「SP北上」）。"""
    t = unicodedata.normalize("NFKC", chunk)
    low = _kata(t.lower())
    first, last = sub[0].text, sub[-1].text
    i = low.find(first)
    j = low.find(last, max(i, 0))
    if i >= 0 and j >= 0:
        return t[i:j + len(last)]
    return chunk


def file_parties(files: dict[int, Any], aliases: dict[str, Alias]) -> dict[int, list[tuple[str, Alias]]]:
    """ファイル → 名前・フォルダ名の区切りに出る別の書き方と、その寄せた先。"""
    out: dict[int, list[tuple[str, Alias]]] = {}
    if not aliases:
        return out
    comp_hits: dict[str, list[tuple[str, Alias]]] = {}
    for fid, f in files.items():
        hits: list[tuple[str, Alias]] = []
        for comp in f.rel_path.split("/"):
            got = comp_hits.get(comp)
            if got is None:
                got = [(c, aliases[c]) for c in chunks(comp.rsplit(".", 1)[0] if comp == f.rel_path.split("/")[-1]
                                                        else comp) if c in aliases]
                if len(comp_hits) < 500_000:
                    comp_hits[comp] = got
            hits.extend(got)
        if hits:
            out[fid] = hits
    return out
