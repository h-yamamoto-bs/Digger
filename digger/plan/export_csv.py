"""整理案を評価用の CSV に書き出す（`python -m digger export-plan`）。台帳を読むだけ。

列：`path`（対象ルートからの相対パス）、`dest_folder`（整理後の相対フォルダ。整理案に入れないファイルは空）、
`tags`（`|` 区切り。判定の担当のタグ、無ければ名前の共通語。案件番号・相手先を先に）。
書き出し先は対象フォルダの外に限る。既にあるファイルは上書きしない（`overwrite=True` のときだけ置き換える）。
"""
from __future__ import annotations

import csv
import os
import sqlite3
from typing import Any, Iterator

from .. import platform_fs
from ..ledger import loads
from ..errors import ApiError
from . import compose, facets, materials, store


def rows(conn: sqlite3.Connection, plan_id: int) -> Iterator[tuple[str, str, str]]:
    store.get_plan(conn, plan_id)
    u = facets.load(conn, store.settings(conn))
    mats = materials.load(conn, u)
    folder = {int(r["id"]): str(r["rel_path"] or "") for r in
              conn.execute("SELECT id, rel_path FROM plan_nodes WHERE plan_id=?", (plan_id,))}
    saved = plan_tags(conn, plan_id)
    for r in conn.execute("""SELECT i.file_id, i.node_id, i.action, f.rel_path FROM plan_items i
                             JOIN files f ON f.id=i.file_id WHERE i.plan_id=? ORDER BY f.rel_path""", (plan_id,)):
        dest = "" if r["action"] == "leave" or r["node_id"] is None else folder.get(int(r["node_id"]), "")
        fid = int(r["file_id"])
        ts = saved.get(fid) if saved is not None and r["action"] == "place" else None
        yield str(r["rel_path"]), dest, "|".join(ts if ts is not None else compose.tags_of(u, mats, fid))


def plan_tags(conn: sqlite3.Connection, plan_id: int) -> dict[int, list[str]] | None:
    """整理案に保存した見せるタグ（options_json.tags）。ファイル → タグ。無い案（軸を並べた案・第 12 回より前の案）は None。"""
    p = conn.execute("SELECT options_json FROM plans WHERE id=?", (plan_id,)).fetchone()
    t = (loads(p["options_json"], {}) or {}).get("tags") if p is not None else None
    if not t:
        return None
    texts = t.get("texts") or []
    return {int(k): [texts[i] for i in v if 0 <= i < len(texts)] for k, v in (t.get("of") or {}).items()}


def write(conn: sqlite3.Connection, plan_id: int, out: str, root: str | None, overwrite: bool = False) -> dict[str, Any]:
    out = os.path.abspath(out)
    if root and platform_fs.is_inside(root, out):
        raise ApiError("bad_params", "書き出し先は対象フォルダの外にしてください")
    if os.path.exists(out) and not overwrite:
        raise ApiError("exists", f"書き出し先に既にファイルがあります（上書きしません）：{out}")
    n = 0
    tmp = out + ".partial"
    with open(tmp, "w", encoding="utf-8", newline="") as fp:
        w = csv.writer(fp)
        w.writerow(["path", "dest_folder", "tags"])
        for row in rows(conn, plan_id):
            w.writerow(row)
            n += 1
    os.replace(tmp, out)
    return {"path": out, "rows": n, "plan_id": plan_id}
