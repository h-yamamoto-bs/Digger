"""まとまりを見て選んだ原本の保護と、整理案に入れる版。ファイル操作はしない。

重複の保護は内容の SHA-256 に、版の選択はその時点の構成と最新の印に結ぶ。
台帳を作り直して群番号が再利用されても、新しい版を以前の判断で除外しない。
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from itertools import groupby
from typing import Any, Iterator

from .errors import ApiError
from .ledger import current_generation, dumps, get_meta, set_meta


def _digest(value: Any) -> str:
    return hashlib.sha256(dumps(value).encode("utf-8")).hexdigest()


def revision(conn: sqlite3.Connection) -> int:
    return int(get_meta(conn, "output_revision", 0))


def _bump(conn: sqlite3.Connection) -> None:
    set_meta(conn, "output_revision", revision(conn) + 1)


@dataclass(slots=True)
class Decision:
    key: str
    signature: str
    mode: str
    latest: sqlite3.Row | None = None
    older: tuple[sqlite3.Row, ...] = ()
    reason: str | None = None

    def token(self) -> str:
        return _digest([self.key, self.signature, self.mode])

    def detail(self) -> dict:
        return {"mode": self.mode, "token": self.token(), "reason": self.reason,
                "latest_path": self.latest["rel_path"] if self.latest else None,
                "older_count": len(self.older)}


def _version(rows: list[sqlite3.Row], overlaps: dict[str, bool]) -> Decision:
    key = rows[0]["gkey"]
    marked = [r for r in rows if r["latest"]]
    latest = marked[0] if len(marked) == 1 else None
    # 同じ中身で保存し直した v2 と v10 でも、「最新だけ」なら v10 の名前の 1 件を残す。
    older = tuple(r for r in rows if latest and r["id"] != latest["id"])
    reason = None
    if not latest or not older or latest["tied"] or any(r["source"] == "user" for r in rows):
        reason = "最新の版を一つに特定できないため、すべて残します。"
    elif any(r["overlap"] or (r["sha256"] in overlaps and
             (overlaps[r["sha256"]] or not r["numbered"])) for r in rows):
        reason = "別の系列や定期の記録、同じ様式の書類にも含まれるため、すべて残します。"
    signature = _digest([[r[k] for k in ("file_key", "rel_path", "mtime_ns", "size", "sha256", "latest")]
                         for r in rows] + [reason])
    mode = rows[0]["mode"] if rows[0]["signature"] == signature else "pending"
    return Decision(key, signature, mode, latest, older, reason)


def _groups(conn: sqlite3.Connection, kind: str, gid: int | None = None) -> Iterator[Decision]:
    clause = " AND g.id=?" if gid is not None else ""
    args = (gid,) if gid is not None else ()
    if kind == "dup":
        for g in conn.execute("""SELECT g.gkey, g.file_count, d.mode FROM groups g
                                 LEFT JOIN group_decisions d ON d.kind=g.kind AND d.gkey=g.gkey
                                 WHERE g.kind='dup'""" + clause + " ORDER BY g.id", args):
            yield Decision(g["gkey"], str(g["file_count"]), g["mode"] or "pending")
        return
    # 別名の写しがほかの系列・記録・様式に使われている場合も保護する。
    # 写しが多いときも同じ内容ごとに 1 回だけ数える（自己結合で全組を作らない）。
    hashes = "" if gid is None else """ AND f.sha256 IN (
        SELECT f0.sha256 FROM group_members m0 JOIN files f0 ON f0.id=m0.file_id WHERE m0.group_id=?)"""
    # 詳細画面は選んだ組のハッシュから検索する。全組の集計時は SQLite が決めた結合順を使う。
    join = "CROSS JOIN" if gid is not None else "JOIN"
    overlaps = {r[0]: bool(r[1]) for r in conn.execute(f"""
        SELECT f.sha256, COUNT(DISTINCT CASE WHEN g.kind<>'template' THEN g.id END)>1
        FROM files f {join} group_members m ON m.file_id=f.id {join} groups g ON g.id=m.group_id
        WHERE f.sha256 IS NOT NULL AND g.kind IN ('series','record','template')
        AND COALESCE(g.status,'auto') NOT IN ('candidate','dismissed')""" + hashes +
        " GROUP BY f.sha256 HAVING COUNT(DISTINCT g.id)>1", args)}
    # 関係が重なる場合は単純な一括選択から外す。最新の印はページ先頭に限らず全員を照合する。
    rows = conn.execute("""
        SELECT g.id gid, g.gkey, d.mode, d.signature, f.id, f.rel_path, f.file_key, f.size, f.mtime_ns, f.sha256, m.source,
               json_extract(m.evidence_json,'$.latest') latest,
               json_extract(m.evidence_json,'$.latest_tied') tied,
               json_extract(g.evidence_json,'$.numbered_versions') numbered,
               EXISTS(SELECT 1 FROM group_members m2 JOIN groups g2 ON g2.id=m2.group_id
                      WHERE m2.file_id=f.id AND g2.id<>g.id AND g2.kind IN ('series','record','template')
                        AND (g2.kind<>'template' OR json_extract(g.evidence_json,'$.numbered_versions') IS NOT 1)
                        AND COALESCE(g2.status,'auto') NOT IN ('candidate','dismissed')) overlap
        FROM groups g JOIN group_members m ON m.group_id=g.id JOIN files f ON f.id=m.file_id
        LEFT JOIN group_decisions d ON d.kind=g.kind AND d.gkey=g.gkey
        WHERE g.kind='series' AND COALESCE(g.status,'auto') NOT IN ('candidate','dismissed')
        """ + clause + " ORDER BY g.id, f.rel_path", args)
    for _, group in groupby(rows, key=lambda r: r["gid"]):
        yield _version(list(group), overlaps)


def detail(conn: sqlite3.Connection, kind: str, gid: int) -> dict | None:
    if kind not in ("dup", "series"):
        return None
    d = next(_groups(conn, kind, gid), None)
    return d.detail() if d else None


def _summarize(conn: sqlite3.Connection, kind: str) -> dict:
    digest = hashlib.sha256(str(current_generation(conn)).encode())
    total = eligible = chosen = older = older_unique = 0
    for d in _groups(conn, kind):
        digest.update(d.token().encode())
        total += 1
        eligible += int(not d.reason)
        chosen += int(d.mode in ("latest", "keep"))
        if d.mode == "latest":
            older += len(d.older)
            older_unique += len({r["sha256"] or r["id"] for r in d.older
                                if not r["sha256"] or not d.latest or r["sha256"] != d.latest["sha256"]})
    return {"token": digest.hexdigest(), "total": total, "eligible": eligible, "chosen": chosen,
            "older_count": older, "older_unique": older_unique}


def summary(conn: sqlite3.Connection) -> dict:
    return {k: _summarize(conn, k) for k in ("dup", "series")}


def choose(conn: sqlite3.Connection, kind: str, gid: int | None, mode: str, token: str) -> dict:
    if mode not in {"dup": ("keep", "pending"), "series": ("all", "latest")}.get(kind, ()):
        raise ApiError("bad_params", "このまとまりでは選べない設定です")
    # 比較が終わるまで書き込まない。全件の構成員は保持せず、変更する組の値だけを残す。
    changes = []
    layout_changed = False
    skipped = 0
    digest = hashlib.sha256(str(current_generation(conn)).encode())
    single = None
    for d in _groups(conn, kind, gid):
        single = d.token()
        digest.update(single.encode())
        if gid is not None and single != token:
            break
        if d.reason and mode == "latest":
            if gid is not None:
                raise ApiError("latest_uncertain", d.reason)
            skipped += 1
            continue
        if d.mode == mode:
            continue
        layout_changed |= mode == "latest" or d.mode == "latest"
        latest = d.latest if mode == "latest" else None
        changes.append((kind, d.key, mode, d.signature, latest["rel_path"] if latest else None,
                        latest["sha256"] if latest else None))
    if single is None or (single if gid is not None else digest.hexdigest()) != token:
        raise ApiError("groups_changed", "まとまりや選択が変わりました。もう一度一覧を開いてください")
    if mode == "pending":
        conn.executemany("DELETE FROM group_decisions WHERE kind=? AND gkey=?", (r[:2] for r in changes))
    else:
        conn.executemany("""INSERT OR REPLACE INTO group_decisions
                            (kind, gkey, mode, signature, latest_path, latest_sha) VALUES(?,?,?,?,?,?)""", changes)
    if layout_changed:
        _bump(conn)
    return {"changed": len(changes), "skipped": skipped, "layout_changed": layout_changed}


def reconcile(conn: sqlite3.Connection) -> None:
    """群の修正・再分析で構成が変わった系列を、全版を残す初期値に戻す。"""
    prior = dict(conn.execute("SELECT gkey, mode FROM group_decisions WHERE kind='series'"))
    if prior:
        for d in _groups(conn, "series"):
            if d.mode != "pending":
                prior.pop(d.key, None)
        conn.executemany("DELETE FROM group_decisions WHERE kind='series' AND gkey=?", ((k,) for k in prior))
        if "latest" in prior.values():
            _bump(conn)


def excluded(conn: sqlite3.Connection) -> set[int]:
    """旧版の写しも対象に含める。代表を変えたり写しを全部出力しても旧版を復活させない。"""
    if not conn.execute("SELECT 1 FROM group_decisions WHERE kind='series' AND mode='latest' LIMIT 1").fetchone():
        return set()
    ids: set[int] = set()
    keep: set[int] = set()
    hashes: set[str] = set()
    for d in _groups(conn, "series"):
        if d.mode == "latest" and not d.reason and d.latest:
            keep.add(d.latest["id"])
            ids.update(r["id"] for r in d.older)
            hashes.update(r["sha256"] for r in d.older if r["sha256"])
    if hashes:
        ids.update(r["id"] for r in conn.execute("SELECT id, sha256 FROM files WHERE sha256 IS NOT NULL")
                   if r["sha256"] in hashes)
    return ids - keep
