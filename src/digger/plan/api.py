"""整理案の API（設計 6 章・9.3）。台帳にだけ書く。対象フォルダにも整理先にも書かない。"""
from __future__ import annotations

import functools
import os
from typing import Any, Callable

from .. import jobs, logs, paths
from ..api import _bool, _int, _page, _str
from ..context import Context
from ..errors import ApiError
from ..export import naming
from ..ledger import loads
from . import ai_exchange, compose, facets, materials, preview, propose, questions, review, store

log = logs.get("plan")

# 整理案を書き換える処理と同時に動かしてはいけないジョブ（台帳の群やファイルが変わる・実行が整理案を読む）
_BLOCKING_JOBS = ("plan_ai_export", "plan_ai_import", "scan", "analyze", "execute", "undo", "quarantine", "trash_dups", "plan_update_choices",
                  "plan_propose", "plan_create", "plan_move_branch", "plan_move_files", "plan_rule_delete", "naming_import")

# この件数を超える調査では、整理案を作る（plan_propose・plan_create）・分け方の質問の下調べ・答えの変更による
# 作り直しをジョブで動かす（API の中で長く計算してほかの API を待たせない）。API で呼ぶと use_job を返す。
# 環境変数 DIGGER_PLAN_JOB_FILES で変えられる（画面の試験で小さい調査でもジョブの経路を通すため）。
# CLI（python -m digger plan propose / create）は use_job を受けたら同じジョブをその場で動かす（plan/cli.py）
JOB_FILES = 5000
JOB_FILES_ENV = "DIGGER_PLAN_JOB_FILES"


def job_files() -> int:
    v = os.environ.get(JOB_FILES_ENV, "").strip()
    if v:
        try:
            return max(0, int(v))
        except ValueError:
            log.warning("%s の値が数ではないので既定（%s 件）を使います：%r", JOB_FILES_ENV, JOB_FILES, v)
    return JOB_FILES


def _files_now(conn: Any) -> int:
    from ..ledger import current_generation
    return int(conn.execute("SELECT COUNT(*) FROM files WHERE seen_gen=?", (current_generation(conn),)).fetchone()[0])


def _needs_job(ctx: Context) -> bool:
    return _files_now(ctx.conn) > job_files()


def _use_job(kind: str, what: str) -> ApiError:
    return ApiError("use_job", f"ファイルが多い調査では、{what}に時間がかかるため、ジョブ（job_start の kind「{kind}」）で"
                               "動かしてください。進み具合を見られ、途中で取り消せます")


def _writes(fn: Callable[[Context, dict], Any]) -> Callable[[Context, dict], Any]:
    """書き込む API：調査が開いていること、邪魔なジョブが動いていないことを確かめ、成功したら確定、失敗したら戻す。"""
    @functools.wraps(fn)
    def wrapper(ctx: Context, params: dict) -> Any:
        ctx.require()
        j = ctx.jobs.running()
        if j is not None and j.kind in _BLOCKING_JOBS:
            raise ApiError("job_running", f"{store.job_text(j.kind)}が動いているあいだは整理案を変えられません。終わってからにしてください")
        conn = ctx.conn
        try:
            out = fn(ctx, params)
            conn.commit()
            return out
        except BaseException:
            conn.rollback()
            raise
    return wrapper


def _plan_id(params: dict) -> int:
    v = _int(params, "plan_id", params.get("id"), required=True)
    assert v is not None
    return v


def _levels(params: dict) -> list[str]:
    lv = params.get("levels")
    if isinstance(lv, str):
        lv = [x.strip() for x in lv.split(",") if x.strip()]
    return store.validate_levels(lv)


# ------------------------------------------------------------------ 一覧・詳細
def plan_list(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    items = [store.plan_brief(c, p) for p in c.execute(store.BRIEF_SELECT + " ORDER BY id")]
    return {"items": items, "total": len(items)}


def plan_detail(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    p = store.get_plan(c, _plan_id(params), brief=True)
    d = store.plan_brief(c, p)
    cap = int(store.settings(c)["folder_cap"])
    d["cap"] = cap
    d["attention"] = dict(c.execute(f"""SELECT COUNT(CASE WHEN i.source='check' THEN 1 END) AS checks,
        COUNT(CASE WHEN {preview.RELOCATED} THEN 1 END) AS relocated,
        COUNT(CASE WHEN i.dest_name<>f.name THEN 1 END) AS renamed,
        COUNT(CASE WHEN i.source='user' THEN 1 END) AS edited
        FROM plan_items i JOIN files f ON f.id=i.file_id JOIN plan_nodes n ON n.id=i.node_id
        WHERE i.plan_id=? AND i.action='place'""", (p["id"],)).fetchone())
    d["attention"]["unsorted"] = c.execute(
        "SELECT COALESCE(SUM(desc_files),0) FROM plan_nodes WHERE plan_id=? AND axis='unsorted' AND parent_id IS NULL",
        (p["id"],)).fetchone()[0]
    d["level_states"] = [review.level_state(c, p["id"], i, cap) for i in range(1, int(d["review_levels"]) + 1)]
    d["rules"] = store.rules_of(c, p["id"], brief=True)
    d["executions"] = [dict(r) for r in c.execute(
        "SELECT id, kind, mode, dest_root, status, started_at, finished_at FROM executions WHERE plan_id=? ORDER BY id",
        (p["id"],))]
    return d


def plan_axes(ctx: Context, params: dict) -> dict:
    """軸ごとの被覆率・フォルダ数・最大フォルダ（画面で軸を選ぶときの材料。10.3-1）。"""
    ctx.require()
    u = facets.load(ctx.conn, store.settings(ctx.conn))
    s = propose.suggest(u)
    return {"axes": s["axes"], "files": s["files"], "cap": s["cap"],
            "unapplied_overrides": u.unapplied_overrides}


def plan_rules(ctx: Context, params: dict) -> dict:
    ctx.require()
    pid = _plan_id(params)
    p = store.get_plan(ctx.conn, pid, brief=True)
    opts = loads(p["options_json"], {}) or {}
    un = set(opts.get("unapplied_rules") or [])
    why = opts.get("unapplied_reasons") or {}
    items = store.rules_of(ctx.conn, pid, brief=True)
    for r in items:
        r["applied"] = r["id"] not in un
        r["unapplied_reason"] = (why.get(str(r["id"])) or "直したフォルダが今の構成にありません") if r["id"] in un else None
    return {"items": items, "total": len(items), "unapplied": sorted(un)}


# ------------------------------------------------------------------ 作る・変える
def _propose(ctx: Context, params: dict, progress: Any = None) -> dict:
    create = _str(params, "create") or "default"
    if create not in ("default", "all", "none"):
        raise ApiError("bad_params", "create は default / all / none のどれかで指定してください")
    check = progress.check if progress is not None else None

    def step(done: int, total: int, label: str) -> None:
        if progress is not None:
            progress.update(phase="plan_propose", done=done, total=total, label=label)
            progress.check()
    c = ctx.conn
    n_st = len(compose.STYLES)
    total = 2 + n_st + (0 if create == "none" else (n_st if create == "all" else 1))
    step(0, total, "調査の結果を読んでいます")
    u = facets.load(c, store.settings(c))
    if not u.placeable():
        raise ApiError("no_files", "整理案に入れられるファイルがありません。走査が終わっているか確かめてください")
    s = propose.suggest(u)
    # 既定と別案は「フォルダごとに組み立てる」組み立て方（業務を先・案件を先・年度を先・今の部署を保つ）。
    # 軸を並べる従来の案は axis_suggestions に残す（作らない。利用者が軸を選んで plan_create で作れる）
    step(1, total, "ファイルの手がかりを読んでいます")
    # 組み立て方の比べは store.rebuild を通らない計算なので、ここで分析・整理案づくりの区間に入る（実行の担当の依頼。
    # 別の調査の分析と同時に動かさない。同じスレッドの入れ子は通る）
    with jobs.compute_section("整理案づくり"):
        mats = materials.load(c, u)
        styles = compose.suggest_styles(u, mats, step=lambda i, lab: step(2 + i, total, f"組み立て方を比べています（{lab}）"))
    for sg in s["suggestions"]:
        sg["default"] = False
        sg["label"] = "・".join(facets.AXIS_LABELS[a] for a in sg["levels"])
    s["axis_suggestions"] = s["suggestions"]
    s["suggestions"] = styles
    created = []
    todo = [] if create == "none" else [(i, sg) for i, sg in enumerate(s["suggestions"])
                                        if create == "all" or sg["default"]]
    for n, (i, sg) in enumerate(todo):
        step(2 + n_st + n, total, f"整理案を作っています（{n + 1}/{len(todo)}）")
        name = None if sg["default"] else f"別案 {i}（{sg['label']}）"
        pid = store.create(c, sg["levels"], name, auto=True, reasons=sg["reasons"], u=u, mats=mats, check=check)
        sg["plan_id"] = pid
        created.append(pid)
    if progress is not None:
        progress.update(done=total)
    log.info("整理案の自動提案：調査 %s、作成 %s", ctx.session_id, created)
    return {**s, "created": created, "unapplied_overrides": u.unapplied_overrides}


def _in_job(ctx: Context, progress: Any, fn: Callable[[], dict]) -> dict:
    """ジョブの中で整理案を書く：邪魔なジョブは JobManager が 1 つずつ動かすので無い。取り消し・失敗では何も書かない。"""
    ctx.require()
    conn = ctx.conn
    try:
        out = fn()
        if progress is not None:
            progress.check()
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return out


@_writes
def plan_propose(ctx: Context, params: dict) -> dict:
    """自動提案（設計 6.1）。create：default（既定の 1 案を作る、既定値）/ all（別案も作る）/ none（作らない）。
    ファイルが job_files() 件を超える調査では use_job（ジョブ plan_propose で作る。CLI は同じジョブをその場で動かす）。"""
    if _needs_job(ctx):
        raise _use_job("plan_propose", "整理案づくり")
    return _propose(ctx, params)


def job_plan_propose(ctx: Context, params: dict, progress: Any) -> dict:
    """ジョブ：自動提案（params・結果は plan_propose と同じ）。取り消すと整理案を作らない。"""
    return _in_job(ctx, progress, lambda: _propose(ctx, params, progress))


def _create(ctx: Context, params: dict, progress: Any = None) -> dict:
    levels = _levels(params)
    name = _str(params, "name", max_len=200)
    choices = store.validate_choices(params.get("choices"))
    if progress is not None:
        progress.update(phase="plan_create", done=0, total=1, label="整理案を組み立てています")
    pid = store.create(ctx.conn, levels, name, choices=choices,
                       check=progress.check if progress is not None else None)
    if progress is not None:
        progress.update(done=1)
    return store.plan_brief(ctx.conn, store.get_plan(ctx.conn, pid, brief=True))


@_writes
def plan_create(ctx: Context, params: dict) -> dict:
    if _needs_job(ctx):
        _levels(params)
        store.validate_choices(params.get("choices"))
        raise _use_job("plan_create", "整理案づくり")
    return _create(ctx, params)


def job_plan_create(ctx: Context, params: dict, progress: Any) -> dict:
    """ジョブ：軸か組み立て方を選んで整理案を作る（params・結果は plan_create と同じ）。取り消すと作らない。"""
    return _in_job(ctx, progress, lambda: _create(ctx, params, progress))


def _questions_args(ctx: Context, params: dict) -> tuple[str, dict | None, list[dict], bool]:
    pid = _int(params, "plan_id")
    if pid is not None:
        p = store.get_plan(ctx.conn, pid)
        brief = store.plan_brief(ctx.conn, p)
        if brief["style"] == "external":
            raise ApiError("bad_params", "外部 AI の案はフォルダやファイルを選んで直してください。")
        if not brief.get("style"):
            raise ApiError("bad_params", "この整理案は軸を並べて作った案なので、分け方の質問はありません")
        return brief["style"], brief.get("choices"), store.rules_of(ctx.conn, pid), True
    return _str(params, "style") or "work", None, [], False


def plan_questions(ctx: Context, params: dict) -> dict:
    """利用者に聞く判断（正解が 1 つに決まらないもの）の一覧。答えごとに実際に組み立てて比べ、答えを変えても
    構成がほとんど変わらないものは出さない（skipped に理由）。選択肢ごとに、この調査での具体例を付ける。
    plan_id を渡すとその整理案の組み立て方の既定と今の値（current）、直したことを使う。plan_id が無ければ
    style（work・case・year・dept。既定 work）の既定で答える。
    作ってある結果があればすぐ返す。無く、ファイルが job_files() 件を超える調査では use_job（ジョブ
    plan_questions で下調べする）。"""
    ctx.require()
    style, choices, rules, given = _questions_args(ctx, params)
    hit = questions.cached(ctx.conn, style, choices, rules, given)
    if hit is not None:
        return hit
    if _needs_job(ctx):
        raise _use_job("plan_questions", "分け方の質問の下調べ")
    return questions.questions(ctx.conn, style, choices, rules, current_given=given)


def job_plan_questions(ctx: Context, params: dict, progress: Any) -> dict:
    """ジョブ：分け方の質問の下調べ（params は plan_questions と同じ）。結果は plan_questions と同じ形で、
    使い回しに入るので、終わったあとの plan_questions はすぐ返る。"""
    ctx.require()
    style, choices, rules, given = _questions_args(ctx, params)
    return questions.questions(ctx.conn, style, choices, rules, current_given=given, progress=progress)


@_writes
def plan_update_choices(ctx: Context, params: dict) -> dict:
    """整理案の判断（plan_questions の id → 選んだ値。null で既定に戻す）を変えて作り直す。"""
    pid = _plan_id(params)
    ch = params.get("choices")
    if not isinstance(ch, dict) or not ch:
        raise ApiError("bad_params", "choices を {id: 値} の形で指定してください")
    if _needs_job(ctx):
        raise _use_job("plan_update_choices", "作り直し")
    res = store.set_choices(ctx.conn, pid, ch)
    return {**store.plan_brief(ctx.conn, store.get_plan(ctx.conn, pid, brief=True)), "rebuild": res}


def job_plan_update_choices(ctx: Context, params: dict, progress: Any) -> dict:
    """ジョブ：答えを変えて作り直す（params は plan_update_choices と同じ）。取り消すと何も変えない。"""
    ctx.require()
    conn = ctx.conn
    pid = _plan_id(params)
    ch = params.get("choices")
    if not isinstance(ch, dict) or not ch:
        raise ApiError("bad_params", "choices を {id: 値} の形で指定してください")
    progress.update(phase="plan_update_choices", done=0, total=1, label="整理案の作り直し")
    try:
        res = store.set_choices(conn, pid, ch, check=progress.check)
        out = {**store.plan_brief(conn, store.get_plan(conn, pid, brief=True)), "rebuild": res}
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    progress.update(done=1)
    return out


def _edit(ctx: Context, params: dict, kind: str, progress: Any = None) -> dict:
    """画面からの一括編集はジョブに切り替えられる。従来の同期 API の呼び方も保つ。"""
    if progress is None and _bool(params, "background") and _needs_job(ctx):
        raise _use_job(kind, store.job_text(kind))
    pid = _plan_id(params)
    if "plan_version" in params and store.require_editable(ctx.conn, pid)["updated_at"] != params["plan_version"]:
        raise ApiError("plan_changed", "整理案が変更されました。対象を選び直してください")
    check = progress.check if progress is not None else None
    if check:
        check()
    if kind == "plan_rule_delete":
        rid = _int(params, "rule_id", required=True)
        return review.delete_rule(ctx.conn, pid, int(rid or 0), check=check)
    if kind == "plan_move_files":
        return review.move_files(ctx.conn, pid, params.get("file_ids"), params.get("node_id"),
                                 params.get("new_folder"), check=check)
    if kind == "naming_import" and params.get("target") == "plan":
        return _import_names(ctx, params, check)
    raise ApiError("bad_params", "整理案の編集方法を確認してください")


def _edit_job(kind: str) -> Callable:
    def job(ctx: Context, params: dict, progress: Any) -> dict:
        progress.update(phase=kind, label=store.job_text(kind))
        return _in_job(ctx, progress, lambda: _edit(ctx, params, kind, progress))
    return job


@_writes
def plan_rule_delete(ctx: Context, params: dict) -> dict:
    """直したことの記録を 1 件消して作り直す（F14）。"""
    return _edit(ctx, params, "plan_rule_delete")


def plan_check_files(ctx: Context, params: dict) -> dict:
    """要確認のファイルの一覧（level・last_level・node_id で絞る）。"""
    ctx.require()
    offset, limit = _page(params)
    return preview.plan_check_files(ctx.conn, _plan_id(params), _int(params, "level"), _int(params, "last_level"),
                                    _int(params, "node_id"), offset, limit)


@_writes
def plan_update_levels(ctx: Context, params: dict) -> dict:
    pid = _plan_id(params)
    res = review.update_levels(ctx.conn, pid, _levels(params))
    return {**store.plan_brief(ctx.conn, store.get_plan(ctx.conn, pid, brief=True)), "rebuild": res}


@_writes
def plan_duplicate(ctx: Context, params: dict) -> dict:
    pid = store.duplicate(ctx.conn, _plan_id(params), _str(params, "name", max_len=200))
    return store.plan_brief(ctx.conn, store.get_plan(ctx.conn, pid, brief=True))


@_writes
def plan_delete(ctx: Context, params: dict) -> dict:
    pid = _plan_id(params)
    store.delete(ctx.conn, pid)
    return {"deleted": pid}


@_writes
def plan_rename(ctx: Context, params: dict) -> dict:
    pid = _plan_id(params)
    store.get_plan(ctx.conn, pid)
    name = _str(params, "name", required=True, max_len=200)
    ctx.conn.execute("UPDATE plans SET name=? WHERE id=?", (name, pid))
    return store.plan_brief(ctx.conn, store.get_plan(ctx.conn, pid, brief=True))


# ------------------------------------------------------------------ 確認
def plan_level(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    lv = _int(params, "level", required=True)
    return preview.plan_level(ctx.conn, _plan_id(params), int(lv or 0), offset, limit, _str(params, "sort"),
                              _str(params, "order"), params.get("status"), _str(params, "q", max_len=500) or "")


@_writes
def plan_reject(ctx: Context, params: dict) -> dict:
    payload = params.get("payload") or {}
    reason = _str(params, "reason", required=True)
    return review.reject(ctx.conn, int(_int(params, "node_id", required=True) or 0), str(reason), payload)


@_writes
def plan_unreject(ctx: Context, params: dict) -> dict:
    return review.unreject(ctx.conn, int(_int(params, "node_id", required=True) or 0))


@_writes
def plan_approve_level(ctx: Context, params: dict) -> dict:
    return review.approve_level(ctx.conn, _plan_id(params), int(_int(params, "level", required=True) or 0))


@_writes
def plan_skip_rest(ctx: Context, params: dict) -> dict:
    return review.skip_rest(ctx.conn, _plan_id(params), int(_int(params, "level", required=True) or 0))


@_writes
def plan_reproposal(ctx: Context, params: dict) -> dict:
    return review.reproposal(ctx.conn, _plan_id(params))


@_writes
def plan_move_file(ctx: Context, params: dict) -> dict:
    return review.move_file(ctx.conn, _plan_id(params), int(_int(params, "file_id", required=True) or 0),
                            int(_int(params, "node_id", required=True) or 0))


@_writes
def plan_move_files(ctx: Context, params: dict) -> dict:
    """何件かのファイルをまとめて、今あるフォルダ（node_id）か新しく作るフォルダ（new_folder）へ移す。"""
    return _edit(ctx, params, "plan_move_files")


def _move_branch(ctx: Context, params: dict, progress: Any = None) -> dict:
    if "parent_node_id" not in params:
        raise ApiError("bad_params", "親フォルダを指定してください。最上位は null です")
    return review.move_branch(ctx.conn, _plan_id(params), int(_int(params, "node_id", required=True) or 0),
                              _int(params, "parent_node_id"), _str(params, "plan_version", required=True) or "",
                              progress.check if progress is not None else None)


@_writes
def plan_move_branch(ctx: Context, params: dict) -> dict:
    if _needs_job(ctx):
        raise _use_job("plan_move_branch", "フォルダの配置変更")
    return _move_branch(ctx, params)


def job_plan_move_branch(ctx: Context, params: dict, progress: Any) -> dict:
    progress.update(phase="plan_move_branch", label="フォルダの配置を変更中")
    return _in_job(ctx, progress, lambda: _move_branch(ctx, params, progress))


# ------------------------------------------------------------------ プレビュー
def plan_tree(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    return preview.plan_tree(ctx.conn, _plan_id(params), _int(params, "node_id"), offset, limit,
                             _str(params, "q", max_len=1000) or "", _str(params, "sort") or "tree")


def plan_destinations(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    return preview.destinations(ctx.conn, _plan_id(params), _int(params, "node_id"), _bool(params, "recursive", True),
                                _str(params, "q", max_len=1000) or "", _str(params, "filter") or "all",
                                _str(params, "sort") or "dest", offset, limit, params.get("node_ids"),
                                reason=_str(params, "reason"), reasons_only=_bool(params, "reasons_only"),
                                reason_q=_str(params, "reason_q", max_len=1000) or "")


def plan_node_files(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    return preview.plan_node_files(ctx.conn, int(_int(params, "node_id", required=True) or 0), offset, limit,
                                   _str(params, "sort"), _str(params, "order"), _bool(params, "recursive"))


def plan_unplaced(ctx: Context, params: dict) -> dict:
    ctx.require()
    offset, limit = _page(params)
    return preview.plan_unplaced(ctx.conn, _plan_id(params), _str(params, "action") or "leave", offset, limit)


def plan_file(ctx: Context, params: dict) -> dict:
    ctx.require()
    return preview.plan_file(ctx.conn, _plan_id(params), int(_int(params, "file_id", required=True) or 0))


# ------------------------------------------------------------------ 命名
@_writes
def naming_export(ctx: Context, params: dict) -> dict:
    target = _str(params, "target") or "groups"
    kinds = params.get("kinds")
    if kinds is not None and not isinstance(kinds, list):
        raise ApiError("bad_params", "kinds は配列で指定してください")
    return naming.export(ctx.conn, ctx.root, str(ctx.session_id), str(paths.digger_home()), target,
                              _str(params, "dir"), _int(params, "plan_id"), kinds)


@_writes
def naming_import(ctx: Context, params: dict) -> dict:
    if params.get("target") == "plan":
        return _edit(ctx, params, "naming_import")
    return _import_names(ctx, params)


def _import_names(ctx: Context, params: dict, check: Callable[[], None] | None = None) -> dict:
    target = _str(params, "target") or "groups"
    text = params.get("tsv_text")
    if text is None and _str(params, "tsv_path"):
        try:
            with open(str(_str(params, "tsv_path")), encoding="utf-8-sig") as fp:
                text = fp.read()
        except (OSError, UnicodeDecodeError) as exc:
            raise ApiError("bad_params", f"TSV を読めませんでした（{exc}）。UTF-8 のファイルか確かめてください")
    if not isinstance(text, str):
        raise ApiError("bad_params", "tsv_text（TSV の中身）か tsv_path を指定してください")
    res = naming.import_names(ctx.conn, target, text, _int(params, "plan_id"), check=check)
    log.info("命名の取り込み：%s 採用 %s 修正 %s 空欄 %s 無視 %s", target, res["adopted"], res["fixed"], res["blank"],
             res["ignored"])
    return res


def _session_state(ctx: Context) -> dict:
    c = ctx.conn
    rows = c.execute("SELECT status, COUNT(*), MIN(id) FROM plans GROUP BY status").fetchall()
    return {"plans": sum(r[1] for r in rows), "by_status": {r[0]: r[1] for r in rows},
            "first_id": min((r[2] for r in rows), default=None)}


METHODS: dict[str, Callable] = {
    "plan_list": plan_list, "plan_detail": plan_detail, "plan_axes": plan_axes, "plan_rules": plan_rules,
    "plan_propose": plan_propose, "plan_create": plan_create, "plan_update_levels": plan_update_levels,
    "plan_duplicate": plan_duplicate, "plan_delete": plan_delete, "plan_rename": plan_rename,
    "plan_level": plan_level, "plan_reject": plan_reject, "plan_unreject": plan_unreject,
    "plan_approve_level": plan_approve_level, "plan_skip_rest": plan_skip_rest, "plan_reproposal": plan_reproposal,
    "plan_move_branch": plan_move_branch, "plan_move_file": plan_move_file, "plan_move_files": plan_move_files, "plan_tree": plan_tree, "plan_destinations": plan_destinations, "plan_node_files": plan_node_files,
    "plan_unplaced": plan_unplaced, "plan_file": plan_file,
    "plan_questions": plan_questions, "plan_update_choices": plan_update_choices,
    "plan_rule_delete": plan_rule_delete, "plan_check_files": plan_check_files,
    "plan_ai_open": ai_exchange.open_folder, "naming_export": naming_export, "naming_import": naming_import,
}
JOBS: dict[str, Callable] = {"plan_ai_export": functools.partial(ai_exchange.run, exporting=True),
                             "plan_ai_import": functools.partial(ai_exchange.run, exporting=False),
                             "plan_questions": job_plan_questions, "plan_update_choices": job_plan_update_choices,
                             "plan_move_branch": job_plan_move_branch, "plan_propose": job_plan_propose, "plan_create": job_plan_create}
JOBS.update({kind: _edit_job(kind) for kind in ("plan_rule_delete", "plan_move_files", "naming_import")})
SESSION_STATE = _session_state
