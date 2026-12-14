"""整理案の形と自動提案（設計 6.1 の終わり。今の既定は組み立て方）。台帳から作った Universe と、階層ごとの軸の並び、修正ルールから、
提案フォルダ（ノード）と各ファイルの配置を決める。ディスクには何も書かない。

修正ルール（`plan_rules`）の当て方：
- `move_file`   {file_key, target:[[axis,value],...]}  その軸の値を target の値に固定する（軸を変えても効く）
- `merge_values`{parent:[[axis,value],...], axis, value, into}  親が parent のとき value を into に寄せる
- `collapse_value`{parent, axis, value}  親が parent のとき value のフォルダを作らず「その他」にまとめる
- `rename_node` {axis, value, name}  その値のフォルダ名を変える（どの親の下でも）
- `force_split` / `note` / `exclude` は配置を変えない（確認の省略の判定と記録に使う）
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Any, Callable

from . import names
from .facets import (AXES, AXIS_LABELS, GROUP_AXES, MISSING_LABELS, NONE, OTHER, SINGLE_AXES, FileRec, Universe,
                     sort_key)

# 根拠の文で、まとまりの出どころを言う言い方（設計 4.2：「案件」ではなく「同じ番号・名称を持つ資料」）
SOURCE_TEXT = {"case": "同じ番号・名称を持つ資料", "series": "同じ文書の版違い", "template": "同じ様式の資料",
               "term": "名前に共通の語がある資料"}

Key = tuple[tuple[str, str], ...]


def key_str(key: Key | list) -> str:
    import json
    return json.dumps([list(p) for p in key], ensure_ascii=False, separators=(",", ":"))


def key_from(s: str | list | None) -> Key:
    import json
    if s is None:
        return ()
    lst = json.loads(s) if isinstance(s, str) else s
    return tuple((str(a), str(v)) for a, v in lst)


@dataclass
class NodeSpec:
    key: Key
    level: int
    axis: str
    value: str
    label: str = ""
    name: str = ""
    rel_path: str = ""
    files: list[int] = field(default_factory=list)       # 直下に置くファイル（place）
    dups: list[int] = field(default_factory=list)        # 直下に割り当てた完全重複の写し（dup_copy）
    children: list[Key] = field(default_factory=list)
    desc: int = 0
    desc_dups: int = 0
    rules: list[int] = field(default_factory=list)
    signature: str = ""
    basis: dict[str, Any] = field(default_factory=dict)

    @property
    def parent(self) -> Key:
        return self.key[:-1]


@dataclass
class Layout:
    levels: list[str]
    nodes: dict[Key, NodeSpec]
    items: dict[int, dict]                 # file_id → {node_key, dest_name, action, source}
    unapplied_rules: list[int]
    roots: list[Key]


# ------------------------------------------------------------------ 軸の統計
def axis_stats(files: list[FileRec], axes: tuple[str, ...] = AXES) -> dict[str, dict]:
    out: dict[str, dict] = {}
    n = len(files)
    for a in axes:
        counts: dict[str, int] = {}
        for f in files:
            v = f.values.get(a, NONE)
            counts[v] = counts.get(v, 0) + 1
        covered = n - counts.get(NONE, 0)
        k = len(counts)
        if k > 1 and n:
            h = -sum((c / n) * math.log(c / n) for c in counts.values())
            even = h / math.log(k)
        else:
            even = 0.0
        cov = covered / n if n else 0.0
        out[a] = {"axis": a, "label": AXIS_LABELS[a], "coverage": round(cov, 4), "folders": k,
                  "max_folder": max(counts.values()) if counts else 0, "evenness": round(even, 4),
                  "score": round(cov * even, 4), "covered_files": covered, "files": n}
    return out


def _partition(files: list[FileRec], levels: list[str]) -> dict[tuple, list[FileRec]]:
    parts: dict[tuple, list[FileRec]] = {}
    for f in files:
        parts.setdefault(tuple(f.values.get(a, NONE) for a in levels), []).append(f)
    return parts


def _over_files(parts: dict[tuple, list[FileRec]], cap: int) -> int:
    return sum(len(v) for v in parts.values() if len(v) > cap)


# 自動では使わない軸（元の構造を写すだけの案になるため。利用者が選ぶことはできる）
MANUAL_ONLY_AXES = ("orig1",)


def redundant(a: str, levels: list[str]) -> bool:
    """既にある階層と中身が重なる軸（group と、それを作る案件・系列・様式・名前の語）。自動では足さない。"""
    if a in levels:
        return True
    if a == "group":
        return any(x in GROUP_AXES for x in levels)
    return a in GROUP_AXES and "group" in levels


def deepen(files: list[FileRec], levels: list[str], cap: int, max_levels: int,
           usable: list[str]) -> tuple[list[str], list[str]]:
    """上限を超えるフォルダが残るあいだ、超過フォルダを最もよく分ける軸を足す。"""
    levels = list(levels)
    notes: list[str] = []
    while len(levels) < max_levels:
        parts = _partition(files, levels)
        over = _over_files(parts, cap)
        if over == 0:
            break
        best: tuple | None = None
        for a in usable:
            if redundant(a, levels):
                continue
            after = 0
            new_folders = 0
            none = 0
            for v in parts.values():
                if len(v) <= cap:
                    continue
                sub: dict[str, int] = {}
                for f in v:
                    x = f.values.get(a, NONE)
                    sub[x] = sub.get(x, 0) + 1
                new_folders += len(sub)
                none += sub.get(NONE, 0)
                after += sum(c for c in sub.values() if c > cap)
            # 超過が少ない → 「なし」に落ちるファイルが少ない → 新しいフォルダが少ない、の順に良い
            cand = (after, none, new_folders, AXES.index(a), a)
            if best is None or cand < best:
                best = cand
        if best is None or best[0] >= over:
            notes.append(f"{cap} 件を超えるフォルダが残りますが、これ以上うまく分けられる分け方がありません")
            break
        levels.append(best[-1])
        notes.append(f"{cap} 件を超えるフォルダ（合わせて {over} 件）を『{AXIS_LABELS[best[-1]]}』で分けます"
                     f"（{cap} 件を超えるのは {best[0]} 件に）")
    return levels, notes


def shape(files: list[FileRec], levels: list[str]) -> dict[str, Any]:
    """案の形の要約：第 1 階層のフォルダ数、末端のフォルダ数、最大の末端フォルダの件数、
    「なし」（値が無い）に落ちたファイルの割合（第 1 階層で／どこかの階層で）。"""
    parts = _partition(files, levels)
    n = len(files) or 1
    first = {k[0] for k in parts}
    none_first = sum(len(v) for k, v in parts.items() if k[0] == NONE)
    none_any = sum(len(v) for k, v in parts.items() if NONE in k)
    return {"first_level_folders": len(first), "leaf_folders": len(parts),
            "max_leaf_files": max((len(v) for v in parts.values()), default=0),
            "none_share_first": round(none_first / n, 4), "none_share_any": round(none_any / n, 4)}


def suggest(u: Universe) -> dict[str, Any]:
    """軸の並びの自動提案（設計 6.1 の終わりの古い形）。既定の 1 案と、第 1 階層の軸が違う別案を最大 `plan_max_alternatives` 個。

    - 元の第 1 階層（orig1）は既定の案にも第 1 階層の自動選択にも使わない（利用者が選ぶことはできる）。
    - 単独の軸（案件・系列・様式）は、被覆率が `plan_first_level_min_coverage` 未満なら第 1 階層の候補にしない。
      複合の軸 group は候補に入れる。
    """
    s = u.settings
    files = u.placeable()
    stats = axis_stats(files)
    cap = int(s["folder_cap"])
    lo, hi = int(s["plan_first_level_min_folders"]), int(s["plan_first_level_max_folders"])
    max_levels = int(s["plan_max_levels"])
    min_cov = float(s["plan_first_level_min_coverage"])
    usable = [a for a in AXES if a not in MANUAL_ONLY_AXES
              and (a not in GROUP_AXES and a != "group" or stats[a]["covered_files"] > 0)]
    excluded: dict[str, str] = {a: "元の構造を写すだけの案になるため、自動では選びません" for a in MANUAL_ONLY_AXES}
    firsts = []
    for a in usable:
        st = stats[a]
        if a in SINGLE_AXES and st["coverage"] < min_cov:
            excluded[a] = (f"当てはまるファイルが全体の {st['coverage']:.0%} しかなく（{min_cov:.0%} 未満）、"
                           f"残りが「{MISSING_LABELS.get(a, '')}」に集まるため、第 1 階層にはしません")
            continue
        if not (lo <= st["folders"] <= hi) or st["coverage"] <= 0:
            excluded[a] = f"フォルダが {st['folders']} 個（{lo}〜{hi} 個の外）のため、第 1 階層にはしません"
            continue
        firsts.append(a)
    firsts.sort(key=lambda a: (-stats[a]["score"], AXES.index(a)))
    if not firsts:
        firsts = ["kind"]
    out = []
    for i, first in enumerate(firsts[: 1 + int(s["plan_max_alternatives"])]):
        st = stats[first]
        why = [f"第 1 階層は『{AXIS_LABELS[first]}』（当てはまるファイル {st['coverage']:.0%}、フォルダ {st['folders']} 個、"
               f"偏りの少なさ {st['evenness']:.2f}）"]
        if first == "kind" and not (lo <= st["folders"] <= hi):
            why = [f"フォルダが {lo}〜{hi} 個に収まる分け方が無いため、第 1 階層は『種類』にします"]
        # 2 階層目より下も、被覆率の低い単独の軸は使わない（大半が「なし」のフォルダに落ちるため）
        deep_usable = [a for a in usable if not (a in SINGLE_AXES and stats[a]["coverage"] < min_cov)]
        levels, notes = deepen(files, [first], cap, max_levels, deep_usable)
        out.append({"levels": levels, "default": i == 0, "reasons": why + notes, "shape": shape(files, levels)})
    for a, st in stats.items():
        st["first_level_excluded"] = excluded.get(a)
    return {"axes": [stats[a] for a in AXES], "suggestions": out, "files": len(files), "cap": cap}


# ------------------------------------------------------------------ 配置
def _rule_maps(rules: list[dict]) -> dict[str, Any]:
    moves: dict[str, tuple[int, dict[str, str]]] = {}
    merges: dict[tuple[Key, str, str], tuple[int, str]] = {}
    collapses: dict[tuple[Key, str, str], int] = {}
    renames: dict[tuple[str, str], tuple[int, str]] = {}
    # 改名は、改名したフォルダの道筋（親までの軸と値、node_key）で当てる。同じ値のフォルダが別の親の下に
    # 並ぶ構成（年度を 2 段目にした案の「各部署／2025年度」など）で、ほかのフォルダに当たらないように。
    # node_key の無い古い記録だけ、(軸, 値) で当てる（その頃の構成では同じ値のフォルダは 1 つだった）
    renames_at: dict[Key, tuple[int, str]] = {}
    for r in rules:
        p = r.get("payload") or {}
        rid = int(r["id"])
        try:
            if r["kind"] == "move_file":
                moves[str(p["file_key"])] = (rid, {a: v for a, v in key_from(p["target"])})
            elif r["kind"] == "merge_values":
                merges[(key_from(p.get("parent")), str(p["axis"]), str(p["value"]))] = (rid, str(p["into"]))
            elif r["kind"] == "collapse_value":
                collapses[(key_from(p.get("parent")), str(p["axis"]), str(p["value"]))] = rid
            elif r["kind"] == "rename_node":
                if p.get("node_key"):
                    renames_at[key_from(p["node_key"])] = (rid, str(p["name"]))
                else:
                    renames[(str(p["axis"]), str(p["value"]))] = (rid, str(p["name"]))
        except (KeyError, TypeError, ValueError):
            continue
    return {"moves": moves, "merges": merges, "collapses": collapses, "renames": renames, "renames_at": renames_at}


def build_layout(u: Universe, levels: list[str], rules: list[dict]) -> Layout:
    rm = _rule_maps(rules)
    used: set[int] = set()
    nodes: dict[Key, NodeSpec] = {}
    items: dict[int, dict] = {}
    for f in sorted(u.files.values(), key=lambda x: x.rel_path):
        if f.action == "leave":
            items[f.id] = {"node_key": None, "dest_name": f.name, "action": "leave",
                           "source": "older_version" if f.leave_reason == "older_version" else "auto"}
            continue
        mv = rm["moves"].get(f.file_key)
        if mv:
            used.add(mv[0])
        path: list[tuple[str, str]] = []
        for lvl, axis in enumerate(levels, 1):
            parent: Key = tuple(path)
            if mv and axis in mv[1]:
                v = mv[1][axis]
            else:
                v = f.values.get(axis, NONE)
                for _ in range(8):              # 寄せ先がさらに寄せられている場合（循環は 8 回で打ち切る）
                    m = rm["merges"].get((parent, axis, v))
                    if m is None or m[1] == v:
                        break
                    used.add(m[0])
                    v = m[1]
                c = rm["collapses"].get((parent, axis, v))
                if c is not None:
                    used.add(c)
                    v = OTHER
            path.append((axis, v))
            k: Key = tuple(path)
            if k not in nodes:
                nodes[k] = NodeSpec(key=k, level=lvl, axis=axis, value=v)
                if parent:
                    nodes[parent].children.append(k)
        leaf = nodes[tuple(path)]
        (leaf.files if f.action == "place" else leaf.dups).append(f.id)
        items[f.id] = {"node_key": leaf.key, "dest_name": f.name, "action": f.action,
                       "source": "user" if mv else "auto"}

    return finish_layout(u, levels, nodes, items, rm, used, rules)


def finish_layout(u: Universe, levels: list[str], nodes: dict[Key, NodeSpec], items: dict[int, dict], rm: dict,
                  used: set[int], rules: list[dict],
                  label_of: Callable[[NodeSpec], str] | None = None,
                  sort_of: Callable[[NodeSpec, str], tuple] | None = None,
                  basis_of: Callable[[NodeSpec, list[int]], dict[str, Any]] | None = None) -> Layout:
    """ノードの名前（安全な名前・兄弟の重なり）、ファイル名の連番、件数・署名・根拠を決めて Layout にする。
    軸ごとの並べ方（build_layout）とフォルダごとの組み立て（compose）で共通。"""
    s = u.settings
    roots: list[Key] = [k for k in nodes if len(k) == 1]
    fmax = int(s["folder_name_max_chars"])
    nmax = int(s["file_name_max_chars"])
    lab = label_of or (lambda n: u.label(n.axis, n.value))
    srt = sort_of or (lambda n, label: sort_key(n.axis, n.value, label))

    def name_children(keys: list[Key], parent_path: str, top: bool) -> list[Key]:
        for k in keys:
            n = nodes[k]
            rn = rm["renames_at"].get(k) or rm["renames"].get((n.axis, n.value))
            if rn:
                used.add(rn[0])
                n.rules.append(rn[0])
            n.label = rn[1] if rn else lab(n)
        keys.sort(key=lambda k: srt(nodes[k], nodes[k].label))
        labels = [names.safe_folder_name(nodes[k].label, fmax) for k in keys]
        taken = {x.casefold() for x in names.RESERVED_DEST_NAMES} if top else set()
        for k, nm in zip(keys, names.dedupe(labels, is_file=False, taken=taken)):
            nodes[k].name = nm
            nodes[k].rel_path = f"{parent_path}/{nm}" if parent_path else nm
        return keys

    order: list[Key] = []
    stack = list(reversed(name_children(roots, "", True)))
    while stack:
        k = stack.pop()
        order.append(k)
        n = nodes[k]
        stack.extend(reversed(name_children(n.children, n.rel_path, False)))

    # 同じフォルダ内のファイル名の重なりは、ここで連番を決めて固定する（設計 6.3）
    for n in nodes.values():
        if not n.files and not n.dups:
            continue
        ids = sorted(n.files, key=lambda i: u.files[i].rel_path) + sorted(n.dups, key=lambda i: u.files[i].rel_path)
        safe = [names.safe_file_name(u.files[i].name, nmax) for i in ids]
        for i, nm in zip(ids, names.dedupe(safe, is_file=True)):
            items[i]["dest_name"] = nm

    # 件数・署名・根拠（深いほうから集計）
    subtree: dict[Key, list[int]] = {}
    for k in reversed(order):
        n = nodes[k]
        ids = list(n.files) + list(n.dups)
        n.desc, n.desc_dups = len(n.files), len(n.dups)
        for c in n.children:
            ids.extend(subtree[c])
            n.desc += nodes[c].desc
            n.desc_dups += nodes[c].desc_dups
        subtree[k] = ids
        h = hashlib.sha1(n.name.encode("utf-8"))
        h.update(",".join(map(str, sorted(ids))).encode("ascii"))
        n.signature = h.hexdigest()
    for k in order:
        n = nodes[k]
        n.basis = _node_basis(u, n, subtree[k], nodes, rm, used)
        if basis_of is not None:
            n.basis.update(basis_of(n, subtree[k]))

    unapplied = [int(r["id"]) for r in rules if r["kind"] in ("move_file", "move_branch", "merge_values", "collapse_value",
                                                                 "rename_node") and int(r["id"]) not in used]
    return Layout(levels=list(levels), nodes={k: nodes[k] for k in order}, items=items,
                  unapplied_rules=unapplied, roots=roots)


def _node_basis(u: Universe, n: NodeSpec, ids: list[int], nodes: dict[Key, NodeSpec], rm: dict,
                used: set[int]) -> dict[str, Any]:
    chain = [nodes[n.key[:i]] for i in range(1, len(n.key) + 1)]
    b: dict[str, Any] = {
        "axis": n.axis, "axis_label": AXIS_LABELS.get(n.axis, n.axis), "value": n.value,
        "value_label": u.label(n.axis, n.value),
        "path_text": " / ".join(f"{AXIS_LABELS.get(c.axis, c.axis)}＝{u.label(c.axis, c.value)}" for c in chain),
        "signature": n.signature,
    }
    placed = [u.files[i] for i in ids]
    b["unanalyzed_files"] = sum(1 for f in placed if f.action == "place" and f.unanalyzed)
    b["user_moved_files"] = sum(1 for f in placed if f.file_key in rm["moves"])
    if n.value == OTHER:
        b["text"] = "修正ルール（細かく分けすぎ）で「その他」にまとめたファイル"
    elif n.value == NONE:
        b["text"] = ("同じ番号・名称、版違い、同じ様式、名前の共通の語のどれにも当てはまらないファイル" if n.axis == "group"
                     else f"どの{AXIS_LABELS.get(n.axis, '')}にも入っていないファイル")
    elif n.axis == "group":
        g = u.groups.get((n.axis, n.value), {})
        b["group"] = g
        srcs = g.get("sources") or []
        b["sources"] = srcs
        kinds = "・".join(dict.fromkeys(SOURCE_TEXT.get(x["kind"], x["kind_label"]) for x in srcs))
        ev = "／".join((g.get("evidence") or [])[:3])
        b["text"] = f"まとまり「{g.get('name', n.value)}」：{kinds}" + (f"（{ev}）" if ev else "")
        b["strength"] = g.get("strength")
    elif n.axis in GROUP_AXES:
        g = u.groups.get((n.axis, n.value), {})
        b["group"] = g
        ev = "／".join(g.get("evidence") or [])
        b["text"] = f"{SOURCE_TEXT[n.axis]}「{g.get('name', n.value)}」" + (f"（{ev}）" if ev else "")
        b["strength"] = g.get("strength")
    elif n.axis in ("fy", "year"):
        by_name = sum(1 for f in placed if (f.basis.get(n.axis) or {}).get("date_source") == "name")
        by_mtime = sum(1 for f in placed if (f.basis.get(n.axis) or {}).get("date_source") == "mtime")
        b["date_sources"] = {"name": by_name, "mtime": by_mtime}
        b["text"] = f"名前の日付から {by_name} 件、更新日時から {by_mtime} 件"
        b["strength"] = "weak" if by_mtime >= by_name else "medium"
    elif n.axis == "kind":
        exts: dict[str, int] = {}
        for f in placed:
            exts[f.ext or "（拡張子なし）"] = exts.get(f.ext or "（拡張子なし）", 0) + 1
        top = sorted(exts.items(), key=lambda t: (-t[1], t[0]))[:5]
        b["exts"] = dict(top)
        b["text"] = "拡張子：" + "、".join(f"{e} {c} 件" for e, c in top)
        b["strength"] = "certain"
    elif n.axis == "orig1":
        b["text"] = f"整理前の第 1 階層「{u.label(n.axis, n.value)}」"
        b["strength"] = "certain"
    applied = [rid for rid in n.rules]
    for (parent, axis, value), (rid, into) in rm["merges"].items():
        if parent == n.parent and axis == n.axis and into == n.value and rid in used:
            applied.append(rid)
    for (parent, axis, value), rid in rm["collapses"].items():
        if parent == n.parent and axis == n.axis and n.value == OTHER and rid in used:
            applied.append(rid)
    b["rules"] = sorted(set(applied))
    return b
