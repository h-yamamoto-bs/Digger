"""判定の結果の形と、根拠の文の部品（設計 4 章・旧 8.1）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from .features import FileFeat


def release_memory() -> None:
    """ごみを集め、malloc が持ったままの空きページを OS に返す（macOS は malloc_zone_pressure_relief、Linux は malloc_trim）。
    放した後も確保の空きが最大メモリ（RSS）に残るのを減らす。使えない環境では何もしない。"""
    import gc
    gc.collect()
    try:
        import ctypes
        import sys
        if sys.platform == "darwin":
            f = ctypes.CDLL(None).malloc_zone_pressure_relief
            f.restype, f.argtypes = ctypes.c_size_t, [ctypes.c_void_p, ctypes.c_size_t]
            f(None, 0)
        elif sys.platform.startswith("linux"):
            ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass

STRENGTH_LABEL = {"certain": "確実", "strong": "強い", "medium": "中", "weak": "弱い"}
STRENGTH_ORDER = {"certain": 3, "strong": 2, "medium": 1, "weak": 0}
WARNING_LABEL = {"mojibake": "文字化けの疑い", "fragments_only": "断片しか読めない", "image_only": "文字の無い PDF",
                 "encoding_guess": "文字コードを推定"}


@dataclass
class Group:
    kind: str
    gkey: str
    members: list[int]                       # 並び順（series は版・日付順）
    reps: list[int]                          # 代表（最大 3 件）
    member_evidence: dict[int, dict[str, Any]]
    evidence: dict[str, Any]
    auto_name: str = ""
    extra: dict[str, Any] = field(default_factory=dict)   # 命名などに使う補足（台帳には書かない）
    status: str = "auto"                     # auto（まとまり）／candidate（候補。設計 4.1・旧 8.11）


CANDIDATE_PREFIX = "cand:"   # 候補の群の gkey の頭（まとまりの gkey と混ざらないように）


def pct(x: float | None) -> int:
    return int(round(100 * (x or 0.0)))


def ev(type_: str, strength: str, text: str, **extra: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"type": type_, "strength": strength, "strength_label": STRENGTH_LABEL[strength], "text": text}
    d.update(extra)
    return d


def warning_note(f: FileFeat) -> str:
    w = [WARNING_LABEL.get(x, x) for x in f.bad_warnings]
    return f"（読み取りの注意：{'、'.join(w)}）" if w else ""


def quote_list(items: Iterable[str], limit: int = 5) -> str:
    xs = list(items)[:limit]
    return "、".join(f"「{x}」" for x in xs)


def strongest(strengths: Iterable[str]) -> str:
    best = "weak"
    for s in strengths:
        if STRENGTH_ORDER.get(s, 0) > STRENGTH_ORDER[best]:
            best = s
    return best


def shallow_order(files: dict[int, FileFeat], ids: Iterable[int]) -> list[int]:
    """浅いパス順（同じ深さはパスの文字順）。"""
    return sorted(ids, key=lambda i: (files[i].depth, files[i].rel_path))
