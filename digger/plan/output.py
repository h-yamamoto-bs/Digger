"""Choices made during group review and file selection for organized output."""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from uuid import uuid4

from ..errors import ApiError
from ..ledger import current_generation, dumps, get_meta, loads, set_meta, utc_now

GROUP_KEY = "output_group:"
REVISION = "output_group_revision"
GROUP_CHOICES = {"dup": ("one", "all"), "series": ("latest", "all")}


def group_key(group: sqlite3.Row) -> str:
    return f"{GROUP_KEY}{group['kind']}:{group['gkey']}"


def series_members(conn: sqlite3.Connection, group_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT m.file_id, m.evidence_json, f.sha256 FROM group_members m
           JOIN files f ON f.id=m.file_id WHERE m.group_id=? AND f.seen_gen=? ORDER BY m.file_id""",
        (group_id, current_generation(conn)),
    ).fetchall()


def latest_member(members: list[sqlite3.Row]) -> sqlite3.Row | None:
    marked = [m for m in members if (loads(m["evidence_json"], {}) or {}).get("latest") is True]
    return marked[0] if len(members) > 1 and len(marked) == 1 else None


def matches_series(saved: dict, members: list[sqlite3.Row], latest: sqlite3.Row | None) -> bool:
    return (latest is not None and saved.get("latest") == latest["file_id"] and
            saved.get("members") == [m["file_id"] for m in members])


def group_review(conn: sqlite3.Connection, group: sqlite3.Row) -> dict | None:
    if group["kind"] not in GROUP_CHOICES or group["status"] in ("dismissed", "candidate"):
        return None
    saved = loads(get_meta(conn, group_key(group)), {}) or {}
    latest = None
    if group["kind"] == "series":
        members = series_members(conn, group["id"])
        latest = latest_member(members)
        if saved.get("mode") == "latest" and not matches_series(saved, members, latest):
            saved = {}
    return {"mode": saved.get("mode"), "latest_file_id": latest["file_id"] if latest else None}


def set_group(conn: sqlite3.Connection, group: sqlite3.Row, mode: str) -> dict:
    review = group_review(conn, group)
    if review is None or mode not in (*GROUP_CHOICES[group["kind"]], "default"):
        raise ApiError("bad_params", "このまとまりには指定した出力方法を適用できません")
    if mode == "latest" and review["latest_file_id"] is None:
        raise ApiError("bad_params", "最新の版を一つに特定できません")
    key = group_key(group)
    if mode == "default":
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
    else:
        data = {"mode": mode}
        if mode == "latest":
            data["latest"] = review["latest_file_id"]
            data["members"] = [m["file_id"] for m in series_members(conn, group["id"])]
        set_meta(conn, key, dumps(data))
    set_meta(conn, REVISION, uuid4().hex)
    return group_review(conn, group) or {}


def group_effects(conn: sqlite3.Connection) -> tuple[dict[str, str], set[int], set[str]]:
    """Return duplicate policies and old-version exclusions for the current survey."""
    gen = current_generation(conn)
    rows = conn.execute(
        """SELECT g.id, g.kind, g.gkey, saved.value, m.file_id, m.evidence_json, f.sha256
           FROM groups g JOIN meta saved ON saved.key=? || g.kind || ':' || g.gkey
           JOIN group_members m ON m.group_id=g.id JOIN files f ON f.id=m.file_id
           WHERE g.kind IN ('dup','series') AND coalesce(g.status,'auto') NOT IN ('candidate','dismissed')
             AND f.seen_gen=? ORDER BY g.id, m.file_id""", (GROUP_KEY, gen))
    duplicate_modes: dict[str, str] = {}
    series: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        if row["kind"] == "dup":
            duplicate_modes[row["gkey"]] = loads(row["value"], {})["mode"]
        else:
            series[row["id"]].append(row)

    old_ids: set[int] = set()
    old_hashes: set[str] = set()
    keep_ids: set[int] = set()
    keep_hashes: set[str] = set()
    for members in series.values():
        saved = loads(members[0]["value"], {})
        latest = latest_member(members)
        if saved.get("mode") != "latest" or latest is None or not matches_series(saved, members, latest):
            keep_ids.update(m["file_id"] for m in members)
            keep_hashes.update(m["sha256"] for m in members if m["sha256"])
            continue
        keep_ids.add(latest["file_id"])
        if latest["sha256"]:
            keep_hashes.add(latest["sha256"])
        for m in members:
            if m["file_id"] != latest["file_id"]:
                old_ids.add(m["file_id"])
                if m["sha256"]:
                    old_hashes.add(m["sha256"])
    return duplicate_modes, old_ids - keep_ids, old_hashes - keep_hashes


def file_exclusions(plan: sqlite3.Row) -> set[int]:
    opts = loads(plan["options_json"], {}) or {}
    return set(opts.get("output_excluded") or [])


def omit_reason(item: sqlite3.Row, explicit: set[int], old_ids: set[int], old_hashes: set[str]) -> str | None:
    if item["file_id"] in explicit:
        return "excluded_by_user"
    if item["file_id"] in old_ids or item["sha256"] in old_hashes:
        return "older_version"
    return None


def set_file(conn: sqlite3.Connection, plan: sqlite3.Row, file_id: int, include: bool) -> None:
    row = conn.execute("SELECT action, node_id FROM plan_items WHERE plan_id=? AND file_id=?",
                       (plan["id"], file_id)).fetchone()
    if row is None or row["action"] == "leave" or row["node_id"] is None:
        raise ApiError("bad_params", "出力先のあるファイルを選んでください")
    opts = loads(plan["options_json"], {}) or {}
    excluded = file_exclusions(plan)
    if include:
        excluded.discard(file_id)
    else:
        excluded.add(file_id)
    opts["output_excluded"] = sorted(excluded)
    conn.execute("UPDATE plans SET options_json=?, updated_at=? WHERE id=?",
                 (dumps(opts), utc_now(), plan["id"]))


def zip_selection(conn: sqlite3.Connection, plan: sqlite3.Row, node_id: int | None) -> tuple[list, dict[int, str], int]:
    folder_path = None
    if node_id is not None:
        row = conn.execute("SELECT rel_path FROM plan_nodes WHERE plan_id=? AND id=?", (plan["id"], node_id)).fetchone()
        if row is None:
            raise ApiError("not_found", "整理案のフォルダが見つかりません")
        folder_path = row["rel_path"]
    rows = conn.execute(
        """SELECT i.file_id, i.action, i.dest_name, n.rel_path AS node_path,
                  f.rel_path, f.size, f.mtime_ns, f.file_key, f.sha256
           FROM files f LEFT JOIN plan_items i ON i.file_id=f.id AND i.plan_id=?
           LEFT JOIN plan_nodes n ON n.id=i.node_id WHERE f.seen_gen=?
           ORDER BY n.rel_path, i.dest_name, f.id""", (plan["id"], current_generation(conn)))
    duplicate_modes, old_ids, old_hashes = group_effects(conn)
    explicit = file_exclusions(plan)
    selected, reasons, total = [], {}, 0
    for item in rows:
        path = item["node_path"]
        if folder_path is not None and (not path or (path != folder_path and not path.startswith(folder_path + "/"))):
            continue
        total += 1
        if not path or item["action"] == "leave":
            continue
        reason = omit_reason(item, explicit, old_ids, old_hashes)
        if not reason and item["action"] == "dup_copy" and duplicate_modes.get(item["sha256"]) != "all":
            reason = "duplicate"
        if reason:
            reasons[item["file_id"]] = reason
        else:
            selected.append(item)
    return selected, reasons, total
