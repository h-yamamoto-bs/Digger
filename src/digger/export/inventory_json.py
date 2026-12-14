"""調査結果 JSON（設計 9.2、01 の 5 章・8.2）。

- 集計（totals ほか）は digger.inventory.summary をそのまま使う（画面と同じ集計）。
- groups[] は台帳の groups を種類を問わず全部出す（後続の担当が群を足せばそのまま出る）。
- 本文は含めない。include_excerpt=True のときだけ先頭 200 文字の抜粋を入れる。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections import defaultdict

from .. import __version__
from ..inventory import summary, unanalyzed_reason
from ..ledger import current_generation, loads, ns_to_iso, utc_now

SCHEMA_VERSION = "1.0-proto"
EXCERPT_CHARS = 200


def build(conn: sqlite3.Connection, include_excerpt: bool = False) -> dict:
    s = summary(conn)
    gen = current_generation(conn)

    dup_of: dict[int, int] = {}
    groups_by_file: dict[int, list[int]] = defaultdict(list)
    groups = []
    for g in conn.execute("SELECT * FROM groups ORDER BY kind, id").fetchall():
        members = conn.execute(
            """SELECT m.file_id, m.role, m.evidence_json, m.source FROM group_members m
               JOIN files f ON f.id = m.file_id WHERE m.group_id=? ORDER BY m.role DESC, f.rel_path""",
            (g["id"],)).fetchall()
        for m in members:
            groups_by_file[m["file_id"]].append(g["id"])
            if g["kind"] == "dup":
                dup_of[m["file_id"]] = g["id"]
        groups.append({
            "id": g["id"], "kind": g["kind"], "gkey": g["gkey"],
            "name": g["user_name"] or g["auto_name"], "auto_name": g["auto_name"], "user_name": g["user_name"],
            "status": g["status"], "evidence": loads(g["evidence_json"]),
            "file_count": g["file_count"], "total_bytes": g["total_bytes"], "run_id": g["run_id"],
            "members": [{"file_id": m["file_id"], "role": m["role"], "source": m["source"],
                         "evidence": loads(m["evidence_json"])} for m in members],
        })

    dup_groups = []
    for g in groups:
        if g["kind"] != "dup":
            continue
        rep = next((m["file_id"] for m in g["members"] if m["role"] == "rep"), None)
        n = g["file_count"] or 0
        size = (g["total_bytes"] or 0) // n if n else 0
        dup_groups.append({"id": g["id"], "content_hash": g["gkey"], "hash_algorithm": "sha256", "size_bytes": size,
                           "file_count": n, "representative_file_id": rep,
                           "member_file_ids": [m["file_id"] for m in g["members"]],
                           "reclaimable_bytes": (n - 1) * size if n else 0, "name": g["name"],
                           "status": g["status"]})

    files = []
    unreadable = []
    for r in conn.execute(
            """SELECT f.*, e.status AS x_status, e.reason AS x_reason, e.method AS x_method, e.title AS x_title,
                      e.title_source AS x_title_source, e.char_count AS x_chars, e.truncated AS x_trunc,
                      e.warnings_json AS x_warn, e.meta_json AS x_meta,
                      CASE WHEN ? THEN substr(e.text, 1, ?) END AS x_excerpt
               FROM files f LEFT JOIN extracts e ON e.file_id = f.id
               WHERE f.seen_gen = ? ORDER BY f.rel_path""", (1 if include_excerpt else 0, EXCERPT_CHARS, gen)):
        extract = None
        if r["x_status"] is not None:
            extract = {"status": r["x_status"], "reason": r["x_reason"], "method": r["x_method"],
                       "title": r["x_title"], "title_source": r["x_title_source"], "char_count": r["x_chars"],
                       "truncated": bool(r["x_trunc"]), "warnings": loads(r["x_warn"], []),
                       "meta": loads(r["x_meta"], {})}
            if include_excerpt:
                extract["excerpt"] = r["x_excerpt"]
        files.append({
            "id": r["id"], "file_key": r["file_key"], "path": r["rel_path"], "name": r["name"],
            "extension": r["ext"], "size_bytes": r["size"],
            "modified_at": ns_to_iso(r["mtime_ns"]), "created_at": ns_to_iso(r["ctime_ns"]),
            "folder_id": r["folder_id"], "attributes": r["attrs"],
            "content_hash": r["sha256"], "hash_algorithm": "sha256" if r["sha256"] else None,
            "partial_hash": r["partial_hash"], "hash_state": r["hash_state"],
            "state": r["state"], "reason_code": r["reason"], "attempt_count": r["attempts"],
            "noise": r["noise"], "duplicate_group_id": dup_of.get(r["id"]),
            "group_ids": groups_by_file.get(r["id"], []),
            "unanalyzed_reason": None if r["noise"] else unanalyzed_reason(r["state"], r["reason"], r["x_status"]),
            "extract": extract,
        })
        if r["state"] in ("failed", "skipped"):
            unreadable.append({"file_id": r["id"], "path": r["rel_path"], "state": r["state"],
                               "reason_code": r["reason"], "attempt_count": r["attempts"],
                               "last_attempt_at": r["last_attempt_at"]})

    folders = [{
        "id": f["id"], "folder_key": f["folder_key"], "path": f["rel_path"], "parent_id": f["parent_id"],
        "name": f["name"], "created_at": ns_to_iso(f["ctime_ns"]), "modified_at": ns_to_iso(f["mtime_ns"]),
        "file_count": f["direct_files"], "descendant_file_count": f["desc_files"],
        "state": f["state"], "reason_code": f["reason"],
    } for f in conn.execute("SELECT * FROM folders WHERE seen_gen=? ORDER BY rel_path", (gen,))]

    missing = [{"id": r["id"], "path": r["rel_path"], "last_seen_generation": r["seen_gen"]}
               for r in conn.execute("""SELECT id, rel_path, seen_gen FROM files
                                        WHERE seen_gen<? AND reason='not_found_during_scan' ORDER BY rel_path""",
                                     (gen,))]

    plans = []
    for p in conn.execute("SELECT * FROM plans ORDER BY id").fetchall():
        nodes = conn.execute("SELECT status, COUNT(*) FROM plan_nodes WHERE plan_id=? GROUP BY status",
                             (p["id"],)).fetchall()
        items = conn.execute("SELECT action, COUNT(*) FROM plan_items WHERE plan_id=? GROUP BY action",
                             (p["id"],)).fetchall()
        plans.append({"id": p["id"], "name": p["name"], "levels": loads(p["levels_json"], []),
                      "options": loads(p["options_json"], {}), "status": p["status"],
                      "created_at": p["created_at"], "updated_at": p["updated_at"],
                      "node_counts": {k: v for k, v in nodes}, "item_counts": {k: v for k, v in items}})

    scan = dict(s["scan"])
    scan.update({"schema_version": SCHEMA_VERSION, "exported_at": utc_now(), "digger_version": __version__})
    return {
        "schema_version": SCHEMA_VERSION,
        "scan": scan,
        "totals": s["totals"],
        "summary": {k: v for k, v in s.items() if k not in ("scan", "totals")},
        "files": files,
        "folders": folders,
        "duplicate_groups": dup_groups,
        "unreadable": unreadable,
        "missing": missing,
        "groups": groups,
        "unanalyzed": s["unanalyzed"],
        "unclassified_count": s["totals"]["unclassified_count"],
        "rules": {r["key"]: loads(r["value_json"]) for r in conn.execute("SELECT key, value_json FROM rules")},
        "overrides": [{"id": o["id"], "action": o["action"], "kind": o["kind"], "gkey": o["gkey"],
                       "file_key": o["file_key"], "payload": loads(o["payload_json"]),
                       "created_at": o["created_at"], "active": bool(o["active"])}
                      for o in conn.execute("SELECT * FROM overrides ORDER BY id")],
        "plans": plans,
        "options": {"include_excerpt": include_excerpt},
    }


def write(conn: sqlite3.Connection, path: str, include_excerpt: bool = False) -> dict:
    data = build(conn, include_excerpt=include_excerpt)
    path = os.path.abspath(os.path.expanduser(path))
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".digger-export-", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {"path": path, "bytes": os.path.getsize(path), "file_count": len(data["files"]),
            "group_count": len(data["groups"]), "totals": data["totals"]}
