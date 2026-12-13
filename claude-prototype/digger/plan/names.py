"""フォルダ名・ファイル名の安全化（設計 6.3）。

- 禁止文字 `\\ / : * ? " < > |` と制御文字は `_`。
- 末尾の空白とピリオドを除く。
- 予約名（CON PRN AUX NUL COM1〜9 LPT1〜9）は、拡張子を除いた部分が予約名なら `_` を付ける
  （Windows では `CON.txt` も予約名として扱われるため）。
- フォルダ名は `folder_name_max_chars` で切る。ファイル名は拡張子を残して `file_name_max_chars` で切る。
- 同じ親の下で名前が重なったら ` (2)` ` (3)` … を付ける。重なりは大文字小文字を区別せずに見る（Windows に合わせる）。
"""
from __future__ import annotations

import re
import unicodedata

_FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
# Windows は上付き数字の COM¹ なども予約名として扱う
_RESERVED |= {f"COM{c}" for c in "¹²³"} | {f"LPT{c}" for c in "¹²³"}

# Digger が整理先の直下に作る名前（フォルダ名がこれと重ならないようにする）
RESERVED_DEST_NAMES = ("_重複の写し",)


def _clean(s: str) -> str:
    s = unicodedata.normalize("NFC", s or "")
    s = _FORBIDDEN.sub("_", s)
    return s.rstrip(" .")


def _reserved(stem: str) -> bool:
    return stem.strip().upper() in _RESERVED


def _fix_reserved(s: str) -> str:
    """最初のピリオドより前が予約名なら、そこに `_` を付ける（`CON.tar.gz` → `CON_.tar.gz`）。"""
    head, sep, rest = s.partition(".")
    return head + "_" + sep + rest if _reserved(head) else s


def safe_folder_name(name: str, max_chars: int = 60) -> str:
    s = _clean(name)
    if len(s) > max_chars:
        s = s[:max_chars].rstrip(" .")
    if not s or s in (".", ".."):
        s = "_"
    return _fix_reserved(s)


def split_ext(name: str) -> tuple[str, str]:
    """`a.b.txt` → (`a.b`, `.txt`)。先頭のピリオドだけのもの（`.DS_Store`）は拡張子なし。"""
    i = name.rfind(".")
    if i <= 0:
        return name, ""
    return name[:i], name[i:]


def safe_file_name(name: str, max_chars: int = 200) -> str:
    s = _clean(name)
    stem, ext = split_ext(s)
    if len(ext) > 20:          # 拡張子らしくない長い末尾は本体として扱う
        stem, ext = s, ""
    if len(stem) + len(ext) > max_chars:
        stem = stem[:max(1, max_chars - len(ext))].rstrip(" .")
    if not stem:
        stem = "_"
    return _fix_reserved(stem + ext)


def numbered(name: str, n: int, is_file: bool) -> str:
    """`name` に ` (n)` を付ける。ファイルは拡張子の前に付ける。"""
    if is_file:
        stem, ext = split_ext(name)
        return f"{stem} ({n}){ext}"
    return f"{name} ({n})"


def dedupe(names: list[str], is_file: bool, taken: set[str] | None = None) -> list[str]:
    """同じ親の下の名前の並びから、重なりに ` (2)` … を付けた並びを返す（順序が先のものが元の名前を使う）。
    `taken` は既に使われている名前（大文字小文字を区別しない比較用に casefold 済みのもの）。"""
    used = set(taken or ())
    out: list[str] = []
    # 同名が大量に集まったとき、既に試した連番を毎回先頭から探し直さない。
    last: dict[str, int] = {}
    for nm in names:
        cand = nm
        n = last.get(nm, 1)
        while cand.casefold() in used:
            n += 1
            cand = numbered(nm, n, is_file)
        last[nm] = n
        used.add(cand.casefold())
        out.append(cand)
    return out
