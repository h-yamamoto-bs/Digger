"""棚卸しの集計。画面（inventory_summary）と調査結果 JSON は、どちらもこの関数の結果を使う（設計 1.3 の 6）。

数え方：
- 対象は「今回の走査で見つかったファイル」（ビュー current_files）。前回まであって今回見つからなかったものは
  missing_count に別に数える。
- 未解析（unanalyzed）は、ノイズの印が無いファイルのうち、state が failed/skipped/pending のもの（理由はその reason）、
  または抽出の status が ok 以外・未抽出のもの（理由は抽出の status、未抽出は not_extracted）。設計 1.3 の 2。
- ノイズの印が付いたファイルは未解析にも未分類にも数えず、noise に数える。
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import datetime

from .ledger import all_meta, current_generation, loads


def year_of(ns: int | None) -> str:
    if not ns:
        return "不明"
    try:
        return str(datetime.fromtimestamp(ns / 1e9).year)
    except (OverflowError, OSError, ValueError):
        return "不明"


def top_of(rel_path: str) -> str:
    return rel_path.split("/", 1)[0] if "/" in rel_path else "（直下）"


def unanalyzed_reason(state: str, reason: str | None, extract_status: str | None) -> str | None:
    """未解析ならその理由、解析できたなら None。"""
    if state in ("failed", "skipped"):
        return reason or state
    if state == "pending":
        return reason or "pending"
    if extract_status is None:
        return "not_extracted"
    if extract_status != "ok":
        return extract_status
    return None


def _ext_rows(counter: Counter[str], bytes_: Counter[str]) -> list[dict]:
    return [{"ext": k or "（なし）", "count": v, "bytes": bytes_[k]}
            for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0] or ""))]


def summary(conn: sqlite3.Connection) -> dict:
    meta = all_meta(conn)
    gen = current_generation(conn)
    rows = conn.execute(
        """SELECT f.id, f.rel_path, f.ext, f.size, f.mtime_ns, f.state, f.reason, f.noise,
                  e.status AS x_status, e.warnings_json AS x_warn
           FROM files f LEFT JOIN extracts e ON e.file_id = f.id
           WHERE f.seen_gen = ?""", (gen,))

    by_ext: Counter[str] = Counter()
    by_ext_b: Counter[str] = Counter()
    by_top: Counter[str] = Counter()
    by_top_b: Counter[str] = Counter()
    by_year: Counter[str] = Counter()
    by_year_b: Counter[str] = Counter()
    by_state: Counter[str] = Counter()
    by_reason: Counter[str] = Counter()
    noise_n: Counter[str] = Counter()
    noise_b: Counter[str] = Counter()
    noise_ext: dict[str, Counter[str]] = {"system": Counter(), "temp": Counter()}
    noise_extb: dict[str, Counter[str]] = {"system": Counter(), "temp": Counter()}
    x_status: Counter[str] = Counter()
    x_warn: Counter[str] = Counter()
    unanalyzed: Counter[str] = Counter()
    total_bytes = 0
    zero_byte = 0
    analyzable_ids: set[int] = set()
    # 各行は一度だけ使う。全件のパスや警告 JSON をリストに展開しない。
    for fid, path, ext, size, mtime, state, reason, noise_kind, status, warnings in rows:
        size = size or 0
        total_bytes += size
        by_ext[ext] += 1
        by_ext_b[ext] += size
        t = top_of(path)
        by_top[t] += 1
        by_top_b[t] += size
        y = year_of(mtime)
        by_year[y] += 1
        by_year_b[y] += size
        by_state[state] += 1
        if reason:
            by_reason[reason] += 1
        if reason == "zero_byte":
            zero_byte += 1
        if noise_kind in noise_ext:
            noise_n[noise_kind] += 1
            noise_b[noise_kind] += size
            noise_ext[noise_kind][ext] += 1
            noise_extb[noise_kind][ext] += size
            continue
        if status:
            x_status[status] += 1
            if warnings and warnings != "[]":
                for w in loads(warnings, []) or []:
                    x_warn[w] += 1
        ur = unanalyzed_reason(state, reason, status)
        if ur:
            unanalyzed[ur] += 1
        else:
            analyzable_ids.add(fid)

    noise = {k: {"count": noise_n[k], "bytes": noise_b[k], "by_ext": _ext_rows(noise_ext[k], noise_extb[k])}
             for k in ("system", "temp")}

    dup = conn.execute(
        """SELECT COUNT(*) AS groups, COALESCE(SUM(file_count),0) AS files,
                  COALESCE(SUM(total_bytes - total_bytes / file_count),0) AS reclaim
           FROM groups WHERE kind='dup' AND file_count > 0""").fetchone()

    folders = conn.execute("SELECT COUNT(*) FROM folders WHERE seen_gen=?", (gen,)).fetchone()[0]
    empty_folders = conn.execute(
        """SELECT COUNT(*) FROM folders d WHERE d.seen_gen=? AND d.state='verified' AND COALESCE(d.direct_files,0)=0
           AND NOT EXISTS (SELECT 1 FROM folders c WHERE c.parent_id=d.id AND c.seen_gen=?)""",
        (gen, gen)).fetchone()[0]
    folder_states = Counter(dict(conn.execute(
        "SELECT state, COUNT(*) FROM folders WHERE seen_gen=? GROUP BY state", (gen,)).fetchall()))
    folder_reasons = Counter(dict(conn.execute(
        "SELECT reason, COUNT(*) FROM folders WHERE seen_gen=? AND reason IS NOT NULL GROUP BY reason",
        (gen,)).fetchall()))
    missing = conn.execute("SELECT COUNT(*) FROM files WHERE seen_gen<? AND reason='not_found_during_scan'",
                           (gen,)).fetchone()[0]

    # 未分類（設計 1.3 の 2）：分析が一度でも走っていれば数える。まだなら None。
    has_analysis = conn.execute("SELECT COUNT(*) FROM analysis_runs WHERE finished_at IS NOT NULL").fetchone()[0] > 0
    unclassified = term_only = None
    if has_analysis:
        # 各ファイルの全所属を持つ代わりに、主なまとまりに入った番号を候補から除く。
        terms: set[int] = set()
        main = {"dup", "series", "case", "template"}
        for fid, kind in conn.execute(
                """SELECT m.file_id, g.kind FROM group_members m JOIN groups g ON g.id=m.group_id
                   WHERE COALESCE(g.status,'auto') NOT IN ('dismissed','candidate')"""):
            if kind in main:
                analyzable_ids.discard(fid)
            elif kind == "term":
                terms.add(fid)
        unclassified = len(analyzable_ids)
        term_only = len(analyzable_ids & terms)

    group_counts = {k: {"groups": g, "files": f} for k, g, f in conn.execute(
        """SELECT g.kind, COUNT(DISTINCT g.id), COUNT(DISTINCT m.file_id) FROM groups g
           LEFT JOIN group_members m ON m.group_id=g.id
           WHERE COALESCE(g.status,'auto') NOT IN ('dismissed','candidate') GROUP BY g.kind""")}

    file_count = sum(by_state.values())
    totals = {
        "file_count": file_count,
        "total_bytes": total_bytes,
        "folder_count": folders,
        "empty_folder_count": empty_folders,
        "verified_count": by_state.get("verified", 0),
        "failed_count": by_state.get("failed", 0),
        "skipped_count": by_state.get("skipped", 0),
        "pending_count": by_state.get("pending", 0),
        "zero_byte_count": zero_byte,
        "duplicate_group_count": dup["groups"],
        "duplicate_file_count": dup["files"],
        "reclaimable_bytes": dup["reclaim"],
        "unreadable_count": by_state.get("failed", 0) + by_state.get("skipped", 0),
        "unanalyzed_count": sum(unanalyzed.values()),
        "unclassified_count": unclassified,
        "term_only_count": term_only,
        "noise_count": noise_n["system"] + noise_n["temp"],
        "missing_count": missing,
    }
    return {
        "scan": {
            "session_id": meta.get("session_id"),
            "root": meta.get("root"),
            "scan_generation": gen,
            "phase": meta.get("phase"),
            "completed": meta.get("scan_completed") == "1",
            "started_at": meta.get("scan_started_at") or None,
            "finished_at": meta.get("scan_finished_at") or None,
            "extractor_version": meta.get("extractor_version"),
            "rule_version": meta.get("rule_version"),
        },
        "totals": totals,
        "by_ext": _ext_rows(by_ext, by_ext_b),
        "by_top": [{"name": k, "count": v, "bytes": by_top_b[k]}
                   for k, v in sorted(by_top.items(), key=lambda kv: (-kv[1], kv[0]))],
        "by_year": [{"year": k, "count": by_year[k], "bytes": by_year_b[k]} for k in sorted(by_year)],
        "by_state": dict(sorted(by_state.items())),
        "by_reason": dict(sorted(by_reason.items())),
        "folders": {"by_state": dict(sorted(folder_states.items())),
                    "by_reason": dict(sorted(folder_reasons.items()))},
        "noise": noise,
        "extract": {"by_status": dict(sorted(x_status.items())), "by_warning": dict(sorted(x_warn.items()))},
        "unanalyzed": {"total": sum(unanalyzed.values()), "by_reason": dict(sorted(unanalyzed.items()))},
        "groups": group_counts,
    }
