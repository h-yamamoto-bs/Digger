"""2 ファイルの組の比較（版違い・様式の判定で共通に使う）。

- 拒否条件（設計 4.2・旧 8.4 B）：名前の固有語の食い違い、識別子の食い違い、拡張子の系統の違い。
"""
from __future__ import annotations

import re
from collections import Counter, OrderedDict
from typing import Any, Callable

from . import similarity
from .features import FileFeat, content_ok, families_compatible
from .normalize import NameInfo


def unique_word_conflict(a: NameInfo, b: NameInfo) -> bool:
    """両方の名前に、相手に無い固有の語がある（共通部分と版・日付・識別子の表記を除いた残りが両方に残る）。
    片方が汎用名、片方の残りが空、片方の名前キーが他方を含む場合は食い違いとしない。"""
    ra, rb = a.residual_key, b.residual_key
    if not ra or not rb or ra in rb or rb in ra:
        return False
    # 汎用名でも、汎用の語と数字のほかに固有の語（人名・社名など）があれば比べる（設計 4.1・旧 8.11：「森分_001778355」と
    # 「001778355-みずほ台工業」は別の人・社が記入したもの）
    ua = any(t not in rb for t in a.tokens if _unique_token(t))
    ub = any(t not in ra for t in b.tokens if _unique_token(t))
    return ua and ub


def _unique_token(t: str) -> bool:
    from .normalize import GENERIC_WORDS
    return not t.isdigit() and t.lower() not in GENERIC_WORDS and len(t) >= 2


_PARTY = re.compile(r"株式会社|有限会社|合同会社|合資会社|合名会社|社団法人|財団法人|医療法人|社会福祉法人|学校法人|"
                    r"NPO法人|\(株\)|\(有\)|\(同\)|御中|(?<![仕同模多異各皆])様(?=$|[\s_\-】\])）」』.])|殿(?=$|[\s_\-】\])）」』.])")


def party_added(a: NameInfo, b: NameInfo) -> bool:
    """片方の名前にだけ取引先の名前（法人格の語・御中）がある。様式の名前に相手先を足した名前は、
    その様式を相手先ごとに埋めたもの（同一様式）で、版ではない。"""
    pa, pb = bool(_PARTY.search(a.norm)), bool(_PARTY.search(b.norm))
    return pa != pb


def name_added(a: NameInfo, b: NameInfo) -> str | None:
    """設計 4.1・旧 8.11 の 4：片方の名前にだけ、相手先や記入者を示す語が足されている（空欄の様式と記入済み）。
    - 取引先の名前（party_added）
    - 名前の識別子（案件番号など）が片方にだけある
    - 片方の名前（識別子を除く）が他方を含み、2 文字以上の語が足されている（人名・社名・部署名など）
    足された部分を返す（無ければ None）。"""
    if party_added(a, b):
        return "取引先の名前"
    ia, ib = {str(x.value) for x in a.ids}, {str(x.value) for x in b.ids}
    if bool(ia) != bool(ib):
        return "番号"
    ra, rb = a.residual_key, b.residual_key
    if ra and rb and ra != rb:
        short, long_ = (ra, rb) if len(ra) < len(rb) else (rb, ra)
        if len(short) >= 2 and short in long_:
            extra = long_.replace(short, "", 1)
            if len(extra) >= 2 and not extra.isdigit():
                return extra
    return None


_NUM_RUN = re.compile(r"\d+")


def number_conflict(a: NameInfo, b: NameInfo) -> bool:
    """名前（版・日付・識別子を除く）の数字が食い違う（「様式1」と「様式2」、「第8表」と「第10表」）。
    番号の付いた別の文書（組になった様式・表）を版違いにしない（設計 4.1・旧 8.11）。"""
    if a.generic or b.generic:
        return False   # 番号だけの名前（汎用名）の数字は文書の区別に使えない
    na = _NUM_RUN.findall(a.residual_key)
    nb = _NUM_RUN.findall(b.residual_key)
    return bool(na) and bool(nb) and sorted(na) != sorted(nb)


def prefix_match(a: FileFeat, b: FileFeat, min_bytes: int = 8192) -> int:
    """短いほうの先頭が長いほうの先頭と一致するとみられる長さ（バイト）。一致しなければ 0（設計 4.1・旧 8.11：途中で切れた写し）。
    抽出のときに取った先頭 n バイト（2 のべき乗）のハッシュで比べる。短いほうの長さの半分以上を比べられるときだけ。"""
    if not a.head_hashes or not b.head_hashes or a.size == b.size:
        return 0
    short = a if a.size < b.size else b
    best = 0
    for k, h in short.head_hashes.items():
        n = int(k)
        if n >= min_bytes and n * 2 >= short.size and b.head_hashes.get(k) == a.head_hashes.get(k) == h:
            best = max(best, n)
    return best


_TITLE_NOISE = re.compile(r"[\d\s　()（）\[\]【】「」『』・.,、。:：_\-~～/]|令和|平成|昭和|年度|年|月|日|第|回|号|元")


def title_key(f: FileFeat) -> str:
    """題名か本文の最初の行から、日付・回次・数字・記号を除いたもの（定期の記録の比較用）。"""
    from .normalize import nfkc
    t = f.title or f.head_line or ""
    return _TITLE_NOISE.sub("", nfkc(t)).lower()[:60]


def near_folders(a: FileFeat, b: FileFeat) -> bool:
    """同じフォルダ、親子のフォルダ（片方が他方の直下）、兄弟のフォルダ（親が同じ）。"""
    pa, pb = a.parent, b.parent
    if pa == pb:
        return True
    for x, y in ((pa, pb), (pb, pa)):
        if x and y.startswith(x + "/") and "/" not in y[len(x) + 1:]:
            return True
    ga = pa.rsplit("/", 1)[0] if "/" in pa else ""
    gb = pb.rsplit("/", 1)[0] if "/" in pb else ""
    return ga == gb


# ------------------------------------------------------------------ 名前の形による版・回次・時点の違い（設計 4.1・旧 8.11 の改善）
_SEP_CHARS = " 　_-‐－.,・()（）[]［］【】「」『』#＃★☆~～/+＋!！*＊=＝:：'\""
_STATE_END = set("済後案版稿定新正了前改訂修控写")
_STATE_START = set("再改旧修仮")   # 再見積、改訂、旧版、修正、仮版
_KANJI_NUM = set("一二三四五六七八九十〇")
_SEQ_CHARS = set("第回号次")
_ERA_END = set("和成正治")     # 令和・平成・大正・明治の後の年の数字
_NUM_AFTER_OK = set("回版号月年度日週次期")


def _is_numeral(c: str) -> bool:
    return c.isdigit() or c in _KANJI_NUM


def _numeral_run_ok(s: str, k: int) -> bool:
    """s[k] から始まる数字の並びが、版・回次・時点の番号の位置にあるか。
    語に直接付いた番号（「様式1」「様式第一号」「第8表」「第一工場」）は文書の種類を決める番号なので不可。"""
    k0 = k
    while k0 > 0 and _is_numeral(s[k0 - 1]):
        k0 -= 1
    e = k
    while e < len(s) and (_is_numeral(s[e]) or (s[e] in ".," and e + 1 < len(s) and s[e + 1].isdigit())):
        e += 1
    p = k0 - 1
    if p >= 0 and s[p] == "第":
        p -= 1
    pre = s[p] if p >= 0 else ""
    after = s[e] if e < len(s) else ""
    if pre and _is_cjk(pre) and pre not in _ERA_END:
        return False
    if after and _is_cjk(after) and after not in _NUM_AFTER_OK:
        return False
    return True


def _diff_ok(seg: str, s: str, i: int, j: int) -> bool:
    """名前の違う部分 seg（s[i:j]）が、版・回次・時点・状態の短い表記として読めるか。"""
    core = "".join(c for c in seg if c not in _SEP_CHARS)
    if not core:
        return True
    if len(core) > 6 or _PARTY.search(seg):
        return False
    # 違いに触れる数字の並び（隣の共通部分に続くものを含む）は、版・回次・時点の位置にあること
    nums = [k for k in range(max(0, i - 1), min(len(s), j + 1)) if _is_numeral(s[k])
            and (i <= k < j or (k == i - 1 and i < j and _is_numeral(s[i])) or (k == j and j > i and _is_numeral(s[j - 1])))]
    if any(not _numeral_run_ok(s, k) for k in nums):
        return False
    if any(_is_numeral(c) for c in core):
        return True
    if all(c.isascii() and c.isalpha() for c in core):
        # final, fix, old, draft など。漢字・かなに直接付いた英字（A社／B社、A案／B案）は別の対象
        before = s[i - 1] if i > 0 else ""
        after = s[j] if j < len(s) else ""
        if (before and _is_cjk(before)) or (after and _is_cjk(after)):
            return False
        return len(core) <= 5
    # 回次の印（第・回・号・次）
    if all(c in _SEQ_CHARS for c in core):
        return True
    # 承認後、決裁済、最新版 など。語の途中の 1 字の違い（永井／石井）は別の対象
    before = s[i - 1] if i > 0 else ""
    if before and _is_cjk(before) and _is_cjk(seg[0]):
        return False
    return 2 <= len(core) <= 4 and (core[-1] in _STATE_END or core[0] in _STATE_START)


def _is_cjk(c: str) -> bool:
    o = ord(c)
    return 0x3040 <= o <= 0x30FF or 0x3400 <= o <= 0x9FFF


def name_variant(a: NameInfo, b: NameInfo) -> bool:
    """名前の大部分が共通し、違いが版・回次・時点・状態の短い表記だけ（設計 4.1・旧 8.11 の改善：形で捉える）。
    違いに長い固有の語（部署名・社名・別の対象）や、語と結び付いた番号（様式1／様式2）があるものは含めない。"""
    import difflib
    if a.generic or b.generic:
        return False
    sa, sb = a.norm.lower(), b.norm.lower()
    if sa == sb:
        return True
    sm = difflib.SequenceMatcher(None, sa, sb, autojunk=False)
    # 共通部分が区切りを除いて 4 文字以上で、語の文字（数字を除く）か全体（数字を含む）で長い方の半分以上
    def count(t: str, digits: bool) -> int:
        return sum(1 for c in t if c not in _SEP_CHARS and (digits or not c.isdigit()))
    blocks = [sa[m.a:m.a + m.size] for m in sm.get_matching_blocks()]
    common_all = sum(count(t, True) for t in blocks)
    common_word = sum(count(t, False) for t in blocks)
    if common_all < 4:
        return False
    if common_word < 0.5 * max(count(sa, False), count(sb, False)) \
            and common_all < 0.6 * max(count(sa, True), count(sb, True)):
        return False
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if not _diff_ok(sa[i1:i2], sa, i1, i2) or not _diff_ok(sb[j1:j2], sb, j1, j2):
            return False
    return True


def id_sets(a: FileFeat, b: FileFeat) -> tuple[set[str], set[str]]:
    """比べる識別子：名前・題名・本文の冒頭のもの（フォルダ名は写しの置き場所で変わるので使わない）。"""
    return a.id_keys(include_path=False), b.id_keys(include_path=False)


def id_conflict(a: FileFeat, b: FileFeat) -> bool:
    ia, ib = id_sets(a, b)
    return bool(ia) and bool(ib) and not (ia & ib)


def levenshtein_ratio(a: str, b: str) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return 1.0 - prev[-1] / max(len(a), len(b))


def label_jaccard(a: FileFeat, b: FileFeat) -> float:
    if not a.labels or not b.labels:
        return 0.0
    inter = len(a.labels & b.labels)
    return inter / (len(a.labels) + len(b.labels) - inter)


PAIR_MASK = 0xFFFFFFFF
MAX_LINES = 600   # 記入欄の比較で見る本文の行数
_DIGITS = re.compile(r"\d+")
_FIELD_SEP = re.compile(r"[\t:：]")
FIELD_SHORT = 12          # 区切りの無い短い行（表の 1 つのセル・名前・相手先の値）は記入欄の値とみる
FILL_IN_MIN = 0.8         # 違う行のうち記入欄の行の割合がこれ以上なら「記入欄だけが違う」


def date_only_difference(a: NameInfo, b: NameInfo) -> bool:
    """名前の違いが日付（月・日・週の細かさのもの）だけ。年・年度だけの違い（年ごとの版）と版の表記の違いは含めない。"""
    from .normalize import remove_spans
    if not a.dates or not b.dates or a.norm == b.norm:
        return False
    if [v.text for v in a.versions] != [v.text for v in b.versions]:
        return False
    if remove_spans(a.norm, a.dates).strip() != remove_spans(b.norm, b.dates).strip():
        return False
    va, vb = [(d.sub, str(d.value)) for d in a.dates], [(d.sub, str(d.value)) for d in b.dates]
    return any(x != y and (x[0] != "y" or y[0] != "y") for x, y in zip(va, vb)) or len(va) != len(vb)


def marker_only_difference(a: NameInfo, b: NameInfo) -> bool:
    """名前の違いが、回ごと・人ごとの記録に付ける短い印だけ（月・日・週の日付、回次「第3回」、1〜2 文字の英字・数字「_A」「_03」）。
    版の表記（v2・rev・Ver・案・済・修正）の違い、年・年度だけの違い、長い語の違いは含めない。"""
    import difflib

    from .normalize import remove_spans
    if a.norm == b.norm:
        return False
    if [v.text for v in a.versions if v.sub != "seq"] != [v.text for v in b.versions if v.sub != "seq"]:
        return False
    if date_only_difference(a, b):
        return True
    if a.dates and b.dates and all(d.sub == "y" for d in a.dates + b.dates) and \
            [str(d.value) for d in a.dates] != [str(d.value) for d in b.dates]:
        return False   # 年ごとの版
    # 印は両方にあること（片方にだけ日付・回次がある「日付を付けて保存した写し」は記録の並びではない）
    if bool(a.dates) != bool(b.dates):
        return False
    if bool([v for v in a.versions if v.sub == "seq"]) != bool([v for v in b.versions if v.sub == "seq"]):
        return False
    sa = remove_spans(a.norm, [x for x in a.dates + a.versions if x.kind == "date" or x.sub == "seq"]).lower()
    sb = remove_spans(b.norm, [x for x in b.dates + b.versions if x.kind == "date" or x.sub == "seq"]).lower()
    if sa == sb:
        return True   # 回次・日付だけが違う
    sm = difflib.SequenceMatcher(None, sa, sb, autojunk=False)
    ops = [op for op in sm.get_opcodes() if op[0] != "equal"]
    if not ops or len(ops) > 2 or any(op[0] != "replace" for op in ops):
        return False   # 置き換えだけ（片方にだけ付いた印は写しの印）
    diffs = [(sa[i1:i2], sb[j1:j2]) for _tag, i1, i2, j1, j2 in ops]
    for x, y in diffs:
        for t in (x, y):
            if len(t.strip(_SEP_CHARS)) > 2 or not all(c.isascii() and c.isalnum() or c in _SEP_CHARS for c in t):
                return False
    return True


def _period_marks(a: NameInfo) -> tuple[str, ...]:
    """名前の回ごとの印：月・日・週の細かさの日付と回次（年・年度だけの日付は含めない。ダウンロードの写しの番号「(12)」は
    回の印でない：同じ名前で中身の違う別々の出力が多い）。"""
    out = [f"d{d.value}" for d in a.dates if d.sub != "y"]
    out += [f"{v.sub}{v.text.strip()}" for v in a.versions if v.sub == "seq"]
    return tuple(sorted(out))


def period_marker_difference(a: NameInfo, b: NameInfo) -> bool:
    """名前から日付・回次・写しの番号を除いた鍵が同じで、その印の値だけが違う（印の位置・書き方は問わない：
    「R6.6.26 打合せ記録」と「打合せ記録（R6.8.7）」、「請求集計_R6.4」と「請求集計（6月分）」）。
    版の表記の違い・年だけの違いは含めない。"""
    if a.norm == b.norm or not a.key or a.key != b.key or len(a.key) < 2:
        return False
    if [v.text for v in a.versions if v.sub not in ("seq", "dup")] != \
            [v.text for v in b.versions if v.sub not in ("seq", "dup")]:
        return False
    ma, mb = _period_marks(a), _period_marks(b)
    return bool(ma) and bool(mb) and ma != mb


def letter_marker_only(a: NameInfo, b: NameInfo) -> bool:
    """名前の違いが英字 1〜2 文字の印だけ（「評価票_A」「評価票_B」）。人ごと・対象ごとの様式で、回ごとの記録とは限らない。"""
    if not marker_only_difference(a, b) or date_only_difference(a, b) or _period_marks(a) != _period_marks(b):
        return False
    import difflib
    sm = difflib.SequenceMatcher(None, a.norm.lower(), b.norm.lower(), autojunk=False)
    diff = "".join(a.norm.lower()[i1:i2] + b.norm.lower()[j1:j2] for t, i1, i2, j1, j2 in sm.get_opcodes() if t != "equal")
    return any(c.isalpha() for c in diff)


def fill_in_only(la: Counter[str], lb: Counter[str]) -> bool:
    """2 つの本文の違いが記入欄（日付・数値・相手などの値）だけか。
    行の数字を寄せた上で、違う行の多くが「項目名＋値」の行で同じ項目名が相手にもあるか、短い値の行（表のセル）。
    文の書き直し・段落の追加（同じ文書の直し）は記入欄の違いとみない。"""
    oa, ob = la - lb, lb - la
    n = sum(oa.values()) + sum(ob.values())
    if n == 0:
        return True
    def labels(c: Counter[str]) -> set[str]:
        return {_FIELD_SEP.split(t, 1)[0] for t in c if _FIELD_SEP.search(t)}
    la_, lb_ = labels(oa), labels(ob)
    def field(t: str, other: set[str]) -> bool:
        if _FIELD_SEP.search(t):
            return _FIELD_SEP.split(t, 1)[0] in other or len(t) <= FIELD_SHORT * 2
        return len(t) <= FIELD_SHORT
    k = sum(v for t, v in oa.items() if field(t, lb_)) + sum(v for t, v in ob.items() if field(t, la_))
    return k >= FILL_IN_MIN * n


def pk(a: int, b: int) -> int:
    """組を整数 1 つに詰める（小さい id を上位 32 ビットに）。10 万件で数百万の組を持つので、数の組（tuple）より
    1 組あたりのメモリが半分ほどで済む（設計 4.5・旧 15 章のメモリ）。"""
    return (a << 32) | b if a < b else (b << 32) | a


def unpk(k: int) -> tuple[int, int]:
    return k >> 32, k & PAIR_MASK


class PairContext:
    """組の比較に要るもの（shingle の集合のキャッシュ、設定）をまとめる。"""

    def __init__(self, files: dict[int, FileFeat], settings: dict[str, Any], cache: similarity.ShingleCache):
        self.files = files
        self.settings = settings
        self.cache = cache
        self.pdf_with_sheet = bool(settings["series_pdf_pairs_with_sheet"])
        self._sim: dict[int, float] = {}
        # 本文（行の比較で、記入欄だけが違う記録を見分けるとき。呼ぶ側が台帳から読む関数を入れる。無ければ見ない）
        self.text: Callable[[int], str] | None = None
        self._lines: OrderedDict[int, Counter[str]] = OrderedDict()

    def masked_lines(self, fid: int) -> Counter[str] | None:
        """本文の行（数字を 0 に寄せ、空白を除いたもの）の数。本文を読めないときは None。最近の 256 件だけ覚える。"""
        if self.text is None or not self.usable(fid):
            return None
        v = self._lines.get(fid)
        if v is not None:
            self._lines.move_to_end(fid)
            return v
        v = Counter()
        for ln in self.text(fid).split("\n", MAX_LINES)[:MAX_LINES]:
            t = _DIGITS.sub("0", "".join(ln.split(" ")).strip())
            if t:
                v[t] += 1
        self._lines[fid] = v
        while len(self._lines) > 256:
            self._lines.popitem(last=False)
        return v

    def usable(self, fid: int) -> bool:
        return content_ok(self.files[fid], self.settings)

    def sim(self, a: int, b: int) -> float | None:
        """定型を除いた本文の Jaccard。どちらかの本文が使えなければ None。"""
        if not (self.usable(a) and self.usable(b)):
            return None
        k = pk(a, b)
        v = self._sim.get(k)
        if v is None:
            v = similarity.jaccard(self.cache.get(a), self.cache.get(b))
            self._sim[k] = v
        return v

    def containment(self, a: int, b: int) -> float | None:
        if not (self.usable(a) and self.usable(b)):
            return None
        return similarity.containment(self.cache.get(a), self.cache.get(b))

    def family_ok(self, a: int, b: int) -> bool:
        return families_compatible(self.files[a].family, self.files[b].family, self.pdf_with_sheet)
