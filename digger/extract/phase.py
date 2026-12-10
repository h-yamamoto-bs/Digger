"""抽出の工程（設計 3 章・3.3）。台帳から対象を選び、ワーカーで抽出し、親プロセスで upsert する。

対象：今回の走査で見つかり、state='verified'（ハッシュの工程で読めた）で、ノイズの印が無いもの。
使い回し：src_size / src_mtime_ns / extractor_version が同じで、timeout / error 以外なら読み直さない。
timeout / error は 3 回 [仮] まで（1 回のジョブでは 1 回だけ）試す。
"""
from __future__ import annotations

import os
import sqlite3

from typing import Any

from .. import logs, platform_fs
from ..defaults import DEFAULTS
from ..ledger import BatchCommitter, dumps, utc_now
from . import quality
from .common import configure, options_from, result
from .dispatcher import extractor_version, is_supported, method_of, too_large_result
from .worker import WorkerPool

RETRY_STATUSES = ("timeout", "error")


def _needs(r: sqlite3.Row, max_attempts: int) -> bool:
    if r["status"] is None:
        return True
    if (r["src_size"] != r["size"] or r["src_mtime_ns"] != r["mtime_ns"]
            or r["extractor_version"] != extractor_version(r["ext"])):
        return True
    return r["status"] in RETRY_STATUSES and (r["attempts"] or 0) < max_attempts


def _same_source(r: sqlite3.Row) -> bool:
    return (r["status"] is not None and r["src_size"] == r["size"] and r["src_mtime_ns"] == r["mtime_ns"]
            and r["extractor_version"] == extractor_version(r["ext"]))


def write_extract(conn: sqlite3.Connection, r: sqlite3.Row, res: dict) -> None:
    attempts = ((r["attempts"] or 0) if _same_source(r) else 0) + 1
    text = res.get("text") or ""
    conn.execute(
        """INSERT INTO extracts(file_id, status, reason, method, title, title_source, text, char_count, truncated,
                                segments_json, meta_json, warnings_json, src_size, src_mtime_ns,
                                extractor_version, extracted_at, attempts)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(file_id) DO UPDATE SET status=excluded.status, reason=excluded.reason,
             method=excluded.method, title=excluded.title, title_source=excluded.title_source, text=excluded.text,
             char_count=excluded.char_count, truncated=excluded.truncated, segments_json=excluded.segments_json,
             meta_json=excluded.meta_json, warnings_json=excluded.warnings_json, src_size=excluded.src_size,
             src_mtime_ns=excluded.src_mtime_ns, extractor_version=excluded.extractor_version,
             extracted_at=excluded.extracted_at, attempts=excluded.attempts""",
        (r["id"], res["status"], res.get("reason") or "", res.get("method") or "", res.get("title") or "",
         res.get("title_source") or "", text, len(text), 1 if res.get("truncated") else 0,
         dumps(res.get("segments") or []), dumps(res.get("meta") or {}), dumps(res.get("warnings") or []),
         r["size"], r["mtime_ns"], extractor_version(r["ext"]), utc_now(), attempts))


def extract_phase(conn: sqlite3.Connection, root: str, gen: int, progress: Any,
                  settings: dict[str, Any] | None = None, workers: int | None = None,
                  func: str | None = None) -> dict:
    """func は抽出関数の "モジュール:関数"（試験で打ち切りを確かめるときだけ使う）。"""
    s = settings or DEFAULTS
    opts = options_from(s)
    configure(opts)  # 親で書く too_large / unsupported の判定にも同じ設定を使う
    rows = conn.execute(
        """SELECT f.id, f.rel_path, f.ext, f.size, f.mtime_ns,
                  e.status, e.src_size, e.src_mtime_ns, e.extractor_version, e.attempts
           FROM files f LEFT JOIN extracts e ON e.file_id = f.id
           WHERE f.seen_gen=? AND f.state='verified' AND f.noise IS NULL
           ORDER BY f.rel_path""", (gen,)).fetchall()
    todo = [r for r in rows if _needs(r, int(s["max_attempts"]))]
    total = len(todo)
    progress.update(phase="extract", done=0, total=total, current="")
    batch = BatchCommitter(conn, rows=int(s["commit_every_rows"]), seconds=float(s["commit_every_seconds"]),
                           on_commit=progress.check)
    stats = {"extracted": 0, "reused": len(rows) - total, "changed": 0}
    lib_total: dict[str, int] = {}     # ライブラリの出した注意（種類 → 件数）。端末へは出さず、最後にログへ要約する
    lib_files: dict[str, int] = {}
    done = 0

    def finish(r: sqlite3.Row, res: dict) -> None:
        nonlocal done
        done += 1
        if not res.get("method"):
            res["method"] = method_of(r["ext"])
        try:
            st = platform_fs.lstat(os.path.join(root, r["rel_path"]))
            changed = st.st_size != r["size"] or st.st_mtime_ns != r["mtime_ns"]
        except OSError:
            changed = False  # 消えた等は次の走査で分かる。結果はそのまま残す
        if changed:
            conn.execute("""UPDATE files SET state='pending', reason='changed_during_scan', partial_hash=NULL,
                            sha256=NULL, hash_state='none', attempts=attempts+1, last_attempt_at=? WHERE id=?""",
                         (utc_now(), r["id"]))
            stats["changed"] += 1
        else:
            lib = (res.get("meta") or {}).get("lib_messages")
            if isinstance(lib, dict):
                for k, v in lib.items():
                    lib_total[k] = lib_total.get(k, 0) + int(v)
                    lib_files[k] = lib_files.get(k, 0) + 1
            write_extract(conn, r, res)
            full = (res.get("meta") or {}).get("file_sha256")
            if isinstance(full, dict) and full.get("size") == r["size"] and full.get("mtime_ns") == r["mtime_ns"]:
                # 走査で照合値を取らなかったファイル（大きさが重ならない）にも、抽出で読んだ中身の照合値を残す
                conn.execute("UPDATE files SET sha256=? WHERE id=? AND sha256 IS NULL AND size=? AND mtime_ns=?",
                             (full["sha256"], r["id"], r["size"], r["mtime_ns"]))
            stats["extracted"] += 1
            if res["status"] in ("error", "timeout"):
                progress.add_failed()
                logs.get("extract").warning("抽出できません：%s（%s：%s）", r["rel_path"], res["status"],
                                            res.get("reason") or "")
        progress.update(done=done, current=r["rel_path"])
        batch.tick()

    # ワーカーに渡すまでもないもの（未対応の形式、大きすぎる）は親で書く
    to_workers = []
    for r in todo:
        if not is_supported(r["ext"]):
            finish(r, quality.apply(result("unsupported", "")))
        elif (r["size"] or 0) > int(s["max_extract_bytes"]):
            finish(r, too_large_result(r["ext"]))
        else:
            to_workers.append(r)
    batch.flush()

    if to_workers:
        kw = {"func": func} if func else {}
        with WorkerPool(workers, timeout=float(s["extract_timeout_seconds"]),
                        recycle_after=int(s["worker_recycle_after"]), **kw) as pool:
            tasks = ((r, (os.path.join(root, r["rel_path"]), r["ext"], r["size"], opts)) for r in to_workers)
            for r, res in pool.imap(tasks):
                finish(r, res)
            stats["worker_restarts"] = pool.restarts
    batch.flush()
    if lib_total:
        log = logs.get("extract")
        log.info("読み取りに使う部品の注意：%s 種類、計 %s 件（本文は記録しない）", len(lib_total), sum(lib_total.values()))
        for k, v in sorted(lib_total.items(), key=lambda kv: -kv[1])[:30]:
            log.info("  %s 件（%s ファイル）：%s", v, lib_files[k], k)
        stats["library_messages"] = sum(lib_total.values())
    return stats
