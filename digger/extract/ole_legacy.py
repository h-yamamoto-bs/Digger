"""旧形式 Office（doc / ppt / xls）と RTF。

`_clean_ole_text` `_utf16_runs` `parse_doc_ole` `parse_ppt_ole` `ole_has_macro` `ole_title` `_rtf_text` は
prototype/file_inventory_app.py から解析の手順を保ったまま移植した。変えたのは次の点だけ：
- OLE ファイルを 1 回だけ開いて使い回す（関数は OleFileIO を受け取る）。
- 暗号化は ValueError ではなく Encrypted を投げる。断片抽出に落ちたかどうかを呼び出し側へ返す。
- RTF は striprtf を使わず（依存に無い）、グループの入れ子をたどって制御語と付帯情報を除く。
  `\\'xx` の連続を cp932（\\ansicpg があればそのコードページ）でまとめて復号する処理はそのまま。
"""
from __future__ import annotations

import re
import struct
from typing import Any

import olefile

from .common import OPTIONS, Corrupted, Encrypted, TextBuilder, library_log, result

JP_RUN_RE = re.compile(r"[\u3000-\u30ff\u4e00-\u9fff\uff00-\uffefA-Za-z0-9 、。，．・：；（）「」『』【】\-/%]{4,}")
CFB_SIGNATURE = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"


# ------------------------------------------------------------------ 移植部分
def _clean_ole_text(s: str) -> str:
    s = s.replace("\r", "\n").replace("\x07", "\t").replace("\x0b", "\n").replace("\x0c", "\n")
    # Word のフィールドコード（\x13 コード \x14 表示 \x15）からコード部を除去
    s = re.sub(r"\x13[^\x14\x15]*\x14?", "", s).replace("\x15", "")
    s = "".join(ch for ch in s if ch in "\n\t" or ord(ch) >= 0x20)
    s = re.sub(r"[ \t]+", " ", s)
    return re.sub(r"\n{2,}", "\n", s).strip()


def _utf16_runs(data: bytes) -> str:
    """バイナリから UTF-16LE の日本語・英数字の連続部分を拾う（最終手段）"""
    txt = data.decode("utf-16le", errors="ignore")
    return "\n".join(JP_RUN_RE.findall(txt))[:200000] if len(txt) else ""


class _Fragments(Exception):
    """構造をたどれず断片抽出に落ちた。args[0] に断片のテキスト。"""


def parse_doc_ole(ole: olefile.OleFileIO) -> str:
    """Word 97-2003 (.doc) の本文をピーステーブルから抽出。断片抽出に落ちたら _Fragments を投げる。"""
    wd = ole.openstream("WordDocument").read()
    flags = struct.unpack_from("<H", wd, 0x0A)[0]
    if flags & 0x0100:
        raise Encrypted("暗号化(パスワード付き)文書")
    # Word 6/95 の非複合文書は、本文が WordDocument 内に連続している。
    # fcMin/fcMac の外は書式情報なので、本文として復号しない。
    ident, version = struct.unpack_from("<HH", wd)
    if ident == 0xA5DC and version in (0x65, 0x68) and not flags & 0x0004:
        start, end = struct.unpack_from("<II", wd, 0x18)
        main_chars = struct.unpack_from("<I", wd, 0x34)[0]
        lang = struct.unpack_from("<H", wd, 6)[0] & 0x3FF
        enc = {0x11: "cp932", 0x09: "cp1252", 0x07: "cp1252", 0x0C: "cp1252"}.get(lang)
        if enc and 0x38 <= start <= end <= len(wd):
            return _clean_ole_text(wd[start:end].decode(enc)[:main_chars])
    table_name = "1Table" if flags & 0x0200 else "0Table"
    if not ole.exists(table_name):
        raise _Fragments(_utf16_runs(wd))
    table = ole.openstream(table_name).read()
    fc_clx, lcb_clx = struct.unpack_from("<II", wd, 0x01A2)
    clx = table[fc_clx:fc_clx + lcb_clx]
    pos = 0
    while pos < len(clx) and clx[pos] == 0x01:           # Prc を読み飛ばす
        cb = struct.unpack_from("<H", clx, pos + 1)[0]
        pos += 3 + cb
    if pos >= len(clx) or clx[pos] != 0x02:
        raise _Fragments(_utf16_runs(wd))
    lcb = struct.unpack_from("<I", clx, pos + 1)[0]
    plc = clx[pos + 5:pos + 5 + lcb]
    n = (lcb - 4) // 12
    cps = struct.unpack_from(f"<{n + 1}I", plc, 0)
    parts = []
    for i in range(n):
        pcd_off = (n + 1) * 4 + i * 8
        fc = struct.unpack_from("<I", plc, pcd_off + 2)[0]
        cnt = cps[i + 1] - cps[i]
        if fc & 0x40000000:
            start = (fc & 0x3FFFFFFF) // 2
            parts.append(wd[start:start + cnt].decode("cp1252", errors="ignore"))
        else:
            parts.append(wd[fc:fc + cnt * 2].decode("utf-16le", errors="ignore"))
    return _clean_ole_text("".join(parts))


def parse_ppt_ole(ole: olefile.OleFileIO) -> str:
    """PowerPoint 97-2003 (.ppt) のテキストレコードを抽出（マスター等の定型文は除外）"""
    data = ole.openstream("PowerPoint Document").read()
    parts, pos, n = [], 0, len(data)
    skip_until = -1                                           # マスター/配布資料の範囲は読み飛ばす
    while pos + 8 <= n:
        ver_inst, rtype, rlen = struct.unpack_from("<HHI", data, pos)
        if (ver_inst & 0x000F) == 0x000F:                     # コンテナ → 中へ
            if rtype in (0x03F8, 0x0FF0) and pos >= skip_until:   # MainMaster / Handout
                skip_until = pos + 8 + rlen
            pos += 8
            continue
        if pos >= skip_until:
            body = data[pos + 8:pos + 8 + rlen]
            if rtype == 0x0FA0:                               # TextCharsAtom (UTF-16)
                parts.append(body.decode("utf-16le", errors="ignore"))
            elif rtype == 0x0FA8:                             # TextBytesAtom
                parts.append(body.decode("latin-1", errors="ignore"))
        pos += 8 + rlen
    parts = [t for t in parts if t.strip() not in ("*", "")
             and not re.match(r"(Click to edit|マスター.*(書式|編集)|第\s*\d\s*レベル)", t.strip())]
    return _clean_ole_text("\n".join(parts))


def ole_has_macro(ole: olefile.OleFileIO) -> bool:
    try:
        names = ["/".join(e).lower() for e in ole.listdir()]
    except Exception:
        return False
    return any("vba" in n or "_vba_project" in n or "macros" in n for n in names)


def ole_title(ole: olefile.OleFileIO) -> str:
    try:
        meta = ole.get_metadata()
    except Exception:
        return ""
    t = meta.title
    if isinstance(t, bytes):
        for enc in ("cp932", "utf-8", "latin-1"):
            try:
                return t.decode(enc).strip("\x00 ").strip()
            except UnicodeDecodeError:
                continue
    return (t or "").strip() if isinstance(t, str) else ""


def _decode_hex_runs(raw: str, codepage: str) -> str:
    # \'xx の連続（Shift_JIS 2バイト文字）を先にまとめて復号
    def repl(m: re.Match[str]) -> str:
        bs = bytes(int(h, 16) for h in re.findall(r"\\'([0-9a-fA-F]{2})", m.group(0)))
        return bs.decode(codepage, errors="ignore")
    return re.sub(r"(?:\\'[0-9a-fA-F]{2})+", repl, raw)


# RTF の付帯情報（本文でないグループ）
_RTF_SKIP_DEST = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "header", "footer",
                  "headerl", "headerr", "headerf", "footerl", "footerr", "footerf", "listtable",
                  "listoverridetable", "rsidtbl", "generator", "themedata", "colorschememapping",
                  "datastore", "latentstyles", "xmlnstbl", "fldinst", "bkmkstart", "bkmkend",
                  "revtbl", "filetbl", "pgdsctbl", "mmathPr", "wgrffmtfilter"}
_RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\([^a-zA-Z])|([{}])|([^\\{}]+)", re.S)


def _rtf_text(raw_bytes: bytes) -> tuple[str, str]:
    """(本文, 題名)。グループの入れ子をたどり、付帯情報のグループ（\\* と _RTF_SKIP_DEST）を読み飛ばす。"""
    raw = raw_bytes.decode("latin-1", errors="ignore")
    m = re.search(r"\\ansicpg(\d+)", raw)
    codepage = "cp932"
    if m and m.group(1) not in ("0", "1252"):
        try:
            "".encode(f"cp{m.group(1)}")
            codepage = f"cp{m.group(1)}"
        except LookupError:
            pass
    raw = _decode_hex_runs(raw, codepage)
    body: list[str] = []
    title: list[str] = []
    stack: list[tuple[bool, int, bool]] = []
    skip, uc, in_title = False, 1, False      # 読み飛ばし中、\\uN の代替文字数、題名の中
    pending = 0                               # \\uN の後に読み飛ばす代替文字の残り
    group_start = False

    def emit(t: str) -> None:
        if not skip:
            (title if in_title else body).append(t)

    for mt in _RTF_TOKEN.finditer(raw):
        word, arg, sym, brace, text = mt.groups()
        first, group_start = group_start, False
        if brace == "{":
            stack.append((skip, uc, in_title))
            group_start = True
            pending = 0
            continue
        if brace == "}":
            if stack:
                skip, uc, in_title = stack.pop()
            pending = 0
            continue
        if word:
            pending = 0
            if first and word == "title":
                skip, in_title = False, True
            elif first and word in _RTF_SKIP_DEST:
                skip = True
            elif word == "uc" and arg:
                uc = int(arg)
            elif word == "u" and arg:
                emit(chr(int(arg) % 65536))
                pending = uc
            elif word in ("par", "line", "row", "sect", "page"):
                emit("\n")
            elif word in ("tab", "cell"):
                emit("\t")
            continue
        if sym:
            if sym == "*" and first:
                skip = True
            elif sym in "\\{}":
                emit(sym)
            elif sym == "~":
                emit(" ")
            elif sym in "\n\r":
                emit("\n")
            continue
        if text:
            if pending:
                cut = min(pending, len(text))
                text, pending = text[cut:], pending - cut
            emit(text.replace("\r", "").replace("\n", ""))
    out = re.sub(r"[ \t]+\n", "\n", "".join(body))
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out, "".join(title).strip()


# ------------------------------------------------------------------ 抽出器
def open_ole(path: str) -> olefile.OleFileIO:
    try:
        return olefile.OleFileIO(path)
    except OSError:
        raise
    except Exception as exc:  # olefile は壊れた構造で様々な例外を出す
        raise Corrupted("ファイルの中の構造が壊れています") from exc


def is_encrypted_ooxml(ole: olefile.OleFileIO) -> bool:
    return ole.exists("EncryptedPackage") or (ole.exists("EncryptionInfo") and not ole.exists("WordDocument"))


def extract_doc(ole: olefile.OleFileIO) -> dict:
    warnings: list[str] = []
    method = "ole-doc"
    try:
        text = parse_doc_ole(ole)
    except Encrypted:
        return result("encrypted", "ole-doc")
    except _Fragments as fr:
        text, method = fr.args[0], "fragments"
        warnings.append("fragments_only")
    except Exception:
        try:
            text = _utf16_runs(ole.openstream("WordDocument").read())
        except Exception:
            raise Corrupted("Word 文書の構造をたどれません")
        method = "fragments"
        warnings.append("fragments_only")
    title = ole_title(ole)
    tb = TextBuilder()
    tb.add("本文", text)
    return tb.build(method, title=title, title_source="文書プロパティ" if title else "",
                    meta={"macro": ole_has_macro(ole)}, warnings=warnings)


def extract_ppt(ole: olefile.OleFileIO) -> dict:
    if ole.exists("EncryptedSummary"):
        return result("encrypted", "ole-ppt")
    warnings: list[str] = []
    method = "ole-ppt"
    try:
        text = parse_ppt_ole(ole)
    except Exception:
        try:
            text = _utf16_runs(ole.openstream("PowerPoint Document").read())
        except Exception:
            raise Corrupted("PowerPoint 文書の構造をたどれません")
        method = "fragments"
        warnings.append("fragments_only")
    title, src = ole_title(ole), "文書プロパティ"
    if not title and text:
        title, src = text.splitlines()[0], "1枚目スライド"
    tb = TextBuilder()
    tb.add("本文", text)
    return tb.build(method, title=title, title_source=src if title else "",
                    meta={"macro": ole_has_macro(ole)}, warnings=warnings)


def _xls_value(cell: Any, datemode: int) -> str:
    import xlrd
    ct = cell.ctype
    v = cell.value
    if ct in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if ct == xlrd.XL_CELL_NUMBER:
        return str(int(v)) if float(v).is_integer() else repr(v)
    if ct == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate.xldate_as_datetime(v, datemode).isoformat(sep=" ")
        except Exception:
            return str(v)
    if ct == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if v else "FALSE"
    if ct == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(v, "#ERR")
    return str(v).strip()


def extract_xls(path: str, ole: olefile.OleFileIO | None) -> dict:
    import xlrd
    try:
        wb = xlrd.open_workbook(path, on_demand=True, logfile=library_log())
    except xlrd.XLRDError as exc:
        if "encrypt" in str(exc).lower():
            # 開くパスワードの無い「Excel の既定の鍵」で暗号化された xls もここに来る（xlrd は復号しない。
            # 依存は足さない）。利用者向けにはパスワード付きと区別できないので、両方の可能性を書く
            return result("encrypted", "xlrd", "暗号化された xls です（パスワード付き、または Excel の既定の鍵で"
                                               "暗号化されたもの。Excel では開けても、Digger は読みません）")
        raise Corrupted(f"Excel 97-2003 形式として読めません（{exc}）") from exc
    except (struct.error, IndexError, KeyError, ValueError, AssertionError, EOFError) as exc:
        raise Corrupted("Excel 97-2003 形式として読めません") from exc
    try:
        tb = TextBuilder()
        names, hidden = [], []
        for i in range(wb.nsheets):
            sh = wb.sheet_by_index(i)
            names.append(sh.name)
            if getattr(sh, "visibility", 0):
                hidden.append(sh.name)
            if tb.full:
                tb.truncated = True
                continue
            for r in range(min(sh.nrows, int(OPTIONS["xlsx_rows_per_sheet"]))):
                vals = [_xls_value(c, wb.datemode) for c in sh.row(r)]
                vals = [v for v in vals if v]
                if vals:
                    tb.add_line(sh.name, "\t".join(vals))
            wb.unload_sheet(i)
    finally:
        wb.release_resources()
    title = ole_title(ole) if ole else ""
    macro = ole_has_macro(ole) if ole else False
    return tb.build("xlrd", title=title, title_source="文書プロパティ" if title else "",
                    meta={"sheets": names, "hidden_sheets": hidden, "sheet_count": len(names), "macro": macro})


def extract_rtf(path: str) -> dict:
    with open(path, "rb") as f:
        raw = f.read()
    if not raw.lstrip().startswith(b"{\\rtf"):
        raise Corrupted("RTF の見出しがありません")
    text, title = _rtf_text(raw)
    tb = TextBuilder()
    tb.add("本文", text)
    return tb.build("rtf", title=title, title_source="文書プロパティ" if title else "")
