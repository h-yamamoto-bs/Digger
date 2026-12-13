"""黙って崩れる抽出の検出（設計 3.3）。抽出器が付けた警告に、本文から分かる警告を足す。"""
from __future__ import annotations

import re

from .common import OPTIONS

# 設計 3.3 の警告。encoding_guess は追加（charset-normalizer で推定したとき）。
WARNING_CODES = ("mojibake", "fragments_only", "formula_no_cache", "image_only", "truncated", "too_short",
                 "encoding_guess")


def _bad_char_ratio(text: str) -> float:
    if not text:
        return 0.0
    bad = 0
    for ch in text:
        if ch == "�":
            bad += 1
        else:
            o = ord(ch)
            # 制御文字と私用領域（cp932 が 0xFD〜0xFF などを私用領域へ写すため、誤った文字コードの印になる）
            if (o < 0x20 and ch not in "\n\t\r") or 0x7F <= o < 0xA0 or 0xE000 <= o <= 0xF8FF:
                bad += 1
    return bad / len(text)


# 判定の担当が足したもの：置換文字が無くても、日本語の文書として不自然な並びが多い本文は文字化けとみる（判定の担当が足した）。
# - UTF-8 を cp932 で読んだ形：漢字と半角カナが交互に並ぶ（「縺ｮ縺ｯ」）。
# - cp932 / UTF-8 を latin-1 で読んだ形：Latin-1 補助の文字（Ã â ¢ など）が隣り合って並ぶ（「ã‚¢」）。
_KANJI_HWKANA = re.compile(r"[\u4e00-\u9fff][\uff61-\uff9f](?=[\u4e00-\u9fff])")
_LATIN1_PAIR = re.compile(r"[\u00a0-\u00ff\u0152-\u0192\u02c6-\u02dc\u2018-\u203a\u20ac\u2122]"
                          r"[\u0080-\u00ff\u0152-\u0192\u02c6-\u02dc\u2018-\u203a\u20ac\u2122]")


def _garbled_ratio(text: str) -> float:
    """不自然な並びの文字の割合（空白を除いた文字数に対して）。"""
    sample = text[:200_000]
    n = sum(1 for ch in sample if not ch.isspace())
    if n < 40:
        return 0.0
    bad = 2 * len(_KANJI_HWKANA.findall(sample)) + 2 * len(_LATIN1_PAIR.findall(sample))
    return bad / n


def apply(res: dict) -> dict:
    warnings = list(res.get("warnings") or [])
    text = res.get("text") or ""
    if text and (_bad_char_ratio(text) > float(OPTIONS["mojibake_ratio"])
                 or _garbled_ratio(text) > float(OPTIONS.get("mojibake_garbled_ratio", 0.15))):
        warnings.append("mojibake")
    if res.get("truncated"):
        warnings.append("truncated")
    if res.get("status") == "ok" and len(text.strip()) < int(OPTIONS["too_short_chars"]):
        warnings.append("too_short")
    res["warnings"] = list(dict.fromkeys(warnings))  # 重複を除き、順は保つ
    return res
