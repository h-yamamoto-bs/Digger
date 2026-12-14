"""実行の API とジョブ（設計 7 章・9.3）。

ファイルを動かすのはジョブ（execute / undo / quarantine / trash_dups）だけ。API は台帳を読み書きするだけ。
再開時に自動では動かさない（中断した実行は interrupted と出し、利用者が「続き」か「取り消し」を選ぶ）。
"""
from __future__ import annotations

import os
from typing import Any, Callable

from .. import logs, paths, platform_fs
from ..api import _bool, _int, _page, _str
from ..context import Context
from ..errors import ApiError, JobCancelled
from ..jobs import Progress
from ..ledger import dumps, loads, utc_now
from ..personal import SENSITIVE_RULES_VERSION
from ..plan.store import job_text
from . import dups, fsops, mapping, preflight, quarantine, runner, undo

log = logs.get("execute")
_RUNNING: set[int] = set()
_EXEC_JOBS = ("execute", "undo", "quarantine", "trash_dups", "preflight")


def _eid(params: dict) -> int:
    v = _int(params, "execution_id", params.get("id"), required=True)
    assert v is not None
    return v


def _no_exec_job(ctx: Context) -> None:
    j = ctx.jobs.running()
    if j is not None and j.kind in _EXEC_JOBS + ("scan", "analyze"):
        raise ApiError("job_running", f"{job_text(j.kind)}が動いています。終わってからにしてください")


def _match_token(token: Any, stored: Any, *, required: bool = False) -> None:
    if token is None and not required:
        return
    if not isinstance(token, str) or not token or token != stored:
        raise ApiError("execution_changed", "この実行の識別子が予定と一致しません。一覧を読み直してください")


def _check_token(ctx: Context, eid: int, params: dict) -> None:
    token = params.get("execution_token")
    if token is None:
        return
    row = ctx.conn.execute("SELECT json_extract(options_json, '$.execution_token') FROM executions WHERE id=?",
                           (eid,)).fetchone()
    if row is None:
        raise ApiError("not_found", f"実行 {eid} はありません")
    _match_token(token, row[0])


def _tx(ctx: Context, fn: Callable[[], Any]) -> Any:
    try:
        out = fn()
        ctx.conn.commit()
        return out
    except BaseException:
        ctx.conn.rollback()
        raise


# ------------------------------------------------------------------ 実行（ジョブ）
def _run(ctx: Context, eid: int, progress: Any, request: dict | None = None) -> dict[str, Any]:
    conn = ctx.conn
    root = ctx.root
    ex = runner.get_execution(conn, eid)
    opts = loads(ex["options_json"], {}) or {}
    if request is not None:
        _match_token(request.get("execution_token"), opts.get("execution_token"),
                     required=ex["kind"] in ("organize", "quarantine"))
        _apply_ack(ctx, ex, opts, request.get("ack_sensitive"))
    preflight.check_root(root)
    if ex["status"] in ("done", "undone"):
        return {"execution_id": eid, "status": ex["status"], "already": True,
                "summary": loads(ex["summary_json"], {})}
    if ex["mode"] == "zip" and ex["status"] != "planned":
        raise ApiError("bad_params", "中断した ZIP は事前確認から作り直してください")
    if ex["kind"] != "undo" and undo.blocking_undo(conn, eid) is not None:
        raise ApiError("undo_pending", "この実行の取り消しが途中です。先に取り消しを続けて終えてください"
                                       "（元の実行の画面の「取り消す」で、止まった取り消しの続きを行います）")
    if preflight.preflight_stale(ex, opts):
        raise ApiError("preflight_stale", "この予定は前の版の事前確認で作ったものです。事前確認からやり直してください")
    if ex["kind"] == "organize" and ex["status"] == "planned":
        p = conn.execute("SELECT * FROM plans WHERE id=?", (ex["plan_id"],)).fetchone()
        branches = opts.get("selected_folders")
        if branches and (not request or request.get("confirm_folders") != branches):
            raise ApiError("confirm_required", "選択したフォルダを事前確認の一覧と照合してください")
        if p is None or (not branches and p["status"] not in ("approved", "executed")) or \
                p["updated_at"] != opts.get("plan_updated_at"):
            raise ApiError("plan_changed", "事前確認の後に整理案が変わりました。事前確認からやり直してください")
        from ..plan import store as plan_store
        plan_store.require_fresh(conn, p)    # 事前確認の後に読み取り・分析をやり直した（続きのときは問わない）
        if opts.get("blockers"):
            raise ApiError("blocked", "事前確認で実行できない理由がありました：" +
                           "、".join(b["message"] for b in opts["blockers"]))
        need = int(opts.get("required_bytes") or 0)
        if need and need > platform_fs.free_bytes(ex["dest_root"]):
            raise ApiError("no_space", "整理先の空き容量が足りません。事前確認からやり直してください")
    if ex["kind"] == "quarantine" and ex["status"] == "planned":
        _require_fresh_quarantine(conn, opts)
    _check_bases(root, ex, opts)
    if ex["kind"] == "trash_dups":
        _check_authorized(conn, ex, opts)
    lock_targets = [root] + ([ex["dest_root"]] if ex["dest_root"] else [])
    with fsops.ExecLocks(lock_targets):
        pre: dict[int, tuple] = {}
        if ex["kind"] in ("organize", "quarantine"):
            # 隔離も、動かすファイルに個人の資料・見られる人が限られていそうな資料があれば確認の印を求める（第 27 回 中1）
            # 続きの判定し直しは、ロックの中で行い、途中の操作を実物で調べた結果（操作ごとに 1 回）を続きの照合に渡す
            # （Codex 第 30 回 高2：2 回調べると、そのあいだに状態が変わったときに食い違う）
            if ex["status"] == "planned":
                _check_sensitive_recorded(opts)
            else:
                opts, pre = _recheck_remaining(ctx, eid, opts)
            _check_sensitive_ack(opts)
        runner.tune_for_execution(conn)
        _RUNNING.add(eid)
        try:
            # 読んだときの状態から移す（そのあいだに予定が消された・別の接続で始まったなら始めない。第 29 回 中2）
            cur = conn.execute("UPDATE executions SET status='running', started_at=COALESCE(started_at, ?) "
                               "WHERE id=? AND status=? AND json_extract(options_json, '$.execution_token') IS ?",
                               (utc_now(), eid, ex["status"], opts.get("execution_token")))
            if cur.rowcount != 1:
                conn.rollback()
                raise ApiError("execution_changed", "この実行の状態が変わりました（消された・別の画面で始まったなど）。"
                                                    "一覧を読み直してください")
            if ex["kind"] == "organize" and ex["mode"] != "zip" and not opts.get("selected_folders"):
                conn.execute("UPDATE plans SET status='executed' WHERE id=?", (ex["plan_id"],))
            conn.commit()
            log.info("実行 %s（%s %s）を開始：整理先 %s", eid, ex["kind"], ex["mode"], ex["dest_root"])
            if ex["mode"] == "zip":
                from .archive import publish
                try:
                    archive_facts = publish(conn, root, eid, ex["dest_root"], progress)
                except Exception:
                    runner.finish_execution(conn, eid, "interrupted")
                    raise
                out = runner.finish_execution(conn, eid, "done", {"archive_facts": archive_facts})
                return {"execution_id": eid, "status": "done", "summary": out, "archive": ex["dest_root"]}
            r = runner.Runner(conn, runner.get_execution(conn, eid), root, progress)
            try:
                rr = r.run(pre)
            except (JobCancelled, Exception):
                runner.finish_execution(conn, eid, "interrupted")
                _write_mapping(ctx, eid)
                raise
            extra: dict[str, Any] = {"reconciled": rr["reconciled"]}
            if rr.get("dir_sync_failed"):
                extra["dir_sync_failed"] = rr["dir_sync_failed"]
            if ex["kind"] == "undo":
                extra["undo_result"] = undo.mark_original(conn, eid)
            out = runner.finish_execution(conn, eid, "done", extra)
            out["mapping_files"] = _write_mapping(ctx, eid)
            log.info("実行 %s が終わりました：%s", eid, out["by_status"])
            return {"execution_id": eid, "status": "done", "summary": out}
        finally:
            _RUNNING.discard(eid)
            if conn.in_transaction:
                # 止まり方によっては書きかけの記録が残る。捨てても、続きの実行で実物から照らし合わせ直す
                conn.rollback()
            runner.tune_back(conn)


def _built_marker(conn: Any) -> dict:
    """走査の世代と分析の回（整理案の鮮度の見方と同じ）。"""
    from ..ledger import current_generation
    run = None
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='analysis_runs'").fetchone():
        run = conn.execute("SELECT MAX(id) FROM analysis_runs").fetchone()[0]
    return {"generation": current_generation(conn), "analysis_run": run}


def _require_fresh_quarantine(conn: Any, opts: dict) -> None:
    """隔離の予定を作った後に読み取り・分析をやり直したら、その予定では動かさない（Codex 第 28 回 高3）。"""
    built = opts.get("built")
    if not isinstance(built, dict) or built != _built_marker(conn):
        raise ApiError("plan_stale", "隔離の予定を作った後に読み取りか分析をやり直したため（または前の版の予定のため）、"
                                     "この予定は古くなりました。隔離の予定を作り直してください")


def _check_bases(root: str, ex: Any, opts: dict) -> None:
    """書き込む置き場の検証（隔離先・整理先。取り消しなら元の実行の置き場）。始めるときも続きのときも毎回。"""
    kind = ex["kind"]
    if kind == "undo":
        kind = opts.get("of_kind") or ""
    if kind in ("organize", "quarantine"):
        bad = preflight.output_base_problem(root, kind, ex["dest_root"])
        if bad and not (ex["kind"] == "undo" and bad[0] == "dest_parent_missing"):
            raise ApiError(bad[0], bad[1])


def _check_sensitive_recorded(opts: dict) -> None:
    """整理の実行を始めるには、事前確認で「見られる人が限られていそうな資料」の判定が成功した記録が要る（Codex 第 26 回 高1）。
    記録が無い（前の版の台帳・事前確認の途中で止まった）か、判定が使えなかった予定は始めず、事前確認をやり直させる。
    始まった実行の続きは問わない（途中で止めるほうが危ない。続きのときの確認の印は _check_sensitive_ack で見る）。"""
    chk = opts.get("sensitive_check")
    if not isinstance(chk, dict) or chk.get("available") is not True or not isinstance(chk.get("file_ids"), list):
        raise ApiError("sensitive_check_missing",
                       "この事前確認の結果には、見られる人が限られていそうな資料の確認の記録がありません。"
                       "事前確認をやり直してから実行してください")
    # 前の版の決まりで確かめた結果（「該当なし」も）は使わない（Codex 第 27 回 高1）
    if chk.get("rules_version") != SENSITIVE_RULES_VERSION:
        raise ApiError("sensitive_check_missing",
                       "この事前確認の結果は、前の版の決まりで見られる人が限られていそうな資料を確かめたものです。"
                       "事前確認をやり直してから実行してください")


def _started_doing(ctx: Context, ex: Any) -> dict[int, tuple]:
    """途中（doing）の操作のうち、読むだけで調べて、始まっている（済み・途中・手を付けない）と分かったものの番号。
    始まっていない（planned）と分かったものは入れない（そちらは判定し直す）。"""
    out: dict[int, tuple] = {}
    rows = ctx.conn.execute("SELECT * FROM ops WHERE execution_id=? AND status='doing' AND op IN ('copy','move')",
                            (int(ex["id"]),)).fetchall()
    if not rows:
        return out
    r = runner.Runner(ctx.conn, ex, ctx.root, None, read_only=True)
    for op in rows:
        try:
            res = r.assess(op)
        except OSError:
            res = ("failed", "unproven_copy", None, {})
        st, info = res[0], res[3]
        if st != "planned":
            out[int(op["id"])] = res          # 公開済み・証明不足は、この結果を続きの照合で使う
            continue
        tmp = info.get("tmp")
        if tmp:
            # 正式名が無くても、一時ファイルがある操作は未着手ではない。後始末が終わるまで新しく置かない。
            if not info.get("source_present") or not fsops.remove_owned_tmp(tmp, info.get("tmp_ident")):
                ctx.conn.execute("UPDATE ops SET status='failed', error='temp_cleanup_pending', "
                                 "tmp_ident=COALESCE(?, tmp_ident), done_at=? WHERE id=?",
                                 (info.get("tmp_ident"), utc_now(), op["id"]))
                continue
        # 未着手、または一時ファイルを片付けた操作だけを改めて判定する。
        ctx.conn.execute("UPDATE ops SET status='planned', error=NULL, phase=NULL, tmp_token=NULL, tmp_ident=NULL "
                         "WHERE id=? AND status='doing'", (op["id"],))
    if ctx.conn.in_transaction:
        ctx.conn.commit()               # 調べるときに台帳へ書いたもの（起点の識別など）があれば確定する
    return out


def _unjudgeable(ctx: Context, eid: int) -> list[int]:
    """続きで置く操作のうち、今の走査の記録で確かめられないもの（操作の番号）。台帳の今の世代に行が無い、元の道筋が
    違う、照合値が違う。これらは「判定して当たらなかった」ものと区別し、動かさない（Codex 第 28 回 高2）。"""
    from ..ledger import current_generation
    gen = current_generation(ctx.conn)
    root = ctx.root
    bad: list[int] = []
    for r in ctx.conn.execute(
            "SELECT o.id, o.src, o.sha256 AS osha, f.rel_path, f.seen_gen, f.sha256 AS fsha, f.id AS fid "
            "FROM ops o LEFT JOIN files f ON f.id=o.file_id WHERE o.execution_id=? AND o.op IN ('copy','move') "
            "AND o.status IN ('planned','doing') AND o.file_id IS NOT NULL", (eid,)):
        if r["fid"] is None or r["seen_gen"] != gen:
            bad.append(int(r["id"]))
            continue
        want = preflight.abs_in(root, r["rel_path"]) if root else None
        if want is not None and os.path.normcase(os.path.normpath(want)) != \
                os.path.normcase(os.path.normpath(r["src"] or "")):
            bad.append(int(r["id"]))
            continue
        if r["osha"] and r["fsha"] and r["osha"] != r["fsha"]:
            bad.append(int(r["id"]))
    return bad


def _recheck_remaining(ctx: Context, eid: int, opts: dict) -> tuple[dict, dict[int, tuple]]:
    """中断した整理・隔離の続き：これから置く操作（予定・途中）を今の決まりで判定し直す（Codex 第 27 回 高1・第 28 回 高2）。

    - 今の走査の記録で確かめられない操作（世代に行が無い・道筋や照合値が違う）は、判定できないので動かさない
      （skipped / not_judged。「判定して当たらなかった」に混ぜない）。
    - 前の確認の結果に無い資料が当たったか、同じ資料の理由（根拠）が変わったら、確認の結果を新しい版にする（印の値が
      変わるので、前の印は効かない。_check_sensitive_ack で利用者の確認を求める）。変わらなければ前の結果のまま。"""
    ex = runner.get_execution(ctx.conn, eid)
    # 途中（doing）の操作は、先に読むだけで実物を調べる。改名・公開まで進んだもの（済み・途中）は、判定し直しの対象に
    # せず、続きの照合（Runner.reconcile）に任せる。元のパスが今の走査に無くても「判定できない」で捨てない
    # （Codex 第 29 回 高2：捨てると整理先の唯一のファイルを取り消せなくなる）。始まっていないと分かったものだけ判定する
    started = _started_doing(ctx, ex)
    old_version = opts.get("preflight_version") != preflight.PREFLIGHT_VERSION
    if old_version:
        # 前の版の事前確認で始めた実行：残り（始まっていないもの）に照合値を取り直し、確認の結果を新しい版にする
        # （前の印をそのまま通さない。第 29 回 高1）
        _baseline_hashes(ctx, eid)
        opts = dict(opts)
        opts["baseline_hash"] = (loads(runner.get_execution(ctx.conn, eid)["options_json"], {}) or {}).get("baseline_hash")
        opts["preflight_version"] = preflight.PREFLIGHT_VERSION
    bad = [i for i in _unjudgeable(ctx, eid) if i not in started]
    if bad:
        ctx.conn.executemany("UPDATE ops SET status='skipped', error='not_judged', done_at=? WHERE id=?",
                             [(utc_now(), i) for i in bad])
        ctx.conn.commit()
        log.warning("実行 %s：今の走査の記録で確かめられない %d 件は動かしません", eid, len(bad))
    left_ids = [int(r[1]) for r in ctx.conn.execute(
        "SELECT id, file_id FROM ops WHERE execution_id=? AND op IN ('copy','move') AND status IN ('planned','doing') "
        "AND file_id IS NOT NULL", (eid,)) if int(r[0]) not in started]
    hits = _judge(ctx, left_ids, ex["kind"] == "quarantine")
    for i in set(_unproven_content(ctx, eid)) & set(left_ids):        # 第 29 回 高3
        h = dict(hits.get(i) or {"personal": False, "sensitive": True})
        h["reasons"] = list(h.get("reasons") or []) + [UNPROVEN_REASON]
        hits[i] = h
    raw_chk = opts.get("sensitive_check")
    chk: dict = raw_chk if isinstance(raw_chk, dict) else {}
    old = {int(i) for i in chk.get("file_ids") or []}
    old_why = chk.get("reasons") or {}
    added = set(hits) - old
    old_owner = chk.get("owners") or {}
    # 理由の文だけでなく、持ち主（鍵・表示）と個人・機密の別が変わったものも「変わった」（Codex 第 29 回 中1）
    changed = {i for i in set(hits) & old
               if list(hits[i].get("reasons") or []) != list(old_why.get(str(i)) or [])
               or _owner_of(hits[i]) != (old_owner.get(str(i)) or {})}
    if old_version:
        changed = set(hits) & old
    if not added and not changed and chk.get("available") is True:
        if old_version:
            ctx.conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(opts), eid))
            ctx.conn.commit()
        return opts, started
    ids = sorted(old | set(hits))
    why = dict(old_why)
    why.update({str(i): list(hits[i].get("reasons") or []) for i in hits})
    owners = dict(chk.get("owners") or {})
    owners.update({str(i): _owner_of(hits[i]) for i in hits})
    opts = dict(opts)
    opts["sensitive_check"] = {"file_ids": ids, "digest": _digest(eid, ids), "reasons": why, "owners": owners,
                               "available": True, "rules_version": SENSITIVE_RULES_VERSION, "rechecked_at": utc_now(),
                               "added_on_resume": sorted(added), "changed_on_resume": sorted(changed)}
    new = opts["sensitive_check"]
    new["list_count"] = _store_list(ctx.conn, eid, new)
    ctx.conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(opts), eid))
    ctx.conn.commit()
    return opts, started


def _digest(eid: int, ids: list[int]) -> str | None:
    import hashlib
    # 事前確認ごとに変わる値（乱数）を混ぜる。台帳の番号は作り直しで同じ番号が再び使われることがあるので、
    # 番号だけでは「どの事前確認の結果を確かめたか」を区別できない
    return hashlib.sha256((f"{eid}:{os.urandom(16).hex()}:" + ",".join(map(str, ids))).encode()).hexdigest() \
        if ids else None


def _store_list(conn: Any, eid: int, chk: dict) -> int:
    """確認の明細を、操作の順に並べて表 sensitive_items に置く（確認の結果の版 digest ごと。理由と持ち主も）。件数を返す。
    明細のページはこの表を範囲で読む（Codex 第 28 回 低3：ページごとに全部の操作と確認の結果を読み直さない）。"""
    conn.execute("DELETE FROM sensitive_items WHERE execution_id=?", (eid,))
    ids = {int(i) for i in chk.get("file_ids") or []}
    digest = chk.get("digest")
    if not ids or not digest:
        return 0
    why = chk.get("reasons") or {}
    owners = chk.get("owners") or {}
    rows: list[tuple] = []
    for r in conn.execute("SELECT id, file_id FROM ops WHERE execution_id=? AND op IN ('copy','move') "
                          "AND file_id IS NOT NULL ORDER BY seq", (eid,)):
        fid = int(r[1])
        if fid not in ids:
            continue
        ow = owners.get(str(fid)) or {}
        p, sn = ow.get("personal"), ow.get("sensitive")
        rows.append((eid, digest, len(rows), int(r[0]), fid, dumps(list(why.get(str(fid)) or [])),
                     ow.get("owner_key"), ow.get("owner_label"),
                     None if p is None else int(bool(p)), None if sn is None else int(bool(sn))))
    conn.executemany("INSERT INTO sensitive_items(execution_id, digest, ord, op_id, file_id, reasons, owner_key, "
                     "owner_label, personal, sensitive) VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def _check_sensitive_ack(opts: dict) -> None:
    """見られる人が限られていそうな資料を整理先に置く実行は、その事前確認の結果に対する利用者の確認の印が無ければ
    始めない（L5）。印は実行（＝事前確認の結果）ごとに持ち、外す選択を変えると事前確認が作り直されて新しい実行になる
    ので、前の印は使えない。どの入口（画面・CLI・execute の直呼び）から来ても、続きのときも、ここで確かめる。"""
    chk = opts.get("sensitive_check")
    if not chk or not chk.get("file_ids"):
        return
    ack = opts.get("sensitive_ack") or {}
    if ack.get("digest") != chk.get("digest"):
        n = len(chk["file_ids"])
        raise ApiError("sensitive_ack_required",
                       f"見られる人が限られていそうな資料 {n} 件を整理先に置きます。一覧を確かめ、整理先に置いてよいと"
                       "判断してから実行してください（外すなら、事前確認で外すファイルを選び直してください）")


_UNAVAILABLE = "見られる人が限られていそうな資料を確かめられないため、事前確認を終えられません"


def _judge(ctx: Context, file_ids: list[int], include_noise: bool = False, progress: Any = None) -> dict[int, dict]:
    """基盤の判定（sensitive_judge）で、指定したファイルだけを判定する（Codex 第 27 回 中7：台帳の全件は判定しない）。
    判定が無い・途中で失敗したときは、どちらも sensitive_check_unavailable にそろえる（第 27 回「取引と状態遷移」）。
    止める操作（中止）はそのまま通す。"""
    api = getattr(ctx, "api", None)
    methods = getattr(api, "methods", {}) if api is not None else {}
    fn = methods.get("sensitive_judge")
    if fn is None or methods.get("sensitive_files") is None:
        raise ApiError("sensitive_check_unavailable", _UNAVAILABLE)
    if not file_ids:
        return {}
    try:
        res = fn(ctx, {"file_ids": sorted(set(file_ids)), "include_noise": include_noise,
                       "_check_cancel": progress.check if progress is not None else None})
    except JobCancelled:
        raise
    except Exception as exc:       # 台帳の読み取りの失敗・判定の不具合（BaseException の中止は通す）
        log.warning("見られる人が限られていそうな資料の判定に失敗：%r", exc)
        raise ApiError("sensitive_check_unavailable", _UNAVAILABLE + "（判定の途中で失敗しました）") from exc
    return {int(it["file_id"]): it for it in res.get("items") or []}


def _owner_of(it: dict) -> dict:
    return {"owner_key": it.get("owner_key"), "owner_label": it.get("owner_label"),
            "personal": bool(it.get("personal")), "sensitive": bool(it.get("sensitive"))}


def _sensitive_check(ctx: Context, eid: int, progress: Any = None) -> dict:
    """事前確認の結果のうち、整理先（隔離なら隔離フォルダ）に置く（複製・移動する）ファイルで、見られる人が限られて
    いそうなもの・個人の資料。判定は基盤の sensitive_judge に任せ、この実行で置くファイルとその写しの組だけを判定する
    （写し（dup_copy）も漏らさない。Codex 第 27 回 中7）。判定の決まりの版（rules_version）と、持ち主（owners）も書く。"""
    ex = runner.get_execution(ctx.conn, eid)
    planned = [int(r[0]) for r in ctx.conn.execute(
        "SELECT file_id FROM ops WHERE execution_id=? AND op IN ('copy','move') AND status='planned' "
        "AND file_id IS NOT NULL", (eid,))]
    hits = _judge(ctx, planned, ex["kind"] == "quarantine", progress)
    reasons = {i: list(hits[i].get("reasons") or []) for i in hits}
    owners = {i: _owner_of(hits[i]) for i in hits}
    # 走査で照合値を取らなかったファイル（事前確認で照合値を付けたもの）は、判定に使った中身（抽出・分析）と同じ
    # バイト列だと示せない。事前確認の前に中身だけが変わっていても気づけないので、確認の対象にする（Codex 第 29 回 高3）
    for i in _unproven_content(ctx, eid):
        reasons.setdefault(i, []).append(UNPROVEN_REASON)
        owners.setdefault(i, {"owner_key": None, "owner_label": None, "personal": False, "sensitive": True})
    ids = sorted(reasons)
    return {"file_ids": ids, "digest": _digest(eid, ids),
            "reasons": {str(i): reasons[i] for i in ids},
            "owners": {str(i): owners[i] for i in ids},
            "available": True, "rules_version": SENSITIVE_RULES_VERSION}


UNPROVEN_REASON = ("中身が、判定したときと同じか確かめられない（読み取りで中身の指紋を取らない設定）。"
                   "名前・場所・前に読んだ中身では当たらなくても、今の中身は確かめていません")


def _unproven_content(ctx: Context, eid: int) -> list[int]:
    """置く操作のうち、走査で照合値を取らず、事前確認で照合値を付けたファイル（判定と同じ中身だと示せないもの）。
    走査の既定（hash_all_files）では全部のファイルに照合値があるので、取らない設定・前の版の台帳のときだけ当たる。
    読み直しはしない（10 万件の事前確認の時間を伸ばさない）。"""
    return [int(r[0]) for r in ctx.conn.execute(
        "SELECT o.file_id FROM ops o JOIN files f ON f.id=o.file_id WHERE o.execution_id=? AND o.op IN ('copy','move') "
        "AND o.status='planned' AND f.sha256 IS NULL", (eid,))]


# 事前確認で照合値を取るファイルの大きさの上限（これより大きく、走査でも照合値を取らなかったものは、
# 中身が変わっても気づけないので動かさない。Codex 第 28 回 高3）
BASELINE_HASH_MAX = 4 * 1024 ** 3


def _baseline_hashes(ctx: Context, eid: int, progress: Any = None) -> dict[str, int]:
    """走査で照合値（SHA-256）を取らなかったファイル（大きさが単独のものなど）を置く操作に、事前確認のときの照合値を
    付ける。実行の直前に比べ、事前確認の後に中身が変わったものは動かさない・写さない（第 28 回 高3。移動は改名の直前、
    複製は写した中身で比べる）。上限を超えて読まないものは、照合できないので動かさない（too_large_to_verify）。
    読んでいるあいだに変わったもの・走査のときと大きさや日時が違うものは changed_since_scan。"""
    n = {"hashed": 0, "bytes": 0, "too_large": 0, "changed": 0}
    rows = ctx.conn.execute("SELECT id, src, size, src_mtime_ns FROM ops WHERE execution_id=? AND op IN ('copy','move') "
                            "AND status='planned' AND sha256 IS NULL AND file_id IS NOT NULL", (eid,)).fetchall()
    if progress is not None:
        progress.update(phase="baseline_hash", done=0, total=len(rows))
    for i, r in enumerate(rows):
        if progress is not None:
            progress.check()                    # 中止なら JobCancelled。_tx が予定ごと取り消す
            progress.update(done=i, current=str(r["src"]))
        if r["size"] is not None and int(r["size"]) > BASELINE_HASH_MAX:
            ctx.conn.execute("UPDATE ops SET status='skipped', error='too_large_to_verify' WHERE id=?", (r["id"],))
            n["too_large"] += 1
            continue
        try:
            f = fsops.hash_facts(r["src"], check=progress.check if progress is not None else None)
        except OSError:
            ctx.conn.execute("UPDATE ops SET status='skipped', error='changed_since_scan' WHERE id=?", (r["id"],))
            n["changed"] += 1
            continue
        if (r["size"] is not None and f.size != r["size"]) or \
                (r["src_mtime_ns"] is not None and f.mtime_ns != r["src_mtime_ns"]):
            ctx.conn.execute("UPDATE ops SET status='skipped', error='changed_since_scan' WHERE id=?", (r["id"],))
            n["changed"] += 1
            continue
        ctx.conn.execute("UPDATE ops SET sha256=? WHERE id=?", (f.sha256, r["id"]))
        n["hashed"] += 1
        n["bytes"] += f.size
    if any(n.values()):
        ex = runner.get_execution(ctx.conn, eid)
        opts = loads(ex["options_json"], {}) or {}
        opts["baseline_hash"] = n
        ctx.conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(opts), eid))
    return n


def _with_check(ctx: Context, make: Callable[[], int], progress: Any = None) -> dict:
    """予定を作り、確認の結果を保存し、応答を組み立てるまでを 1 つの取引で行う（Codex 第 26 回 高1・第 27 回 取引の確認）。
    確認の途中で止まったり失敗したりしたら予定ごと残さず、確定した後に応答を作れずに失敗することもない。"""
    def build() -> dict:
        if progress is not None:
            progress.check()
            progress.update(phase="preflight_plan", label="実行の予定づくり")
        eid = make()
        _baseline_hashes(ctx, eid, progress)
        if progress is not None:
            progress.check()
            progress.update(phase="preflight_check", done=None, total=None, current="")
        chk = _sensitive_check(ctx, eid, progress)
        chk["list_count"] = _store_list(ctx.conn, eid, chk)
        ex = runner.get_execution(ctx.conn, eid)
        opts = loads(ex["options_json"], {}) or {}
        opts["sensitive_check"] = chk
        opts["preflight_version"] = preflight.PREFLIGHT_VERSION
        ctx.conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(opts), eid))
        out = preflight.describe(ctx.conn, eid)
        if isinstance(progress, Progress):
            progress.begin_commit()
        elif progress is not None:
            progress.check()
        return out
    return _tx(ctx, build)


def _check_authorized(conn: Any, ex: Any, opts: dict) -> None:
    """重複の写しのごみ箱送り・完全削除は、利用者の確認（件数の一致）と対象一覧の確定を通ったものだけを動かす。
    どの入口（execute / quarantine / trash_dups / CLI）から来ても、ここで確かめる。続きのときも同じ。"""
    if conn.execute("""SELECT 1 FROM ops o JOIN group_decisions d ON d.gkey=o.sha256
                       WHERE d.kind='dup' AND d.mode='keep' AND o.execution_id=?
                         AND o.status IN ('planned','doing') LIMIT 1""", (ex["id"],)).fetchone():
        raise ApiError("target_list_changed", "「削除しない」に変わった組があります。対象を選び直してください")
    if conn.execute("""SELECT 1 FROM ops o JOIN files f ON f.id=o.file_id
                       JOIN group_decisions d ON d.latest_sha=o.sha256 AND d.latest_path=f.rel_path
                       WHERE d.kind='series' AND d.mode='latest' AND o.execution_id=?
                         AND o.status IN ('planned','doing') LIMIT 1""", (ex["id"],)).fetchone():
        raise ApiError("target_list_changed", "「最新だけ残す」で選んだ版が含まれています。対象を選び直してください")
    auth = opts.get("authorization") or {}
    if not auth or auth.get("mode") != ex["mode"]:
        n = dups.planned_count(conn, int(ex["id"]))
        if ex["mode"] == "purge":
            raise ApiError("confirm_required", f"完全削除は、対象の件数（{n} 件）を入力して確かめてから実行してください")
        raise ApiError("confirm_required", f"{n} 件をごみ箱へ送ります。送ってよいか確かめてから実行してください")
    if auth.get("digest") != dups.target_digest(conn, int(ex["id"])):
        raise ApiError("target_list_changed", "確かめた対象の一覧と、台帳の対象が違います。対象の一覧を作り直してください")
    allowed = set(auth.get("seqs") or [])
    active = {int(r[0]) for r in conn.execute("SELECT seq FROM ops WHERE execution_id=? AND status IN "
                                              "('planned','doing')", (ex["id"],))}
    if not active <= allowed:
        raise ApiError("target_list_changed", "確かめた対象の一覧に無い操作があります。対象の一覧を作り直してください")


def _write_mapping(ctx: Context, eid: int) -> list[dict]:
    conn = ctx.conn
    ex = runner.get_execution(conn, eid)
    to_dest = ex["kind"] in ("organize", "quarantine") and \
        preflight.output_base_problem(ctx.root, ex["kind"], ex["dest_root"]) is None
    files = mapping.write(conn, eid, str(ctx.session_id), to_dest=to_dest, root=ctx.root)
    s = loads(ex["summary_json"], {}) or {}
    s["mapping_files"] = (s.get("mapping_files") or []) + files
    conn.execute("UPDATE executions SET summary_json=? WHERE id=?", (dumps(s), eid))
    conn.commit()
    return files


def job_execute(ctx: Context, params: dict, progress: Any) -> dict:
    """実行を始める、または中断した実行の続きを行う（どの種類の実行でも）。
    ack_sensitive に事前確認の結果の sensitive_ack_token を渡すと、見られる人が限られていそうな資料を整理先に置く
    ことの確認の印を、この実行に付ける（別の事前確認の結果の値は効かない）。"""
    return _run(ctx, _eid(params), progress, params)


def _apply_ack(ctx: Context, ex: Any, opts: dict, token: Any) -> None:
    """確認の印を、照合した予定と明細の版に付ける。"""
    if not token:
        return
    if not isinstance(token, str):
        raise ApiError("bad_params", "ack_sensitive には、事前確認の結果の sensitive_ack_token を渡してください")
    chk = opts.get("sensitive_check") or {}
    if (ex["kind"] in ("organize", "quarantine") and ex["status"] in ("planned", "running", "interrupted")
            and chk.get("file_ids") and token == chk.get("digest")):
        opts["sensitive_ack"] = {"digest": chk["digest"], "count": len(chk["file_ids"]), "at": utc_now()}
        cur = ctx.conn.execute("UPDATE executions SET options_json=? WHERE id=? AND status=? AND options_json IS ?",
                               (dumps(opts), ex["id"], ex["status"], ex["options_json"]))
        if cur.rowcount != 1:
            ctx.conn.rollback()
            raise ApiError("execution_changed", "確認の間に実行の状態が変わりました。一覧を読み直してください")
        ctx.conn.commit()


def job_undo(ctx: Context, params: dict, progress: Any) -> dict:
    target = _eid(params)
    preflight.check_root(ctx.root)
    conn = ctx.conn
    t = runner.get_execution(conn, target)
    locks = [ctx.root] + ([t["dest_root"]] if t["dest_root"] else [])
    with fsops.ExecLocks(locks):
        runner.tune_for_execution(conn)
        try:
            uid = undo.plan_undo(conn, ctx.root, target, progress)
        finally:
            runner.tune_back(conn)
    res = _run(ctx, uid, progress)
    res["undo_of"] = target
    return res


def job_quarantine(ctx: Context, params: dict, progress: Any) -> dict:
    eid = _int(params, "execution_id", required=True)
    assert eid is not None
    if runner.get_execution(ctx.conn, eid)["kind"] != "quarantine":
        raise ApiError("bad_params", "隔離の実行ではありません")
    return _run(ctx, eid, progress, params)


def job_trash_dups(ctx: Context, params: dict, progress: Any) -> dict:
    eid = _int(params, "execution_id", required=True)
    assert eid is not None
    conn = ctx.conn
    ex = runner.get_execution(conn, eid)
    _check_token(ctx, eid, params)
    if ex["kind"] != "trash_dups":
        raise ApiError("bad_params", "重複の写しの実行ではありません")
    if ex["status"] == "planned":
        n = dups.planned_count(conn, eid)
        if ex["mode"] == "purge":
            cnt = _int(params, "confirm_count")
            if cnt != n:
                raise ApiError("confirm_mismatch", f"確認の件数が一致しません（対象は {n} 件です）。完全削除は行いませんでした")
        elif not _bool(params, "confirm"):
            raise ApiError("confirm_required", f"{n} 件をごみ箱へ送ります。送ってよいか確かめてから実行してください")
        if ex["mode"] == "trash":
            ok, why = fsops.trash_support(ctx.root)
            if not ok:
                raise ApiError("trash_unavailable", why)
        _authorize(conn, ex, n)
    return _run(ctx, eid, progress)


def _authorize(conn: Any, ex: Any, n: int) -> None:
    """確認を通ったことを、確かめた対象の一覧（照合値・件数・連番）とともに台帳に残す（_run が毎回確かめる）。"""
    eid = int(ex["id"])
    opts = loads(ex["options_json"], {}) or {}
    tl = opts.get("target_list") or {}
    if not tl or tl.get("digest") != dups.target_digest(conn, eid) or int(tl.get("count", -1)) != n:
        raise ApiError("target_list_changed", "対象の一覧を作った後に対象が変わりました。対象の一覧を作り直してください")
    kept = [f for f in tl.get("files") or [] if os.path.isfile(platform_fs.long_path(f["path"]))]
    if not kept:
        raise ApiError("target_list_missing", "保存した対象の一覧が見つかりません。対象の一覧を作り直してから実行してください")
    seqs = [int(r[0]) for r in conn.execute("SELECT seq FROM ops WHERE execution_id=? AND status='planned' ORDER BY seq",
                                            (eid,))]
    opts["authorization"] = {"mode": ex["mode"], "count": n, "digest": tl["digest"], "seqs": seqs, "at": utc_now(),
                             "target_list_files": [f["path"] for f in kept]}
    conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(opts), eid))
    conn.commit()


# ------------------------------------------------------------------ API
def execution_defaults(ctx: Context, params: dict) -> dict:
    ctx.require()
    root = ctx.root
    risks = ctx.root_risks()
    return {"root": root, "default_dest": preflight.default_dest(root), "default_zip": preflight.default_zip(root),
            "inside_dest": os.path.join(root, preflight.INSIDE_DEST_NAME),
            "execution_blocked": bool(risks), "root_risks": risks,
            "options": {k: list(v) for k, v in preflight.OPTION_CHOICES.items()},
            "option_defaults": preflight.OPTION_DEFAULTS,
            "trash_available": fsops.trash_support(root)[0]}


def output_count(ctx: Context, params: dict) -> dict:
    """原本を調べ直す前の出力予定。除外に伴い外れる同じ内容の資料も事前確認と同じく数える。"""
    from ..plan import store
    ctx.require()
    pid = _int(params, "plan_id", required=True)
    assert pid is not None
    plan = store.get_plan(ctx.conn, pid)
    store.require_fresh(ctx.conn, plan)
    if _str(params, "plan_version", required=True) != plan["updated_at"]:
        raise ApiError("plan_changed", "整理案が変わりました。選択し直してください")
    mode = _str(params, "mode", required=True)
    if mode not in preflight.MODES:
        raise ApiError("bad_params", "出力方法を選び直してください")
    options = preflight.parse_options(params.get("options"))
    ids = set(preflight.parse_file_ids(params.get("exclude_file_ids"), "exclude_file_ids"))
    cands = preflight.exclusion_candidates(ctx.conn, pid)
    same = preflight.exclusion_effect(cands, ids)["same_content"]
    copies = mode == "move" or options["dup_policy"] == "keep_all"
    included = sum(1 for fid, (_, action) in cands.items() if (copies or action == "place")
                   and fid not in ids and fid not in same)
    return {"included": included}


def preflight_api(ctx: Context, params: dict) -> dict:
    ctx.require()
    _no_exec_job(ctx)
    return _preflight(ctx, params, None)


def job_preflight(ctx: Context, params: dict, progress: Any) -> dict:
    """事前確認をジョブで行う（ファイルが多く、照合値を取るのに時間がかかるとき。進み具合と中止ができる）。
    結果は preflight と同じ形。中止したら予定ごと残さない。"""
    if params.get("kind") == "quarantine":
        return _preflight_quarantine(ctx, params, progress)
    return _preflight(ctx, params, progress)


def _preflight(ctx: Context, params: dict, progress: Any) -> dict:
    plan_id = _int(params, "plan_id", required=True)
    mode = _str(params, "mode", required=True)
    if "node_ids" in params and params["node_ids"] is None:
        raise ApiError("bad_params", "出力するフォルダを選んでください")
    # 実行の予定（操作）と、見られる人が限られていそうな資料の確認の結果は、同じ取引で確定する（Codex 第 26 回 高1）。
    # 確認の途中で止まったり失敗したりしたら、予定ごと残さない。応答も同じ取引の中で組み立てる（第 27 回）
    return _with_check(ctx, lambda: int(preflight.organize(
        ctx.conn, ctx.root, int(plan_id or 0), str(mode), _str(params, "dest_root"),
        params.get("options"), params.get("exclude_file_ids"), params.get("node_ids"),
        _str(params, "plan_version"))["execution_id"]), progress)


def mapping_preview(ctx: Context, params: dict) -> dict:
    ctx.require()
    eid = _eid(params)
    runner.get_execution(ctx.conn, eid)
    offset, limit = _page(params)
    where, args = "execution_id=?", [eid]
    for col in ("status", "op"):
        v = params.get(col)
        vals = v if isinstance(v, list) else ([v] if v else [])
        if vals:
            where += f" AND {col} IN ({','.join('?' * len(vals))})"
            args += vals
    total = ctx.conn.execute(f"SELECT COUNT(*) FROM ops WHERE {where}", args).fetchone()[0]
    rows = list(mapping.rows(ctx.conn, eid, params.get("status"), params.get("op"), offset, limit))
    counts = runner.summarize(ctx.conn, eid)
    return {"execution_id": eid, "columns": mapping.COLUMNS, "total": total, "offset": offset, "limit": limit,
            "items": rows, "counts": counts}


def _brief(ctx: Context, r: Any) -> dict:
    s = loads(r["summary_json"], {}) or {}
    o = loads(r["options_json"], {}) or {}
    st = runner.effective_status(r, _RUNNING)
    k = runner.count_kinds(ctx.conn, int(r["id"]))     # 台帳から数え直す（前の版の要約は対応表のファイルも数えていた）
    files_done = k["files"]["done"]
    chk = None
    if st == "interrupted" and k["files"]["doing"]:
        # 落ちた直後は、実際に済んだものも台帳では「途中」のまま。続きの調べ直しと同じ判定で実物を数える（読むだけ）
        try:
            chk = runner.interrupted_check(ctx.conn, int(r["id"]), ctx.root)
            files_done += chk["done"]
        except (OSError, ApiError):
            chk = None
    return {"id": r["id"], "kind": r["kind"], "mode": r["mode"], "plan_id": r["plan_id"], "dest_root": r["dest_root"],
            "status": st, "started_at": r["started_at"], "finished_at": r["finished_at"],
            "undo_of": o.get("undo_of"), "by_status": s.get("by_status"), "files_done": files_done,
            "scope_total": o.get("scope_total"),
            "files_done_recorded": k["files"]["done"], "interrupted_check": chk,
            "dirs_done": k["dirs"]["done"], "extras_done": k["extras"]["done"], "by_kind": k,
            "pending_undo": undo.blocking_undo(ctx.conn, int(r["id"])) if r["kind"] != "undo" else None,
            "can_resume": r["mode"] != "zip" and st in ("planned", "interrupted") and
            not (st == "planned" and o.get("selected_folders")) and
            (r["kind"] == "undo" or undo.blocking_undo(ctx.conn, int(r["id"])) is None)
            and not preflight.preflight_stale(r, o),
            "preflight_stale": preflight.preflight_stale(r, o),
            "execution_token": o.get("execution_token"),
            "can_undo": r["mode"] != "zip" and r["kind"] != "undo" and st in ("done", "interrupted") and r["kind"] != "trash_dups",
            "mapping_files": [m["path"] for m in s.get("mapping_files") or []],
            # 完全な対応表（利用者の側。外したファイルも含む）と、整理先に置いた表（置いた資料の行だけ）。第 28 回 高6
            "mapping_full_files": [m["path"] for m in s.get("mapping_files") or [] if not m.get("in_dest")],
            "mapping_dest_files": [m["path"] for m in s.get("mapping_files") or [] if m.get("in_dest")],
            "mapping_full_dir": str(paths.digger_home() / "exports")}


def execution_list(ctx: Context, params: dict) -> dict:
    ctx.require()
    items = [_brief(ctx, r) for r in ctx.conn.execute("SELECT * FROM executions ORDER BY id DESC")]
    return {"items": items, "total": len(items),
            "interrupted": [i["id"] for i in items if i["status"] == "interrupted"]}


def execution_detail(ctx: Context, params: dict) -> dict:
    ctx.require()
    eid = _eid(params)
    r = runner.get_execution(ctx.conn, eid)
    d = _brief(ctx, r)
    d["options"] = public_options(loads(r["options_json"], {}))
    d["summary"] = loads(r["summary_json"], {})
    d["counts"] = runner.summarize(ctx.conn, eid)
    d["preflight"] = preflight.describe(ctx.conn, eid)
    if r["kind"] == "trash_dups":
        # 確認の画面を開き直しても同じ数・同じ一覧を出せるように（trash_dups_plan の結果と同じ項目）
        tl = d["options"].get("target_list") or {}
        auth = d["options"].get("authorization") or {}
        d["preflight"]["confirm_count"] = int(auth.get("count") or tl.get("count") or dups.planned_count(ctx.conn, eid))
        d["preflight"]["target_list_files"] = tl.get("files") or []
        d["preflight"]["irreversible"] = r["mode"] == "purge"
    d["undos"] = [x["id"] for x in ctx.conn.execute("SELECT id, options_json FROM executions WHERE kind='undo'")
                  if (loads(x["options_json"], {}) or {}).get("undo_of") == eid]
    d["not_undoable"] = ctx.conn.execute("SELECT COUNT(*) FROM ops WHERE execution_id=? AND status='done' "
                                         "AND op IN ('trash','delete')", (eid,)).fetchone()[0]
    return d


def execution_discard(ctx: Context, params: dict) -> dict:
    """まだ始めていない実行（事前確認だけ済んだもの）を消す。"""
    ctx.require()
    eid = _eid(params)

    def go() -> dict:
        r = runner.get_execution(ctx.conn, eid)
        token = (loads(r["options_json"], {}) or {}).get("execution_token")
        _match_token(params.get("execution_token"), token, required=r["kind"] in ("organize", "quarantine"))
        if r["status"] != "planned":
            raise ApiError("bad_params", "始まった実行は消せません（取り消しを使ってください）")
        if r["kind"] == "undo":
            # 取り消しの準備は元の実行の記録も変えている（行っていない操作の印など）。予定だけを消すと元に戻せなく
            # なるので消さない（第 28 回 高5）
            raise ApiError("bad_params", "取り消しの予定は消せません。元の実行の画面の「取り消す」で続けてください")
        # 読んでから消すまでに、別の接続で実行が始まっていれば消さない（状態を条件にして消す。第 29 回 中2）
        cur = ctx.conn.execute("DELETE FROM executions WHERE id=? AND status='planned' AND started_at IS NULL "
                               "AND json_extract(options_json, '$.execution_token') IS ?", (eid, token))
        if cur.rowcount != 1:
            raise ApiError("bad_params", "始まった実行は消せません（取り消しを使ってください）")
        ctx.conn.execute("DELETE FROM ops WHERE execution_id=?", (eid,))
        ctx.conn.execute("DELETE FROM sensitive_items WHERE execution_id=?", (eid,))
        return {"deleted": eid}
    _no_exec_job(ctx)
    return _tx(ctx, go)


def mapping_export(ctx: Context, params: dict) -> dict:
    """対応表を DIGGER_HOME/exports に出し直す（画面の「対応表をもう一度書き出す」。設計 7.3）。"""
    ctx.require()
    eid = _eid(params)
    runner.get_execution(ctx.conn, eid)
    files = mapping.write(ctx.conn, eid, str(ctx.session_id), to_dest=False)
    return {"execution_id": eid, "files": files, "dir": str(paths.digger_home() / "exports")}


def quarantine_preview(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    d = quarantine.preview(ctx.conn, ctx.root, offset, limit)
    d["execution_blocked"] = bool(ctx.root_risks())
    return d


def quarantine_plan(ctx: Context, params: dict) -> dict:
    """隔離の操作ログを作る（まだ動かさない）。動かすのは job_start(quarantine, {execution_id, execution_token})。"""
    ctx.require()
    _no_exec_job(ctx)
    return _preflight_quarantine(ctx, params, None)


def _preflight_quarantine(ctx: Context, params: dict, progress: Any) -> dict:
    return _with_check(ctx, lambda: quarantine.plan(ctx.conn, ctx.root, {"built": _built_marker(ctx.conn)},
                                                    params.get("exclude_file_ids"), progress), progress)


def trash_dups_preview(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    gid = _int(params, "group_id")
    sha = _str(params, "sha256", required=gid is not None)
    if sha and gid is None:
        raise ApiError("bad_params", "重複の組を指定してください")
    d = dups.preview(ctx.conn, ctx.root, offset, limit, _str(params, "q", max_len=1000) or "",
                     _str(params, "sort") or "id", gid, sha)
    d["execution_blocked"] = bool(ctx.root_risks())
    return d


def trash_dups_plan(ctx: Context, params: dict) -> dict:
    """重複の写しの操作ログを作り、対象の一覧を対応表として先に保存する（設計 7.5）。動かすのは job_start(trash_dups)。"""
    ctx.require()
    _no_exec_job(ctx)
    mode = _str(params, "mode") or "trash"
    conn = ctx.conn
    file_ids = params.get("file_ids")
    sel = None if file_ids is None else preflight.parse_file_ids(file_ids, "file_ids")
    generation = _int(params, "generation")
    if generation is not None:
        from ..ledger import current_generation
        if generation != current_generation(conn) or not sel:
            raise ApiError("bad_params", "重複の対象を確認できません。一覧を開き直してください")
    kept = preflight.parse_file_ids(params.get("keep_file_ids"), "keep_file_ids")
    eid = _tx(ctx, lambda: dups.plan(conn, ctx.root, mode, _bool(params, "verify", True), sel, kept))
    files = mapping.write(conn, eid, str(ctx.session_id), to_dest=False, label="対象一覧")
    if not any(f["path"].endswith(".csv") for f in files):
        # 対象の一覧を保存できなければ、確かめる手段が無いので実行を作らない
        conn.execute("DELETE FROM ops WHERE execution_id=?", (eid,))
        conn.execute("DELETE FROM sensitive_items WHERE execution_id=?", (eid,))
        conn.execute("DELETE FROM executions WHERE id=?", (eid,))
        conn.commit()
        raise ApiError("target_list_failed", "対象の一覧を保存できなかったため、実行を作りませんでした。"
                                             "Digger の保存場所の空き容量と書き込みの許可を確かめてください")
    ex = runner.get_execution(conn, eid)
    opts = loads(ex["options_json"], {}) or {}
    opts["target_list"] = {"files": files, "digest": dups.target_digest(conn, eid),
                           "count": dups.planned_count(conn, eid)}
    _tx(ctx, lambda: conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(opts), eid)))
    d = preflight.describe(conn, eid)
    d["confirm_count"] = dups.planned_count(ctx.conn, eid)
    d["target_list_files"] = files
    d["irreversible"] = mode == "purge"
    return d


def _session_state(ctx: Context) -> dict:
    rows = ctx.conn.execute("SELECT * FROM executions WHERE status IN ('running','planned','interrupted') ORDER BY id").fetchall()
    inter = [r["id"] for r in rows if runner.effective_status(r, _RUNNING) == "interrupted"]
    return {"interrupted": inter, "running": sorted(_RUNNING), "execution_blocked": bool(ctx.root_risks()),
            "planned": [r["id"] for r in rows if r["status"] == "planned"]}


def _cursor(digest: str, offset: int) -> str:
    """明細の続きの印（カーソル）。確認の結果の版（digest）と位置に結び付ける。digest は外に出さないので、
    サービスが返したカーソルを順にたどる以外に作れない（Codex 第 28 回 高1）。"""
    import hashlib
    import hmac
    mac = hmac.new(digest.encode(), f"sensitive-list:{offset}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{offset}.{mac}"


def _cursor_offset(digest: str | None, cursor: Any) -> int:
    import hmac
    if not isinstance(cursor, str) or "." not in cursor or not digest:
        raise ApiError("bad_params", "cursor には、前のページの next_cursor をそのまま渡してください")
    head = cursor.split(".", 1)[0]
    if not head.isdigit() or not hmac.compare_digest(_cursor(digest, int(head)), cursor):
        raise ApiError("bad_params", "cursor が正しくないか、確認の明細が新しくなりました。初めのページから読み直してください")
    return int(head)


def execution_sensitive(ctx: Context, params: dict) -> dict:
    """事前確認で確定した「見られる人が限られていそうな資料」（整理先に置くもの）の明細を、最後までページ送りで読む
    （事前確認の結果の sensitive_planned は 500 件まで。Codex 第 26 回 中8）。判定はやり直さず、事前確認が保存した結果
    （options_json.sensitive_check）と操作の記録（ops）を読むだけ。

    確認の印の値（sensitive_ack_token）は、初めのページ（cursor なし・offset 0）から next_cursor を順にたどって
    最後のページに着いたときだけ返す（Codex 第 28 回 高1：サービスの側で全部のページを順に渡したことを確かめる）。
    offset で飛ばして読むこともできるが、そのときは印の値を返さない。明細の末尾を越える offset は bad_params。"""
    ctx.require()
    eid = _eid(params)
    offset, limit = _page(params)
    # 確認の結果の大きな JSON（理由・持ち主）は Python に読み込まない。要る値だけを台帳で取り出す（第 28 回 低3）
    m = ctx.conn.execute(
        "SELECT json_extract(options_json, '$.execution_token') AS token, "
        "json_extract(options_json, '$.sensitive_check.digest') AS digest, "
        "json_extract(options_json, '$.sensitive_check.available') AS available, "
        "json_array_length(options_json, '$.sensitive_check.file_ids') AS n, "
        "json_extract(options_json, '$.sensitive_check.list_count') AS list_count, "
        "json_extract(options_json, '$.sensitive_ack.digest') AS ack FROM executions WHERE id=?", (eid,)).fetchone()
    if m is None:
        raise ApiError("not_found", f"実行 {eid} はありません")
    _match_token(params.get("execution_token"), m["token"])
    digest = m["digest"]
    n_ids = int(m["n"] or 0)
    cursor = params.get("cursor")
    chain = False
    if cursor is not None:
        offset = _cursor_offset(digest, cursor)
        chain = True
    elif offset == 0:
        chain = True                       # 初めのページ
    total = _list_count(ctx, eid, digest, m["list_count"], m["token"]) if n_ids and digest else 0
    if offset > 0 and offset >= total:
        raise ApiError("bad_params", f"offset が明細の件数（{total} 件）を越えています")
    # 確定したときの操作の順の表を、範囲で読む（第 28 回 低3）
    rows = ctx.conn.execute(
        "SELECT o.file_id, o.src, o.dst, o.status, s.reasons, s.owner_key, s.owner_label, s.personal, s.sensitive "
        "FROM sensitive_items s JOIN ops o ON o.id=s.op_id "
        "WHERE s.execution_id=? AND s.digest=? AND s.ord>=? AND s.ord<? ORDER BY s.ord",
        (eid, digest, offset, offset + limit)).fetchall() if total else []
    items = [{"file_id": int(r["file_id"]), "src": r["src"], "dst": r["dst"], "status": r["status"],
              "reasons": loads(r["reasons"], []) or [], "owner_key": r["owner_key"], "owner_label": r["owner_label"],
              "personal": None if r["personal"] is None else bool(r["personal"]),
              "sensitive": None if r["sensitive"] is None else bool(r["sensitive"])}
             for r in rows]
    if not ctx.conn.execute(
            "SELECT 1 FROM executions WHERE id=? AND json_extract(options_json, '$.execution_token') IS ? "
            "AND json_extract(options_json, '$.sensitive_check.digest') IS ?",
            (eid, m["token"], digest)).fetchone():
        raise ApiError("execution_changed", "確認の明細が新しくなりました。初めのページから読み直してください")
    complete = offset + len(items) >= total
    nxt = offset + len(items)
    return {"execution_id": eid, "total": total, "offset": offset, "limit": limit, "items": items,
            "sensitive_count": n_ids, "sensitive_checked": m["available"] == 1,
            "sensitive_ack_required": bool(n_ids) and m["ack"] != digest,
            "complete": complete,
            "next_cursor": _cursor(digest, nxt) if chain and digest and not complete else None,
            "sensitive_ack_token": digest if n_ids and complete and chain else None}


def _list_count(ctx: Context, eid: int, digest: str, list_count: Any, token: str | None) -> int:
    """明細の表の件数。前の版の台帳で作った実行（表が無い・版が違う）なら、ここで作る（そのときだけ確認の結果を読む）。"""
    if isinstance(list_count, int) and ctx.conn.execute(
            "SELECT 1 FROM sensitive_items WHERE execution_id=? AND digest=? LIMIT 1", (eid, digest)).fetchone():
        return list_count

    def build() -> int:
        # 書き込み権を取るのと同時に版を照合する。以降の明細の生成・件数の記録は同じ取引に入る。
        cur = ctx.conn.execute(
            "UPDATE executions SET options_json=options_json WHERE id=? "
            "AND json_extract(options_json, '$.execution_token') IS ? "
            "AND json_extract(options_json, '$.sensitive_check.digest')=?",
            (eid, token, digest))
        if cur.rowcount != 1:
            raise ApiError("execution_changed", "確認の明細が新しくなりました。初めのページから読み直してください")
        ex = runner.get_execution(ctx.conn, eid)
        chk = (loads(ex["options_json"], {}) or {})["sensitive_check"]
        cnt = _store_list(ctx.conn, eid, chk)
        ctx.conn.execute("UPDATE executions SET options_json=json_set(options_json, '$.sensitive_check.list_count', ?) "
                         "WHERE id=?", (cnt, eid))
        return cnt
    return int(_tx(ctx, build))


def public_options(opts: dict | None) -> dict:
    """実行の設定のうち、外に返してよい形（確認の印の値 digest を除く。Codex 第 28 回 高1）。"""
    out = dict(opts or {})
    out.pop("selection_basis", None)
    for k in ("sensitive_check", "sensitive_ack"):
        v = out.get(k)
        if isinstance(v, dict) and "digest" in v:
            v = dict(v)
            v["digest_present"] = bool(v.pop("digest"))
            out[k] = v
    return out


METHODS: dict[str, Callable] = {
    "output_count": output_count,
    "execution_defaults": execution_defaults, "preflight": preflight_api, "mapping_preview": mapping_preview,
    "execution_list": execution_list, "execution_detail": execution_detail, "execution_discard": execution_discard,
    "mapping_export": mapping_export, "quarantine_preview": quarantine_preview, "quarantine_plan": quarantine_plan,
    "trash_dups_preview": trash_dups_preview, "trash_dups_plan": trash_dups_plan,
    "execution_sensitive": execution_sensitive,
}
JOBS: dict[str, Callable] = {"preflight": job_preflight, "execute": job_execute, "undo": job_undo, "quarantine": job_quarantine,
                             "trash_dups": job_trash_dups}
SESSION_STATE = _session_state
