"""検査済みの外部案を台帳の整理案にする。返答には配置以外の操作権限を持たせない。"""
from __future__ import annotations

from ..errors import ApiError
from . import compose, facets, materials
from .propose import Layout


def exclusions(u: facets.Universe, mats: dict[int, materials.Mat]) -> dict[int, str]:
    # 開発用の構成を AI に組み替えさせない。個人の資料は通常案と同じ「残す」設定を尊重する。
    leave = {}
    for f in u.placeable():
        m = mats[f.id]
        if m.system:
            leave[f.id] = "dev"
        elif u.settings["compose_personal"] == "leave" and m.origin in ("facet", "path"):
            leave[f.id] = "personal"
    return leave


def build_layout(u: facets.Universe, mats: dict[int, materials.Mat], folders: list[dict],
                 rules: list[dict]) -> tuple[Layout, compose.Plan]:
    c = compose.Composer(u, mats, "external", rules)
    leave = exclusions(u, mats)
    tree: dict[int, compose.Path] = {}
    unsure, reasons = {}, {}
    for row in folders:
        path = tuple(("external", name) for name in row["path"])
        for x in path:
            c.labels[x] = x[1]
            c.why[x] = "外部 AI が提案したフォルダです"
        for fid in row["file_ids"]:
            tree[fid] = path
            if row.get("reason"):
                reasons[fid] = "外部 AI の提案理由：" + row["reason"]
            if row.get("review"):
                unsure[fid] = "外部 AI が確認を勧めています"
    if tree.keys() != {f.id for f in u.placeable()} - leave.keys():
        raise ApiError("plan_stale", "対象が変わりました。外部 AI 用の資料を書き出し直し、新しい案を取り込んでください。")
    # 自動分類による並べ替え・小さい枝の吸収は行わず、利用者が明示した直しだけを適用する。
    changed = c._apply_rules(c._forced_split_after(tree))
    c.used.update(c.forced_rule[k] for k in c.split_done)
    c.labels[("misc", "_")] = compose.MISC_LABEL
    plan = compose.Plan(changed, c.labels, c.why, leave=leave, unsure=unsure,
                        why_here={fid: why for fid, why in reasons.items() if changed[fid] == tree[fid]},
                        tags={fid: compose.tags_of(u, mats, fid) for fid in tree}, records=c._record_places(changed))
    return compose.layout_from_plan(u, plan, "external", rules, c.used)
