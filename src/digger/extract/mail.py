"""メール：msg（olefile で MAPI のストリームを直接読む。extract-msg は使わない）と eml（標準の email）。"""
from __future__ import annotations

import email
import email.policy
import re
import struct
from datetime import datetime, timedelta, timezone

import olefile

from .common import Corrupted, TextBuilder

# MAPI のプロパティ ID
PR_SUBJECT = 0x0037
PR_BODY = 0x1000
PR_BODY_HTML = 0x1013
PR_SENDER_NAME = 0x0C1A
PR_SENDER_EMAIL = 0x0C1F
PR_SENDER_SMTP = 0x5D01
PR_DISPLAY_TO = 0x0E04
PR_CLIENT_SUBMIT_TIME = 0x0039
PR_MESSAGE_DELIVERY_TIME = 0x0E06
PR_INTERNET_CPID = 0x3FDE
PR_ATTACH_LONG_FILENAME = 0x3707
PR_ATTACH_FILENAME = 0x3704
PR_DISPLAY_NAME = 0x3001

PT_UNICODE = 0x001F
PT_STRING8 = 0x001E
PT_BINARY = 0x0102
PT_SYSTIME = 0x0040
PT_LONG = 0x0003


def _strip_tags(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", html)
    html = re.sub(r"<[^>]+>", " ", html)
    import html as _h
    return _h.unescape(html)


class _Msg:
    def __init__(self, ole: olefile.OleFileIO, prefix: list[str] | None = None, codepage: str = "cp932"):
        self.ole = ole
        self.prefix = prefix or []
        self.codepage = codepage

    def _stream(self, name: str) -> bytes | None:
        path = self.prefix + [name]
        if self.ole.exists("/".join(path)):
            try:
                return self.ole.openstream(path).read()
            except Exception:
                return None
        return None

    def string(self, prop: int) -> str:
        raw = self._stream(f"__substg1.0_{prop:04X}{PT_UNICODE:04X}")
        if raw is not None:
            return raw.decode("utf-16le", errors="replace").rstrip("\x00")
        raw = self._stream(f"__substg1.0_{prop:04X}{PT_STRING8:04X}")
        if raw is not None:
            return raw.decode(self.codepage, errors="replace").rstrip("\x00")
        return ""

    def binary(self, prop: int) -> bytes | None:
        return self._stream(f"__substg1.0_{prop:04X}{PT_BINARY:04X}")

    def fixed_props(self, header: int) -> dict[int, tuple[int, bytes]]:
        """__properties_version1.0 の固定長プロパティ：{prop_id: (型, 8 バイトの値)}"""
        raw = self._stream("__properties_version1.0")
        out: dict[int, tuple[int, bytes]] = {}
        if not raw:
            return out
        pos = header
        while pos + 16 <= len(raw):
            tag, _flags = struct.unpack_from("<II", raw, pos)
            value = raw[pos + 8:pos + 16]
            out[tag >> 16] = (tag & 0xFFFF, value)
            pos += 16
        return out


def _filetime(v: bytes) -> str | None:
    ft = struct.unpack("<Q", v)[0]
    if not ft:
        return None
    try:
        dt = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=ft // 10)
    except OverflowError:
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_msg(ole: olefile.OleFileIO) -> dict:
    root = _Msg(ole)
    props = root.fixed_props(32)  # 最上位のメッセージは見出しが 32 バイト
    cp = props.get(PR_INTERNET_CPID)
    if cp and cp[0] == PT_LONG:
        cpid = struct.unpack_from("<I", cp[1])[0]
        if cpid == 65001:
            root.codepage = "utf-8"
        elif cpid:
            try:
                "".encode(f"cp{cpid}")
                root.codepage = f"cp{cpid}"
            except LookupError:
                pass
    subject = root.string(PR_SUBJECT).strip()
    body = root.string(PR_BODY)
    body_kind = "plain"
    if not body.strip():
        html = root.binary(PR_BODY_HTML)
        if html:
            body = _strip_tags(html.decode(root.codepage, errors="replace"))
            body_kind = "html"
    sender = root.string(PR_SENDER_NAME).strip()
    sender_addr = (root.string(PR_SENDER_SMTP) or root.string(PR_SENDER_EMAIL)).strip()
    to = root.string(PR_DISPLAY_TO).strip()
    date = None
    for pid in (PR_CLIENT_SUBMIT_TIME, PR_MESSAGE_DELIVERY_TIME):
        v = props.get(pid)
        if v and v[0] == PT_SYSTIME:
            date = _filetime(v[1])
            if date:
                break
    attachments = []
    for entry in ole.listdir(streams=False, storages=True):
        if len(entry) == 1 and entry[0].lower().startswith("__attach_version1.0_"):
            a = _Msg(ole, [entry[0]], root.codepage)
            name = a.string(PR_ATTACH_LONG_FILENAME) or a.string(PR_ATTACH_FILENAME) or a.string(PR_DISPLAY_NAME)
            attachments.append(name.strip())
    if not subject and not body.strip() and not sender and not ole.exists("__properties_version1.0"):
        raise Corrupted("Outlook のメールの形式ではありません")
    tb = TextBuilder()
    tb.add_line("件名", subject)
    tb.add("本文", body.replace("\r\n", "\n").strip())
    meta = {"from": sender, "from_address": sender_addr, "to": to, "date": date,
            "attachments": attachments, "body_kind": body_kind if body.strip() else None}
    return tb.build("msg", title=subject, title_source="件名" if subject else "", meta=meta)


def extract_eml(path: str) -> dict:
    with open(path, "rb") as f:
        raw = f.read()
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception as exc:
        raise Corrupted("メールとして読めません") from exc
    if not msg.keys():
        raise Corrupted("メールの見出しがありません")
    subject = str(msg.get("subject", "") or "").strip()
    text = ""
    kind = None
    try:
        body = msg.get_body(preferencelist=("plain", "html"))
        if body is not None:
            text = body.get_content()
            kind = body.get_content_type()
            if kind == "text/html":
                text = _strip_tags(text)
    except Exception:
        # 文字コードの宣言が壊れている等。生のペイロードを置換読みする
        payload = msg.get_payload(decode=True) or b""
        text = payload.decode("utf-8", errors="replace") if isinstance(payload, bytes) else str(payload)
    atts = []
    try:
        atts = [a.get_filename() or "" for a in msg.iter_attachments()]
    except Exception:
        pass
    tb = TextBuilder()
    tb.add_line("件名", subject)
    tb.add("本文", (text or "").replace("\r\n", "\n").strip())
    meta = {"from": str(msg.get("from", "") or ""), "to": str(msg.get("to", "") or ""),
            "date": str(msg.get("date", "") or ""), "attachments": atts, "body_kind": kind}
    return tb.build("eml", title=subject, title_source="件名" if subject else "", meta=meta)
