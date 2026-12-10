"""識別子（設計 4 章・旧 8.2-6・7）：案件番号・注文番号などを名前・パス・題名・本文の冒頭から取り出す。

- 英字 1〜5 文字＋数字（区切り `-` は任意、後続の `-数字` を含む）。例 `PJ-2026-0123` `PO2024-0012` `K-2023-045` `SO123456`。
- 漢字の略号＋年 2 桁＋連番（`共研25-016` `発注25-1713`）。略号の前が漢字なら取らない。
- 数字だけの番号は、直前に 番号・No・№・伝票・注文・案件・工事・見積・受注・発注 があるときだけ。
- 除くもの：和暦の `R6.4` の形、郵便番号・電話番号の形、規格・用紙（ISO9001、JIS、A4）、年度（FY2026）、
  版（V10、REV12）、`rules.identifier_exclude`。日付・版として認識した部分は呼び出し側が覆う（normalize.py）。
- 比較用のキーは大文字化してハイフン等を除いたもの。表示には最初に見つけた表記を使う。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable

_ALNUM_ID = re.compile(r"(?<![A-Za-z0-9])(?:N[Oo]\.?(?=[A-Z]{2}))?([A-Z]{1,5})(-?)(\d{2,10})((?:-\d{1,6})*)(?![0-9A-Za-z])")
_NUM_ID = re.compile(r"(?:番号|No\.?|NO\.?|№|伝票|注文|案件|工事|見積|受注|発注|受付)[ \t　]*"
                     r"(?:番号|No\.?|NO\.?|№)?[ \t　]*[:：#]?[ \t　]*第?"
                     r"(?<![0-9])(\d{3,12}(?:-\d{1,6})*)(?![0-9A-Za-z])")
# 年＋連番（2025-0920、2024-0868、2025-216）と、和暦の年＋連番（R7-439）。設計 4.1・旧 8.11：番号の取りこぼしの監査から
_YEAR_SERIAL = re.compile(r"(?<![0-9A-Za-z.\-/])((?:19|20)\d{2}-\d{3,5})(?![0-9A-Za-z]|[-./]\d)")
_ERA_SERIAL = re.compile(r"(?<![0-9A-Za-z])([RH]\d{1,2}-\d{3,6})(?![0-9A-Za-z]|[-./]\d)")
# 年度の記号＋区分の 1 字＋連番（R6案326、H30工12）。区分の字が年・月・日・度・回・期・号・第のものは日付や回次
_ERA_KIND_SERIAL = re.compile(r"(?:(?<![0-9A-Za-z])|(?<=(?<![A-Za-z])No)|(?<=(?<![A-Za-z])NO)|(?<=(?<![A-Za-z])No\.)|(?<=(?<![A-Za-z])NO\.))([RH]\d{1,2}[\u4e00-\u9fff]\d{2,6})(?![0-9A-Za-z]|[-./]\d)")
# 漢字の略号＋年 2 桁＋連番（共研25-016、発注25-1713、倫25-012、受託25-042）。略号は漢字の語の頭から始まるものだけ
_KANJI_SERIAL = re.compile(r"(?<![\u4e00-\u9fff々A-Za-z0-9])([\u4e00-\u9fff]{1,4}\d{2}-\d{3,5})(?![0-9A-Za-z]|[-./]\d)")
_KANJI_SERIAL_BAD = re.compile(r"(令和|平成|昭和|[年月日第号回期度円件時分秒歳人個本枚台頁図表])\d")
_ERA_KIND_EXCLUDED = set("年月日度回期号第時分秒歳人件円個本枚台")
_NUM_HEAD = re.compile(r"(?<![0-9A-Za-z\-./])\d{2,4}-$")
_YEAR4 = re.compile(r"^(?:19|20)\d{2}$")
# 識別子にしない英字の部分（規格・用紙・年度・版・連絡先）
_EXCLUDED_PREFIXES = {"ISO", "JIS", "JISQ", "JISZ", "JISX", "IEC", "EN", "FY", "V", "VER", "REV", "TEL", "FAX",
                      "NO", "UTF", "CP", "ZIP", "PT", "DPI"}
# 「MS」＋数字は番号にする（物件の番号など。第 23 回）。文字コードの名前（MS932 など）だけは除く
_CODEPAGE_PREFIXES = {"MS"}
_CODEPAGES = {"874", "932", "936", "949", "950"}
_ERA_LETTERS = {"R", "H", "S", "T", "M"}
_POSTAL = re.compile(r"^\d{3}-\d{4}$")
_PHONE = re.compile(r"^(?:0\d{1,4}-\d{1,4}-\d{3,4}|0\d{9,10})$")
_YMD8 = re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")


def _era_date_digits(d: str) -> bool:
    """和暦の年の後ろに続く「月」「月日」の形の数字か（510、0510、90401、090401）。"""
    for ylen in (1, 2):
        y, rest = d[:ylen], d[ylen:]
        if not y or not rest:
            continue
        if len(rest) == 2 and 1 <= int(rest) <= 12:
            return True
        if len(rest) == 4 and 1 <= int(rest[:2]) <= 12 and 1 <= int(rest[2:]) <= 31:
            return True
    return False


def id_key(display: str) -> str:
    """比較用のキー：NFKC、大文字化、英数字以外を除く（PO-2024-0012 と PO2024-0012 を同じにする）。"""
    s = unicodedata.normalize("NFKC", display).upper()
    return "".join(c for c in s if c.isalnum())


_SHORT_ID = re.compile(r"[A-Z]{1,2}\d{2}")


def is_short(key: str) -> bool:
    """英字 1〜2 字＋数字 2 桁だけの短い識別子（「P10」「A12」）。表の行の符号（駐車区画・座席）に多く、本文・題名から
    取ったものは案件の識別子として使わない（名前・フォルダ名にあるものは使う）。"""
    return bool(_SHORT_ID.fullmatch(key))


def id_shape(key: str) -> str:
    """形：数字を 9、英字を A に置き換えたもの（一覧・台帳の判定に使う。A8774-29 と B9608-61 は同じ形）。"""
    return re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", key))


@dataclass
class IdRules:
    exclude: set[str] = field(default_factory=set)            # 比較用キーの集合
    patterns: list[re.Pattern[str]] = field(default_factory=list)

    @classmethod
    def from_rules(cls, exclude: Iterable[str] = (), patterns: Iterable[str] = ()) -> "IdRules":
        pats: list[re.Pattern[str]] = []
        for p in patterns:
            try:
                pats.append(re.compile(p))
            except re.error:
                continue  # rules_set で検証済み。古い台帳に壊れた式があっても止めない
        return cls(exclude={id_key(x) for x in exclude if x}, patterns=pats)


@dataclass
class Hit:
    start: int
    end: int
    display: str
    key: str


def _overlaps(hits: list[Hit], a: int, b: int) -> bool:
    return any(not (b <= h.start or a >= h.end) for h in hits)


def find(s: str, rules: IdRules | None = None) -> list[Hit]:
    """正規化済みの文字列 s（normalize.nfkc を通したもの）から識別子を取り出す。位置の順。"""
    rules = rules or IdRules()
    hits: list[Hit] = []
    for rx in rules.patterns:
        for m in rx.finditer(s):
            g = m.group(1) if m.lastindex else m.group(0)
            if not g:
                continue
            a = m.start(1) if m.lastindex else m.start()
            b = a + len(g)
            k = id_key(g)
            if k and k not in rules.exclude and not _overlaps(hits, a, b):
                hits.append(Hit(a, b, g, k))
    for m in _ALNUM_ID.finditer(s):
        letters, digits, tail = m.group(1), m.group(3), m.group(4)
        if letters in _EXCLUDED_PREFIXES or letters.startswith("JIS") or letters.startswith("ISO"):
            continue
        if letters in _CODEPAGE_PREFIXES and digits in _CODEPAGES:
            continue   # 文字コードの名前（MS932）。ほかの数字の「MS012」は番号（第 23 回）
        a0 = m.start()
        if a0 >= 2 and s[a0 - 1] == "-" and s[a0 - 2].isascii() and s[a0 - 2].isalpha():
            continue   # 「JIS-Z8301」の Z8301 のように、英字の語に続く部分は識別子にしない
        if letters in _ERA_LETTERS and len(digits) <= 2 and not tail:
            continue   # 和暦の年（R6、H31）
        if letters in _ERA_LETTERS and not tail and _era_date_digits(digits):
            continue   # 和暦の日付の形（R510＝令和5年10月、R090401）。設計 4.1・旧 8.11：鍵にしない
        if letters == "W" and len(digits) <= 2 and not tail:
            continue   # 週の番号（W37）。日付の表記として扱う（normalize.py）
        if set(letters) == {"X"}:
            continue   # 仮の値（XXX03）
        a, b = m.start(1), m.end()
        pre = _NUM_HEAD.search(s[:a])
        if pre:
            a = pre.start()   # 「23-A-0369」：前の年などの数字＋「-」も番号の一部
        disp = s[a:b]
        k = id_key(disp)
        if k in rules.exclude or _overlaps(hits, a, b):
            continue
        hits.append(Hit(a, b, disp, k))
    for rx in (_YEAR_SERIAL, _ERA_SERIAL):
        for m in rx.finditer(s):
            disp = m.group(1)
            if _YEAR4.match(disp.split("-")[1]):
                continue   # 年の範囲（2023-2024）
            a, b = m.start(1), m.end(1)
            k = id_key(disp)
            if k in rules.exclude or _overlaps(hits, a, b):
                continue
            hits.append(Hit(a, b, disp, k))
    for m in _ERA_KIND_SERIAL.finditer(s):
        disp = m.group(1)
        kind = next(c for c in disp if not c.isascii())
        if kind in _ERA_KIND_EXCLUDED:
            continue
        a, b = m.start(1), m.end(1)
        k = id_key(disp)
        if k in rules.exclude or _overlaps(hits, a, b):
            continue
        hits.append(Hit(a, b, disp, k))
    for m in _KANJI_SERIAL.finditer(s):
        disp = m.group(1)
        if _KANJI_SERIAL_BAD.search(disp):
            continue
        a, b = m.start(1), m.end(1)
        k = id_key(disp)
        if k in rules.exclude or _overlaps(hits, a, b):
            continue
        hits.append(Hit(a, b, disp, k))
    for m in _NUM_ID.finditer(s):
        num = m.group(1)
        if _POSTAL.match(num) or _PHONE.match(num) or _YMD8.match(num.replace("-", "")):
            continue
        if _num_id_rejected(s, m, num):
            continue
        a, b = m.start(1), m.end(1)
        k = id_key(num)
        if k in rules.exclude or _overlaps(hits, a, b):
            continue
        hits.append(Hit(a, b, num, k))
    hits.sort(key=lambda h: h.start)
    return hits


_NOUN_KEYWORDS = ("伝票", "注文", "案件", "工事", "見積", "受注", "発注")
_LABEL_END = re.compile(r"(?:番号|No\.?|NO\.?|№)[ \t　]*[:：#]?[ \t　]*$")
_WORD_CHAR = re.compile(r"[一-鿿㐀-䶿々〆ヶぁ-んァ-ヺ]")


def _num_id_rejected(s: str, m: re.Match[str], num: str) -> bool:
    """数字だけの識別子にしないもの（設計 4 章・旧 8.2 の 6 と追補）。

    - 語の一部の「工事」「見積」など（「土工事」「杭工事」）。前に漢字・かなが続く名詞は項目名ではない。
    - 表の隣のセル（タブを挟む）の数字は、項目名が「〜番号」「No」で終わるときだけ（「見積\t150000」は金額）。
    - 表計算の日付の通し番号とみられる 5 桁（30000〜60000）。
    """
    prefix = s[m.start():m.start(1)]
    kw = prefix.strip(" \t　:：#")
    if kw.startswith(_NOUN_KEYWORDS) and m.start() > 0 and _WORD_CHAR.match(s[m.start() - 1]):
        return True
    if "\t" in prefix and not _LABEL_END.search(prefix):
        return True
    if "-" not in num and len(num) == 5 and 30000 <= int(num) <= 60000:
        return True
    return False


def max_same_shape(s: str, rules: IdRules | None = None) -> int:
    """同じ形の識別子が何種類あるか（最大の形）。一覧・台帳の判定（設計 4.2・旧 8.5）に使う。"""
    by_shape: dict[str, set[str]] = {}
    for h in find(s, rules):
        by_shape.setdefault(id_shape(h.key), set()).add(h.key)
    return max((len(v) for v in by_shape.values()), default=0)
