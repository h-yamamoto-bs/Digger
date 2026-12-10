"""列挙（設計 3.1）。全フォルダ・全ファイルを台帳に upsert する。中身は読まない。"""
from __future__ import annotations

import os
import stat as statmod
import sqlite3
from collections import defaultdict
from typing import Any

from .. import logs, platform_fs
from ..defaults import DEFAULTS
from ..ledger import BatchCommitter, utc_now

# 飛ばすフォルダ（設計 3.1）。行は残す（skipped / out_of_scope）。
SYSTEM_EXCLUDE_DIRS = {"$recycle.bin", "system volume information"}
# Digger 自身が対象の直下に作るフォルダ（設計 7.1・7.5）
DIGGER_ROOT_DIRS = {"_digger隔離", "_digger整理"}

# ノイズの印（設計 3.1）
# 判定の担当が足したもの：OS・アプリが自動で作るもの、ダウンロード途中、実行できるスクリプト
NOISE_SYSTEM_EXTS = {".bat", ".cmd", ".exe", ".dll", ".msi", ".com", ".scr", ".sys", ".ps1", ".vbs", ".lnk", ".url",
                     ".js", ".jse", ".vbe", ".wsf", ".wsh", ".hta", ".jar", ".reg", ".cpl", ".msc", ".inf", ".ocx",
                     ".drv", ".pif", ".ini", ".db", ".lock", ".icns", ".cab", ".msp", ".appref-ms"}
NOISE_TEMP_NAMES = {"thumbs.db", "ehthumbs.db", "ehthumbs_vista.db", "desktop.ini", ".ds_store", "icon\r",
                    ".localized", ".directory", "folder.jpg", "albumartsmall.jpg", ".spotlight-v100", ".trashes",
                    ".fseventsd", ".temporaryitems", ".apdisk", ".volumeicon.icns", "~lock.tmp", "zone.identifier"}
NOISE_TEMP_EXTS = {".tmp", ".temp", ".bak", ".asd", ".wbk", ".xlk", ".~tmp", ".crdownload", ".part", ".partial",
                   ".download", ".opdownload", ".!ut", ".swp", ".swo", ".lck", ".laccdb", ".ldb", ".owner", ".cache",
                   ".dmp", ".log1", ".log2", ".etl"}
# ~WRL0001.tmp・~WRD0001.tmp（Word）、~DF1234.tmp は .tmp で入る


def split_ext(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    return ext


def noise_of(name: str, ext: str) -> str | None:
    low = name.lower()
    if name.startswith("~$") or low in NOISE_TEMP_NAMES or ext in NOISE_TEMP_EXTS:
        return "temp"
    if ext in NOISE_SYSTEM_EXTS:
        return "system"
    if low.startswith(".~lock.") and low.endswith("#"):
        return "temp"   # LibreOffice のロックファイル（判定の担当が足した）
    if name.startswith("._") or low.startswith(".~") or low.endswith("~") or low.endswith(":zone.identifier"):
        return "temp"   # macOS の付随ファイル（AppleDouble）、エディタのバックアップ
    if low.startswith("~") and ext in (".tmp", ""):
        return "temp"
    return None


def is_excluded_dir(name: str, rel_parent: str) -> bool:
    low = name.casefold()
    if low in SYSTEM_EXCLUDE_DIRS:
        return True
    return rel_parent == "" and low in DIGGER_ROOT_DIRS


def _join(rel_dir: str, name: str) -> str:
    return name if rel_dir == "" else rel_dir + "/" + name


def upsert_folder(conn: sqlite3.Connection, gen: int, rel: str, name: str, parent_id: int | None,
                  st: os.stat_result | None, state: str, reason: str | None) -> int:
    ctime = platform_fs.birth_ns(st) if st else None
    mtime = st.st_mtime_ns if st else None
    key = platform_fs.file_key(st, rel) if st else "path:" + rel
    row = conn.execute(
        """INSERT INTO folders(rel_path, name, parent_id, ctime_ns, mtime_ns, state, reason, seen_gen, folder_key)
           VALUES(?,?,?,?,?,?,?,?,?)
           ON CONFLICT(rel_path) DO UPDATE SET name=excluded.name, parent_id=excluded.parent_id,
             ctime_ns=excluded.ctime_ns, mtime_ns=excluded.mtime_ns, state=excluded.state,
             reason=excluded.reason, seen_gen=excluded.seen_gen, folder_key=excluded.folder_key
           RETURNING id""",
        (rel, name, parent_id, ctime, mtime, state, reason, gen, key)).fetchone()
    return int(row[0])


_RESET_HASH = "partial_hash=NULL, sha256=NULL, hash_state='none'"


def upsert_file(conn: sqlite3.Connection, gen: int, folder_id: int, rel: str, name: str,
                st: os.stat_result | None, forced_state: tuple[str, str] | None = None) -> None:
    """1 ファイルを upsert する。サイズと更新時刻が前回と同じならハッシュ・状態を使い回す（設計 3 章）。"""
    ext = split_ext(name)
    noise = noise_of(name, ext)
    if st is None:
        size = mtime = ctime = None
        key = "path:" + rel
        attrs = 0
        skip = forced_state
    else:
        size, mtime, ctime = st.st_size, st.st_mtime_ns, platform_fs.birth_ns(st)
        key = platform_fs.file_key(st, rel)
        attrs = platform_fs.attrs_of(st)
        if forced_state:
            skip = forced_state
        else:
            r = platform_fs.skip_reason(st)
            if r:
                skip = ("skipped", r)
            elif size == 0:
                skip = ("skipped", "zero_byte")
            else:
                skip = None

    row = conn.execute("SELECT id, size, mtime_ns, state, reason FROM files WHERE rel_path=?", (rel,)).fetchone()
    common = (folder_id, name, ext, size, mtime, ctime, key, attrs, noise, gen)
    if row is None:
        if skip:
            conn.execute(
                """INSERT INTO files(folder_id, name, ext, size, mtime_ns, ctime_ns, file_key, attrs, noise, seen_gen,
                                     rel_path, state, reason, hash_state, attempts)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'none',0)""",
                common + (rel, skip[0], skip[1]))
            return
        # 改名・移動（同じ安定キー・同じサイズと更新時刻の前回の行）ならハッシュと抽出を引き継ぐ
        prev = None
        if not key.startswith("path:"):
            prev = conn.execute(
                """SELECT id, partial_hash, sha256, hash_state FROM files
                   WHERE file_key=? AND size=? AND mtime_ns=? AND state='verified' AND seen_gen<? LIMIT 1""",
                (key, size, mtime, gen)).fetchone()
        if prev:
            cur = conn.execute(
                """INSERT INTO files(folder_id, name, ext, size, mtime_ns, ctime_ns, file_key, attrs, noise, seen_gen,
                                     rel_path, state, reason, hash_state, partial_hash, sha256, attempts)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,'verified',NULL,?,?,?,0)""",
                common + (rel, prev["hash_state"], prev["partial_hash"], prev["sha256"]))
            new_id = cur.lastrowid
            conn.execute(
                """INSERT OR REPLACE INTO extracts(file_id, status, reason, method, title, title_source, text, char_count,
                       truncated, segments_json, meta_json, warnings_json, src_size, src_mtime_ns, extractor_version,
                       extracted_at, attempts)
                   SELECT ?, status, reason, method, title, title_source, text, char_count, truncated, segments_json,
                       meta_json, warnings_json, src_size, src_mtime_ns, extractor_version, extracted_at, attempts
                   FROM extracts WHERE file_id=?""", (new_id, prev["id"]))
        else:
            conn.execute(
                """INSERT INTO files(folder_id, name, ext, size, mtime_ns, ctime_ns, file_key, attrs, noise, seen_gen,
                                     rel_path, state, reason, hash_state, attempts)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,'pending',NULL,'none',0)""",
                common + (rel,))
        return

    set_common = ("folder_id=?, name=?, ext=?, size=?, mtime_ns=?, ctime_ns=?, file_key=?, attrs=?, noise=?, "
                  "seen_gen=?")
    if skip:
        conn.execute(f"UPDATE files SET {set_common}, state=?, reason=?, {_RESET_HASH} WHERE id=?",
                     common + (skip[0], skip[1], row["id"]))
        return
    changed = row["size"] != size or row["mtime_ns"] != mtime
    if changed or row["state"] == "skipped":
        # 中身が変わった、または前回は読まなかった（見つからなかった等）→ 読み直す
        conn.execute(f"UPDATE files SET {set_common}, state='pending', reason=NULL, attempts=0, {_RESET_HASH} "
                     "WHERE id=?", common + (row["id"],))
    else:
        conn.execute(f"UPDATE files SET {set_common} WHERE id=?", common + (row["id"],))


def enumerate_tree(conn: sqlite3.Connection, root: str, gen: int, progress: Any,
                   settings: dict[str, Any] | None = None) -> dict:
    """ルート以下を列挙して upsert する。同じ世代でやり直しても結果は同じ（upsert）。"""
    s = settings or DEFAULTS
    batch = BatchCommitter(conn, rows=int(s["commit_every_rows"]), seconds=float(s["commit_every_seconds"]),
                           on_commit=progress.check)
    root = os.path.abspath(root)
    root_st = platform_fs.lstat(root)
    root_id = upsert_folder(conn, gen, "", os.path.basename(root.rstrip(os.sep)) or root, None, root_st,
                            "pending", None)
    stack: list[tuple[str, str, int]] = [(root, "", root_id)]
    n_files = n_dirs = 0
    progress.update(phase="enumerate", done=0, total=None, current="")
    while stack:
        abs_dir, rel_dir, fid = stack.pop()
        try:
            with os.scandir(platform_fs.long_path(abs_dir)) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            reason = platform_fs.reason_from_oserror(exc)
            logs.get("scan").warning("フォルダを開けません：%s（%s: %s）", rel_dir or "（対象フォルダ）", reason, exc)
            conn.execute("UPDATE folders SET state='failed', reason=? WHERE id=?", (reason, fid))
            batch.tick()
            continue
        subdirs: list[tuple[str, str, int]] = []
        for e in entries:
            rel = _join(rel_dir, e.name)
            abs_p = os.path.join(abs_dir, e.name)
            try:
                st = platform_fs.lstat(abs_p)
            except OSError as exc:
                reason = platform_fs.reason_from_oserror(exc)
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                except OSError:
                    is_dir = False
                if is_dir:
                    upsert_folder(conn, gen, rel, e.name, fid, None, "failed", reason)
                    n_dirs += 1
                else:
                    upsert_file(conn, gen, fid, rel, e.name, None, ("failed", reason))
                    n_files += 1
                batch.tick()
                continue
            if platform_fs.is_link_like(st):
                if os.path.isdir(abs_p):
                    upsert_folder(conn, gen, rel, e.name, fid, st, "skipped", "reparse_point")
                    n_dirs += 1
                else:
                    upsert_file(conn, gen, fid, rel, e.name, st, ("skipped", "reparse_point"))
                    n_files += 1
            elif statmod.S_ISDIR(st.st_mode):
                n_dirs += 1
                if is_excluded_dir(e.name, rel_dir):
                    upsert_folder(conn, gen, rel, e.name, fid, st, "skipped", "out_of_scope")
                else:
                    cid = upsert_folder(conn, gen, rel, e.name, fid, st, "pending", None)
                    subdirs.append((abs_p, rel, cid))
            elif statmod.S_ISREG(st.st_mode):
                upsert_file(conn, gen, fid, rel, e.name, st)
                n_files += 1
            else:  # デバイス・パイプなど
                upsert_file(conn, gen, fid, rel, e.name, st, ("skipped", "unsupported"))
                n_files += 1
            progress.update(done=n_files, current=rel)
            batch.tick()
        conn.execute("UPDATE folders SET state='verified', reason=NULL WHERE id=? AND state='pending'", (fid,))
        stack.extend(reversed(subdirs))
        batch.tick()
    batch.flush()
    finish_enumeration(conn, gen)
    return {"files": n_files, "folders": n_dirs + 1}


def finish_enumeration(conn: sqlite3.Connection, gen: int) -> None:
    """見つからなかった行に印を付け（消さない）、フォルダの件数を数え直す。"""
    now = utc_now()
    conn.execute("""UPDATE files SET state='skipped', reason='not_found_during_scan', last_attempt_at=?
                    WHERE seen_gen < ? AND (reason IS NULL OR reason != 'not_found_during_scan')""", (now, gen))
    conn.execute("""UPDATE folders SET state='skipped', reason='not_found_during_scan'
                    WHERE seen_gen < ? AND (reason IS NULL OR reason != 'not_found_during_scan')""", (gen,))
    recount_folders(conn, gen)
    conn.commit()


def recount_folders(conn: sqlite3.Connection, gen: int) -> None:
    folders = conn.execute("SELECT id, parent_id, rel_path FROM folders WHERE seen_gen=?", (gen,)).fetchall()
    direct = defaultdict(int)
    for fid, cnt in conn.execute("SELECT folder_id, COUNT(*) FROM files WHERE seen_gen=? GROUP BY folder_id", (gen,)):
        direct[fid] = cnt
    desc = {f["id"]: direct.get(f["id"], 0) for f in folders}
    parent = {f["id"]: f["parent_id"] for f in folders}

    def depth(rel: str) -> int:
        return 0 if rel == "" else rel.count("/") + 1

    for f in sorted(folders, key=lambda r: depth(r["rel_path"]), reverse=True):
        p = parent[f["id"]]
        if p is not None and p in desc:
            desc[p] += desc[f["id"]]
    conn.executemany("UPDATE folders SET direct_files=?, desc_files=? WHERE id=?",
                     [(direct.get(fid, 0), desc[fid], fid) for fid in desc])
