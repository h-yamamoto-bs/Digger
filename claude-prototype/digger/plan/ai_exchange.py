"""ファイルを介した外部 AI とのやり取り。通信せず、原本にも書き込まない。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import jobs, paths, platform_fs
from ..analyze import jatext, pipeline
from ..api import _no_open, _str
from ..context import Context, normalize_folder_input
from ..errors import ApiError
from ..ledger import dumps, get_meta
from . import ai_contract as contract
from . import compose, external, facets, materials, store

BODY_CHARS = 4000
WORD_LIMIT = 8


def _words(text: str) -> list[tuple[str, int]]:
    counts = Counter(t.surface.casefold() for t in jatext.tokens_once(text)
                     if t.pos in ("名詞", "固有名詞") and 2 <= len(t.surface) <= 24
                     and not t.surface.isdecimal())
    return [(w, n) for w, n in counts.most_common(WORD_LIMIT) if n >= 2]


def _snapshot(ctx: Context, progress: jobs.Progress, *, exporting: bool) -> tuple[
        facets.Universe, dict[int, materials.Mat], dict[int, str], str]:
    c = ctx.conn
    progress.update(phase="plan_ai", label="調査とまとまりを確認しています")
    progress.check()
    if get_meta(c, "scan_completed") != "1" or pipeline.stale_reason(c):
        raise ApiError("analysis_required", "フォルダの読み取りと最新の分析を終えてから、外部 AI 用の資料を書き出してください。")
    u = facets.load(c, store.settings(c), all_members=exporting)
    progress.check()
    mats = materials.load(c, u)
    leave = external.exclusions(u, mats)
    files = {f.id: f.rel_path for f in u.placeable() if f.id not in leave}
    if not files:
        raise ApiError("no_files", "外部 AI に配置を依頼できるファイルがありません。")
    # 同じ資料から複数案を作れるよう、書き出しやアプリ再起動のたびには変えない。
    # 台帳の絶対パスやファイルの実体キーは外に出さない。
    stamp = hashlib.sha256(dumps([contract.INPUT_FORMAT, ctx.session_id, u.generation, u.analysis_run,
                                  get_meta(c, "analysis_rule_hash")]).encode())
    for row in c.execute("SELECT id, action, kind, gkey, file_key, payload_json, active FROM overrides ORDER BY id"):
        stamp.update(dumps(list(row)).encode())
    for row in c.execute("SELECT key, value_json FROM rules ORDER BY key"):
        stamp.update(dumps(list(row)).encode())
    for fid in sorted(files):
        f = u.files[fid]
        stamp.update(dumps([fid, f.rel_path, f.file_key, f.size, f.mtime_ns]).encode())
    return u, mats, files, stamp.hexdigest()[:24]


def _input(ctx: Context, progress: jobs.Progress, u: facets.Universe, mats: dict[int, materials.Mat],
           files: dict[int, str], request_id: str) -> dict:
    groups = []
    for (kind, key), members in sorted(u.group_members.items()):
        ids = sorted(files.keys() & members)
        info = u.groups.get((kind, "g:" + key))
        if len(ids) < 2 or not info:
            continue
        groups.append({"kind": kind, "name": info["name"], "status": info["status"],
                       "strength": info["strength"], "file_ids": ids})
    progress.update(label="ファイルごとの頻出語とタグをまとめています", total=len(files), done=0)
    rows: list[dict] = []
    # 本文は台帳から少しずつ取り出して語を数え、書き出し用の辞書には入れない。
    for fid, text in ctx.conn.execute("""SELECT f.id, CASE WHEN e.status='ok' THEN substr(e.text,1,?) END
        FROM files f LEFT JOIN extracts e ON e.file_id=f.id WHERE f.seen_gen=? ORDER BY f.id""",
                                     (BODY_CHARS, u.generation)):
        if fid not in files:
            continue
        if len(rows) % 50 == 0:
            progress.check()
            progress.update(done=len(rows))
        f, m = u.files[fid], mats[fid]
        rows.append({"id": fid, "name": f.name, "folder": f.rel_path.rpartition("/")[0],
                     "kind": f.values["kind"], "document_type": m.doctype, "period": m.period_label,
                     "tags": compose.tags_of(u, mats, fid, limit=10), "frequent_words": _words(text) if text else [],
                     "has_text": bool(text)})
    progress.update(done=len(rows))
    return {"format": contract.INPUT_FORMAT, "request_id": request_id, "file_count": len(rows),
            "groups": groups, "files": rows}


def _write(ctx: Context, params: dict, progress: jobs.Progress, data: dict, prompt: str, *, repair: bool) -> dict:
    user_dir = _str(params, "dir")
    base = Path(normalize_folder_input(user_dir)) if user_dir else paths.digger_home() / "exports"
    if platform_fs.is_inside(ctx.root, str(base)):
        raise ApiError("bad_params", "書き出す先は調査対象の外にしてください。")
    stem = "ai_repair" if repair else "ai_input"
    filenames = ("errors.json", "repair_prompt.txt") if repair else ("input.json", "prompt.txt")
    progress.update(label="検査結果を書き出しています" if repair else "資料を書き出しています", total=None, done=0)
    progress.check()
    try:
        base.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix=datetime.now().strftime(f"Digger_{stem}_%Y%m%d-%H%M%S_"), dir=base))
        try:
            with (directory / filenames[0]).open("x", encoding="utf-8", newline="\n") as fp:
                json.dump(data, fp, ensure_ascii=False, separators=(",", ":"))
                fp.write("\n")
            progress.check()
            with (directory / filenames[1]).open("x", encoding="utf-8", newline="\n") as fp:
                fp.write(prompt)
            size = (directory / filenames[0]).stat().st_size
            progress.begin_commit()
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
    except OSError as exc:
        raise ApiError("write_failed", f"2 つのファイルを保存できませんでした。書き出す先を確認してください（{exc}）。") from exc
    return {"dir": str(directory), "files": list(filenames), "bytes": size}


def _exchange(ctx: Context, params: dict, progress: jobs.Progress, *, exporting: bool) -> dict[str, Any]:
    text = params.get("json_text")
    if not exporting:
        if not isinstance(text, str):
            raise ApiError("bad_params", "外部 AI が返した JSON を指定してください。")
        if len(text.encode("utf-8", "surrogatepass")) > contract.MAX_BYTES:
            raise ApiError("bad_params", "返答の JSON は 4 MiB 以内にしてください。空白や任意の理由を省くと短くできます。")
    u, mats, files, request_id = _snapshot(ctx, progress, exporting=exporting)
    depth, length, cap = (int(u.settings[k]) for k in ("plan_max_levels_user", "folder_name_max_chars", "folder_cap"))
    if exporting:
        data = _input(ctx, progress, u, mats, files, request_id)
        output = _write(ctx, params, progress, data, contract.prompt(depth, length, cap), repair=False)
        return {**output, "count": len(files), "groups": len(data["groups"]), "excluded": len(u.files) - len(files)}
    progress.update(label="識別子、配置の漏れ・重複、フォルダ名と階層を検査しています")
    progress.check()
    assert isinstance(text, str)
    copies: dict[int, list[str]] = {}
    for f in u.files.values():
        if f.action == "dup_copy" and f.rep_id is not None:
            copies.setdefault(f.rep_id, []).append(f.rel_path)
    report, rows = contract.validate(text, request_id, files, depth=depth, length=length,
                                     file_length=int(u.settings["file_name_max_chars"]), copies=copies)
    if report.counts:
        output = _write(ctx, params, progress, report.data(), contract.prompt(depth, length, cap, repair=True), repair=True)
        return {**output, "valid": False, "issues": report.issues[:6], "counts": dict(report.counts),
                "missing": len(report.missing), "missing_sample": report.missing[:10]}
    progress.check()
    progress.update(label="確認用の整理案を保存しています")
    pid = store.create(ctx.conn, [], None, reasons=["外部 AI の案です。配置の漏れ・重複と構造を検査しました。分類の妥当性は確認してください。"],
                       u=u, mats=mats, check=progress.check, imported={"request_id": request_id, "folders": rows})
    progress.begin_commit()
    return {"valid": True, "plan_id": pid, "count": len(files)}


def run(ctx: Context, params: dict, progress: jobs.Progress, *, exporting: bool) -> dict:
    ctx.require()
    with jobs.compute_section("外部 AI の整理案"), ctx.conn:
        # 書き出しは同じ時点の台帳を読む。取り込みは検査開始から案の保存までを 1 取引にする。
        ctx.conn.execute("BEGIN" if exporting else "BEGIN IMMEDIATE")
        return _exchange(ctx, params, progress, exporting=exporting)


def open_folder(ctx: Context, params: dict) -> dict:
    """このアプリが作った書き出し先だけを開く。返答の JSON からはパスを受け取らない。"""
    ctx.require()
    job = ctx.jobs.get(str(_str(params, "job_id", required=True)))
    if job.kind not in ("plan_ai_export", "plan_ai_import") or job.state != "done":
        raise ApiError("bad_params", "書き出しが完了した処理を指定してください。")
    path = job.result.get("dir")
    if not path or not os.path.isdir(path) or platform_fs.is_link_like(os.lstat(path)):
        raise ApiError("not_found", "書き出したフォルダが見つかりません。")
    if not _no_open():
        platform_fs.reveal(path)
    return {"opened": not _no_open()}
