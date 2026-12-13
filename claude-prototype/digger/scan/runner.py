"""走査ジョブ（設計 3 章）：列挙 → ハッシュ → 抽出。meta.phase に今の工程を持ち、中断したらそこから再開する。

- 前回の走査が終わっていれば（phase が enumerate / hash / extract 以外）、scan_generation を 1 つ上げて全列挙する。
- 終わっていなければ同じ世代のまま、止まった工程から続ける（各工程は upsert なのでやり直しても結果は同じ）。
- params: extract（既定 True）、workers、timeout、restart（True なら中断中でも新しい世代で始め直す）
"""
from __future__ import annotations

import os

from typing import Any

from .. import defaults, logs
from ..errors import ApiError
from ..extract.dispatcher import EXTRACTOR_VERSION
from ..extract.phase import extract_phase
from ..ledger import current_generation, get_meta, set_meta, utc_now
from .dedup import hash_phase
from .walker import enumerate_tree

PHASES = ("enumerate", "hash", "extract")
MAX_ROUNDS = 3


def run_scan(ctx: Any, params: dict, progress: Any) -> dict:
    conn = ctx.conn
    root = ctx.root
    if not os.path.isdir(root):
        raise ApiError("root_missing", f"対象のフォルダが見つかりません：{root}")
    params = params or {}
    do_extract = params.get("extract", True)
    for key in ("extract", "restart"):
        if key in params and not isinstance(params[key], bool):
            raise ApiError("bad_params", f"{key} は true か false で指定してください")
    phase = get_meta(conn, "phase", "created")
    resuming = phase in PHASES and get_meta(conn, "scan_completed", "0") != "1" and not params.get("restart")
    if resuming:
        gen = current_generation(conn)
        start = PHASES.index(phase)
    else:
        gen = current_generation(conn) + 1
        start = 0
        set_meta(conn, "scan_generation", gen)
        set_meta(conn, "scan_started_at", utc_now())
        set_meta(conn, "scan_finished_at", "")
        set_meta(conn, "scan_completed", 0)
        set_meta(conn, "phase", "enumerate")
        # 新しい世代では、失敗したものを試し直す
        conn.execute("UPDATE files SET attempts=0 WHERE state='failed'")
        conn.execute("UPDATE extracts SET attempts=0 WHERE status IN ('timeout','error')")
        conn.commit()
    # 中断して開き直したときも、重複の照合だけを選んだことを画面に伝える。
    set_meta(conn, "duplicates_only", 0 if do_extract else 1)
    set_meta(conn, "extractor_version", EXTRACTOR_VERSION)
    conn.commit()
    settings = defaults.effective(conn)
    log = logs.get("scan")
    log.info("走査を開始：調査 %s、世代 %s、%s", ctx.session_id, gen, f"{phase} から再開" if resuming else "新規")

    workers = params.get("workers")
    if workers is not None:
        if isinstance(workers, bool) or not isinstance(workers, int) or not 1 <= workers <= 32:
            raise ApiError("bad_params", "workers は 1〜32 の整数で指定してください")
    out: dict = {"generation": gen, "resumed": resuming, "resumed_from": phase if resuming else None}
    for _round in range(MAX_ROUNDS):
        if start <= 0:
            out["enumerate"] = enumerate_tree(conn, root, gen, progress, settings)
            set_meta(conn, "phase", "hash")
            conn.commit()
        if start <= 1:
            out["hash"] = hash_phase(conn, root, gen, progress, settings)
            set_meta(conn, "phase", "extract")
            conn.commit()
        if start <= 2 and do_extract:
            out["extract"] = extract_phase(conn, root, gen, progress, settings, workers=workers)
            conn.commit()
        changed = conn.execute("SELECT COUNT(*) FROM files WHERE seen_gen=? AND state='pending'",
                               (gen,)).fetchone()[0]
        if not changed:
            break
        start = 1  # 走査中に変わったファイルを読み直す
    progress.update(phase="finish", done=0, total=None, current="")
    set_meta(conn, "phase", "scanned")
    set_meta(conn, "scan_completed", 1)
    set_meta(conn, "scan_finished_at", utc_now())
    set_meta(conn, "extract_done", 1 if do_extract else 0)
    conn.commit()
    log.info("走査を終了：調査 %s、世代 %s、%s", ctx.session_id, gen, out)
    return out
