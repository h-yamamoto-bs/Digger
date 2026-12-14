"""名前の一括編集用に、記入欄と中身の例を並べた表を書き出す。本文は含めない。

folder_names.tsv は表の識別子と番号で照合する。従来の 2 列 TSV と groups.json にも対応する。
自動の組み立て方ではフォルダごとに名前を編集できる。手動で軸を指定した案は従来どおり軸の値ごとに扱う。
"""
from __future__ import annotations

import csv
import io
import json
import secrets
import os
import posixpath
import sqlite3
from datetime import datetime
from typing import Any, Callable

from .. import defaults
from ..errors import ApiError
from ..ledger import dumps, get_meta, loads, set_meta, utc_now
from ..plan import names

KIT_KINDS = ("case", "series", "template", "term")
DEFAULT_KINDS = ("case", "series", "template")
PLAN_AXES = ("group", "case", "series", "template", "term", "orig1")

HEADER = ("番号", "新しい名前", "現在の名前", "件数", "整理後の場所", "元の共通フォルダ", "代表ファイル", "表の識別子")


def _cell(value: str | None) -> str:
    """資料の名前に由来するセルを 1 行に保ち、表計算ソフトが数式として扱わないようにする。"""
    s = " ".join((value or "").split())
    return "'" + s if s.startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) else s


def _common_path(paths: list[str]) -> str:
    dirs = [posixpath.dirname(p) for p in paths]
    if not dirs:
        return ""
    parts = [d.split("/") if d else [] for d in dirs]
    out: list[str] = []
    for seg in zip(*parts):
        if all(s == seg[0] for s in seg):
            out.append(seg[0])
        else:
            break
    return "/".join(out)


def _examples(conn: sqlite3.Connection, file_ids: list[int], reps: set[int], k: int) -> tuple[list[str], str]:
    if not file_ids:
        return [], ""
    rows: list[sqlite3.Row] = []
    for i in range(0, len(file_ids), 500):
        chunk = file_ids[i:i + 500]
        rows.extend(conn.execute(f"SELECT id, rel_path, name FROM files WHERE id IN ({','.join('?' * len(chunk))})",
                                 chunk).fetchall())
    rows.sort(key=lambda r: (0 if r["id"] in reps else 1, r["rel_path"]))
    seen: list[str] = []
    for r in rows:
        if r["name"] not in seen:
            seen.append(r["name"])
        if len(seen) >= k:
            break
    return seen, _common_path([r["rel_path"] for r in rows])


def _targets_groups(conn: sqlite3.Connection, kinds: list[str]) -> list[dict]:
    from ..plan import facets
    u = facets.load(conn, defaults.effective(conn))
    k = int(defaults.DEFAULTS["plan_kit_example_files"])
    out = []
    by_value: dict[tuple[str, str], list[int]] = {}
    for f in u.files.values():
        for axis in kinds:
            v = f.values.get(axis)
            if v and v.startswith("g:"):
                by_value.setdefault((axis, v), []).append(f.id)
    reps = {r[0] for r in conn.execute("SELECT file_id FROM group_members WHERE role='rep'")}
    for (axis, v), ids in sorted(by_value.items(), key=lambda t: (kinds.index(t[0][0]), u.label(*t[0]))):
        g = u.groups.get((axis, v)) or {}
        files, common = _examples(conn, ids, reps, k)
        out.append({"ref": {"kind": axis, "gkey": v[2:], "group_id": g.get("group_id")},
                    "files": files, "common_path": common, "count": len(ids), "current": g.get("name")})
    return out


def _targets_plan(conn: sqlite3.Connection, plan_id: int) -> list[dict]:
    from ..plan import store, compose
    p = store.get_plan(conn, plan_id)
    style = compose.is_style(loads(p["levels_json"], []))
    k = int(defaults.DEFAULTS["plan_kit_example_files"])
    reps = {r[0] for r in conn.execute("SELECT file_id FROM group_members WHERE role='rep'")}
    nodes = {r["id"]: r for r in conn.execute("""SELECT id,parent_id,axis,value,name,rel_path,
             json_extract(basis_json,'$.key') AS node_key FROM plan_nodes WHERE plan_id=? ORDER BY rel_path""", (plan_id,))}
    # 表の行ごとに全配置を検索せず、一度の走査で所属先と親を引く。
    by_node: dict[int, list[int]] = {}
    for node_id, fid in conn.execute("SELECT node_id,file_id FROM plan_items WHERE plan_id=? AND action='place'", (plan_id,)):
        while node_id in nodes:
            by_node.setdefault(node_id, []).append(fid)
            node_id = nodes[node_id]["parent_id"]
    by_value: dict[tuple, dict] = {}
    for nid, node in nodes.items():
        axis, value = node["axis"], node["value"]
        if not style and (axis not in PLAN_AXES or value in ("_none", "_other")):
            continue
        group = (nid,) if style else (axis, value)
        ref = {"axis": axis, "value": value}
        if style:
            ref["node_key"] = node["node_key"]
        entry = by_value.setdefault(group, {"ref": ref, "ids": [], "current": node["name"], "paths": []})
        entry["ids"].extend(by_node.get(nid, []))
        entry["paths"].append(node["rel_path"])
    out = []
    for entry in by_value.values():
        ids = list(dict.fromkeys(entry.pop("ids")))
        files, common = _examples(conn, ids, reps, k)
        paths = entry.pop("paths")
        dest = " ／ ".join(paths[:3]) + (f" ほか {len(paths) - 3} か所" if len(paths) > 3 else "")
        out.append({**entry, "files": files, "common_path": common, "count": len(ids), "destination": dest})
    return out


def _meta_key(target: str, plan_id: int | None) -> str:
    return "naming_kit:groups" if target == "groups" else f"naming_kit:plan:{plan_id}"


def export(conn: sqlite3.Connection, root: str, session_id: str, home: str, target: str, out_dir: str | None,
           plan_id: int | None = None, kinds: list[str] | None = None) -> dict[str, Any]:
    from .. import platform_fs
    if target == "groups":
        ks = list(kinds or DEFAULT_KINDS)
        for x in ks:
            if x not in KIT_KINDS:
                raise ApiError("bad_params", f"kinds に使えない種類です：{x}（{', '.join(KIT_KINDS)}）")
        targets = _targets_groups(conn, ks)
    elif target == "plan":
        if plan_id is None:
            raise ApiError("bad_params", "plan_id を指定してください")
        targets = _targets_plan(conn, plan_id)
    else:
        raise ApiError("bad_params", "target は groups か plan で指定してください")
    base = os.path.abspath(os.path.expanduser(out_dir)) if out_dir else os.path.join(home, "exports")
    if platform_fs.is_inside(root, base):
        raise ApiError("bad_params", "書き出し先を対象フォルダの中にはできません（整理案の段階では対象に書きません）")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    label = "groups" if target == "groups" else f"plan{plan_id}"
    d = os.path.join(base, f"{session_id}_naming_{label}_{stamp}")
    n = 1
    while os.path.exists(d):
        n += 1
        d = os.path.join(base, f"{session_id}_naming_{label}_{stamp}_{n}")
    try:
        os.makedirs(d)
        rows = [{"id": i, "files": t["files"], "common_path": t["common_path"], "count": t["count"]}
                for i, t in enumerate(targets, 1)]
        with open(os.path.join(d, "groups.json"), "x", encoding="utf-8", newline="\n") as fp:
            json.dump(rows, fp, ensure_ascii=False, indent=1)
            fp.write("\n")
        sheet = "D-" + secrets.token_hex(8)
        with open(os.path.join(d, "folder_names.tsv"), "x", encoding="utf-8-sig", newline="") as fp:
            writer = csv.writer(fp, delimiter="\t", lineterminator="\n")
            writer.writerow(HEADER)
            for i, entry in enumerate(targets, 1):
                writer.writerow((i, "", _cell(entry["current"]), entry["count"], _cell(entry.get("destination")),
                                 _cell(entry["common_path"]), _cell(" ／ ".join(entry["files"])), sheet))
        with open(os.path.join(d, "folder_names_blank.tsv"), "x", encoding="utf-8", newline="\n") as fp:
            for r in rows:
                fp.write(f"{r['id']}\t\n")
    except OSError as exc:
        raise ApiError("write_failed", f"書き出せませんでした（{exc.strerror or exc}）。書き出し先と空き容量を確かめてください")
    mapping = {str(i): t["ref"] for i, t in enumerate(targets, 1)}
    version = None
    if target == "plan":
        version = conn.execute("SELECT updated_at FROM plans WHERE id=?", (plan_id,)).fetchone()[0]
    set_meta(conn, _meta_key(target, plan_id), dumps({"dir": d, "at": utc_now(), "map": mapping,
                                                    "sheet": sheet, "version": version}))
    return {"dir": d, "count": len(rows), "files": ["folder_names.tsv", "groups.json", "folder_names_blank.tsv"],
            "target": target, "plan_id": plan_id}


def _two_columns(text: str, kit: dict) -> str:
    """番号と新しい名前だけを取り込む。別の書き出しや、見出しが欠けた表とは混ぜない。"""
    text = text.lstrip("\ufeff")
    if not text.startswith(HEADER[0] + "\t" + HEADER[1]):
        if any(line.count("\t") > 1 for line in text.splitlines()):
            raise ApiError("bad_params", "表全体を見出し付きで読み込むか、番号と新しい名前の 2 列を貼り付けてください")
        return text
    reader = csv.reader(io.StringIO(text), delimiter="\t", strict=True)
    try:
        if tuple(next(reader)) != HEADER:
            raise ApiError("bad_params", "名前の表の見出しが異なります。書き出した表の列をそのまま使ってください")
        converted = []
        for row in reader:
            if not row or not any(row):
                continue
            if len(row) != len(HEADER) or row[-1] != kit.get("sheet"):
                raise ApiError("bad_params", "列または表の識別子が異なります。この画面で最後に書き出した表を使ってください")
            if any(c in row[0] + row[1] for c in "\n\r\t"):
                raise ApiError("bad_params", "番号や名前に改行・タブは使えません")
            converted.append(row[0] + "\t" + row[1])
        return "\n".join(converted)
    except csv.Error as exc:
        raise ApiError("bad_params", "表を読み取れません。タブ区切りで保存してください") from exc


def parse_tsv(text: str) -> tuple[list[tuple[int, str, int]], list[dict]]:
    """[(id, 名前, 行番号)] と、読めなかった行の一覧。"""
    if text.startswith("﻿"):
        text = text[1:]
    good: list[tuple[int, str, int]] = []
    bad: list[dict] = []
    for ln, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        if not line.strip():
            continue
        if "\t" not in line:
            bad.append({"line": ln, "reason": "no_tab", "text": line[:80]})
            continue
        sid, name = line.split("\t", 1)
        try:
            i = int(sid.strip())
        except ValueError:
            bad.append({"line": ln, "reason": "bad_id", "text": line[:80]})
            continue
        good.append((i, name.strip().strip("\t"), ln))
    return good, bad


def import_names(conn: sqlite3.Connection, target: str, tsv_text: str, plan_id: int | None = None,
                 check: Callable[[], None] | None = None) -> dict[str, Any]:
    if target not in ("groups", "plan"):
        raise ApiError("bad_params", "target は groups か plan で指定してください")
    if not isinstance(tsv_text, str):
        raise ApiError("bad_params", "tsv_text を文字列で指定してください")
    kit = loads(get_meta(conn, _meta_key(target, plan_id)), None)
    if not kit:
        raise ApiError("not_found", "対応する命名キットがありません。先にキットを書き出してください")
    mapping: dict[str, dict] = kit["map"]
    if target == "plan" and kit.get("version"):
        from ..plan import store
        if store.require_editable(conn, plan_id)["updated_at"] != kit["version"]:
            raise ApiError("plan_changed", "書き出し後に整理案が変わりました。名前の表をもう一度書き出してください")
    rows, bad = parse_tsv(_two_columns(tsv_text, kit))
    fmax = int(defaults.effective(conn)["folder_name_max_chars"])
    adopted: list[dict] = []
    ignored: list[dict] = [dict(b) for b in bad]
    blank = 0
    fixed = 0
    seen_ids: set[int] = set()
    used: set[str] = set()
    for i, raw, ln in rows:
        if str(i) not in mapping:
            ignored.append({"line": ln, "id": i, "reason": "unknown_id"})
            continue
        if i in seen_ids:
            ignored.append({"line": ln, "id": i, "reason": "duplicate_id"})
            continue
        seen_ids.add(i)
        if not raw:
            blank += 1
            continue
        safe = names.safe_folder_name(raw, fmax)
        uniq = names.dedupe([safe], is_file=False, taken=used)[0]
        used.add(uniq.casefold())
        changed = uniq != raw
        fixed += int(changed)
        adopted.append({"id": i, "name": uniq, "raw": raw, "fixed": changed, "ref": mapping[str(i)]})
    missing = len(mapping) - len(seen_ids)
    if target == "groups":
        for a in adopted:
            ref = a["ref"]
            g = conn.execute("SELECT id FROM groups WHERE kind=? AND gkey=?", (ref["kind"], ref["gkey"])).fetchone()
            if g is None:
                a["applied"] = False
                continue
            conn.execute("UPDATE groups SET user_name=? WHERE id=?", (a["name"], g["id"]))
            conn.execute("INSERT INTO overrides(action, kind, gkey, file_key, payload_json, created_at, active) "
                         "VALUES('rename',?,?,NULL,?,?,1)",
                         (ref["kind"], ref["gkey"], dumps({"name": a["name"], "by": "naming_table"}), utc_now()))
            a["applied"] = True
        rebuilt = None
    else:
        from ..plan import store
        store.require_editable(conn, plan_id)
        for a in adopted:
            ref = a["ref"]
            store.add_rule(conn, int(plan_id or 0), "rename_node",
                           {**ref, "name": a["name"], "by": "naming_table"})
            a["applied"] = True
        rebuilt = store.rebuild(conn, int(plan_id or 0), check=check) if adopted else None
    return {"target": target, "plan_id": plan_id, "kit_size": len(mapping), "adopted": len(adopted),
            "fixed": fixed, "blank": blank, "ignored": len(ignored), "not_returned": missing,
            "details": {"adopted": [{k: v for k, v in a.items() if k != "ref"} for a in adopted][:200],
                        "ignored": ignored[:200]},
            "rebuilt": rebuilt}
