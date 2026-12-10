"""OOXML（docx / xlsx / pptx）を zipfile と XML パーサで直接読む（設計 3.3）。

名前空間は無視して要素の局所名で読む（Transitional と Strict の両方を同じ処理で読むため）。
"""
from __future__ import annotations

import datetime as _dt
import posixpath
import re
import zipfile
import xml.etree.ElementTree as ET
from typing import IO
from xml.etree.ElementTree import Element

from .common import OPTIONS, Corrupted, Encrypted, TextBuilder


def local(tag: object) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _attr(el: Element, name: str) -> str | None:
    """名前空間つきの属性も局所名で探す。"""
    v = el.get(name)
    if v is not None:
        return v
    for k, val in el.attrib.items():
        if local(k) == name:
            return val
    return None


def _children(el: Element, name: str) -> list[Element]:
    return [c for c in el if local(c.tag) == name]


def _child(el: Element | None, name: str) -> Element | None:
    if el is None:
        return None
    for c in el:
        if local(c.tag) == name:
            return c
    return None


class Package:
    def __init__(self, path: str):
        try:
            self.z = zipfile.ZipFile(path)
        except zipfile.BadZipFile as exc:
            raise Corrupted("Office の新しい形式（docx・xlsx・pptx）として開けません") from exc
        except OSError:
            raise
        self.names = set(self.z.namelist())
        if any(i.flag_bits & 0x1 for i in self.z.infolist()):
            raise Encrypted()

    def close(self) -> None:
        self.z.close()

    def read(self, name: str) -> bytes:
        try:
            return self.z.read(name)
        except KeyError as exc:
            raise Corrupted("ファイルの中に必要な部品がありません") from exc
        except (zipfile.BadZipFile, EOFError, ValueError) as exc:
            raise Corrupted("ファイルの中の部品が壊れています") from exc
        except NotImplementedError as exc:
            raise Corrupted("ファイルの中の部品の圧縮のしかたに対応していません") from exc

    def xml(self, name: str) -> Element:
        try:
            return ET.fromstring(self.read(name))
        except ET.ParseError as exc:
            raise Corrupted("ファイルの中の部品が壊れています") from exc

    def open(self, name: str) -> IO[bytes]:
        try:
            return self.z.open(name)
        except KeyError as exc:
            raise Corrupted("ファイルの中に必要な部品がありません") from exc

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """part の関係：{rId: (種類の末尾, 部品名)}"""
        d, base = posixpath.split(part)
        rel_name = posixpath.join(d, "_rels", base + ".rels")
        out: dict[str, tuple[str, str]] = {}
        if rel_name not in self.names:
            return out
        for r in self.xml(rel_name):
            if local(r.tag) != "Relationship":
                continue
            if (r.get("TargetMode") or "").lower() == "external":
                continue
            target = r.get("Target") or ""
            if target.startswith("/"):
                full = target.lstrip("/")
            else:
                full = posixpath.normpath(posixpath.join(d, target))
            out[r.get("Id") or ""] = ((r.get("Type") or "").rsplit("/", 1)[-1], full)
        return out

    def main_part(self, default: str) -> str:
        for _rid, (typ, target) in self.rels("").items():
            if typ == "officeDocument" and target in self.names:
                return target
        if default in self.names:
            return default
        raise Corrupted("本文の部分が見つかりません")

    def core_title(self) -> str:
        if "docProps/core.xml" not in self.names:
            return ""
        try:
            root = self.xml("docProps/core.xml")
        except Corrupted:
            return ""
        for el in root:
            if local(el.tag) == "title":
                return (el.text or "").strip()
        return ""

    def has_macro(self) -> bool:
        return any(n.lower().endswith("vbaproject.bin") for n in self.names)


# ---------------------------------------------------------------- docx
def _w_par_text(p: Element) -> str:
    out = []
    for el in p.iter():
        name = local(el.tag)
        if name == "t":
            out.append(el.text or "")
        elif name == "tab":
            out.append("\t")
        elif name in ("br", "cr"):
            out.append("\n")
    return "".join(out)


def _style_names(pkg: Package, main: str) -> dict[str, tuple[str, bool]]:
    """styleId → (名前, 見出し階層を持つか)"""
    styles = None
    for _rid, (typ, target) in pkg.rels(main).items():
        if typ == "styles":
            styles = target
    if not styles or styles not in pkg.names:
        return {}
    out = {}
    try:
        root = pkg.xml(styles)
    except Corrupted:
        return {}
    for st in root:
        if local(st.tag) != "style":
            continue
        sid = _attr(st, "styleId") or ""
        name_el = _child(st, "name")
        name = (_attr(name_el, "val") or "") if name_el is not None else ""
        ppr = _child(st, "pPr")
        outline = ppr is not None and _child(ppr, "outlineLvl") is not None
        out[sid] = (name, outline)
    return out


def extract_docx(path: str, ext: str) -> dict:
    pkg = Package(path)
    try:
        main = pkg.main_part("word/document.xml")
        root = pkg.xml(main)
        styles = _style_names(pkg, main)
        body = _child(root, "body")
        if body is None:
            raise Corrupted("本文の部分がありません")
        tb = TextBuilder()
        headings: list[str] = []
        tables_info: list[dict] = []
        n_par = n_tbl = 0
        found = {"title": "", "heading": ""}

        def is_heading(p: Element) -> tuple[bool, bool]:
            ppr = _child(p, "pPr")
            if ppr is None:
                return False, False
            if _child(ppr, "outlineLvl") is not None:
                return True, False
            ps = _child(ppr, "pStyle")
            sid = (_attr(ps, "val") or "") if ps is not None else ""
            if not sid:
                return False, False
            name, outline = styles.get(sid, (sid, False))
            low = name.lower()
            is_title = low in ("title", "表題") or sid.lower() == "title"
            return (is_title or outline or low.startswith("heading") or low.startswith("見出し")), is_title

        def walk(container: Element) -> None:
            nonlocal n_par, n_tbl
            for el in container:
                name = local(el.tag)
                if name == "p":
                    n_par += 1
                    t = _w_par_text(el).strip()
                    if not t:
                        continue
                    h, is_title = is_heading(el)
                    if h:
                        if len(headings) < 100:
                            headings.append(t)
                        if is_title and not found["title"]:
                            found["title"] = t
                        if not found["heading"]:
                            found["heading"] = t
                    tb.add_line("本文", t)
                elif name == "tbl":
                    n_tbl += 1
                    rows = []
                    for tr in el.iter():
                        if local(tr.tag) != "tr":
                            continue
                        cells = []
                        for tc in tr:
                            if local(tc.tag) != "tc":
                                continue
                            cells.append(" ".join(_w_par_text(p).strip() for p in tc.iter()
                                                  if local(p.tag) == "p").strip())
                        rows.append(cells)
                    if len(tables_info) < 20 and rows:
                        tables_info.append({"header": rows[0][:30],
                                            "first_col": [r[0] for r in rows[:50] if r]})
                    loc = f"表{n_tbl}"
                    for cells in rows:
                        line = "\t".join(cells).strip()
                        if line:
                            tb.add_line(loc, line)
                elif name in ("sdt", "sdtContent", "customXml", "smartTag"):
                    walk(el)

        walk(body)
        title, src = pkg.core_title(), "文書プロパティ"
        if not title and (found["title"] or found["heading"]):
            title, src = found["title"] or found["heading"], "見出しスタイル"
        meta = {"paragraphs": n_par, "tables": n_tbl, "headings": headings, "tables_info": tables_info,
                "macro": ext == ".docm" or pkg.has_macro()}
        return tb.build("ooxml-docx", title=title, title_source=src if title else "", meta=meta)
    finally:
        pkg.close()


# ---------------------------------------------------------------- xlsx
def _rich_text(el: Element) -> str:
    """si / is 要素の文字列。ふりがな（rPh）は除く。"""
    out = []
    for c in el:
        name = local(c.tag)
        if name == "t":
            out.append(c.text or "")
        elif name == "r":
            for t in c:
                if local(t.tag) == "t":
                    out.append(t.text or "")
    return "".join(out)


def _shared_strings(pkg: Package, part: str | None) -> list[str]:
    if not part or part not in pkg.names:
        return []
    out = []
    try:
        with pkg.open(part) as f:
            for _ev, el in ET.iterparse(f, events=("end",)):
                if local(el.tag) == "si":
                    out.append(_rich_text(el))
                    el.clear()
    except ET.ParseError as exc:
        raise Corrupted("表の文字の部分が壊れています") from exc
    return out


# 日付の組み込み書式（ECMA-376 の 14〜17・22 と、日本語版の 27〜36・50〜58）。時刻だけの書式は含めない
_DATE_BUILTIN = set(range(14, 18)) | {22} | set(range(27, 37)) | set(range(50, 59))
_FMT_QUOTED = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]')


def _date_styles(pkg: Package, rels: dict[str, tuple[str, str]]) -> set[int]:
    """日付の表示形式を持つセル書式（cellXfs の位置）の集合。無ければ空。"""
    part = next((t for _r, (typ, t) in rels.items() if typ == "styles"), None)
    if not part or part not in pkg.names:
        return set()
    try:
        root = pkg.xml(part)
    except Exception:
        return set()
    custom: set[int] = set()
    fmts = _child(root, "numFmts")
    for nf in _children(fmts, "numFmt") if fmts is not None else []:
        code = _FMT_QUOTED.sub("", (nf.get("formatCode") or "")).lower()
        if "y" in code or "d" in code or "ge" in code:   # 年・日・和暦（ggge）。指数の E は除く
            try:
                custom.add(int(nf.get("numFmtId") or -1))
            except ValueError:
                pass
    out: set[int] = set()
    xfs = _child(root, "cellXfs")
    for i, xf in enumerate(_children(xfs, "xf") if xfs is not None else []):
        try:
            fid = int(xf.get("numFmtId") or 0)
        except ValueError:
            continue
        if fid in _DATE_BUILTIN or fid in custom:
            out.add(i)
    return out


def _serial_to_date(v: str, date1904: bool) -> str | None:
    try:
        x = float(v)
    except ValueError:
        return None
    if not 1 <= x < 2958466:
        return None
    base = _dt.datetime(1904, 1, 1) if date1904 else _dt.datetime(1899, 12, 30)
    d = base + _dt.timedelta(days=x)
    return d.date().isoformat() if d.time() == _dt.time(0) else d.isoformat(sep=" ", timespec="minutes")


def _sheet_rows(pkg: Package, part: str, sst: list[str], max_rows: int, date_styles: frozenset[int] = frozenset(),
                date1904: bool = False) -> tuple[list[list[str]], int]:
    """(行の値のリスト, 数式の保存値が無いセル数) を返す。日付の書式の数値セルは日付（YYYY-MM-DD）にする。"""
    rows: list[list[str]] = []
    no_cache = 0
    try:
        with pkg.open(part) as f:
            cur: list[str] = []
            for ev, el in ET.iterparse(f, events=("end",)):
                name = local(el.tag)
                if name == "c":
                    t = el.get("t")
                    v = f_el = is_el = None
                    for c in el:
                        cn = local(c.tag)
                        if cn == "v":
                            v = c.text
                        elif cn == "f":
                            f_el = c
                        elif cn == "is":
                            is_el = c
                    if f_el is not None and (v is None or v == "") and t != "inlineStr":
                        no_cache += 1
                    val = ""
                    if t == "s" and v is not None:
                        try:
                            val = sst[int(v)]
                        except (ValueError, IndexError):
                            val = ""
                    elif t == "inlineStr" and is_el is not None:
                        val = _rich_text(is_el)
                    elif t == "b" and v is not None:
                        val = "TRUE" if v.strip() == "1" else "FALSE"
                    elif v is not None:
                        val = v
                        if t in (None, "n") and date_styles:
                            try:
                                st = int(el.get("s") or 0)
                            except ValueError:
                                st = 0
                            if st in date_styles:
                                val = _serial_to_date(v, date1904) or v
                    val = val.strip()
                    if val:
                        cur.append(val)
                    el.clear()
                elif name == "row":
                    rows.append(cur)
                    cur = []
                    el.clear()
                    if len(rows) >= max_rows:
                        break
    except ET.ParseError as exc:
        raise Corrupted("シートの部分が壊れています") from exc
    return rows, no_cache


def extract_xlsx(path: str, ext: str) -> dict:
    pkg = Package(path)
    try:
        main = pkg.main_part("xl/workbook.xml")
        wb = pkg.xml(main)
        rels = pkg.rels(main)
        sst_part = next((t for _r, (typ, t) in rels.items() if typ == "sharedStrings"), None)
        sst = _shared_strings(pkg, sst_part)
        date_styles = frozenset(_date_styles(pkg, rels))
        pr = _child(wb, "workbookPr")
        date1904 = pr is not None and (pr.get("date1904") or "").lower() in ("1", "true")
        sheets_el = _child(wb, "sheets")
        sheets = []
        if sheets_el is not None:
            for s in sheets_el:
                if local(s.tag) != "sheet":
                    continue
                rid = _attr(s, "id")
                target = rels.get(rid or "", ("", ""))[1]
                sheets.append((s.get("name") or "", (s.get("state") or "visible"), target))
        tb = TextBuilder()
        no_cache_total = 0
        for name, _state, target in sheets:
            if not target or target not in pkg.names:
                continue  # グラフシート等
            if tb.full:
                tb.truncated = True
                break
            rows, no_cache = _sheet_rows(pkg, target, sst, int(OPTIONS["xlsx_rows_per_sheet"]), date_styles,
                                         date1904)
            no_cache_total += no_cache
            for cells in rows:
                if cells:
                    tb.add_line(name, "\t".join(cells))
        title = pkg.core_title()
        warnings = ["formula_no_cache"] if no_cache_total else []
        meta = {"sheets": [s[0] for s in sheets],
                "hidden_sheets": [s[0] for s in sheets if s[1] in ("hidden", "veryHidden")],
                "sheet_count": len(sheets), "formula_no_cache": no_cache_total,
                "macro": ext in (".xlsm", ".xltm") or pkg.has_macro()}
        return tb.build("ooxml-xlsx", title=title, title_source="文書プロパティ" if title else "",
                        meta=meta, warnings=warnings)
    finally:
        pkg.close()


# ---------------------------------------------------------------- pptx
def _ph_type(sp: Element) -> str | None:
    for el in sp.iter():
        if local(el.tag) == "ph":
            return el.get("type") or "body"
    return None


def _a_paragraphs(el: Element) -> list[str]:
    out = []
    for p in el.iter():
        if local(p.tag) != "p":
            continue
        txt = "".join((t.text or "") if local(t.tag) == "t" else ("\n" if local(t.tag) == "br" else "")
                      for t in p.iter() if local(t.tag) in ("t", "br")).strip()
        if txt:
            out.append(txt)
    return out


def _slide_texts(root: Element, skip_ph: tuple[str, ...] = ("sldNum", "sldImg", "dt", "ftr", "hdr")
                 ) -> tuple[list[str], str]:
    """(段落の一覧, 題)"""
    lines: list[str] = []
    title = ""
    tree = _child(_child(root, "cSld") if _child(root, "cSld") is not None else root, "spTree")
    if tree is None:
        return _a_paragraphs(root), ""

    def walk(container: Element) -> None:
        nonlocal title
        for sp in container:
            name = local(sp.tag)
            if name == "grpSp":
                walk(sp)
                continue
            if name not in ("sp", "graphicFrame", "cxnSp"):
                continue
            ph = _ph_type(sp) if name == "sp" else None
            if ph in skip_ph:
                continue
            paras = []
            for c in sp:
                if local(c.tag) in ("txBody", "graphic"):
                    paras.extend(_a_paragraphs(c))
            if ph in ("title", "ctrTitle") and paras and not title:
                title = " ".join(paras)
            lines.extend(paras)

    walk(tree)
    return lines, title


def extract_pptx(path: str, ext: str) -> dict:
    pkg = Package(path)
    try:
        main = pkg.main_part("ppt/presentation.xml")
        pres = pkg.xml(main)
        rels = pkg.rels(main)
        order = []
        lst = _child(pres, "sldIdLst")
        if lst is not None:
            for s in lst:
                t = rels.get(_attr(s, "id") or "", ("", ""))[1]
                if t:
                    order.append(t)
        if not order:  # 一覧が無ければ部品名の順
            order = sorted((n for n in pkg.names if n.startswith("ppt/slides/slide") and n.endswith(".xml")),
                           key=lambda n: int("".join(ch for ch in n if ch.isdigit()) or 0))
        tb = TextBuilder()
        slide_titles: list[str] = []
        hidden: list[int] = []
        notes_count = 0
        for i, part in enumerate(order, 1):
            if part not in pkg.names:
                continue
            if tb.full:
                tb.truncated = True
                break
            root = pkg.xml(part)
            if root.get("show") == "0":
                hidden.append(i)
            lines, stitle = _slide_texts(root)
            slide_titles.append(stitle)
            for ln in lines:
                tb.add_line(f"スライド {i}", ln)
            for _rid, (typ, target) in pkg.rels(part).items():
                if typ == "notesSlide" and target in pkg.names:
                    nlines, _ = _slide_texts(pkg.xml(target), skip_ph=("sldNum", "sldImg", "dt", "ftr", "hdr"))
                    if nlines:
                        notes_count += 1
                    for ln in nlines:
                        tb.add_line(f"ノート {i}", ln)
        title, src = pkg.core_title(), "文書プロパティ"
        if not title:
            first = next((t for t in slide_titles if t), "")
            if slide_titles and slide_titles[0]:
                title, src = slide_titles[0], "1枚目スライド"
            elif first:
                title, src = first, "スライドの題"
        meta = {"slides": len(order), "slide_titles": slide_titles, "hidden_slides": hidden,
                "notes": notes_count, "macro": ext == ".pptm" or pkg.has_macro()}
        return tb.build("ooxml-pptx", title=title, title_source=src if title else "", meta=meta)
    finally:
        pkg.close()
