"""PDF（pypdf）。先頭 20 ページ [仮]。文字がほぼ無く画像があれば image_only で empty。

日本語などの定義済み CMap（ISO 32000 の 9.7.5.2。/Encoding /90msp-RKSJ-H など）：pypdf 7.3 は一部（90ms-RKSJ-H/V、
UniJIS-UTF16 など）しか知らず、ほかは文字コードを UTF-16BE として読んで本文が化ける。pypdf には CMap 名と
文字コードの対応を足す公開の仕組みが無いので、pypdf の内部の対応表（`pypdf._cmap._predefined_cmap`）に、
無いものだけを足す（形が想定と違えば足さない。そのときは下の判定で信用できない印が付く）。
復号できない文字（知らない CMap、ToUnicode の無い Identity-H/V）が本文の 2 割を超えたら mojibake の印を付け、
本文の判定から外す。
"""
from __future__ import annotations

import codecs
from typing import Any

from .common import OPTIONS, Corrupted, TextBuilder, result

# 定義済み CMap → Python のコーデック（Adobe の CMap の一覧。-V は縦書きで、文字コードは -H と同じ）
_RKSJ = ("83pv-RKSJ-H", "90ms-RKSJ-H", "90ms-RKSJ-V", "90msp-RKSJ-H", "90msp-RKSJ-V", "90pv-RKSJ-H", "90pv-RKSJ-V",
         "Add-RKSJ-H", "Add-RKSJ-V", "Ext-RKSJ-H", "Ext-RKSJ-V", "RKSJ-H", "RKSJ-V")
_JIS_RAW = ("H", "V", "Add-H", "Add-V", "Ext-H", "Ext-V", "NWP-H", "NWP-V")   # JIS X 0208 の区点を 2 バイトで
JIS_RAW_CODEC = "x-digger-jis-x0208"
CMAP_CODECS: dict[str, str] = {
    **{f"/{n}": "cp932" for n in _RKSJ},
    "/EUC-H": "euc_jp", "/EUC-V": "euc_jp",
    **{f"/{n}": JIS_RAW_CODEC for n in _JIS_RAW},
    "/UniJIS-UTF8-H": "utf-8", "/UniJIS-UTF8-V": "utf-8",
    "/UniJIS-UTF32-H": "utf-32-be", "/UniJIS-UTF32-V": "utf-32-be",
    "/UniJIS2004-UTF16-H": "utf-16-be", "/UniJIS2004-UTF16-V": "utf-16-be",
    "/UniJIS2004-UTF8-H": "utf-8", "/UniJIS2004-UTF8-V": "utf-8",
    "/UniJIS2004-UTF32-H": "utf-32-be", "/UniJIS2004-UTF32-V": "utf-32-be",
    "/UniJISX0213-UTF32-H": "utf-32-be", "/UniJISX0213-UTF32-V": "utf-32-be",
    "/UniJISX02132004-UTF32-H": "utf-32-be", "/UniJISX02132004-UTF32-V": "utf-32-be",
    # 韓国語・繁体字（同じ仕組みで足りるもの）
    "/KSC-EUC-H": "euc_kr", "/KSC-EUC-V": "euc_kr", "/KSCpc-EUC-H": "euc_kr", "/KSCpc-EUC-V": "euc_kr",
    "/KSCms-UHC-H": "cp949", "/KSCms-UHC-V": "cp949", "/KSCms-UHC-HW-H": "cp949", "/KSCms-UHC-HW-V": "cp949",
    "/UniKS-UTF16-H": "utf-16-be", "/UniKS-UTF16-V": "utf-16-be",
    "/B5pc-H": "big5", "/B5pc-V": "big5", "/HKscs-B5-H": "big5hkscs", "/HKscs-B5-V": "big5hkscs",
}


def _jis_raw_decode(data: Any, errors: str = "strict") -> tuple[str, int]:
    """JIS X 0208 の区点（0x21〜0x7E の 2 バイト）を EUC-JP に直して読む（/H・/V の CMap）。"""
    b = bytes(data)
    out = bytearray()
    i = 0
    while i < len(b):
        if i + 1 < len(b) and 0x21 <= b[i] <= 0x7E and 0x21 <= b[i + 1] <= 0x7E:
            out += bytes((b[i] | 0x80, b[i + 1] | 0x80))
            i += 2
        else:
            out += b"?"
            i += 1
    return out.decode("euc_jp", "replace" if errors in ("strict", "surrogatepass") else errors), len(b)


def _jis_raw_encode(text: str, errors: str = "strict") -> tuple[bytes, int]:
    e = text.encode("euc_jp", errors)
    return bytes(c & 0x7F for c in e), len(text)


def _search(name: str) -> codecs.CodecInfo | None:
    if name.replace("_", "-") == JIS_RAW_CODEC:
        return codecs.CodecInfo(_jis_raw_encode, _jis_raw_decode, name=JIS_RAW_CODEC)
    return None


codecs.register(_search)


def _install_cmaps() -> bool:
    """pypdf の定義済み CMap の対応表に、無いものだけを足す。足せたら True。"""
    try:
        from pypdf import _cmap
    except Exception:
        return False
    table = getattr(_cmap, "_predefined_cmap", None)
    if not isinstance(table, dict):
        return False
    for k, v in CMAP_CODECS.items():
        table.setdefault(k, v)
    return True


CMAPS_INSTALLED = _install_cmaps()


def _font_decodable(font: Any) -> tuple[bool, str]:
    """(文字コードを Unicode に直せるか, 理由に使う名前)。単純なフォントは pypdf が読める（True）。"""
    try:
        if font is None or font.get("/Subtype") != "/Type0":
            return True, ""
        if "/ToUnicode" in font:
            return True, ""
        enc = font.get("/Encoding")
        name = str(enc) if enc is not None and not hasattr(enc, "keys") else "(埋め込みの CMap)"
    except Exception:
        return True, ""
    if name in ("/Identity-H", "/Identity-V") or name == "(埋め込みの CMap)":
        return False, name
    if "-UCS2-" in name or "-UTF16-" in name:
        return True, ""
    try:
        from pypdf import _cmap
        known = name in getattr(_cmap, "_predefined_cmap", {})
    except Exception:
        known = False
    return known, name   # pypdf の対応表に無い CMap は UTF-16BE として読まれる（化ける）


def _has_image(page: Any) -> bool:
    try:
        res = page.get("/Resources")
        if res is None:
            return False
        res = res.get_object()
        xo = res.get("/XObject")
        if xo is None:
            return False
        xo = xo.get_object()
        for _k, v in xo.items():
            o = v.get_object()
            if o.get("/Subtype") == "/Image":
                return True
            if o.get("/Subtype") == "/Form" and _has_image(o):
                return True
    except Exception:
        return False
    return False


def extract_pdf(path: str) -> dict:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    with open(path, "rb") as f:
        head = f.read(1024)
    if b"%PDF-" not in head:
        raise Corrupted("PDF の見出しがありません")
    try:
        reader = PdfReader(path, strict=False)
    except (PdfReadError, ValueError, KeyError, IndexError, TypeError, AssertionError) as exc:
        raise Corrupted("PDF の中の構造が壊れています") from exc
    meta: dict = {}
    if reader.is_encrypted:
        try:
            opened = bool(reader.decrypt(""))
        except Exception:
            opened = False
        if not opened:
            return result("encrypted", "pdf-pypdf")
        meta["owner_password_only"] = True  # 開くパスワードは無いが、権限の制限がある
    try:
        n_pages = len(reader.pages)
    except Exception as exc:
        raise Corrupted("PDF のページの部分が壊れています") from exc
    title = ""
    try:
        m = reader.metadata
        if m and m.title:
            title = str(m.title).strip()
    except Exception:
        pass
    max_pages = int(OPTIONS["pdf_max_pages"])
    tb = TextBuilder()
    font_ok: dict[int, tuple[bool, str]] = {}
    counts = [0, 0]            # 復号できる文字・できない文字
    bad_fonts: set[str] = set()
    images = False
    page_errors = 0
    for i in range(min(n_pages, max_pages)):
        try:
            page = reader.pages[i]
        except Exception:
            page_errors += 1
            continue
        def visit(text: str, _cm: Any, _tm: Any, font: Any, _size: Any) -> None:
            n = len("".join((text or "").split()))
            if not n:
                return
            key = id(font)
            if key not in font_ok:
                font_ok[key] = _font_decodable(font)
            ok, name = font_ok[key]
            counts[0 if ok else 1] += n
            if not ok:
                bad_fonts.add(name)
        try:
            t = page.extract_text(visitor_text=visit) or ""
        except Exception:
            page_errors += 1
            t = ""
        if not images and _has_image(page):
            images = True
        tb.add(f"p.{i + 1}", t.strip())
        if tb.full:
            tb.truncated = tb.truncated or i + 1 < n_pages
            break
    if n_pages > max_pages:
        meta["pages_read"] = max_pages
    meta.update({"pages": n_pages, "page_errors": page_errors, "has_images": images})
    warnings: list[str] = []
    if counts[1] and counts[1] > 0.2 * (counts[0] + counts[1]):
        warnings.append("mojibake")    # 文字コードを Unicode に直せないフォントの文字が多い：本文を信用しない
        meta["undecodable_fonts"] = sorted(bad_fonts)[:10]
    if page_errors and page_errors >= min(n_pages, max_pages) and n_pages:
        raise Corrupted("どのページも読めませんでした")
    chars = len("".join(tb.text.split()))
    if chars <= int(OPTIONS["pdf_image_only_max_chars"]) and images:
        return result("empty", "pdf-pypdf", "文字の情報が無い、画像だけの PDF です（画像から文字を読み取ることはしません）",
                      title=title, title_source="文書プロパティ" if title else "", text=tb.text,
                      segments=tb.segments, meta=meta, warnings=["image_only"])
    return tb.build("pdf-pypdf", title=title, title_source="文書プロパティ" if title else "", meta=meta,
                    warnings=warnings)
