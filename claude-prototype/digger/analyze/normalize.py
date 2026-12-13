"""名前の正規化（設計 4 章・旧 8.2）：版・日付の表記を認識して取り除き、名前キーと汎用名の印を作る。

出発点は docs/research/ja-identifier-normalization/proto.py（ja-timex には依存しない。規則だけ使う）。

- 元の名前は呼び出し側が保持する。ここでは正規化した文字列と、認識した表記の位置・値を返す。
- 版の表記は**認識できたものだけ**取り除く。語の途中からは取らない（前後が区切り文字・文字種の境界・端のときだけ）。
- 識別子（identifiers.py）を先に見つけて覆い、識別子の中の数字を日付や版と取り違えないようにする。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import identifiers

# ------------------------------------------------------------------ 文字の正規化
HYPHENS = "‐‑‒–—―−－﹣⁃"
LONG_VOWELS = "ーｰ"


def char_class(ch: str) -> str:
    """文字種：digit / latin / hira / kata / kanji / sep（それ以外は区切りとみなす）。"""
    if not ch:
        return "sep"
    o = ord(ch)
    if "0" <= ch <= "9":
        return "digit"
    if "a" <= ch <= "z" or "A" <= ch <= "Z":
        return "latin"
    if 0x3041 <= o <= 0x309F:
        return "hira"
    if 0x30A0 <= o <= 0x30FF or 0x31F0 <= o <= 0x31FF:
        return "kata"
    if 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or ch in "々〆ヶ":
        return "kanji"
    if ch.isalnum():
        return "other_alnum"
    return "sep"


_NFKC_SPECIAL = re.compile("[" + re.escape(HYPHENS + LONG_VOWELS) + "〜～]")
_NFKC_TABLE = str.maketrans({**{h: "-" for h in HYPHENS}, "〜": "~", "～": "~"})


def nfkc(s: str) -> str:
    """NFKC。ハイフン類と、カナに挟まれていない長音記号を '-' に寄せる。'〜' は '~'。"""
    s = unicodedata.normalize("NFKC", s or "")
    if not _NFKC_SPECIAL.search(s):
        return s   # 速い道（ほとんどの文字列はこちら）
    if not any(ch in LONG_VOWELS for ch in s):
        return s.translate(_NFKC_TABLE)
    out: list[str] = []
    for ch in s:
        if ch in HYPHENS:
            out.append("-")
        elif ch in LONG_VOWELS:
            prev = out[-1] if out else ""
            out.append("ー" if prev and char_class(prev) in ("kata", "hira") else "-")
        elif ch in "〜～":
            out.append("~")
        else:
            out.append(ch)
    return "".join(out)


def text_key(s: str) -> str:
    """区切り記号と空白を落として小文字化（名前キーの作り方）。"""
    return "".join(c for c in s.lower() if c.isalnum())


def bounded(s: str, a: int, b: int) -> bool:
    """s[a:b] の前後が区切り・文字種の境界・端か。"""
    if a < 0 or b > len(s) or a >= b:
        return False
    left_ok = a == 0 or char_class(s[a - 1]) == "sep" or char_class(s[a - 1]) != char_class(s[a])
    right_ok = b == len(s) or char_class(s[b]) == "sep" or char_class(s[b]) != char_class(s[b - 1])
    return left_ok and right_ok


# ------------------------------------------------------------------ 版の表記
# 日本語の版の語。連続したもの（「改訂案」「最終修正版」）は 1 つのまとまりとして、前後の境界を確かめる。
_VERSION_WORDS_JA = [
    "差し替え", "差替え", "承認済み", "承認済", "提出用", "送付用", "下書き", "最終", "最新", "確定", "修正", "改訂",
    "改定", "訂正", "差替", "提出", "送付", "控え", "下書", "草案", "原案", "暫定", "締結", "完成", "初版", "初稿", "更新",
    "再版", "済み", "旧", "案", "版", "稿", "済", "控", "改",
]
_JA_WORD = "|".join(sorted(_VERSION_WORDS_JA, key=len, reverse=True))
_JA_COMPOUND = re.compile(rf"(?:{_JA_WORD})+(?:\s*(\d+))?")
_REVISE_WORDS = ("修正", "改訂", "改定", "訂正", "差替", "差し替え", "差替え", "更新")
_WORD_FINAL = {"最終", "確定", "締結", "完成", "承認済", "承認済み", "提出", "提出用", "送付", "送付用"}

_VERSION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"第\s*(\d+(?:\.\d+)*)\s*[版稿]"), "num"),
    # 英字で始まる版の数字は、直後に英字が続けば版ではない（「v1ewer」）
    (re.compile(r"(?i)rev\.?\s*(\d+(?:\.\d+)*)(?![A-Za-z])"), "num"),
    (re.compile(r"(?i)rev\.?\s*([A-Z])(?![A-Za-z])"), "letter"),
    (re.compile(r"(?i)ver\.?\s*(\d+(?:\.\d+)*)(?![A-Za-z])"), "num"),
    (re.compile(r"(?i)v\.?(\d+(?:\.\d+)*)(?![A-Za-z])"), "num"),
    (re.compile(r"^(?:コピー\s*~\s*|(?i:copy)\s+of\s+)"), "copy"),
    (re.compile(r"\s*-\s*(?:コピー|(?i:copy))(?:\s*\((\d+)\))?$"), "copy"),
    (re.compile(r"(?i)(draft|final|latest|old|new|copy|fix|fixed)"), "word"),
    (re.compile(r"ドラフト|ファイナル"), "word"),
    (re.compile(r"\s*のコピー(?:\s*\((\d+)\))?$"), "copy"),
    (re.compile(r"\s*\((\d{1,3})\)$"), "dup"),
    # 回次（設計 4 章・旧 8.2 追補）：直後に漢字が続いてもよい。Vol.3・No.3（3 桁まで。4 桁以上の No は識別子）
    (re.compile(r"第\s*(\d+)\s*回"), "seq"),
    (re.compile(r"(?i)(?<![A-Za-z])(?:vol|no)\.?\s*(\d{1,3})(?![\d])"), "seq"),
    # 「#23」（回・号の番号。3 桁まで。第 12 回：「品質会議 第22回」と「品質会議#23」を同じ会議の回として見る）
    (re.compile(r"[#＃]\s*(\d{1,3})(?![\d])"), "seq"),
    # 括弧つきの改訂の印（「（12月更新）」「(R5改定)」）：括弧ごと除く
    (re.compile(r"[(\[【]\s*(?:(?:令和|平成|[RH])?\s*\d{1,4}\s*(?:年度?|月|/)?\s*(?:\d{1,2}\s*[月日]?)?\s*)?"
                r"(?:更新|改訂|改定|修正|訂正|差替え?|差し替え)(?:版)?\s*[)\]】]"), "ja"),
]


@dataclass
class Span:
    start: int
    end: int
    kind: str           # version / date / identifier
    text: str
    value: Any = None
    sub: str = ""       # 版：num / letter / final / word / copy / dup / seq / ja。日付：ymd / ym / y / md / m / mmdd
    assumed: bool = False


def _overlaps(spans: Iterable[Span], a: int, b: int) -> bool:
    return any(not (b <= s.start or a >= s.end) for s in spans)


def find_versions(s: str, taken: list[Span]) -> list[Span]:
    out: list[Span] = []
    for rx, sub in _VERSION_PATTERNS:
        for m in rx.finditer(s):
            a, b = m.start(), m.end()
            core_a = a + (len(m.group(0)) - len(m.group(0).lstrip()))
            if sub == "seq" and m.group(0).lstrip()[:1] in ("第", "#", "＃"):
                pass   # 「第N回」は形が明確なので、前後に漢字が続いてもよい（設計 4 章・旧 8.2 追補）
            elif sub == "ja" and s[a:a + 1] in "([【":
                pass   # 括弧つきの改訂の印は括弧が区切り
            elif sub not in ("copy", "dup") and not bounded(s, core_a, b):
                continue
            if _overlaps(taken, a, b) or _overlaps(out, a, b):
                continue
            val: Any
            if sub == "num":
                val = [int(x) for x in m.group(1).split(".")]
            elif sub in ("dup", "copy", "seq"):
                g = m.group(1) if m.lastindex else None
                val = int(g) if g else 1
            elif sub == "ja":
                val = m.group(0).strip()
            elif sub == "letter":
                val = m.group(1).upper()
            else:
                val = m.group(0).strip().lower()
            if sub == "final" or (sub == "word" and str(val) in ("final", "ファイナル")):
                sub, val = "final", 0
            out.append(Span(a, b, "version", m.group(0), val, sub))
    for m in _JA_COMPOUND.finditer(s):
        a, b = m.start(), m.end()
        if not bounded(s, a, b) or _overlaps(taken, a, b) or _overlaps(out, a, b):
            continue
        words = m.group(0)
        num = m.group(1)
        if any(w in words for w in _WORD_FINAL):
            sub, val = "final", (1 if any(w in words for w in _REVISE_WORDS) else 0)
        elif num:
            sub, val = "num", [int(num)]
        else:
            sub, val = "ja", words
        out.append(Span(a, b, "version", words, val, sub))
    # 「(2)」と「コピー」が両方あるときは「コピー」の番号を使う（proto.py と同じ）
    if any(v.sub == "copy" for v in out):
        out = [v for v in out if v.sub != "dup"]
    # 「最終_修正」：最終の後の修正（proto.py の ("final", 1)）
    if any(v.sub == "final" for v in out) and any(
            v.sub == "ja" and any(w in str(v.value) for w in _REVISE_WORDS) for v in out):
        for v in out:
            if v.sub == "final":
                v.value = 1
    out.sort(key=lambda v: v.start)
    return out


# ------------------------------------------------------------------ 日付の表記
ERA_BASE = {"R": 2018, "令和": 2018, "H": 1988, "平成": 1988, "S": 1925, "昭和": 1925}
_ERA = r"(令和|平成|昭和|(?<![A-Za-z])[RHS])"
_Y4 = r"((?:19|20)\d{2})"

_DATE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # 週の番号（W37、2024-W37）。点検・週報の回次
    (re.compile(r"(?<![A-Za-z0-9])(?:((?:19|20)\d{2})\s*[-_]?\s*)?[Ww](0?[1-9]|[1-4]\d|5[0-3])(?![\dA-Za-z])"), "week"),
    (re.compile(_ERA + r"\s*(元|\d{1,2})\s*[年.\-/]\s*(\d{1,2})\s*[月.\-/]\s*(\d{1,2})\s*日?(?!\d)"), "era_ymd"),
    (re.compile(r"(?<!\d)" + _Y4 + r"(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"), "ymd8"),
    (re.compile(r"(?<!\d)" + _Y4 + r"\s*[./\-年]\s*(\d{1,2})\s*[./\-月]\s*(\d{1,2})\s*日?(?!\d)"), "ymd"),
    (re.compile(_ERA + r"\s*(元|\d{1,2})\s*[年.]\s*(\d{1,2})\s*月?(?![\d.])"), "era_ym"),
    (re.compile(r"(令和|平成|昭和)\s*(元|\d{1,2})\s*年度?(?!\d)"), "era_y"),
    (re.compile(r"(?<![A-Za-z])([RH])\s*(\d{1,2})\s*年度(?!\d)"), "era_y"),
    # 年号だけ（設計 4 章・旧 8.2 追補）：「R5」「H30」（後ろに数字・小数点・英字が続かないもの）
    (re.compile(r"(?<![A-Za-z0-9])([RH])\s?(\d{1,2})(?![\d.A-Za-z])"), "era_y"),
    (re.compile(r"(?<!\d)" + _Y4 + r"\s*[年./\-]\s*(\d{1,2})\s*月?(?![\d.])"), "ym"),
    (re.compile(r"(?<!\d)" + _Y4 + r"(0[1-9]|1[0-2])(?!\d)"), "ym6"),
    (re.compile(r"(?<!\d)(\d{2})[./](\d{1,2})[./](\d{1,2})(?!\d)"), "yy"),
    # 6 桁の yymmdd（設計 4 章・旧 8.2 追補）：月日として成り立つもの。2 桁年は仮定
    (re.compile(r"(?<![\dA-Za-z])(\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"), "yy"),
    (re.compile(r"(?<![\dA-Za-z])(?:FY|fy)\s*((?:19|20)?\d{2})(?!\d)"), "fy"),
    (re.compile(r"(?<!\d)" + _Y4 + r"\s*年度?(?!\d)"), "y"),
    (re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日(?!\d)"), "md"),
    (re.compile(r"(?<!\d)(\d{1,2})\s*月(?:度|分)?(?!\d)"), "m"),   # 「8月度」「9月分」の度・分も日付の表記に含める
    (re.compile(r"(?<![\dA-Za-z])" + _Y4 + r"(?![\d])"), "y"),
    (re.compile(r"(?<![\dA-Za-z])(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"), "mmdd"),
]


def _era_year(era: str, y: str) -> int:
    return ERA_BASE[era] + (1 if y == "元" else int(y))


def _valid(m: int, d: int | None = None) -> bool:
    return 1 <= m <= 12 and (d is None or 1 <= d <= 31)


def find_dates(s: str, taken: list[Span]) -> list[Span]:
    out: list[Span] = []
    for rx, kind in _DATE_PATTERNS:
        for m in rx.finditer(s):
            a, b = m.start(), m.end()
            if _overlaps(taken, a, b) or _overlaps(out, a, b):
                continue
            g = m.groups()
            assumed = False
            try:
                if kind == "week":
                    w = int(g[1])
                    val, sub, assumed = (f"{int(g[0]):04d}-W{w:02d}" if g[0] else f"--W{w:02d}"), "week", not g[0]
                elif kind == "era_ymd":
                    y, mo, d = _era_year(g[0], g[1]), int(g[2]), int(g[3])
                    if not _valid(mo, d):
                        continue
                    val, sub = f"{y:04d}-{mo:02d}-{d:02d}", "ymd"
                elif kind in ("ymd8", "ymd"):
                    y, mo, d = int(g[0]), int(g[1]), int(g[2])
                    if not _valid(mo, d):
                        continue
                    val, sub = f"{y:04d}-{mo:02d}-{d:02d}", "ymd"
                elif kind == "era_ym":
                    y, mo = _era_year(g[0], g[1]), int(g[2])
                    if not _valid(mo):
                        continue
                    val, sub = f"{y:04d}-{mo:02d}", "ym"
                elif kind == "era_y":
                    val, sub = f"{_era_year(g[0], g[1]):04d}", "y"
                elif kind in ("ym", "ym6"):
                    y, mo = int(g[0]), int(g[1])
                    if not _valid(mo):
                        continue
                    val, sub = f"{y:04d}-{mo:02d}", "ym"
                elif kind == "yy":
                    y, mo, d = 2000 + int(g[0]), int(g[1]), int(g[2])
                    if not _valid(mo, d):
                        continue
                    val, sub, assumed = f"{y:04d}-{mo:02d}-{d:02d}", "ymd", True   # 2 桁年は 20xx と仮定
                elif kind == "fy":
                    yy = g[0]
                    y = int(yy) if len(yy) == 4 else 2000 + int(yy)
                    val, sub = f"{y:04d}", "y"
                elif kind == "y":
                    val, sub = f"{int(g[0]):04d}", "y"
                elif kind == "md":
                    mo, d = int(g[0]), int(g[1])
                    if not _valid(mo, d):
                        continue
                    val, sub, assumed = f"--{mo:02d}-{d:02d}", "md", True
                elif kind == "m":
                    mo = int(g[0])
                    if not _valid(mo):
                        continue
                    val, sub, assumed = f"--{mo:02d}", "m", True
                else:  # mmdd：区切られた 4 桁の月日（年は分からない）
                    if not bounded(s, a, b):
                        continue
                    mo, d = int(g[0]), int(g[1])
                    val, sub, assumed = f"--{mo:02d}-{d:02d}", "mmdd", True
            except (KeyError, ValueError):
                continue
            out.append(Span(a, b, "date", m.group(0), val, sub, assumed))
    return out


# ------------------------------------------------------------------ 汎用名
GENERIC_WORDS = {
    "data", "document", "documents", "doc", "file", "files", "book", "sheet", "image", "img", "scan", "download",
    "untitled", "noname", "memo", "test", "sample", "temp", "tmp", "export", "output", "report", "new", "copy",
    "新規", "無題", "名称未設定", "コピー", "資料", "ファイル", "新しいフォルダー", "新しいフォルダ", "文書", "メモ", "テスト",
    "新規microsoftword文書", "新規microsoftexcelワークシート", "新規microsoftpowerpointプレゼンテーション",
    "新規テキストドキュメント", "新規ドキュメント", "無題のドキュメント", "無題のスプレッドシート", "無題のプレゼンテーション",
    "名称未設定ファイル", "画像", "写真", "スキャン", "ダウンロード", "出力", "一時", "その他", "書類", "検索結果",
}


@dataclass(slots=True)
class NameInfo:
    original: str
    norm: str               # NFKC 等をかけた語幹（拡張子なし）
    key: str                # 名前キー
    display: str            # 版・日付を除いた表示用の名前
    generic: bool
    versions: list[Span] = field(default_factory=list)
    dates: list[Span] = field(default_factory=list)
    ids: list[Span] = field(default_factory=list)
    residual_key: str = ""   # 名前キーから識別子も除いたもの（固有語の比較用）
    tokens: list[str] = field(default_factory=list)   # residual の語（区切りと文字種の境界で分けたもの）


def split_ext(name: str, ext: str | None) -> str:
    """拡張子を除いた語幹。ext は台帳の files.ext（".docx" など、無ければ空）。"""
    if ext and name.lower().endswith(ext.lower()) and len(name) > len(ext):
        return name[: -len(ext)]
    return name


def remove_spans(s: str, spans: list[Span]) -> str:
    out: list[str] = []
    pos = 0
    for sp in sorted(spans, key=lambda x: x.start):
        out.append(s[pos:sp.start])
        out.append(" ")
        pos = sp.end
    out.append(s[pos:])
    return "".join(out)


_OPEN = "([【「『<"
_CLOSE = ")]】」』>"


def _tidy_display(s: str) -> str:
    s = re.sub(r"[\s_]+", " ", s)
    s = re.sub(r"([(\[【「『<])\s+", r"\1", s)
    s = re.sub(r"\s+([)\]】」』>])", r"\1", s)
    s = re.sub(r"\(\)|\[\]|【】|「」|『』|<>", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_~.・,、")
    # 全体を囲む括弧（【文書管理ルール】）は外す
    if len(s) >= 2 and s[0] in _OPEN and s[-1] == _CLOSE[_OPEN.index(s[0])] and s.count(s[0]) == 1:
        s = s[1:-1].strip()
    return s


def tokens_of(s: str) -> list[str]:
    """区切り記号と文字種（英字・数字・かな漢字）の境界で分けた語。かなと漢字は続けて 1 語にする。"""
    toks: list[str] = []
    cur = ""
    cur_cls = ""
    for ch in s:
        c = char_class(ch)
        if c == "sep":
            if cur:
                toks.append(cur)
            cur, cur_cls = "", ""
            continue
        grp = "ja" if c in ("hira", "kata", "kanji", "other_alnum") else c
        if cur and grp != cur_cls:
            toks.append(cur)
            cur = ""
        cur += ch
        cur_cls = grp
    if cur:
        toks.append(cur)
    return [t.lower() for t in toks]


def is_generic(key: str, had_dup_marker: bool, extra: Iterable[str] = ()) -> bool:
    """汎用名（設計 4 章・旧 8.2-5）：2 文字以下、数字だけ、汎用語だけ（後ろの数字は無視）、(n) 付きの短い英単語。"""
    words = GENERIC_WORDS | {text_key(w) for w in extra}
    if len(key) <= 2 or key.isdigit():
        return True
    if key in words:
        return True
    base = key.rstrip("0123456789")
    if base in words or (len(base) <= 2 and base != key):
        return True
    if had_dup_marker and re.fullmatch(r"[a-z]{1,12}\d*", key):
        return True
    return False


def parse_name(name: str, ext: str | None = None, extra_generic: Iterable[str] = (),
               id_rules: identifiers.IdRules | None = None) -> NameInfo:
    stem = split_ext(name, ext)
    s = nfkc(stem)
    ids = [Span(h.start, h.end, "identifier", h.display, h.key) for h in identifiers.find(s, id_rules)]
    versions = find_versions(s, ids)
    dates = find_dates(s, ids + versions)
    rest = remove_spans(s, versions + dates)
    key = text_key(rest)
    display = _tidy_display(rest)
    residual = text_key(remove_spans(s, versions + dates + ids))
    toks = tokens_of(remove_spans(s, versions + dates + ids))
    had_dup = any(v.sub in ("dup", "copy") for v in versions)
    generic = is_generic(key, had_dup, extra_generic)
    return NameInfo(original=name, norm=s, key=key, display=display or s.strip(), generic=generic,
                    versions=versions, dates=dates, ids=ids, residual_key=residual, tokens=toks)


def version_sort_key(versions: list[Span]) -> tuple:
    """群内の並び（設計 4.2・旧 8.4）：数値の版は数として比較、『最終』系は数値版の後、(n) と『コピー』は順序に使わない。"""
    nums = [tuple(v.value) for v in versions if v.sub == "num"]
    letters = [v.value for v in versions if v.sub == "letter"]
    finals = [v.value for v in versions if v.sub == "final"]
    seqs = [v.value for v in versions if v.sub == "seq"]
    return (min(seqs) if seqs else 0,
            1 if finals else 0,
            max(nums) if nums else (),
            max(letters) if letters else "",
            max(finals) if finals else -1)


def date_sort_key(dates: list[Span]) -> str:
    vals = sorted(str(d.value) for d in dates if d.value and not str(d.value).startswith("--"))
    if vals:
        return vals[-1]
    md = sorted(str(d.value) for d in dates if d.value)
    return md[-1] if md else ""
