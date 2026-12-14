"""評価用の予測 CSV（設計 9.2）：path, dup_group, series_group, case_groups, template_group, unreadable,
series_candidate, case_candidate, template_candidate（候補の層。設計 4.1・10 章）、periodic_group, periodic_candidate
（定期の記録の確かな層と候補。分析の kind=record。evalkit/README.md の「定期の記録」）。

- 群は台帳の groups / group_members（修正を当てた後のもの）から作る。無効（dismissed）の群は出さない。
- 候補（status='candidate'）は *_candidate の列にだけ出す（利用者が採用したものは confirmed になり、群の列に出る）。
- 複数所属は `|` 区切り。群の ID は `<種類の頭文字><groups.id>`（例 S12、C3）。
- unreadable：ノイズでないファイルのうち未解析（設計 1.3 の 2。inventory.unanalyzed_reason と同じ判定）のものに 1。
- path は対象フォルダからの相対パス（`/` 区切り）。今回の走査で見つかったファイルを全部出す。
"""
from __future__ import annotations

import csv
import os
import sqlite3
import tempfile
from collections import defaultdict

from ..inventory import unanalyzed_reason
from ..ledger import current_generation

COLUMNS = ["path", "dup_group", "series_group", "case_groups", "template_group", "unreadable",
           "series_candidate", "case_candidate", "template_candidate", "periodic_group", "periodic_candidate"]
CAND_COL = {"series": "series_candidate", "case": "case_candidate", "template": "template_candidate",
            "record": "periodic_candidate"}
PREFIX = {"dup": "D", "series": "S", "case": "C", "template": "T", "record": "P"}
KIND_COL = {"dup": "dup_group", "series": "series_group", "case": "case_groups", "template": "template_group",
            "record": "periodic_group"}


def rows(conn: sqlite3.Connection) -> list[dict[str, str]]:
    gen = current_generation(conn)
    member: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for fid, kind, gid, status in conn.execute(
            """SELECT m.file_id, g.kind, g.id, g.status FROM group_members m JOIN groups g ON g.id = m.group_id
               WHERE g.kind IN ('dup','series','case','template','record') AND COALESCE(g.status,'auto') != 'dismissed'
               ORDER BY g.id"""):
        if status == "candidate":
            if kind in CAND_COL:
                member[fid][CAND_COL[kind]].append(f"{PREFIX[kind]}{gid}")
        else:
            member[fid][KIND_COL[kind]].append(f"{PREFIX[kind]}{gid}")
    out = []
    for r in conn.execute(
            """SELECT f.id, f.rel_path, f.state, f.reason, f.noise, e.status AS xs
               FROM files f LEFT JOIN extracts e ON e.file_id = f.id WHERE f.seen_gen=? ORDER BY f.rel_path""",
            (gen,)):
        m = member.get(r["id"], {})
        unread = (not r["noise"]) and unanalyzed_reason(r["state"], r["reason"], r["xs"]) is not None
        row = {"path": r["rel_path"], "unreadable": "1" if unread else "0"}
        for col in COLUMNS[1:]:
            if col == "unreadable":
                continue
            row[col] = "|".join(m.get(col, []))
        out.append(row)
    return out


def write(conn: sqlite3.Connection, path: str) -> dict:
    data = rows(conn)
    path = os.path.abspath(os.path.expanduser(path))
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".digger-pred-", suffix=".csv", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"path": path, "rows": len(data), "bytes": os.path.getsize(path)}
