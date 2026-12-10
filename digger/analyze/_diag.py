"""診断の入力（測定の道具だけが入れる。製品では使わない）。

利用者が答えたとみなす値を、質問を通さずに分析へ渡す（review/progress_ask.md の M・E の測定）。製品のモジュール
（ask.py・affinity.py）は診断の値を持たず、分析の 1 回ごとに `active()` を 1 度だけ読み、呼び出しの引数で渡す。

使い方（測定の道具）：

    from digger.analyze import _diag
    _diag.ACTIVE = _diag.Diag(given_names=("総務", "人事/採用"))
    ... 分析 ...
    _diag.ACTIVE = None

- given_names：最上位（「最上位」か「最上位/2 段目」）の名前の一式を教えたとみなす（ask の分類の名前の答えに足す）。
- case_names・case_rule：案件型の最上位の名前。前の分析で読み取った件（project）と相手先（party）を持つ資料をそこへ
  （case_rule＝"project" なら件だけ）。
- level_by_contain・contain_share：印の付いた名前の段を、種の資料の包含で決める（contain_share 以上が別の名前の種に
  含まれれば、その子）。
- given_moves：元のパス → 最上位の名前、または [最上位, 主題]（束の行き先を教わったとみなす）。出どころは given_src。
- given_cases：元のパス → [件の鍵, 件の名前]（同じ件と答えたとみなす。project の印 u:鍵、出どころ user、点 0.9）。
- assign_all：辞書で決まらない資料も、与えた最上位の種の重心の近い方へ。
- scheme_assign・scheme_assign_max：骨組みの案（scheme の質問）にファイルの割り当てを付ける（件数の上限まで）。
- link_trace：渡したリストに、置き場をまたぐ件の結び付きの候補と手がかりを足す（affinity.link_cases の trace）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Diag:
    given_names: tuple[str, ...] = ()
    case_names: tuple[str, ...] = ()
    case_rule: str = "project+party"
    level_by_contain: bool = False
    contain_share: float = 0.7
    given_moves: dict[str, Any] = field(default_factory=dict)
    given_src: str = "user"
    given_cases: dict[str, Any] = field(default_factory=dict)
    assign_all: bool = False
    scheme_assign: bool = False
    scheme_assign_max: int = 5000
    link_trace: list[tuple[Any, ...]] | None = None

    def __post_init__(self) -> None:
        self.given_names = tuple(self.given_names)
        self.case_names = tuple(self.case_names)
        self.given_moves = {rel: _move_dest(rel, v) for rel, v in dict(self.given_moves).items()}
        self.given_cases = {rel: _case_of(rel, v) for rel, v in dict(self.given_cases).items()}


ACTIVE: Diag | None = None
_EMPTY = Diag()


def active() -> Diag:
    """今の診断の入力（無ければ空）。分析の 1 回の初めに 1 度だけ読む。"""
    return ACTIVE if ACTIVE is not None else _EMPTY


def _move_dest(rel: str, v: Any) -> tuple[str, str | None]:
    """given_moves の値：最上位の名前（str）か [最上位, 主題]。ほかの形は受け付けない（短い配列で添字の例外にしない）。"""
    if isinstance(v, str) and v:
        return (v, None)
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, str) and x for x in v):
        return (v[0], v[1])
    raise ValueError(f"given_moves[{rel!r}] は最上位の名前か [最上位, 主題] で指定してください：{v!r}")


def _case_of(rel: str, v: Any) -> tuple[str, str]:
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, str) and x for x in v):
        return (v[0], v[1])
    raise ValueError(f"given_cases[{rel!r}] は [件の鍵, 件の名前] で指定してください：{v!r}")


def case_files(d: Diag, conn: Any) -> set[int]:
    """case_names のときだけ：前の分析の件（project）と相手先（party）を持つ資料（case_rule＝project なら件だけ）。"""
    if not d.case_names:
        return set()
    has: dict[int, set[str]] = {}
    for fid, fc in conn.execute("SELECT file_id, facet FROM file_facets WHERE facet IN ('project', 'party')"):
        has.setdefault(fid, set()).add(fc)
    return {f for f, x in has.items() if "project" in x and ("party" in x or d.case_rule == "project")}


def apply_moves(d: Diag, files: dict[int, Any], res: Any, same_name: Callable[[str, str], bool],
                key_of: Callable[[str], str], conf: float) -> None:
    """given_moves：その資料を教わった最上位（と主題）へ置く。"""
    if not d.given_moves:
        return
    by_rel = {x.rel_path: f for f, x in files.items()}
    for rel, (nm, sub) in d.given_moves.items():
        f = by_rel.get(rel)
        if f is None or f not in res.top:
            continue
        k = next((k for k, v in res.top_name.items() if same_name(nm, v)), None) or key_of(nm)
        res.top_name.setdefault(k, nm)
        res.top[f], res.top_conf[f], res.top_src[f] = k, conf, d.given_src
        if sub:
            res.sub[f], res.sub_conf[f], res.sub_src[f] = sub, conf, d.given_src


def case_marks(d: Diag, files: dict[int, Any], make: Callable[[str, str], Any]) -> dict[int, list[Any]]:
    """given_cases：資料 → 足す project の印（make(件の鍵, 件の名前) で作る）。"""
    out: dict[int, list[Any]] = {}
    if d.given_cases:
        by_rel = {x.rel_path: f for f, x in files.items()}
        for rel, (key, label) in d.given_cases.items():
            if rel in by_rel:
                out.setdefault(by_rel[rel], []).append(make(key, label))
    return out


def contain_parents(cats: list[str], seeds: dict[str, set[int]], share: float) -> dict[str, str]:
    """level_by_contain：種の資料の share 以上が、より大きい別の名前の種に含まれる名前は、その子。"""
    parent: dict[str, str] = {}
    for a in cats:
        ov = [(len(seeds[a] & seeds[b]), b) for b in cats if b != a and len(seeds[b]) > len(seeds[a]) and b not in parent]
        k, b = max(ov, default=(0, ""))
        if len(seeds[a]) >= 2 and k >= share * len(seeds[a]):
            parent[a] = b
    return parent
