"""テキスト系（txt/csv/tsv/md/log/json/xml/html/ini）と zip の格納名一覧。

文字コードは utf-8（BOM 含む）→ cp932 → euc_jp → utf-16 の順に厳密に試す（設計 3.3）。
例外として、BOM が UTF-16 のもの、または NUL が多く UTF-16 らしいものは utf-16 を先に試す
（utf-8 は NUL を含んでも通ってしまうため）。全部だめなら charset-normalizer（あれば）、
それも無ければ cp932 の置換読み＋警告 mojibake。
"""
from __future__ import annotations

import codecs
import re
import zipfile

from .common import Corrupted, Encrypted, TextBuilder

TEXT_READ_BYTES = 256 * 1024  # 本文の上限 20,000 文字に足りる量だけ読む

ENCODINGS = ("utf-8-sig", "cp932", "euc_jp", "utf-16")


def _strict_decode(raw: bytes, enc: str, final: bool) -> str | None:
    try:
        dec = codecs.getincrementaldecoder(enc)(errors="strict")
        return dec.decode(raw, final=final)
    except (UnicodeDecodeError, LookupError):
        return None


def decode_bytes(raw: bytes, final: bool = True) -> tuple[str, str, list[str]]:
    """(文字列, 使った文字コード, 警告)"""
    order = list(ENCODINGS)
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        order = ["utf-16"] + [e for e in order if e != "utf-16"]
    elif len(raw) >= 4 and raw[:2000].count(b"\x00") > len(raw[:2000]) // 4:
        order = ["utf-16"] + [e for e in order if e != "utf-16"]
    for enc in order:
        if enc == "utf-16" and len(raw) % 2 and final:
            continue
        s = _strict_decode(raw, enc, final)
        if s is not None:
            if enc == "utf-16" and "\x00" in s:
                continue
            return s, enc, []
    try:
        from charset_normalizer import from_bytes  # 任意
        best = from_bytes(raw).best()
        if best is not None:
            return str(best), best.encoding, ["encoding_guess"]
    except ImportError:
        pass
    return raw.decode("cp932", errors="replace"), "cp932-replace", ["mojibake"]


def _strip_markup(s: str) -> str:
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>|</h\d>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    import html
    return html.unescape(s)


def extract_text_file(path: str, ext: str) -> dict:
    with open(path, "rb") as f:
        raw = f.read(TEXT_READ_BYTES + 1)
    more = len(raw) > TEXT_READ_BYTES
    raw = raw[:TEXT_READ_BYTES]
    text, enc, warnings = decode_bytes(raw, final=not more)
    if ext in (".html", ".htm"):
        text = _strip_markup(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    tb = TextBuilder()
    tb.add("本文", text)
    if more:
        tb.truncated = True
    title = ""
    if ext in (".html", ".htm"):
        m = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw.decode(enc.replace("-replace", ""), errors="ignore")
                      if enc != "cp932-replace" else "")
        if m:
            title = re.sub(r"\s+", " ", m.group(1)).strip()
    return tb.build("text", title=title, title_source="HTML の title" if title else "",
                    meta={"encoding": enc}, warnings=warnings)


def extract_zip(path: str) -> dict:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise Corrupted("圧縮ファイルとして開けません") from exc
    try:
        names = []
        encrypted = False
        for info in z.infolist():
            n = info.filename
            if not (info.flag_bits & 0x800):          # UTF-8 フラグ無し → cp932 で復号
                try:
                    n = n.encode("cp437").decode("cp932")
                except Exception:
                    pass
            if info.flag_bits & 0x1:
                encrypted = True
            names.append(n)
    finally:
        z.close()
    tb = TextBuilder()
    tb.add("格納ファイル名", "\n".join(names))
    meta = {"entries": len(names), "encrypted_entries": encrypted}
    return tb.build("zip-list", meta=meta)


__all__ = ["extract_text_file", "extract_zip", "decode_bytes", "Encrypted"]
