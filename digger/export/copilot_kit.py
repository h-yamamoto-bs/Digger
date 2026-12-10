"""Copilot 命名キット（設計 6.3、development-roadmap「フォルダ名は Copilot に付けさせる」）。

書き出し（対象フォルダの外にだけ書く）：
- `groups.json`            [{"id", "files"（代表 3 件の名前）, "common_path", "count"}]。本文は入れない。
- `naming_prompt.txt`      指示文。検証 1 で合格した 3 点（ダウンロードリンクで返す／記入用 TSV の 2 列目を埋める／
                           区切りはタブ文字 1 個）を必ず含める。
- `folder_names_blank.tsv` ID だけ埋まった 2 列（`1<TAB>` の行）。UTF-8・BOM なし・LF・見出しなし。

取り込み：`ID<TAB>名前` の TSV。知らない ID・形の崩れた行は無視、禁止文字は安全化、重複は ` (2)`、空欄は自動名のまま。
ID と対象（群 / 整理案のフォルダ）の対応は台帳の meta に保存する（キット 1 つにつき 1 つ。新しく書き出すと置き換わる）。

対象：
- `groups`：第 1 段階のまとまり（既定は case / series / template。dismissed を除く）。取り込んだ名前は
  `groups.user_name` に入れ、修正の記録（overrides.rename）も残す。
- `plan`：整理案のフォルダ（群の軸の値ごとに 1 ID）。取り込んだ名前は修正ルール `rename_node` にして整理案を作り直す。
"""
from __future__ import annotations

import json
import os
import posixpath
import sqlite3
from datetime import datetime
from typing import Any

from .. import defaults
from ..errors import ApiError
from ..ledger import dumps, get_meta, loads, set_meta, utc_now
from ..plan import names

KIT_KINDS = ("case", "series", "template", "term")
DEFAULT_KINDS = ("case", "series", "template")
PLAN_AXES = ("group", "case", "series", "template", "term", "orig1")

PROMPT = """\
あなたはフォルダ名を付ける係です。添付の groups.json と folder_names_blank.tsv を使って作業してください。

■ 入力
- groups.json：ファイルのまとまりの一覧です。各要素は id（番号）、files（代表的なファイル名を最大 3 件）、
  common_path（まとまりのファイルが元々置かれていた共通のフォルダ）、count（まとまりのファイル数）です。
- folder_names_blank.tsv：記入用の表です。1 行に 1 件、1 列目に id が入っていて、2 列目が空いています。

■ やること
folder_names_blank.tsv の各行の 2 列目に、その id のまとまりに付けるフォルダ名を書き入れてください。
1 列目の id は変えないでください。行を足したり消したり並べ替えたりしないでください（全 {count} 行）。

■ フォルダ名の決まり
- ファイル名と common_path から、中身を推測しやすい短い日本語の名前にする（30 文字以内）。
- 次の文字は使わない：\\ / : * ? " < > | とタブ文字と改行。
- 別の id と同じ名前にしない。
- 「その他」「データ」「資料」「ファイル」のような何にでも当てはまる名前にしない。

■ 返し方（必ず守ってください）
- 書き入れた表を TSV ファイル（ファイル名 folder_names.tsv、文字コード UTF-8）にして、ダウンロードリンクで返してください。
- 画面には表の中身を書かないでください。返すのはダウンロードリンクだけです。
- 1 列目と 2 列目の区切りは、タブ文字 1 個にしてください。空白やカンマにしないでください。
- 見出しの行は付けないでください。1 行目から id の行にしてください。
"""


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
    from ..plan import store
    store.get_plan(conn, plan_id)
    k = int(defaults.DEFAULTS["plan_kit_example_files"])
    reps = {r[0] for r in conn.execute("SELECT file_id FROM group_members WHERE role='rep'")}
    by_value: dict[tuple[str, str], dict] = {}
    for n in conn.execute("SELECT * FROM plan_nodes WHERE plan_id=? ORDER BY level, json_extract(basis_json,'$.order')",
                          (plan_id,)):
        if n["axis"] not in PLAN_AXES or n["value"] in ("_none", "_other"):
            continue
        d = by_value.setdefault((n["axis"], n["value"]), {"nodes": [], "name": n["name"]})
        d["nodes"].append(n)
    out = []
    for (axis, value), d in by_value.items():
        ids: list[int] = []
        for n in d["nodes"]:
            rp = n["rel_path"]
            ids.extend(r[0] for r in conn.execute(
                """SELECT i.file_id FROM plan_items i JOIN plan_nodes x ON x.id=i.node_id
                   WHERE i.plan_id=? AND i.action='place' AND (x.rel_path=? OR substr(x.rel_path,1,?)=?)""",
                (plan_id, rp, len(rp) + 1, rp + "/")))
        files, common = _examples(conn, ids, reps, k)
        out.append({"ref": {"axis": axis, "value": value}, "files": files, "common_path": common,
                    "count": len(set(ids)), "current": d["name"]})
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
        with open(os.path.join(d, "naming_prompt.txt"), "x", encoding="utf-8", newline="\n") as fp:
            fp.write(PROMPT.replace("{count}", str(len(rows))))
        with open(os.path.join(d, "folder_names_blank.tsv"), "x", encoding="utf-8", newline="\n") as fp:
            for r in rows:
                fp.write(f"{r['id']}\t\n")
    except OSError as exc:
        raise ApiError("write_failed", f"書き出せませんでした（{exc.strerror or exc}）。書き出し先と空き容量を確かめてください")
    mapping = {str(i): t["ref"] for i, t in enumerate(targets, 1)}
    set_meta(conn, _meta_key(target, plan_id), dumps({"dir": d, "at": utc_now(), "map": mapping}))
    return {"dir": d, "count": len(rows), "files": ["groups.json", "naming_prompt.txt", "folder_names_blank.tsv"],
            "target": target, "plan_id": plan_id}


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


def import_names(conn: sqlite3.Connection, target: str, tsv_text: str, plan_id: int | None = None) -> dict[str, Any]:
    if target not in ("groups", "plan"):
        raise ApiError("bad_params", "target は groups か plan で指定してください")
    if not isinstance(tsv_text, str):
        raise ApiError("bad_params", "tsv_text を文字列で指定してください")
    kit = loads(get_meta(conn, _meta_key(target, plan_id)), None)
    if not kit:
        raise ApiError("not_found", "対応する命名キットがありません。先にキットを書き出してください")
    mapping: dict[str, dict] = kit["map"]
    rows, bad = parse_tsv(tsv_text)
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
                         (ref["kind"], ref["gkey"], dumps({"name": a["name"], "by": "copilot_kit"}), utc_now()))
            a["applied"] = True
        rebuilt = None
    else:
        from ..plan import store
        store.require_editable(conn, plan_id)
        for a in adopted:
            ref = a["ref"]
            store.add_rule(conn, int(plan_id or 0), "rename_node",
                           {"axis": ref["axis"], "value": ref["value"], "name": a["name"], "by": "copilot_kit"})
            a["applied"] = True
        rebuilt = store.rebuild(conn, int(plan_id or 0))
    return {"target": target, "plan_id": plan_id, "kit_size": len(mapping), "adopted": len(adopted),
            "fixed": fixed, "blank": blank, "ignored": len(ignored), "not_returned": missing,
            "details": {"adopted": [{k: v for k, v in a.items() if k != "ref"} for a in adopted][:200],
                        "ignored": ignored[:200]},
            "rebuilt": rebuilt}
