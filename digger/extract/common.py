"""抽出器の共通部品：戻り値（設計 3.3）と、出所つきで本文を積む TextBuilder。"""
from __future__ import annotations

import io
import logging
import re
import warnings
from typing import Any

from ..defaults import DEFAULTS

# 抽出の設定（defaults.py の値。調査の rules で上書きした値を `configure` で入れる）。
# ワーカーは 1 プロセス 1 スレッドで 1 件ずつ処理するので、処理の前に入れ替えてよい。
EXTRACT_OPTION_KEYS = ("text_limit_chars", "xlsx_rows_per_sheet", "pdf_max_pages", "pdf_image_only_max_chars",
                       "mojibake_ratio", "too_short_chars", "max_extract_bytes")
OPTIONS: dict[str, Any] = {k: DEFAULTS[k] for k in EXTRACT_OPTION_KEYS}


def configure(opts: dict[str, Any] | None) -> None:
    """抽出の設定を入れ替える（知らないキーは無視）。None なら既定値に戻す。"""
    OPTIONS.clear()
    OPTIONS.update({k: DEFAULTS[k] for k in EXTRACT_OPTION_KEYS})
    for k, v in (opts or {}).items():
        if k in OPTIONS:
            OPTIONS[k] = v


def options_from(settings: dict[str, Any]) -> dict[str, Any]:
    return {k: settings[k] for k in EXTRACT_OPTION_KEYS if k in settings}


# ------------------------------------------------------------------ ライブラリの出す注意
# pypdf などは logging や warnings、xlrd は logfile へ注意を書く。窓の実行時に端末へ流さず、抽出 1 件ごとに
# 「種類 → 件数」に数えて結果の meta.lib_messages に入れ、親が走査の終わりにログへ要約する（本文は書かない）。
LIBRARY_LOGGERS = ("pypdf", "olefile", "xlrd", "charset_normalizer", "PIL", "fontTools")
for _name in LIBRARY_LOGGERS:
    # 取り込み中でなくても端末へ出さない（logging の lastResort が標準エラーへ書くのを止める）
    logging.getLogger(_name).addHandler(logging.NullHandler())

_SAFE_ARG = re.compile(r"^(?:/[A-Za-z0-9_.+#-]{1,60}|-?\d{1,12}(?:\.\d+)?|[A-Za-z_][A-Za-z0-9_.-]{0,40})$")


def _safe_message(template: str, args: Any) -> str:
    """注意の文の型に、短い名前・数（CMap 名など）だけを入れる。本文や長い値は「…」にする。"""
    def safe(v: Any) -> Any:
        t = str(v)
        return t if _SAFE_ARG.match(t) else "…"
    try:
        if isinstance(args, dict):
            msg = template % {k: safe(v) for k, v in args.items()}
        elif args:
            msg = template % tuple(safe(v) for v in (args if isinstance(args, tuple) else (args,)))
        else:
            msg = template
    except Exception:
        msg = template
    msg = " ".join(str(msg).split())
    return msg[:200]


class LibraryMessages(logging.Handler):
    """抽出 1 件の間に、ライブラリの出す注意を数える（with で使う）。"""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.counts: dict[str, int] = {}
        self._saved: list[tuple[logging.Logger, bool, int]] = []
        self._warn: Any = None

    def note(self, source: str, msg: str) -> None:
        key = f"{source}: {msg}"
        self.counts[key] = self.counts.get(key, 0) + 1

    def emit(self, record: logging.LogRecord) -> None:
        top = record.name.split(".")[0]
        self.note(f"{top} {record.levelname}", _safe_message(str(record.msg), record.args))

    def write(self, text: str) -> int:      # xlrd の logfile として
        t = " ".join(str(text).split())
        if t:
            self.note("xlrd", re.sub(r"\d+", "N", t)[:200])
        return len(text)

    def flush(self) -> None:
        pass

    def __enter__(self) -> "LibraryMessages":
        global _CURRENT
        for name in LIBRARY_LOGGERS:
            lg = logging.getLogger(name)
            self._saved.append((lg, lg.propagate, lg.level))
            lg.addHandler(self)
            lg.propagate = False
            lg.setLevel(logging.WARNING)
        self._warn = warnings.catch_warnings(record=True)
        self._records = self._warn.__enter__()
        warnings.simplefilter("always")
        _CURRENT = self
        return self

    def __exit__(self, *exc: Any) -> None:
        global _CURRENT
        _CURRENT = None
        for w in self._records or []:
            mod = (getattr(w, "filename", "") or "").replace("\\", "/")
            src = next((n for n in LIBRARY_LOGGERS if f"/{n}/" in mod), "python")
            self.note(f"{src} {w.category.__name__}", _safe_message(str(w.message), None))
        self._warn.__exit__(*exc)
        for lg, prop, level in self._saved:
            lg.removeHandler(self)
            lg.propagate = prop
            lg.setLevel(level)
        self._saved.clear()

    def top(self, n: int = 10) -> dict[str, int]:
        return dict(sorted(self.counts.items(), key=lambda kv: -kv[1])[:n])


_CURRENT: LibraryMessages | None = None


def library_log() -> Any:
    """取り込み中の数え役（xlrd の logfile に渡す）。取り込み中でなければ捨てる先。"""
    return _CURRENT if _CURRENT is not None else io.StringIO()


STATUSES = ("ok", "empty", "unsupported", "encrypted", "corrupted", "too_large", "timeout", "error")

REASONS = {
    "empty": "読めましたが文字がありません",
    "unsupported": "対応していない形式です",
    "encrypted": "パスワードで保護されています",
    "corrupted": "ファイルが壊れているか、形式が拡張子と合いません",
    "too_large": "大きすぎるため読みませんでした",
    "timeout": "時間内に読み終わりませんでした",
    "error": "読み取り中に予期しないエラーが起きました",
}


def result(status: str, method: str = "", reason: str | None = None, *, title: str = "", title_source: str = "",
           text: str = "", segments: list | None = None, meta: dict | None = None,
           warnings: list | None = None, truncated: bool = False) -> dict[str, Any]:
    assert status in STATUSES, status
    return {
        "status": status,
        "reason": reason if reason is not None else ("" if status == "ok" else REASONS.get(status, "")),
        "method": method,
        "title": title or "",
        "title_source": title_source or "",
        "text": text or "",
        "segments": segments or [],
        "meta": meta or {},
        "warnings": list(warnings or []),
        "truncated": bool(truncated),
    }


class Unsupported(Exception):
    pass


class Encrypted(Exception):
    pass


class Corrupted(Exception):
    pass


class TextBuilder:
    """出所（loc）ごとに本文を積む。上限を超えたら切って truncated を立てる。"""

    def __init__(self, limit: int | None = None):
        self.limit = int(limit if limit is not None else OPTIONS["text_limit_chars"])
        self.parts: list[str] = []
        self.segments: list[dict] = []
        self.length = 0
        self.truncated = False

    @property
    def full(self) -> bool:
        return self.length >= self.limit

    def add(self, loc: str, text: str) -> None:
        """loc の本文を足す。直前と同じ loc なら同じセグメントを伸ばす。"""
        if not text:
            return
        if self.full:
            self.truncated = True
            return
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")
            self.length += 1
        room = self.limit - self.length
        if len(text) > room:
            text = text[:room]
            self.truncated = True
        start = self.length
        self.parts.append(text)
        self.length += len(text)
        if self.segments and self.segments[-1]["loc"] == loc and self.segments[-1]["end"] >= start - 1:
            self.segments[-1]["end"] = self.length
        else:
            self.segments.append({"loc": loc, "start": start, "end": self.length})

    def add_line(self, loc: str, line: str) -> None:
        self.add(loc, line + "\n" if line else "")

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def build(self, method: str, **kw: Any) -> dict:
        txt = self.text
        status = "ok" if txt.strip() else "empty"
        return result(status, method, text=txt, segments=self.segments, truncated=self.truncated, **kw)
