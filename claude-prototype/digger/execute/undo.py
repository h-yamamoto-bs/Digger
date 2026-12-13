"""取り消し（設計 7.4）。元の実行の操作ログを逆順にたどる取り消しの実行（kind = undo）を作って動かす。

- 移動 → 整理先から元のパスへ戻す（元の場所に別のものがあれば上書きせず、戻せなかったと報告）。元のフォルダが
  無ければ作る。
- 複製 → Digger が作った複製を消す。作成後に変わっていない（大きさと更新時刻が記録どおりで、読み直した中身が
  記録した照合値と同じ）もので、しかも元が残っていて中身が同じときだけ（複製が唯一の写しなら消さない）。
- 中断した実行の取り消しでは、準備の段階ではファイルに触らない（読むだけ）。移動の途中で元と複製が両方
  残っていたものは、中身が同じと確かめられれば元を残して複製を消し、確かめられなければ両方を残す。
- Digger が作ったフォルダ → 空なら消す。Digger が消した空フォルダ → 作り直す。
- 整理先に書いた対応表（Digger が書いたもの）→ 変わっていなければ消す（台帳と exports に残る）。
- ごみ箱送り・完全削除 → Digger からは戻せない。
取り消し自体も操作ログを先に確定してから動かすので、途中で落ちても続きから取り消せる。
"""
from __future__ import annotations

import os
import sqlite3
from typing import Any

from .. import platform_fs
from ..errors import ApiError
from ..ledger import dumps, loads, utc_now
from . import fsops, mapping
from .preflight import OpWriter
from .runner import Runner, get_execution, insert_execution


def blocking_undo(conn: sqlite3.Connection, eid: int) -> int | None:
    """元の実行を続け直せない理由になる、終わっていない取り消しの番号（無ければ None）。続きの可否・取り消しの予定の
    破棄の可否は、ここで決める（Codex 第 28 回 高5：取り消しが保留のまま元の実行を続けると、取り消しの準備で
    「行っていない」にした操作が行われないまま完了になる）。"""
    r = pending_undo(conn, eid)
    return int(r["id"]) if r is not None else None


def pending_undo(conn: sqlite3.Connection, target_id: int) -> sqlite3.Row | None:
    # 途中で止めた取り消し（interrupted）も、まだ終わっていない取り消しとして続きから行う。元の実行からもう一度
    # 「取り消す」と、新しい取り消しを作らずに止まった取り消しの続きになる（Codex 第 27 回 高5）
    for r in conn.execute("SELECT * FROM executions WHERE kind='undo' AND status IN ('planned','running','interrupted') "
                          "ORDER BY id DESC"):
        if (loads(r["options_json"], {}) or {}).get("undo_of") == target_id:
            return r
    return None


def plan_undo(conn: sqlite3.Connection, root: str, target_id: int, progress: Any) -> int:
    t = get_execution(conn, target_id)
    if t["mode"] == "zip":
        raise ApiError("bad_params", "ZIP 保存は元のファイルを変更しません。不要な ZIP は保存先で削除してください")
    if t["kind"] == "undo":
        raise ApiError("bad_params", "取り消しの実行はさらに取り消せません。元の実行をもう一度行ってください")
    # 終わっていない取り消しがあれば、元の状態より先にそれを見る（結果の反映だけが済んで止まったものも続ける。
    # Codex 第 28 回 高5）
    ex = pending_undo(conn, target_id)
    if ex is not None:
        return int(ex["id"])
    if t["status"] == "planned":
        raise ApiError("not_started", "この実行はまだ始まっていません（取り消すものがありません）")
    if t["status"] == "undone":
        raise ApiError("already_undone", "この実行は既に取り消してあります")
    # 落ちた実行なら、まず操作ログを実際の状態に合わせる。ここでは読むだけで、ファイルには触らない
    # （元を消す・一時ファイルを消すといった後始末は、取り消しの実行の中の操作として行う）
    extra = _assess_interrupted(conn, t, root, progress)
    # 前の取り消しで終わらなかった後始末（途中で止まった移動の写し・一時ファイル）を引き継ぐ。実行のときに、
    # 消す前の確かめ（大きさ・日時・識別・照合値、元が残っていて同じ中身か）をもう一度行う（Codex 第 28 回 中3）
    carried = _leftover_cleanup(conn, t)
    # 整理先を媒体へ書き出せず、元を消さずに残した移動（dest_not_synced）：写しを片付ける（元と同じ中身のときだけ。
    # Codex 第 30 回 高6）
    for o in conn.execute("SELECT * FROM ops WHERE execution_id=? AND op IN ('move','copy') AND status='failed' "
                          "AND error='dest_not_synced'", (target_id,)).fetchall():
        carried.append(("remove_copy", o["dst"], o["src"],
                        dict(file_id=o["file_id"], size=o["size"], sha256=o["sha256"],
                             src_mtime_ns=o["dst_mtime_ns"], src_ident=o["dst_ident"])))
    recovery = Runner(conn, t, root, progress, read_only=True)
    for o in conn.execute("SELECT * FROM ops WHERE execution_id=? AND tmp_token IS NOT NULL "
                          "AND (phase='tmp_left' OR (status='failed' AND error IN ('temp_cleanup_pending','dest_not_synced')))",
                          (target_id,)).fetchall():
        tmp = recovery.tmp_of(o)
        if tmp is not None and fsops.stat_or_none(tmp) is not None:
            # 中断時の一時ファイルが唯一の写しになっている場合は残す。
            carried.append(("remove_copy", tmp, o["src"],
                            dict(size=o["size"], sha256=o["sha256"], src_ident=o["tmp_ident"])))
    seen_pairs = {(e[1], e[2]) for e in extra}
    for c in carried:
        if (c[1], c[2]) not in seen_pairs:
            seen_pairs.add((c[1], c[2]))
            extra.append(c)
    conn.execute("UPDATE ops SET status='skipped', error='not_run' WHERE execution_id=? AND status='planned'",
                 (target_id,))
    done = conn.execute("SELECT * FROM ops WHERE execution_id=? AND status='done' ORDER BY seq DESC",
                        (target_id,)).fetchall()
    undoable = [o for o in done if o["op"] in ("copy", "move", "mkdir", "rmdir")]
    # Digger が整理先に書いた対応表：書いたときの実体・照合値と同じで、保存場所（exports）の予備の表も今の現物が
    # 記録と同じときだけ消す。前の取り消しで消せずに残ったものも、ここで決め直す（第 28 回 中3）
    summary = loads(t["summary_json"], {}) or {}
    backups = mapping.backup_records(summary)
    tables: list[dict] = []
    held: list[dict] = []
    for mf in summary.get("mapping_files") or []:
        if not mf.get("in_dest") or not mf.get("sha256") or fsops.stat_or_none(mf["path"]) is None:
            continue
        (tables if mapping.backup_matches(backups[mf["path"]]) else held).append(mf)
    if not undoable and not extra and not tables and not held:
        if any(o["op"] in ("trash", "delete") for o in done):
            raise ApiError("not_undoable", "ごみ箱へ送ったもの・完全に削除したものは Digger からは戻せません。"
                                           "ごみ箱から元に戻してください")
        raise ApiError("nothing_to_undo", "取り消す操作がありません")
    w = OpWriter()
    links: dict[str, int] = {}          # 取り消しの操作の連番 → 元の操作の番号（第 28 回 高5：ID で結ぶ）
    recreate = [o for o in undoable if o["op"] == "rmdir"]                  # 消した空フォルダを作り直す
    for o in sorted(recreate, key=lambda o: (o["src"].count(os.sep), o["src"])):
        w.add("mkdir", None, o["src"])
        links[str(len(w.rows))] = int(o["id"])
    made = {o["src"] for o in recreate}
    need: set[str] = set()
    for o in undoable:
        if o["op"] == "move":
            d = os.path.dirname(o["src"])
            while d and d not in made and not os.path.isdir(fsops.lp(d)) and len(d) > len(root):
                need.add(d)
                d = os.path.dirname(d)
    for d in sorted(need, key=lambda d: (d.count(os.sep), d)):
        w.add("mkdir", None, d)
    for o in undoable:
        if o["op"] == "move":
            st = fsops.stat_or_none(o["dst"])
            # 戻すのは今の中身（移動の後に利用者が直したものもそのまま戻す）。移動したときのままなら、記録した
            # 照合値で確かめる（同じボリュームでも別のボリュームでも同じ扱い。同じボリュームは元の実行の verify に従う）。
            # 変わっていれば古い照合値は使わない（対応表にも古い値を今の中身として出さない）
            same = st is not None and st.st_size == o["size"] and st.st_mtime_ns == o["dst_mtime_ns"]
            idm = platform_fs.ident_match(st, o["dst_ident"]) if st is not None else None
            if st is not None and idm is False:
                # 整理先の同じ場所にあるのは、移動したときとは別の実体（利用者が置き換えた・別のファイルを置いた）。
                # 元の資料として元の場所へ戻さず、理由を付けて残す（Codex 第 27 回 高4）
                w.add("move", o["dst"], o["src"], status="skipped", error="replaced_in_dest", file_id=o["file_id"],
                      size=st.st_size, src_mtime_ns=st.st_mtime_ns, src_ident=platform_fs.ident_of(st))
                links[str(len(w.rows))] = int(o["id"])
                continue
            if st is not None and idm is None:
                # 識別で確かめられない（識別の無い古い履歴・識別の取れない場所）。記録した照合値と今の中身が同じときだけ
                # 戻す。照合値も無いか違えば、同じ資料だと示せないので戻さずに残す（第 28 回 高4）
                ok = False
                if o["sha256"]:
                    try:
                        ok = fsops.hash_facts(o["dst"]).sha256 == o["sha256"]
                    except OSError:
                        ok = False
                if not ok:
                    w.add("move", o["dst"], o["src"], status="skipped", error="unverified_in_dest",
                          file_id=o["file_id"], size=st.st_size, src_mtime_ns=st.st_mtime_ns,
                          src_ident=platform_fs.ident_of(st))
                    links[str(len(w.rows))] = int(o["id"])
                    continue
                same = True
            w.add("move", o["dst"], o["src"], file_id=o["file_id"],
                  size=st.st_size if st else o["size"], sha256=o["sha256"] if same else None,
                  src_mtime_ns=st.st_mtime_ns if st else o["dst_mtime_ns"],
                  src_ident=platform_fs.ident_of(st) if st else o["dst_ident"])
            links[str(len(w.rows))] = int(o["id"])
        elif o["op"] == "copy":
            # dst に元のパスを持たせる：元が残っていて中身が同じときだけ複製を消す。写しは作ったときの実体か（識別）も見る
            w.add("remove_copy", o["dst"], o["src"], file_id=o["file_id"], size=o["size"], sha256=o["sha256"],
                  src_mtime_ns=o["dst_mtime_ns"], src_ident=o["dst_ident"])
            links[str(len(w.rows))] = int(o["id"])
    for kind, src, dst, args in extra:
        w.add(kind, src, dst, **args)
    for mf in tables:
        w.add("remove_copy", mf["path"], None, size=mf.get("size"), src_mtime_ns=mf.get("mtime_ns"),
              sha256=mf.get("sha256"), src_ident=mf.get("ident"))
    for mf in held:
        # 予備の表が記録と同じと示せないので消さずに残す。後始末の残りとして数え（「取り消し済み」にしない）、
        # 次の取り消しで決め直す（Codex 第 29 回 中3）
        w.add("remove_copy", mf["path"], None, status="skipped", error="mapping_backup_changed",
              size=mf.get("size"), src_mtime_ns=mf.get("mtime_ns"), sha256=mf.get("sha256"), src_ident=mf.get("ident"))
    for o in undoable:
        if o["op"] == "mkdir" and o["status"] == "done":
            w.add("rmdir", o["dst"], None, src_ident=o["dst_ident"])
            links[str(len(w.rows))] = int(o["id"])
    eid = insert_execution(conn, t["plan_id"], "undo", "undo", t["dest_root"],
                           {"undo_of": target_id, "root": root, "of_kind": t["kind"], "of_mode": t["mode"],
                            "verify": (loads(t["options_json"], {}) or {}).get("verify"), "op_links": links,
                            "mapping_backups": backups})
    w.write(conn, eid)
    conn.commit()
    return eid


def _leftover_cleanup(conn: sqlite3.Connection,
                      t: sqlite3.Row) -> list[tuple[str, str, str | None, dict[str, Any]]]:
    """同じ元の実行の、前の取り消しで行えなかった後始末の操作（最後の取り消しでの結果で見る）。整理先の対応表は
    ここでは引き継がない（取り消しのたびに、記録と予備の表の現物で消してよいかを決め直す）。"""
    target_id = int(t["id"])
    copy_pairs = {(x["dst"], x["src"]) for x in conn.execute(
        "SELECT src, dst FROM ops WHERE execution_id=? AND op='copy'", (target_id,))}
    tables = {mf.get("path") for mf in (loads(t["summary_json"], {}) or {}).get("mapping_files") or []
              if mf.get("in_dest")}
    latest: dict[tuple[str, str | None], sqlite3.Row] = {}
    for u in conn.execute("SELECT id, options_json FROM executions WHERE kind='undo' AND status IN ('done','undone') "
                          "ORDER BY id").fetchall():
        if (loads(u["options_json"], {}) or {}).get("undo_of") != target_id:
            continue
        for o in conn.execute("SELECT * FROM ops WHERE execution_id=? AND op='remove_copy' ORDER BY seq", (u["id"],)):
            if (o["src"], o["dst"]) in copy_pairs or o["src"] in tables:
                continue
            latest[(o["src"], o["dst"])] = o
    return [("remove_copy", o["src"], o["dst"],
             dict(file_id=o["file_id"], size=o["size"], sha256=o["sha256"], src_mtime_ns=o["src_mtime_ns"],
                  src_ident=o["src_ident"]))
            for o in latest.values() if o["status"] != "done" and o["error"] != "missing"]


def _assess_interrupted(conn: sqlite3.Connection, t: sqlite3.Row, root: str,
                        progress: Any) -> list[tuple[str, str, str | None, dict[str, Any]]]:
    """中断した実行の `doing` の操作を読むだけで調べ、操作ログ（台帳）だけを実物に合わせる。

    取り消しで行う後始末の操作を返す：
    - 移動の途中（整理先に元と同じ中身の複製ができ、元も残っている）→ 元はそのまま、整理先の複製を消す。
      元の実行の操作は `interrupted_kept_source`（元を残した）で失敗扱いにする。
    - 書きかけの一時ファイル（~digger-<実行>-<操作>.partial）→ 消す。
    元と整理先の中身が同じと確かめられないものは、どちらにも触らない（`unproven_copy`）。"""
    r = Runner(conn, t, root, progress)
    out: list[tuple[str, str, str | None, dict[str, Any]]] = []
    for op in conn.execute("SELECT * FROM ops WHERE execution_id=? AND status='doing' ORDER BY seq",
                           (int(t["id"]),)).fetchall():
        st, err, dmt, info = r.assess(op)
        if info.get("tmp"):
            # 台帳にある乱数の名前で、識別も合う一時ファイル（Digger が書きかけたもの）だけを消す操作にする
            ps = fsops.stat_or_none(info["tmp"])
            if ps is not None:
                out.append(("remove_copy", info["tmp"], None if info.get("source_present") else op["src"],
                            dict(size=ps.st_size, src_mtime_ns=ps.st_mtime_ns, src_ident=info.get("tmp_ident"))))
        if st == "planned":
            conn.execute("UPDATE ops SET status='skipped', error='not_run' WHERE id=?", (op["id"],))
        elif st == "half":
            conn.execute("UPDATE ops SET status='failed', error='interrupted_kept_source', done_at=? WHERE id=?",
                         (utc_now(), op["id"]))
            d = fsops.stat_or_none(op["dst"])
            out.append(("remove_copy", op["dst"], op["src"],
                        dict(file_id=op["file_id"], size=op["size"], sha256=info.get("sha") or op["sha256"],
                             src_mtime_ns=dmt, src_ident=platform_fs.ident_of(d))))
        else:
            # 照合で得た整理先の識別・照合値を残す（取り消しで、戻すものが同じ資料かを確かめるのに使う。第 28 回 高4）
            conn.execute("UPDATE ops SET status=?, error=?, dst_mtime_ns=COALESCE(?, dst_mtime_ns), "
                         "dst_ident=COALESCE(?, dst_ident), sha256=COALESCE(sha256, ?), done_at=? WHERE id=?",
                         (st, err, dmt, info.get("dst_ident") if st == "done" else None,
                          info.get("sha") if st == "done" else None, utc_now(), op["id"]))
    return out


def mark_original(conn: sqlite3.Connection, undo_id: int) -> dict[str, Any]:
    """取り消しの結果を元の実行の操作ログへ写す（戻せたものを undone に）。"""
    u = get_execution(conn, undo_id)
    target_id = int((loads(u["options_json"], {}) or {})["undo_of"])
    res = {"undone": 0, "not_undone": 0}
    uops = conn.execute("SELECT * FROM ops WHERE execution_id=?", (undo_id,)).fetchall()
    by_pair = {(o["op"], o["src"], o["dst"]): o for o in uops}
    # 取り消しの操作と元の操作を番号で結ぶ（第 28 回 高5）。前の版の取り消し（結び付けが無い）は道筋の組で見る
    links = (loads(u["options_json"], {}) or {}).get("op_links") or {}
    by_orig = {int(v): next((x for x in uops if x["seq"] == int(k)), None) for k, v in links.items()}
    ok = ("done",)
    ok_missing = ("done", "skipped")
    for o in conn.execute("SELECT * FROM ops WHERE execution_id=? AND status='done'", (target_id,)).fetchall():
        st = None
        linked = by_orig.get(int(o["id"])) if by_orig else None
        if o["op"] == "move":
            x = linked or by_pair.get(("move", o["dst"], o["src"]))
            st = x["status"] in ok if x else None
        elif o["op"] == "copy":
            x = linked or by_pair.get(("remove_copy", o["dst"], o["src"])) or by_pair.get(("remove_copy", o["dst"], None))
            st = (x["status"] == "done" or (x["status"] == "skipped" and x["error"] == "missing")) if x else None
        elif o["op"] == "mkdir":
            x = linked or by_pair.get(("rmdir", o["dst"], None))
            st = (x["status"] == "done" or x["error"] == "missing") if x else None
        elif o["op"] == "rmdir":
            x = linked or by_pair.get(("mkdir", None, o["src"]))
            st = x["status"] in ok_missing if x else None
        if st is None:
            continue
        if st:
            conn.execute("UPDATE ops SET status='undone', done_at=? WHERE id=?", (utc_now(), o["id"]))
            res["undone"] += 1
        else:
            res["not_undone"] += 1
    left = conn.execute("SELECT COUNT(*) FROM ops WHERE execution_id=? AND status='done' "
                        "AND op IN ('copy','move','mkdir','rmdir')", (target_id,)).fetchone()[0]
    # 後始末（途中で止まった移動の写し・一時ファイル・対応表）で消せずに残ったもの。残っていれば「取り消し済み」にしない
    copy_pairs = {(x["dst"], x["src"]) for x in conn.execute(
        "SELECT src, dst FROM ops WHERE execution_id=? AND op='copy'", (target_id,))}
    extra_left = sum(1 for o in uops if o["op"] == "remove_copy" and o["status"] != "done"
                     and o["error"] != "missing" and (o["src"], o["dst"]) not in copy_pairs)
    res["extra_left"] = extra_left
    left += extra_left
    t = get_execution(conn, target_id)
    s = loads(t["summary_json"], {}) or {}
    hist = [h for h in s.setdefault("undo", []) if h.get("undo_execution_id") != undo_id]   # 同じ取り消しは重ねない
    s["undo"] = hist + [{"undo_execution_id": undo_id, "at": utc_now(), **res, "left": left}]
    conn.execute("UPDATE executions SET status=?, summary_json=? WHERE id=?",
                 ("undone" if left == 0 else ("done" if t["status"] in ("running", "interrupted") else t["status"]),
                  dumps(s), target_id))
    plan = reopen_plan(conn, t)
    # 確定（commit）は呼ぶ側：取り消しの実行の完了（finish_execution）と同じ取引で確定する（第 28 回 高5）
    return {**res, "left": left, "target_id": target_id, **plan}


def reopen_plan(conn: sqlite3.Connection, t: sqlite3.Row) -> dict[str, Any]:
    """整理の実行がすべて取り消されたら、整理案を承認済みに戻す（同じ案で事前確認からやり直せるように）。
    その整理案の実行に、完了のまま残った操作が 1 つでもあれば戻さず、理由を返す。"""
    if t["kind"] != "organize" or t["plan_id"] is None:
        return {}
    pid = int(t["plan_id"])
    p = conn.execute("SELECT status FROM plans WHERE id=?", (pid,)).fetchone()
    if p is None or p["status"] != "executed":
        return {}
    rows = conn.execute("""SELECT o.op, COUNT(*) AS n FROM ops o JOIN executions e ON e.id=o.execution_id
                           WHERE e.plan_id=? AND e.kind='organize' AND e.mode<>'zip'
                             AND COALESCE(json_array_length(e.options_json, '$.selected_folders'), 0)=0
                             AND o.status='done' GROUP BY o.op""",
                        (pid,)).fetchall()
    left = {r["op"]: int(r["n"]) for r in rows}
    if not left:
        conn.execute("UPDATE plans SET status='approved', updated_at=? WHERE id=?", (utc_now(), pid))
        return {"plan_id": pid, "plan_reopened": True}
    files = left.get("copy", 0) + left.get("move", 0)
    dirs = left.get("mkdir", 0) + left.get("rmdir", 0)
    parts = []
    if files:
        parts.append(f"整理先に残ったファイルが {files} 件")
    if dirs:
        parts.append(f"戻せなかったフォルダが {dirs} 個")
    return {"plan_id": pid, "plan_reopened": False,
            "plan_kept_reason": "取り消せなかったもの（" + "、".join(parts) + "）があるため、整理案は実行済みのままです。"
                                "もう一度実行するには、整理案を複製してください"}
