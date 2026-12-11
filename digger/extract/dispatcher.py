"""形式の振り分け（設計 3.3）。拡張子ではなく中身（先頭の署名）を優先して判定する。

`extract_file(path, ext, size)` は例外を外へ出さず、必ず common.py の形の dict を返す（設計 3.3）。
"""
from __future__ import annotations

import hashlib
import os
from typing import Any

from .. import platform_fs
from . import quality
from .common import OPTIONS, Corrupted, Encrypted, LibraryMessages, Unsupported, configure, result

# 抽出の結果が変わる修正をしたら上げる（再走査で抽出し直す）。種類ごとに持つので、上げた種類だけ読み直す。
# 4：meta に先頭のバイト列のハッシュ（head_hashes）。2〜3：xlsx の日付書式のセルを日付で、壊れた OLE を corrupted、
#    AES の PDF を encrypted に（判定の担当）。
# PDF 5：日本語などの定義済み CMap（90msp-RKSJ-H、EUC-H など）を正しく復号し、復号できない文字が多いものに
#    mojibake の印（判定の担当）。
BASE_EXTRACTOR_VERSION = "4"
KIND_EXTRACTOR_VERSION = {"pdf": "5", "doc": "6", "xls": "6"}
EXTRACTOR_VERSION = "6"   # 今の抽出器全体の版（表示用。ファイルごとの比較は extractor_version(ext)）

CFB_SIGNATURE = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
ZIP_SIGNATURE = b"PK\x03\x04"

EXT_KIND: dict[str, str] = {}
for _k, _exts in {
    "docx": (".docx", ".docm", ".dotx", ".dotm"),
    "xlsx": (".xlsx", ".xlsm", ".xltx", ".xltm"),
    "pptx": (".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm"),
    "pdf": (".pdf",),
    "doc": (".doc", ".dot"),
    "ppt": (".ppt", ".pps", ".pot"),
    "xls": (".xls", ".xlt"),
    "rtf": (".rtf",),
    "msg": (".msg",),
    "eml": (".eml",),
    "text": (".txt", ".csv", ".tsv", ".md", ".log", ".json", ".xml", ".html", ".htm", ".ini"),
    "zip": (".zip",),
}.items():
    for _e in _exts:
        EXT_KIND[_e] = _k

OOXML_KINDS = {"docx", "xlsx", "pptx"}
METHOD_OF = {"docx": "ooxml-docx", "xlsx": "ooxml-xlsx", "pptx": "ooxml-pptx", "pdf": "pdf-pypdf",
             "doc": "ole-doc", "ppt": "ole-ppt", "xls": "xlrd", "rtf": "rtf", "msg": "msg", "eml": "eml",
             "text": "text", "zip": "zip-list"}


def extractor_version(ext: str) -> str:
    """そのファイルの種類の抽出器の版（台帳の extracts.extractor_version と比べる）。"""
    return KIND_EXTRACTOR_VERSION.get(kind_of(ext) or "", BASE_EXTRACTOR_VERSION)


def method_of(ext: str) -> str:
    return METHOD_OF.get(kind_of(ext) or "", "")


def kind_of(ext: str) -> str | None:
    return EXT_KIND.get((ext or "").lower())


def is_supported(ext: str) -> bool:
    return kind_of(ext) is not None


def _cfb(path: str, kind: str) -> dict:
    from . import mail, ole_legacy
    ole = ole_legacy.open_ole(path)
    try:
        if ole_legacy.is_encrypted_ooxml(ole):
            return result("encrypted", METHOD_OF.get(kind, "ole"))
        if ole.exists("WordDocument"):
            return ole_legacy.extract_doc(ole)
        if ole.exists("PowerPoint Document"):
            return ole_legacy.extract_ppt(ole)
        if ole.exists("Workbook") or ole.exists("Book"):
            return ole_legacy.extract_xls(path, ole)
        if ole.exists("__properties_version1.0") or any(
                e and e[0].startswith("__substg1.0_") for e in ole.listdir()):
            return mail.extract_msg(ole)
        if kind in OOXML_KINDS or kind in ("doc", "ppt", "xls", "msg"):
            raise Corrupted("ファイルの中に本文の部分がありません")
        raise Unsupported()
    finally:
        ole.close()


def _dispatch(path: str, ext: str) -> dict:
    kind = kind_of(ext)
    if kind is None:
        raise Unsupported()
    with platform_fs.open_readonly(path) as f:
        head = f.read(8)
    if head.startswith(CFB_SIGNATURE):
        return _cfb(path, kind)
    # Excel 2～4 などの単独 BIFF ストリームには OLE の外枠がない。
    if kind == "xls" and head[:2] in (b"\x09\x00", b"\x09\x02", b"\x09\x04", b"\x09\x08"):
        from . import ole_legacy
        return ole_legacy.extract_xls(path, None)
    if kind in OOXML_KINDS:
        if not head.startswith(b"PK"):
            raise Corrupted("Office の新しい形式（docx・xlsx・pptx）のファイルではありません")
        from . import ooxml
        return {"docx": ooxml.extract_docx, "xlsx": ooxml.extract_xlsx, "pptx": ooxml.extract_pptx}[kind](path, ext)
    if kind in ("doc", "rtf") and head.startswith(b"{\\rtf"):
        from . import ole_legacy
        return ole_legacy.extract_rtf(path)
    if kind in ("doc", "ppt", "xls", "msg"):
        if kind in ("doc", "xls") and head.lstrip(b"\xef\xbb\xbf\xff\xfe \r\n\t")[:1] == b"<":
            # Excel / Word が書き出した HTML・XML を拡張子だけ変えたもの
            from . import text
            res = text.extract_text_file(path, ".html")
            res["meta"]["note"] = "中身はウェブページの形式でした"
            return res
        if head.startswith(ZIP_SIGNATURE) and kind in ("doc", "xls"):
            from . import ooxml
            return (ooxml.extract_docx if kind == "doc" else ooxml.extract_xlsx)(path, ext)
        raise Corrupted("古い Office（97-2003）の形式ではありません")
    if kind == "rtf":
        raise Corrupted("RTF の見出しがありません")
    if kind == "pdf":
        from . import pdf
        return pdf.extract_pdf(path)
    if kind == "eml":
        from . import mail
        return mail.extract_eml(path)
    if kind == "text":
        from . import text
        return text.extract_text_file(path, ext)
    if kind == "zip":
        from . import text
        return text.extract_zip(path)
    raise Unsupported()


def too_large_result(ext: str) -> dict:
    mb = int(OPTIONS["max_extract_bytes"]) // (1024 * 1024)
    return quality.apply(result("too_large", method_of(ext), f"{mb}MB を超えるため読みませんでした"))


HEAD_HASH_SIZES = tuple(2 ** k for k in range(12, 19))   # 4KB〜256KB


# 読み取れなかった理由（設計 3.3 の状態と理由）の、人が読む言い方（画面の UNANALYZED_LABEL と揃える）
_OS_REASON_TEXT = {"access_denied": "アクセスが拒否されました", "sharing_violation": "ほかのアプリが使用中です",
                   "not_found_during_scan": "途中で見つからなくなりました", "timeout": "時間がかかりすぎました",
                   "corrupted": "ファイルが壊れています"}


def head_hashes(path: str) -> dict[str, str]:
    """先頭 n バイトの SHA-256（先頭の 16 桁）。n は 4KB〜256KB の 2 のべき乗で、ファイルがそれ以上の長さのものだけ。
    途中で切れた写し（短いほうの全体が長いほうの先頭と一致）を分析で見つけるため（設計 4.2。判定の担当が足した）。"""
    return file_hashes(path)[0]


def file_hashes(path: str) -> tuple[dict[str, str], dict[str, Any] | None]:
    """(先頭 n バイトの照合値, 全体の照合値 {"sha256", "size", "mtime_ns"} または None)。1 回の読みで両方を作る。
    全体の照合値は、読む前と後で大きさ・更新時刻が変わらなかったときだけ返す（整理の担当の要望：走査では大きさが
    重なるファイルにしか照合値が無いので、抽出で全体を読むときに残す）。"""
    heads: dict[str, str] = {}
    lp = platform_fs.long_path(path)
    try:
        st0 = os.stat(lp)
        h = hashlib.sha256()
        head = b""
        with platform_fs.open_readonly(lp) as f:
            while True:
                b = f.read(1024 * 1024)
                if not b:
                    break
                if len(head) < HEAD_HASH_SIZES[-1]:
                    head += b[:HEAD_HASH_SIZES[-1] - len(head)]
                h.update(b)
        st1 = os.stat(lp)
    except OSError:
        return heads, None
    for n in HEAD_HASH_SIZES:
        if len(head) < n:
            break
        heads[str(n)] = hashlib.sha256(head[:n]).hexdigest()[:16]
    if st0.st_size != st1.st_size or st0.st_mtime_ns != st1.st_mtime_ns:
        return heads, None
    return heads, {"sha256": h.hexdigest(), "size": st1.st_size, "mtime_ns": st1.st_mtime_ns}


def extract_file(path: str, ext: str, size: int | None = None, opts: dict | None = None) -> dict:
    """1 ファイルを抽出する。例外は出さない。opts は抽出の設定（common.EXTRACT_OPTION_KEYS）。"""
    with LibraryMessages() as lib:
        res = _extract_file(path, ext, size, opts)
    meta = res.get("meta")
    if not isinstance(meta, dict):
        meta = {}
        res["meta"] = meta
    if lib.counts:
        meta["lib_messages"] = lib.top()   # ライブラリの出した注意（種類 → 件数）。親が走査の終わりにログへ要約する
    if res.get("status") not in ("too_large", "unsupported"):
        hh, full = file_hashes(path)
        if hh:
            meta["head_hashes"] = hh
        if full:
            meta["file_sha256"] = full
    return res


def _extract_file(path: str, ext: str, size: int | None = None, opts: dict | None = None) -> dict:
    configure(opts)
    try:
        if size is None:
            size = os.path.getsize(path)
        if size > int(OPTIONS["max_extract_bytes"]):
            return too_large_result(ext)
        res = _dispatch(platform_fs.long_path(path), ext)
    except Unsupported:
        res = result("unsupported", "")
    except Encrypted:
        res = result("encrypted", method_of(ext))
    except Corrupted as exc:
        res = result("corrupted", method_of(ext), f"壊れているか形式が違います：{exc}" if str(exc) else None)
    except OSError as exc:
        if type(exc).__name__ == "OleFileError":
            # olefile の構造の不備（途中で切れたファイルなど）は IOError の子だが、読み取りの拒否ではない
            # （判定の担当が直した。以前は access_denied になっていた）
            res = result("corrupted", method_of(ext), "壊れているか形式が違います：ファイルの中の構造が壊れています")
            return quality.apply(res)
        code = platform_fs.reason_from_oserror(exc)
        code = platform_fs.reason_from_oserror(exc)
        res = result("error", method_of(ext), f"読み取れませんでした（{_OS_REASON_TEXT.get(code, 'ファイルを開けません')}）",
                     meta={"os_reason": code})
    except MemoryError:
        res = result("error", method_of(ext), "メモリが足りず読めませんでした")
    except RecursionError:
        res = result("corrupted", method_of(ext), "構造が深すぎて読めませんでした")
    except Exception as exc:  # 想定外。理由に型名を残す
        if type(exc).__name__ == "DependencyError":
            # AES で暗号化された PDF（開くパスワードは無くても、pypdf は cryptography が無いと復号できない）。
            # 依存は足さず、暗号化として未解析にする（判定の担当が直した）
            return quality.apply(result("encrypted", method_of(ext),
                                        "暗号化された PDF です（解除に要る部品を入れていないため読みません）"))
        res = result("error", method_of(ext), "読み取り中に予期しないエラーが起きました",
                     meta={"error": f"{type(exc).__name__}: {str(exc)[:200]}"})   # 型名と内容は開発者向けに meta に残す
    return quality.apply(res)
