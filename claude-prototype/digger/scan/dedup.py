"""完全重複（設計 3.2・4.2）：サイズ → 部分ハッシュ → SHA-256 の 3 段階と、dup 群の登録。"""
from __future__ import annotations

import os
import sqlite3
from collections import Counter, defaultdict

from typing import Any

from .. import logs, platform_fs
from ..defaults import DEFAULTS
from ..ledger import BatchCommitter, dumps, utc_now
from . import hashing

# ハッシュを取る対象：今回の走査で見つかった・0 バイトでない・読まない印が無い・打ち切っていない
ELIGIBLE = ("seen_gen=:gen AND size > 0 AND state != 'skipped' "
            "AND NOT (state='failed' AND attempts >= :maxa)")


def _fail(conn: sqlite3.Connection, fid: int, reason: str) -> None:
    if reason == "not_found_during_scan":
        conn.execute("""UPDATE files SET state='skipped', reason=?, hash_state='none', partial_hash=NULL, sha256=NULL,
                        last_attempt_at=? WHERE id=?""", (reason, utc_now(), fid))
        return
    conn.execute("""UPDATE files SET state='failed', reason=?, hash_state='failed', attempts=attempts+1,
                    last_attempt_at=? WHERE id=?""", (reason, utc_now(), fid))


def _changed(conn: sqlite3.Connection, fid: int, exc: hashing.Changed, max_attempts: int) -> None:
    row = conn.execute("SELECT attempts FROM files WHERE id=?", (fid,)).fetchone()
    attempts = (row[0] or 0) + 1
    state = "failed" if attempts >= max_attempts else "pending"
    conn.execute("""UPDATE files SET state=?, reason='changed_during_scan', size=?, mtime_ns=?, partial_hash=NULL,
                    sha256=NULL, hash_state=?, attempts=?, last_attempt_at=? WHERE id=?""",
                 (state, exc.size, exc.mtime_ns, "failed" if state == "failed" else "none", attempts,
                  utc_now(), fid))


def _ok(conn: sqlite3.Connection, fid: int, **cols: Any) -> None:
    sets = ", ".join(f"{k}=?" for k in cols)
    conn.execute(f"""UPDATE files SET {sets}, reason=NULL,
                     state=CASE WHEN state='failed' THEN 'pending' ELSE state END WHERE id=?""",
                 tuple(cols.values()) + (fid,))


def hash_phase(conn: sqlite3.Connection, root: str, gen: int, progress: Any,
               settings: dict[str, Any] | None = None) -> dict:
    s = settings or DEFAULTS
    maxa = int(s["max_attempts"])
    part = int(s["partial_hash_bytes"])
    hash_all = bool(s.get("hash_all_files", True))
    q = {"gen": gen, "maxa": maxa}
    batch = BatchCommitter(conn, rows=int(s["commit_every_rows"]), seconds=float(s["commit_every_seconds"]),
                           on_commit=progress.check)
    tried_failed: set[int] = set()  # 1 回のジョブで同じファイルを何度も試さない
    stats: Counter[str] = Counter()
    for _round in range(maxa):
        # 段 2：同じサイズが 2 件以上ある群の、部分ハッシュの無いもの
        todo = conn.execute(
            f"""SELECT id, rel_path, size, mtime_ns FROM files WHERE {ELIGIBLE} AND partial_hash IS NULL
                AND size IN (SELECT size FROM files WHERE {ELIGIBLE} GROUP BY size HAVING COUNT(*) > 1)
                ORDER BY id""", q).fetchall()
        todo = [r for r in todo if r["id"] not in tried_failed]
        progress.update(phase="hash", done=0, total=len(todo), current="")
        for i, r in enumerate(todo):
            path = os.path.join(root, r["rel_path"])
            progress.update(done=i, current=r["rel_path"])
            try:
                p, full = hashing.partial_hash(path, r["size"], r["mtime_ns"], part)
                if full:
                    _ok(conn, r["id"], partial_hash=p, sha256=full)
                else:
                    _ok(conn, r["id"], partial_hash=p)
                stats["partial"] += 1
            except hashing.Changed as exc:
                _changed(conn, r["id"], exc, maxa)
                stats["changed"] += 1
            except OSError as exc:
                reason = platform_fs.reason_from_oserror(exc)
                logs.get("scan").warning("中身の照合値を取れません：%s（%s: %s）", r["rel_path"], reason, exc)
                _fail(conn, r["id"], reason)
                tried_failed.add(r["id"])
                progress.add_failed()
            batch.tick()
        batch.flush()

        # 段 3：部分ハッシュが一致する群の、SHA-256 の無いもの
        if hash_all:
            # 全件の照合値（設定 hash_all_files）：重なりの無いファイルも中身全体の SHA-256 を取る
            todo = conn.execute(f"SELECT id, rel_path, size, mtime_ns FROM files WHERE {ELIGIBLE} AND sha256 IS NULL "
                                "ORDER BY id", q).fetchall()
        else:
            todo = conn.execute(
                f"""SELECT id, rel_path, size, mtime_ns FROM files WHERE {ELIGIBLE} AND sha256 IS NULL
                    AND partial_hash IS NOT NULL
                    AND (size, partial_hash) IN (SELECT size, partial_hash FROM files
                         WHERE {ELIGIBLE} AND partial_hash IS NOT NULL GROUP BY size, partial_hash HAVING COUNT(*) > 1)
                    ORDER BY id""", q).fetchall()
        todo = [r for r in todo if r["id"] not in tried_failed]
        progress.update(phase="hash_full", done=0, total=len(todo), current="")
        for i, r in enumerate(todo):
            path = os.path.join(root, r["rel_path"])
            progress.update(done=i, current=r["rel_path"])
            try:
                _ok(conn, r["id"], sha256=hashing.full_hash(path, r["size"], r["mtime_ns"]))
                stats["full"] += 1
            except hashing.Changed as exc:
                _changed(conn, r["id"], exc, maxa)
                stats["changed"] += 1
            except OSError as exc:
                reason = platform_fs.reason_from_oserror(exc)
                logs.get("scan").warning("中身の照合値を取れません：%s（%s: %s）", r["rel_path"], reason, exc)
                _fail(conn, r["id"], reason)
                tried_failed.add(r["id"])
                progress.add_failed()
            batch.tick()
        batch.flush()

        n_changed = conn.execute(f"SELECT COUNT(*) FROM files WHERE {ELIGIBLE} AND state='pending' "
                                 "AND reason='changed_during_scan'", q).fetchone()[0]
        if not n_changed:
            break
    finalize_hash_states(conn, gen, maxa)
    stats["dup_groups"] = register_dup_groups(conn, gen)
    conn.commit()
    return dict(stats)


def finalize_hash_states(conn: sqlite3.Connection, gen: int, max_attempts: int) -> None:
    """読めたファイルを verified にし、どの段で重複なしと確定したかを hash_state に書く。"""
    rows = conn.execute(f"""SELECT id, size, partial_hash, sha256, state, reason, hash_state FROM files
                            WHERE {ELIGIBLE} AND state != 'failed'""",
                        {"gen": gen, "maxa": max_attempts}).fetchall()
    size_n = Counter(r["size"] for r in rows)
    part_n = Counter((r["size"], r["partial_hash"]) for r in rows if r["partial_hash"])
    updates = []
    for r in rows:
        if r["state"] == "pending" and r["reason"] == "changed_during_scan":
            continue  # 次のジョブで読み直す
        if size_n[r["size"]] == 1:
            hs = "unique_size"
        elif r["partial_hash"] is None:
            continue  # まだ読んでいない（中止された）
        elif part_n[(r["size"], r["partial_hash"])] == 1:
            hs = "unique_partial"
        elif r["sha256"]:
            hs = "full"
        else:
            continue
        if r["state"] != "verified" or r["hash_state"] != hs or r["reason"] is not None:
            updates.append((hs, r["id"]))
    conn.executemany("UPDATE files SET state='verified', reason=NULL, hash_state=? WHERE id=?", updates)


def _rep_key(r: sqlite3.Row) -> tuple[int, int, str]:
    rel = r["rel_path"]
    return (rel.count("/"), r["mtime_ns"] or 0, rel)


def register_dup_groups(conn: sqlite3.Connection, gen: int) -> int:
    """SHA-256 が一致する 2 件以上を dup 群にする（gkey = SHA-256）。ノイズと 0 バイトは入れない（設計 3.2）。"""
    rows = conn.execute("""SELECT id, rel_path, name, size, mtime_ns, sha256 FROM files
                           WHERE seen_gen=? AND state='verified' AND hash_state='full' AND sha256 IS NOT NULL
                             AND noise IS NULL AND size > 0""", (gen,)).fetchall()
    by_hash: dict[str, list] = defaultdict(list)
    for r in rows:
        by_hash[r["sha256"]].append(r)
    groups = {h: sorted(m, key=_rep_key) for h, m in by_hash.items() if len(m) >= 2}

    existing = {r["gkey"]: r["id"] for r in conn.execute("SELECT id, gkey FROM groups WHERE kind='dup'")}
    stale = [gid for gk, gid in existing.items() if gk not in groups]
    for gid in stale:
        conn.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        conn.execute("DELETE FROM groups WHERE id=?", (gid,))

    for h, members in groups.items():
        n = len(members)
        size = members[0]["size"]
        rep = members[0]
        evidence = {"type": "sha256", "strength": "certain",
                    "text": f"中身の照合値が一致（中身が完全に同じ。{n} 件、各 {size:,} バイト）",
                    "reclaimable_bytes": (n - 1) * size}
        if h in existing:
            gid = existing[h]
            conn.execute("""UPDATE groups SET auto_name=?, evidence_json=?, file_count=?, total_bytes=?
                            WHERE id=?""", (rep["name"], dumps(evidence), n, n * size, gid))
            conn.execute("DELETE FROM group_members WHERE group_id=?", (gid,))
        else:
            gid = conn.execute("""INSERT INTO groups(kind, gkey, auto_name, user_name, status, evidence_json,
                                    file_count, total_bytes, run_id)
                                  VALUES('dup', ?, ?, NULL, 'auto', ?, ?, ?, NULL)""",
                               (h, rep["name"], dumps(evidence), n, n * size)).lastrowid
        conn.executemany(
            "INSERT INTO group_members(group_id, file_id, role, evidence_json, source) VALUES(?,?,?,?, 'auto')",
            [(gid, m["id"], "rep" if i == 0 else "member",
              dumps({"type": "sha256", "strength": "certain",
                     "text": "代表（最も浅いパス、同じ深さなら更新が最も古いもの）" if i == 0
                     else "中身が代表と完全に同じ（中身の照合値が一致）"}))
             for i, m in enumerate(members)])
    return len(groups)
