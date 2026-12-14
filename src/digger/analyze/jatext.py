"""日本語の語の切り出し（タグ・話題・文書の種類・相手先の材料）。

SudachiPy（Apache-2.0、辞書 sudachidict_core も Apache-2.0）があれば形態素解析で名詞のまとまりを取る。
無い環境では、文字種の境界で切る規則だけの方法に縮退する（同じ形の結果を返す）。

返すのは「名詞のまとまり」（連続した名詞・接尾辞・接頭辞のならび）を語に分けたもの。
  例：「防火設備定期点検結果報告」→ [防火, 設備, 定期, 点検, 結果, 報告]
語の連なり（複合語の候補）は、呼んだ側が n-gram で作る。
"""
from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

_lock = threading.Lock()
_tok: Any = None
_tried = False


@dataclass(frozen=True, slots=True)
class Tok:
    surface: str
    pos: str          # 名詞 / 固有名詞 / 接尾 / 接頭 / 数 / 記号 / 他
    sub: str = ""     # 固有名詞の下位（人名・地名・組織名）など
    oov: bool = False  # 辞書に無い語（文字化けや型番の切れ端に多い）


_dict: Any = None   # 語の分け方に使う辞書（読みの引き当て readings でも同じものを使う。2 つ目を読み込むと 10 万件で +250MB）


def _sudachi() -> Any:
    global _tok, _tried, _dict
    if _tried:
        return _tok
    with _lock:
        if _tried:
            return _tok
        _tried = True
        try:
            from sudachipy import Dictionary  # type: ignore[import-not-found,import-untyped,unused-ignore]
            d = Dictionary(dict="core")
            _tok = d.create() if not hasattr(d, "tokenizer") else d.tokenizer()
            _dict = d
        except Exception:
            _tok = None
    return _tok


def backend() -> str:
    return "sudachi" if _sudachi() is not None else "rules"


_CJK_RUN = re.compile(r"[一-鿿㐀-䶿々〆ヶ]+|[ァ-ヺー]+|[ぁ-ゖ]+|[A-Za-z][A-Za-z0-9&+.'-]*|[0-9]+|.", re.S)


def _rules_tokens(text: str) -> list[Tok]:
    out: list[Tok] = []
    for m in _CJK_RUN.finditer(text):
        s = m.group(0)
        c = s[0]
        if c.isspace():
            out.append(Tok(s, "記号"))
        elif "一" <= c <= "鿿" or c in "々〆ヶ" or "㐀" <= c <= "䶿":
            out.append(Tok(s, "名詞"))
        elif "ァ" <= c <= "ヺ" or c == "ー":
            out.append(Tok(s, "名詞"))
        elif c.isascii() and c.isalpha():
            out.append(Tok(s, "名詞"))
        elif c.isdigit():
            out.append(Tok(s, "数"))
        elif "ぁ" <= c <= "ゖ":
            out.append(Tok(s, "他"))
        else:
            out.append(Tok(s, "記号"))
    return out


def _map_pos(p: tuple[str, ...]) -> tuple[str, str]:
    top = p[0]
    if top == "名詞":
        if p[1] == "固有名詞":
            return "固有名詞", p[2] if p[2] != "一般" else ""
        if p[1] == "数詞":
            return "数", ""
        return "名詞", p[2] if p[2] != "*" else ""
    if top == "接尾辞" and p[1] == "名詞的":
        return "接尾", ""
    if top == "接頭辞":
        return "接頭", ""
    if top in ("補助記号", "空白"):
        return "記号", ""
    if top == "形状詞":
        return "形状", ""
    return "他", ""


CACHE_MAX_CHARS = 200      # 覚えておくのは名前・題名ほどの短い文字列だけ（本文の頭は覚えない。メモリの上限）
CACHE_ENTRIES = 20_000     # 短い文字列 2 万件：およそ 40MB 以内（第 14 回に 5 万件から減らした。10 万件の最大メモリ）


def tokens(text: str) -> tuple[Tok, ...]:
    """文字列を語に分ける（NFKC をかけてから）。短い文字列だけ結果を覚える。"""
    if len(text or "") <= CACHE_MAX_CHARS:
        return _tokens_cached(text or "")
    return _tokens(text)


def tokens_once(text: str) -> tuple[Tok, ...]:
    """tokens と同じだが結果を覚えない（一度しか分けない本文の頭・終わり。覚えると 10 万件で 5 万件分の語の並びが残る）。"""
    return _tokens(text or "")


@lru_cache(maxsize=CACHE_ENTRIES)
def _tokens_cached(text: str) -> tuple[Tok, ...]:
    return _tokens(text)


def clear_cache() -> None:
    """覚えた結果を捨てる（大きいデータで、語の分け方を使い終わった後にメモリを放す）。"""
    _tokens_cached.cache_clear()
    split_short.cache_clear()


def _tokens(text: str) -> tuple[Tok, ...]:
    s = unicodedata.normalize("NFKC", text or "")
    if not s:
        return ()
    tk = _sudachi()
    if tk is None:
        return tuple(_rules_tokens(s))
    out: list[Tok] = []
    try:
        from sudachipy import SplitMode  # type: ignore[import-not-found,import-untyped,unused-ignore]
        # 長すぎる入力は Sudachi が受け付けないので分けて渡す
        for i in range(0, len(s), 4000):
            for m in tk.tokenize(s[i:i + 4000], SplitMode.C):
                pos, sub = _map_pos(m.part_of_speech())
                out.append(Tok(m.surface(), pos, sub, bool(m.is_oov())))
    except Exception:
        return tuple(_rules_tokens(s))
    return tuple(out)


def _kata(s: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in s)


@lru_cache(maxsize=4096)
def readings(word: str) -> tuple[frozenset[str], bool]:
    """語の読み（カタカナ）の候補と、地名として辞書にあるか。辞書の全ての見出し（「北上」→ホクジョウ・キタカミ）を見る。
    相手先の名前の読み合わせ（partyalias）だけに使う。辞書の無い環境では、かなの語だけ読みを返す。"""
    s = unicodedata.normalize("NFKC", word or "")
    out: set[str] = set()
    place = False
    if s and all("ぁ" <= c <= "ゖ" or "ァ" <= c <= "ヺ" or c == "ー" for c in s):
        out.add(_kata(s))
    tk = _sudachi()
    if tk is not None and s:
        try:
            d = _dict if _dict is not None else getattr(tk, "_digger_dict", None)
            if d is None:
                from sudachipy import Dictionary  # type: ignore[import-not-found,import-untyped,unused-ignore]
                d = Dictionary(dict="core")
                try:
                    tk._digger_dict = d
                except Exception:
                    pass
            for m in d.lookup(s):
                r = m.reading_form()
                if r:
                    out.add(r)
                if m.part_of_speech()[2] == "地名":
                    place = True
        except Exception:
            pass
    return frozenset(out), place


@lru_cache(maxsize=20_000)
def split_short(word: str) -> tuple[str, ...]:
    """語を辞書の短い単位（Sudachi の A 単位）に分ける（「仕入価格」→ 仕入・価格）。辞書の無い環境では分けない。"""
    tk = _sudachi()
    if tk is None or not word:
        return (word,)
    try:
        from sudachipy import SplitMode  # type: ignore[import-not-found,import-untyped,unused-ignore]
        return tuple(m.surface() for m in tk.tokenize(word, SplitMode.A)) or (word,)
    except Exception:
        return (word,)


_NOUNISH = {"名詞", "固有名詞", "接尾", "形状"}


_ASCII_WORD = re.compile(r"^[A-Za-z][A-Za-z0-9]*$")


def noun_runs(text: str) -> list[list[Tok]]:
    """名詞のまとまり（接頭辞は直後が名詞のときだけ付ける。数はまとまりを切る）。"""
    runs: list[list[Tok]] = []
    cur: list[Tok] = []
    pending_prefix: Tok | None = None
    toks = tokens(text)
    skip = -1
    for i, t in enumerate(toks):
        if i == skip:
            continue
        # 英字の語どうしをつなぐ「-」は 1 語にする（「ZAICO-LINK」「Wi-Fi」）
        if t.surface in ("-", "‐") and cur and _ASCII_WORD.match(cur[-1].surface) and i + 1 < len(toks) \
                and _ASCII_WORD.match(toks[i + 1].surface) and toks[i + 1].pos in _NOUNISH:
            cur[-1] = Tok(cur[-1].surface + "-" + toks[i + 1].surface, cur[-1].pos, cur[-1].sub)
            skip = i + 1
            continue
        if t.pos in _NOUNISH and not (t.pos == "接尾" and not cur):
            if pending_prefix is not None and not cur:
                cur.append(pending_prefix)
            pending_prefix = None
            cur.append(t)
            continue
        if t.pos == "接頭":
            if cur:
                runs.append(cur)
                cur = []
            pending_prefix = t
            continue
        pending_prefix = None
        if cur:
            runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs
