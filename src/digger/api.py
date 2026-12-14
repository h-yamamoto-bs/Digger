"""画面向け API（設計 9.3）。`Api.call(method, params)` が {"ok": true, "data": ...} か
{"ok": false, "error": {"code", "message"}} を返す。

拡張点（後続の担当が api.py を書き換えずに足せるように）：
- `digger.analyze.api` / `digger.plan.api` / `digger.execute.api` があれば import し、
  `METHODS: dict[str, fn(ctx, params) -> data]` と `JOBS: dict[str, fn(ctx, params, progress) -> result]` を登録する。
  任意で `SESSION_STATE: fn(ctx) -> dict`（session_state の extensions.<名前> に入る）。
- モジュールが無ければ黙って飛ばす。あるのに import で失敗したら app_info.extension_errors に出す。
詳しくは docs/API.md。
"""
from __future__ import annotations

import atexit
import importlib
import os
import re
import shutil
import sqlite3
import sys
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any, Callable

from . import __version__, inventory, logs, paths, personal, platform_fs
from .context import Context, normalize_folder_input
from .defaults import default_workers
from .errors import ApiError
from .export import inventory_json
from .extract.dispatcher import EXTRACTOR_VERSION
from .ledger import SCHEMA_VERSION, current_generation, dumps, get_meta, loads, ns_to_iso
from .scan.runner import PHASES, run_scan

EXTENSION_PACKAGES = ("analyze", "plan", "execute")
MAX_LIMIT = 1000


# ------------------------------------------------------------------ 引数の取り出し
def _int(params: dict, key: str, default: int | None = None, required: bool = False) -> int | None:
    v = params.get(key, default)
    if v is None:
        if required:
            raise ApiError("bad_params", f"{key} を指定してください")
        return None
    if isinstance(v, bool) or isinstance(v, float) and not v.is_integer():
        raise ApiError("bad_params", f"{key} は整数で指定してください")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ApiError("bad_params", f"{key} は整数で指定してください")


def _str(params: dict, key: str, required: bool = False, max_len: int = 4096) -> str | None:
    v = params.get(key)
    if v is None or v == "":
        if required:
            raise ApiError("bad_params", f"{key} を指定してください")
        return None
    if not isinstance(v, str):
        raise ApiError("bad_params", f"{key} は文字列で指定してください")
    if len(v) > max_len or "\x00" in v:
        raise ApiError("bad_params", f"{key} が長すぎるか、使えない文字を含んでいます")
    return v


def _bool(params: dict, key: str, default: bool = False) -> bool:
    v = params.get(key, default)
    if not isinstance(v, bool):
        raise ApiError("bad_params", f"{key} は true か false で指定してください")
    return v


def _page(params: dict) -> tuple[int, int]:
    offset = max(0, _int(params, "offset", 0) or 0)
    limit = _int(params, "limit", 100) or 100
    return offset, max(1, min(MAX_LIMIT, limit))


def _safe_rel(rel: str) -> str:
    rel = (rel or "").replace("\\", "/")
    if rel.startswith("/") or os.path.isabs(rel) or os.path.splitdrive(rel)[0] or ".." in rel.split("/"):
        raise ApiError("outside_root", "対象フォルダの外は指定できません")
    return rel.strip("/")


# ------------------------------------------------------------------ アプリ
def app_info(ctx: Context, params: dict) -> dict:
    api: Api = ctx.api  # type: ignore[attr-defined]
    return {
        "name": "Digger", "version": __version__, "schema_version": SCHEMA_VERSION,
        "inventory_json_schema": inventory_json.SCHEMA_VERSION, "extractor_version": EXTRACTOR_VERSION,
        "python": sys.version.split()[0], "platform": sys.platform, "mode": api.mode,
        "home": str(paths.digger_home()), "sessions_dir": str(paths.sessions_dir()),
        "methods": sorted(api.methods), "jobs": sorted(api.job_kinds),
        "extensions": api.extensions, "extension_errors": api.extension_errors,
        "default_workers": default_workers(),
        "pick_folder_supported": api.window is not None,
        "log_dir": str(logs.log_dir()),
        "frozen": bool(getattr(sys, "frozen", False)),
    }


def open_logs(ctx: Context, params: dict) -> dict:
    """ログの場所を開く（設計 9 章）。"""
    d = str(logs.log_dir())
    if not _no_open():
        platform_fs.reveal(d)
    return {"opened": not _no_open(), "path": d}


def pick_folder(ctx: Context, params: dict) -> dict:
    api: Api = ctx.api  # type: ignore[attr-defined]
    if api.window is None:
        return {"supported": False, "path": None, "message": "この画面ではフォルダの選択ができません。パスを入力してください"}
    import webview
    if _bool(params, "save_zip"):
        save = getattr(getattr(webview, "FileDialog", None), "SAVE", None)
        if save is None:
            save = webview.SAVE_DIALOG
        res = api.window.create_file_dialog(save, save_filename="Digger整理.zip", file_types=("ZIP (*.zip)",))
        path = (res if isinstance(res, str) else res[0]) if res else None
        if path and not path.lower().endswith(".zip"):
            path += ".zip"
        return {"supported": True, "path": path}
    dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
    if dialog is None:
        dialog = webview.FOLDER_DIALOG  # 古い pywebview
    res = api.window.create_file_dialog(dialog)
    path = res[0] if res else None
    return {"supported": True, "path": path}


def _no_open() -> bool:
    return os.environ.get("DIGGER_NO_OPEN") == "1"


def open_in_explorer(ctx: Context, params: dict) -> dict:
    ctx.require()
    if params.get("file_id") is not None:
        row = ctx.conn.execute("SELECT rel_path FROM files WHERE id=?", (_int(params, "file_id"),)).fetchone()
        if not row:
            raise ApiError("not_found", "ファイルが見つかりません")
        rel = row[0]
    elif params.get("folder_id") is not None:
        row = ctx.conn.execute("SELECT rel_path FROM folders WHERE id=?", (_int(params, "folder_id"),)).fetchone()
        if not row:
            raise ApiError("not_found", "フォルダが見つかりません")
        rel = row[0]
    else:
        rel = _safe_rel(_str(params, "path") or "")
    p = ctx.abs_path(rel)
    if not os.path.exists(p):
        raise ApiError("not_found", f"見つかりません：{rel or '（対象フォルダ）'}")
    if not _no_open():
        platform_fs.reveal(p)
    return {"opened": not _no_open(), "path": p}


_TEMP_DIRS: set[str] = set()


def _cleanup_temp() -> None:
    for d in list(_TEMP_DIRS):
        shutil.rmtree(d, ignore_errors=True)


atexit.register(_cleanup_temp)


def open_copy(ctx: Context, params: dict) -> dict:
    """一時フォルダへ読み取り専用で複製して関連付けアプリで開く。原本は開かない。"""
    ctx.require()
    fid = _int(params, "file_id", required=True)
    row = ctx.conn.execute("SELECT rel_path, name FROM files WHERE id=?", (fid,)).fetchone()
    if not row:
        raise ApiError("not_found", "ファイルが見つかりません")
    src = ctx.abs_path(row["rel_path"])
    if not os.path.isfile(src):
        raise ApiError("not_found", f"元のファイルが見つかりません：{row['rel_path']}")
    d = paths.temp_dir() / (ctx.session_id or "session")
    d.mkdir(parents=True, exist_ok=True)
    _TEMP_DIRS.add(str(d))
    dst = d / f"{fid}_{row['name']}"
    if dst.exists():
        os.chmod(dst, 0o600)
        dst.unlink()
    try:
        shutil.copy2(src, dst)
    except OSError as exc:
        logs.get("api").warning("一時複製に失敗：%s（%s）", row["rel_path"], exc)
        raise ApiError("copy_failed", f"複製できませんでした（{platform_fs.reason_from_oserror(exc)}）。"
                       "ファイルが使用中でないか確かめてください")
    platform_fs.make_readonly(str(dst))
    if not _no_open():
        platform_fs.open_with_default_app(str(dst))
    return {"opened": not _no_open(), "path": str(dst)}


# ------------------------------------------------------------------ 調査
def _session_brief(path: Path) -> dict:
    sid = path.stem
    # 書き込み途中の分（-wal）も記録の一部なので足す（N22。開いている調査は大半が -wal にある）
    size = path.stat().st_size
    for extra in ("-wal", "-shm"):
        try:
            size += Path(str(path) + extra).stat().st_size
        except OSError:
            pass
    info: dict[str, Any] = {"id": sid, "db_path": str(path), "db_bytes": size}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            meta = {k: v for k, v in conn.execute("SELECT key, value FROM meta")}
            gen = int(meta.get("scan_generation") or 0)
            n = conn.execute("SELECT COUNT(*) FROM files WHERE seen_gen=?", (gen,)).fetchone()[0]
        finally:
            conn.close()
        info.update({"root": meta.get("root"), "created_at": meta.get("created_at"), "phase": meta.get("phase"),
                     "scan_generation": gen, "scan_completed": meta.get("scan_completed") == "1",
                     "duplicates_only": meta.get("duplicates_only") == "1",
                     "scan_finished_at": meta.get("scan_finished_at") or None, "file_count": n})
    except sqlite3.Error as exc:
        info["error"] = f"調査の記録ファイルを読めません（{exc}）"
    info["in_use"] = not _lock_free(path)
    info.update(_progress_of(path))
    return info


def _progress_of(path: Path) -> dict:
    """ホームの「どこまで進んだか」と削除の確認に使う、整理案と実行の状態（F21・S2）。表が無ければ空。"""
    out: dict[str, Any] = {"plans": {}, "executions": {}, "undoable": 0}
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return out
    try:
        try:
            out["plans"] = {k or "": n for k, n in conn.execute("SELECT status, COUNT(*) FROM plans GROUP BY status")}
        except sqlite3.Error:
            pass
        try:
            ex: dict[str, int] = {}
            undoable = 0
            for kind, status, n in conn.execute("SELECT kind, status, COUNT(*) FROM executions GROUP BY kind, status"):
                if status == "planned":
                    continue
                key = f"{kind}:{status}"
                ex[key] = ex.get(key, 0) + n
                if kind in ("organize", "quarantine") and status in ("done", "interrupted", "running"):
                    undoable += n
            out["executions"] = ex
            out["undoable"] = undoable
        except sqlite3.Error:
            pass
    finally:
        conn.close()
    return out


def _lock_free(db_path: Any) -> bool:
    lk = platform_fs.FileLock(str(db_path) + ".lock")
    if lk.acquire():
        lk.release()
        return True
    return False


def session_list(ctx: Context, params: dict) -> dict:
    items = [_session_brief(p) for p in sorted(paths.sessions_dir().glob("s-*.sqlite"), reverse=True)
             if paths.valid_session_id(p.stem)]
    return {"items": items, "total": len(items), "current": ctx.session_id}


def _ensure_no_job(ctx: Context) -> None:
    j = ctx.jobs.running()
    if j is not None:
        raise ApiError("job_running", f"処理（{j.kind}）が動いています。終わるか中止してからにしてください")


def session_create(ctx: Context, params: dict) -> dict:
    root = _str(params, "root", required=True)
    _ensure_no_job(ctx)
    ctx.create(str(root))
    logs.get("api").info("調査を作成：%s（対象 %s）", ctx.session_id, ctx.root)
    return session_state(ctx, {})


def session_open(ctx: Context, params: dict) -> dict:
    sid = _str(params, "id") or _str(params, "session_id")
    if not sid or not paths.valid_session_id(sid):
        raise ApiError("bad_params", "調査 ID を指定してください")
    _ensure_no_job(ctx)
    ctx.open(sid)
    return session_state(ctx, {})


def session_close(ctx: Context, params: dict) -> dict:
    """いま開いている調査を閉じる（F19）。ファイルには何もしない。"""
    _ensure_no_job(ctx)
    sid = ctx.session_id
    ctx.close()
    return {"closed": sid}


def session_delete(ctx: Context, params: dict) -> dict:
    sid = _str(params, "id") or _str(params, "session_id")
    if not sid or not paths.valid_session_id(sid):
        raise ApiError("bad_params", "調査 ID を指定してください")
    if sid == ctx.session_id:
        _ensure_no_job(ctx)
        ctx.close()
    base = paths.session_db_path(sid)
    if not base.exists():
        raise ApiError("not_found", f"調査 {sid} は見つかりません")
    lk = platform_fs.FileLock(str(base) + ".lock")
    if not lk.acquire():
        raise ApiError("session_locked", "この調査は別のウィンドウで開かれているため消せません。そちらを閉じてください")
    removed = []
    try:
        for suffix in ("", "-wal", "-shm"):
            p = base.with_name(base.name + suffix)
            if p.exists():
                p.unlink()
                removed.append(p.name)
    finally:
        lk.release()
    try:
        os.unlink(str(base) + ".lock")
    except OSError:
        pass
    logs.get("api").info("調査を削除：%s", sid)
    tmp = paths.temp_dir() / sid
    shutil.rmtree(tmp, ignore_errors=True)
    return {"deleted": sid, "files": removed}


def session_state(ctx: Context, params: dict) -> dict:
    api: Api = ctx.api  # type: ignore[attr-defined]
    running = ctx.jobs.running()
    if ctx.ledger is None:
        return {"open": False, "running_job": running.status() if running else None}
    c = ctx.conn
    phase = get_meta(c, "phase")
    completed = get_meta(c, "scan_completed") == "1"
    gen = current_generation(c)
    root = get_meta(c, "root")
    scan_running = running is not None and running.kind == "scan"
    st = {
        "open": True, "session_id": ctx.session_id, "root": root, "root_exists": os.path.isdir(root or ""),
        "db_path": str(ctx.ledger.path), "created_at": get_meta(c, "created_at"),
        "phase": phase, "scan_generation": gen, "scan_completed": completed,
        "duplicates_only": get_meta(c, "duplicates_only") == "1",
        "scan_started_at": get_meta(c, "scan_started_at") or None,
        "scan_finished_at": get_meta(c, "scan_finished_at") or None,
        "scan_interrupted": phase in PHASES and not completed and not scan_running,
        "file_count": c.execute("SELECT COUNT(*) FROM files WHERE seen_gen=?", (gen,)).fetchone()[0],
        "root_risks": ctx.root_risks(),
        "execution_blocked": bool(ctx.root_risks()),
        "schema_version": get_meta(c, "schema_version"),
        "migration": ctx.ledger.migration,
        "running_job": running.status() if running else None,
        "extensions": {},
    }
    for name, fn in api.state_hooks.items():
        try:
            st["extensions"][name] = fn(ctx)
        except Exception as exc:  # 拡張の失敗で画面全体を止めない
            st["extensions"][name] = {"error": f"{type(exc).__name__}: {exc}"}
    return st


# ------------------------------------------------------------------ ジョブ
def job_start(ctx: Context, params: dict) -> dict:
    api: Api = ctx.api  # type: ignore[attr-defined]
    kind = _str(params, "kind", required=True)
    fn = api.job_kinds.get(kind or "")
    if fn is None:
        raise ApiError("unknown_job", f"この処理はありません：{kind}（使えるもの：{', '.join(sorted(api.job_kinds))}）")
    ctx.require()
    jp = params.get("params") or {}
    if not isinstance(jp, dict):
        raise ApiError("bad_params", "params はオブジェクトで指定してください")
    job = ctx.jobs.start(str(kind), fn, ctx, jp)
    logs.get("jobs").info("ジョブ開始：%s %s（調査 %s）", job.id, kind, ctx.session_id)
    return job.status()


def job_status(ctx: Context, params: dict) -> dict:
    jid = _str(params, "id") or _str(params, "job_id")
    if not jid:
        j = ctx.jobs.running()
        if j is None:
            raise ApiError("bad_params", "ジョブ ID を指定してください")
        return j.status()
    return ctx.jobs.get(jid).status()


def job_cancel(ctx: Context, params: dict) -> dict:
    jid = _str(params, "id") or _str(params, "job_id")
    if not jid:
        raise ApiError("bad_params", "ジョブ ID を指定してください")
    return ctx.jobs.cancel(jid).status()


def job_list(ctx: Context, params: dict) -> dict:
    return {"items": ctx.jobs.list()}


def _job_scan(ctx: Context, params: dict, progress: Any) -> dict:
    return run_scan(ctx, params, progress)


def _default_export_path(ctx: Context, name: str) -> str:
    d = paths.digger_home() / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return str(d / f"{ctx.session_id}_{name}")


def _export_target(ctx: Context, params: dict) -> str:
    """出力先。対象フォルダの中には書かない（第 1・第 2 段階は読むだけ。設計 1.3 の 1）。"""
    raw = _str(params, "path")
    path = normalize_folder_input(raw) if raw else _default_export_path(ctx, "inventory.json")
    if platform_fs.is_inside(ctx.root, path):
        raise ApiError("bad_params", "出力先を対象フォルダの中にはできません。別の場所を指定してください")
    if os.path.isdir(path):
        raise ApiError("bad_params", "出力先にはファイル名まで指定してください")
    return path


def _job_export(ctx: Context, params: dict, progress: Any) -> dict:
    progress.update(phase="export", done=0, total=1, current="")
    out = inventory_json.write(ctx.conn, _export_target(ctx, params),
                               include_excerpt=_bool(params, "include_excerpt"))
    progress.update(done=1)
    return out


# ------------------------------------------------------------------ 棚卸し
def inventory_summary(ctx: Context, params: dict) -> dict:
    ctx.require()
    return inventory.summary(ctx.conn)


_UNANALYZED_SQL = """CASE WHEN f.noise IS NOT NULL THEN NULL
     WHEN f.state IN ('failed','skipped') THEN COALESCE(f.reason, f.state)
     WHEN f.state = 'pending' THEN COALESCE(f.reason, 'pending')
     WHEN e.status IS NULL THEN 'not_extracted'
     WHEN e.status != 'ok' THEN e.status ELSE NULL END"""

_SORTS = {"rel_path": "f.rel_path", "path": "f.rel_path", "name": "f.name", "ext": "f.ext", "size": "f.size",
          "mtime": "f.mtime_ns", "state": "f.state", "reason": "f.reason", "id": "f.id"}


def _as_list(v: Any) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


@cache
def _kanji_delimiters() -> re.Pattern[str]:
    """NFKC で「㍿」→「株式会社」、「見」→「見」など別の表記から生じうる漢字を除く。
    Unicode の版に合わせて初回だけ作る。統合漢字は結合や大小の変換で生じない。"""
    aliases = {k for c in map(chr, range(sys.maxunicode + 1)) if unicodedata.decomposition(c)
               for k in unicodedata.normalize("NFKC", c) if "\u4e00" <= k <= "\u9fff" and c != k}
    return re.compile(r"[^\u4e00-\u9fff]|[" + "".join(sorted(aliases)) + "]")


def _body_probe(word: str) -> str:
    """正規化前の本文にも必ずそのまま現れる、最長の漢字の並び。なければ全文を照合する。"""
    if not re.search(r"[\u4e00-\u9fff]", word):
        return ""
    return max(_kanji_delimiters().split(word), key=len)


def _text_search_sql(conn: sqlite3.Connection, q: str) -> tuple[list[str], list[Any]]:
    """語で探す条件（file_list と「ほかのファイルを探して外す」で同じ）：場所（フォルダ名・ファイル名）・題名・
    読み取った本文・タグ（分析の担当の file_facets の tag）のどれかに含むもの。空白で区切った語はすべて含むもの。
    語は NFKC でそろえる（全角英数字も同じに見る）。files は f、extracts は e で結ぶこと。"""
    tags = _table_exists(conn, "file_facets")
    where: list[str] = []
    args: list[Any] = []
    for word in dict.fromkeys(_fold(q).split()):
        cond = "instr(digger_fold(f.rel_path),?) OR instr(digger_fold(e.title),?)"
        args.extend([word, word])
        # 長い本文は候補だけ正規化する。記号や全角英数字も正規化後の文字列で字面どおりに探す。
        probe = _body_probe(word)
        if probe == word:
            cond += " OR instr(e.text,?)"
        elif probe:
            cond += " OR (instr(e.text,?) AND instr(digger_fold(e.text),?))"
            args.append(probe)
        else:
            cond += " OR instr(digger_fold(e.text),?)"
        args.append(word)
        if tags:
            cond += (" OR EXISTS (SELECT 1 FROM file_facets t WHERE t.file_id=f.id AND t.facet='tag' "
                     "AND (instr(digger_fold(t.label),?) OR instr(digger_fold(t.value),?)))")
            args.extend([word, word])
        where.append(f"({cond})")
    return where, args


def file_list(ctx: Context, params: dict) -> dict:
    """filter：q, ext, state, reason, noise(system/temp/none/any), folder_id（直下）, folder（相対パス、配下すべて）,
    top, year, dup_only, group_id, extract_status, warning, unanalyzed(bool), unanalyzed_reason,
    unclassified(true / "term_only" / "no_term"), include_missing"""
    ctx.require()
    f = dict(params.get("filter") or {})
    for k in ("q", "q_scope", "ext", "state", "reason", "noise", "folder_id", "folder", "top", "year", "dup_only", "group_id",
              "extract_status", "warning", "unanalyzed", "unanalyzed_reason", "unclassified", "include_missing"):
        if k in params and k not in f:
            f[k] = params[k]
    offset, limit = _page(params)
    gen = current_generation(ctx.conn)
    where: list[str] = []
    args: list[Any] = []
    if not f.get("include_missing"):
        where.append("f.seen_gen = ?")
        args.append(gen)
    if f.get("q"):
        # 場所（フォルダ名・ファイル名）に加え、題名・読み取った本文・タグでも探す（F6・N25）。
        if f.get("q_scope") == "path":
            for word in str(f["q"]).split():
                where.append("instr(digger_fold(f.rel_path),digger_fold(?))")
                args.append(word.replace("\\", "/"))
        else:
            w_, a_ = _text_search_sql(ctx.conn, str(f["q"]))
            where.extend(w_)
            args.extend(a_)
    for key, col in (("ext", "f.ext"), ("state", "f.state"), ("reason", "f.reason"),
                     ("extract_status", "e.status")):
        vals = _as_list(f.get(key))
        if vals:
            where.append(f"{col} IN ({','.join('?' * len(vals))})")
            args.extend(vals)
    noise = f.get("noise")
    if noise in ("system", "temp"):
        where.append("f.noise = ?")
        args.append(noise)
    elif noise == "none":
        where.append("f.noise IS NULL")
    if f.get("folder_id") is not None:
        where.append("f.folder_id = ?")
        args.append(_int(f, "folder_id"))
    if f.get("folder"):
        rel = _safe_rel(f["folder"])
        where.append("substr(f.rel_path, 1, ?) = ?")
        args.extend([len(rel) + 1, rel + "/"])
    if f.get("top"):
        if f["top"] == "（直下）":
            where.append("instr(f.rel_path, '/') = 0")
        else:
            where.append("substr(f.rel_path, 1, ?) = ?")
            args.extend([len(f["top"]) + 1, f["top"] + "/"])
    if f.get("year"):
        if f["year"] == "不明":
            where.append("(f.mtime_ns IS NULL OR f.mtime_ns = 0)")
        else:
            where.append("strftime('%Y', f.mtime_ns / 1000000000, 'unixepoch', 'localtime') = ?")
            args.append(str(f["year"]))
    if f.get("dup_only"):
        where.append("EXISTS (SELECT 1 FROM group_members m JOIN groups g ON g.id=m.group_id "
                     "WHERE m.file_id=f.id AND g.kind='dup')")
    if f.get("group_id") is not None:
        where.append("EXISTS (SELECT 1 FROM group_members m WHERE m.file_id=f.id AND m.group_id=?)")
        args.append(_int(f, "group_id"))
    if f.get("warning"):
        where.append("EXISTS (SELECT 1 FROM json_each(e.warnings_json) w WHERE w.value = ?)")
        args.append(f["warning"])
    if f.get("unanalyzed"):
        where.append(f"({_UNANALYZED_SQL}) IS NOT NULL")
    if f.get("unanalyzed_reason"):
        where.append(f"({_UNANALYZED_SQL}) = ?")
        args.append(f["unanalyzed_reason"])
    if f.get("unclassified"):
        # 未分類（設計 1.3 の 2、inventory の unclassified_count と同じ定義）：読めたがどのまとまり
        # （完全重複・版違い・案件・様式。無効の群は除く）にも入っていない。
        # "term_only" は名前の語だけに入るもの、"no_term" は名前の語にも入らないもの。
        def _in(kinds: str) -> str:
            return ("EXISTS (SELECT 1 FROM group_members m JOIN groups g ON g.id=m.group_id WHERE m.file_id=f.id "
                    f"AND g.kind IN ({kinds}) AND COALESCE(g.status,'auto') NOT IN ('dismissed','candidate'))")
        main = _in("'dup','series','case','template'")
        where.append(f"f.noise IS NULL AND ({_UNANALYZED_SQL}) IS NULL AND NOT {main}")
        if f["unclassified"] == "term_only":
            where.append(_in("'term'"))
        elif f["unclassified"] == "no_term":
            where.append("NOT " + _in("'term'"))
    sort = _SORTS.get(params.get("sort") or "rel_path")
    if sort is None:
        raise ApiError("bad_params", f"並べ替えに使えない列です：{params.get('sort')}")
    order = "DESC" if str(params.get("order", "asc")).lower() == "desc" else "ASC"
    w = ("WHERE " + " AND ".join(where)) if where else ""
    base = f"FROM files f LEFT JOIN extracts e ON e.file_id = f.id {w}"
    if f.get("q"):
        # 本文検索を件数取得と表示で二重に実行しない。詳細は一致したページだけを引く。
        page = ctx.conn.execute(f"""SELECT f.id, COUNT(*) OVER () {base}
                                    ORDER BY {sort} {order}, f.id ASC LIMIT ? OFFSET ?""",
                                args + [limit, offset]).fetchall()
        total = page[0][1] if page else 0
        if offset and not page:
            total = ctx.conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
        source = ("FROM json_each(?) p CROSS JOIN files f ON f.id=p.value "
                  "LEFT JOIN extracts e ON e.file_id=f.id ORDER BY p.key")
        values = [dumps([r[0] for r in page])]
    else:
        total = ctx.conn.execute(f"SELECT COUNT(*) {base}", args).fetchone()[0]
        source = f"{base} ORDER BY {sort} {order}, f.id ASC LIMIT ? OFFSET ?"
        values = args + [limit, offset]
    rows = ctx.conn.execute(
        f"""SELECT f.id, f.rel_path, f.name, f.ext, f.size, f.mtime_ns, f.state, f.reason, f.noise, f.hash_state,
                   f.sha256, f.seen_gen, e.status AS x_status, e.warnings_json AS x_warn, e.title AS x_title,
                   ({_UNANALYZED_SQL}) AS unanalyzed_reason,
                   (SELECT m.group_id FROM group_members m JOIN groups g ON g.id=m.group_id
                     WHERE m.file_id=f.id AND g.kind='dup' LIMIT 1) AS dup_group_id
            {source}""", values).fetchall()
    items = [{"id": r["id"], "rel_path": r["rel_path"], "name": r["name"], "ext": r["ext"], "size": r["size"],
              "mtime": ns_to_iso(r["mtime_ns"]), "state": r["state"], "reason": r["reason"], "noise": r["noise"],
              "hash_state": r["hash_state"], "sha256": r["sha256"], "dup_group_id": r["dup_group_id"],
              "extract_status": r["x_status"], "warnings": loads(r["x_warn"], []), "title": r["x_title"],
              "unanalyzed_reason": r["unanalyzed_reason"], "missing": r["seen_gen"] != gen}
             for r in rows]
    if f.get("q"):
        words = _fold(str(f["q"])).split()
        for it in items:
            path = _fold(it["rel_path"])
            it["match"] = "path" if f.get("q_scope") == "path" or all(w in path for w in words) else "text"
    return {"total": total, "offset": offset, "limit": limit, "items": items}


def file_detail(ctx: Context, params: dict) -> dict:
    ctx.require()
    fid = _int(params, "id", params.get("file_id"), required=True)
    c = ctx.conn
    f = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not f:
        raise ApiError("not_found", f"ファイル {fid} はありません")
    folder = c.execute("SELECT id, rel_path FROM folders WHERE id=?", (f["folder_id"],)).fetchone()
    e = c.execute("SELECT * FROM extracts WHERE file_id=?", (fid,)).fetchone()
    extract = None
    if e:
        extract = {"status": e["status"], "reason": e["reason"], "method": e["method"], "title": e["title"],
                   "title_source": e["title_source"], "text": e["text"], "char_count": e["char_count"],
                   "truncated": bool(e["truncated"]), "segments": loads(e["segments_json"], []),
                   "meta": loads(e["meta_json"], {}), "warnings": loads(e["warnings_json"], []),
                   "extracted_at": e["extracted_at"], "extractor_version": e["extractor_version"],
                   "stale": e["src_size"] != f["size"] or e["src_mtime_ns"] != f["mtime_ns"]}
    groups = []
    for g in c.execute("""SELECT g.*, m.role, m.evidence_json AS m_evidence, m.source FROM group_members m
                          JOIN groups g ON g.id = m.group_id WHERE m.file_id=? ORDER BY g.kind, g.id""", (fid,)):
        others = [{"id": o["id"], "rel_path": o["rel_path"], "role": o["role"]} for o in c.execute(
            """SELECT f.id, f.rel_path, m.role FROM group_members m JOIN files f ON f.id=m.file_id
               WHERE m.group_id=? AND m.file_id != ? ORDER BY m.role DESC, f.rel_path LIMIT 20""", (g["id"], fid))]
        groups.append({"group_id": g["id"], "kind": g["kind"], "gkey": g["gkey"],
                       "name": g["user_name"] or g["auto_name"], "status": g["status"], "role": g["role"],
                       "source": g["source"], "evidence": loads(g["m_evidence"]),
                       "group_evidence": loads(g["evidence_json"]), "file_count": g["file_count"],
                       "other_members": others})
    feat = c.execute("SELECT * FROM features WHERE file_id=?", (fid,)).fetchone()
    features = None
    if feat:
        features = {k: (loads(feat[k]) if k.endswith("_json") else feat[k])
                    for k in feat.keys() if k not in ("sketch", "file_id")}
    unanalyzed = None if f["noise"] else inventory.unanalyzed_reason(f["state"], f["reason"],
                                                                     e["status"] if e else None)
    facets_out: list[dict] = []
    try:
        facets_out = [{"facet": r[0], "value": r[1], "label": r[2], "score": r[3], "source": r[4]}
                      for r in c.execute("SELECT facet, value, label, score, source FROM file_facets WHERE file_id=? "
                                         "ORDER BY facet, score DESC", (fid,))]
    except sqlite3.Error:
        pass
    sens = sensitive_reasons(f["name"], f["rel_path"], unanalyzed, facets_out)
    return {
        "id": f["id"], "rel_path": f["rel_path"], "name": f["name"], "ext": f["ext"], "size": f["size"],
        "mtime": ns_to_iso(f["mtime_ns"]), "ctime": ns_to_iso(f["ctime_ns"]), "file_key": f["file_key"],
        "attrs": f["attrs"], "state": f["state"], "reason": f["reason"], "attempts": f["attempts"],
        "last_attempt_at": f["last_attempt_at"], "noise": f["noise"], "partial_hash": f["partial_hash"],
        "sha256": f["sha256"], "hash_state": f["hash_state"],
        "missing": f["seen_gen"] != current_generation(c),
        "folder": {"id": folder["id"], "rel_path": folder["rel_path"]} if folder else None,
        "extract": extract, "groups": groups, "features": features, "unanalyzed_reason": unanalyzed,
        "facets": facets_out, "sensitive": sens,
    }


# ------------------------------------------------------------------ 見られる人が限られていそうな資料（S7）
# 整理先のフォルダを見られる人は、元のフォルダと同じとは限らない。人事・給与・契約・社外秘などの資料が
# 含まれていないかを、実行の前に利用者に確かめてもらうための簡易な判定。消したり外したりはしない。
# 見られる人が限られていそうな資料の見分け（H2）。名前・フォルダ名を NFKC で揃えて casefold してから比べる
# （全角英字・半角カナ・濁点の分かれた NFD も同じに見る）。一般的な業務の語だけを置く（データに固有の語は置かない）。
# 強い語：それだけで当てる。
SENSITIVE_STRONG = ("社外秘", "部外秘", "取扱注意", "取り扱い注意", "関係者外秘", "機密", "極秘", "親展", "秘密保持",
                    "confidential", "secret", "private", "password", "passwd", "パスワード", "暗証",
                    "人事評価", "評価シート", "社員評価", "職員評価", "教員評価", "考課", "査定", "昇給", "昇格", "懲戒", "解雇", "退職勧奨", "内部通報",
                    "ハラスメント相談", "相談記録", "面談記録", "給与明細", "給与台帳", "賃金台帳", "賞与明細", "給料",
                    "年収", "salary", "payroll", "源泉徴収", "年末調整", "扶養控除", "マイナンバー", "個人番号",
                    "個人情報", "履歴書", "職務経歴書", "社員名簿", "従業員名簿", "労働者名簿", "株主名簿", "住所録",
                    "緊急連絡先", "健康診断結果", "健診結果", "診断書", "ストレスチェック結果", "障害者手帳",
                    "住民票", "戸籍", "免許証", "身分証", "パスポート", "口座番号", "振込先口座", "nda",
                    "顧客リスト", "顧客名簿", "会員名簿")
# 取り扱いの印：案内・規程の名前に付いていても当てる
SENSITIVE_MARKS = ("社外秘", "部外秘", "取扱注意", "取り扱い注意", "関係者外秘", "機密", "極秘", "親展", "confidential")
# 弱い語：案内・規程・様式・研修など、だれに見せてもよい文書の名前にも出る語。その語が無いときだけ当てる。
SENSITIVE_WEAK = ("人事", "給与", "賞与", "賃金", "退職", "名簿", "健康診断", "健診", "ストレスチェック",
                  "勤怠", "ハラスメント", "面談", "口座", "源泉", "扶養", "契約", "通報",
                  "連絡先", "勤務表", "出勤簿", "連絡網")
_SENSITIVE_GENERAL = ("案内", "お知らせ", "規程", "規定", "規則", "マニュアル", "手順", "要領", "様式", "書式",
                      "ひな形", "雛形", "テンプレート", "template", "記入例", "研修", "説明会", "faq", "q&a", "制度",
                      "日程", "スケジュール", "について", "のお願い",
                      "書き方", "手引き", "手引", "ガイド", "guide", "記入要領", "作り方", "進め方")
# 案件の資料に付く語（契約書・NDA など）：案件のまとまりに入るファイルでは、これだけなら注意の度合いを下げる（N8）
_SENSITIVE_CASE_WORDS = ("契約", "nda", "秘密保持")
# 表の見出しで見る名簿・連絡先（N7）：本文の頭に「氏名」と、次のどれかがあれば当てる
_ROSTER_NAME = ("氏名", "名前", "フリガナ", "ふりがな")
_ROSTER_COLS = ("社員番号", "職員番号", "学籍番号", "従業員番号", "社員no", "住所", "電話", "携帯", "メール",
                "e-mail", "email", "生年月日", "連絡先", "緊急連絡")
# 「(秘)」「【秘】」「㊙」：秘の字だけは囲みがあるときに当てる（「秘書」は当てない）
_SECRET_MARK = re.compile(r"[(\[【〔<《「『]秘[)\]】〕>》」』]|㊙|^秘[_\-\s]")
_SENSITIVE_FACETS = ("function", "subject", "tag", "doctype", "topic", "dept")
# 中身の分類（分析の担当の性質）は広い語（「人事・労務」「パスワード」「健康診断」など）が多く、
# 研修の案内や規程まで当たってしまうため、見せる相手が限られることがはっきりした語だけを使う。
_SENSITIVE_FACET_WORDS = ("人事評価", "給与", "賞与", "考課", "査定", "昇給", "個人情報", "マイナンバー", "社外秘",
                          "部外秘", "機密", "極秘", "懲戒", "年収")
# 個人のフォルダ（M1）：分析の性質 personal=private が無いときも、フォルダ名で見る。語の一覧は分析・整理案と共通の
# digger/personal.py（Codex 第 26 回 高2）。「My Documents」は前の版から確認では個人のフォルダとして見ていたので残す
# （第 27 回 高2 で digger/personal.py の DOC_PLACES に移した）


def _personal_dir_at(parts: list[str]) -> int | None:
    """個人のフォルダの位置（N7）。「個人」「個人用」「私用」など、「OneDrive」「OneDrive - 〈組織名〉」（個人の OneDrive）、
    デスクトップ、対象の中の「Users」。無ければ None。"""
    return personal.place_index(parts)


def _dirs(rel_path: str, prefix: list[str] | None = None) -> list[str]:
    """判定に使うフォルダ名の並び：調査の対象そのものが個人の置き場なら、その置き場からの並び（prefix）を前に付ける。"""
    return personal.dirs_of(rel_path, prefix)


def personal_owner(rel_path: str, facet_owner: str | None = None, prefix: list[str] | None = None) -> str | None:
    """個人のフォルダの持ち主の名前（N10・第 25 回）。分析の性質 owner（`facet_owner`）があればそれ。
    無いときは道筋から：個人の置き場の直下のフォルダ名で、OS・クラウドの既定の名前・一時や作業用の置き場でないもの（NFKC）。
    「OneDrive - 〈組織名〉」の組織名や、「デスクトップ」のような置き場の名前は持ち主にしない。決まらなければ None。"""
    return personal.origin(rel_path, prefix, owner_facet=facet_owner).owner


def personal_place(rel_path: str, prefix: list[str] | None = None) -> str:
    """個人の置き場の見出し（持ち主が分からないときの表示に使う）：NFKC にした置き場の名前。
    「OneDrive - 〈組織名〉」は組織名を出さずに「OneDrive」。道筋で分からなければ「個人用のフォルダ」。"""
    return personal.origin(rel_path, prefix).place or "個人用のフォルダ"


def owner_label(rel_path: str, owner: str | None, prefix: list[str] | None = None) -> str:
    """持ち主の表示（1 つの形）：分かれば名前、分からなければ「持ち主不明（〈置き場の見出し〉）」。"""
    return owner if owner else f"持ち主不明（{personal_place(rel_path, prefix)}）"


def owner_key(rel_path: str, owner: str | None, prefix: list[str] | None = None) -> str:
    """持ち主ごとにまとめる鍵（表示名と別。Codex 第 26 回 低6）。置き場の道筋を含める（第 27 回 中4）：
    「owner:〈持ち主のフォルダの上の道筋〉::〈名前〉」か「place:〈置き場までの道筋〉」（NFKC・小文字）。
    表示名が同じでも、分かる・分からない、別の置き場、別の部門の同じ名前の人は別の鍵になる。"""
    return personal.owner_key(rel_path, owner, prefix)


def _fold(text: str | None) -> str:
    """比べるための形：NFKC（全角英字・半角カナ・NFD の濁点をそろえる）＋ casefold。"""
    return unicodedata.normalize("NFKC", text or "").casefold()


def _has(t: str, w: str) -> bool:
    """英語の語は語の切れ目で（「nda」が agenda に、「secret」が secretary に当たらないように）。"""
    if w.isascii():
        return re.search(rf"(?<![a-z]){re.escape(w)}(?![a-z])", t) is not None
    return w in t


def _is_general(text: str) -> bool:
    """案内・規程・様式・研修など、だれに見せてもよい文書の名前・フォルダ名か。"""
    t = _fold(text)
    return any(_has(t, g) for g in _SENSITIVE_GENERAL)


def _orig(raw: str, w: str) -> str:
    """当たった語を、元の名前の表記で返す（「nda」でなく「NDA」。N8）。"""
    m = re.search(re.escape(w), unicodedata.normalize("NFKC", raw), re.IGNORECASE)
    return m.group(0) if m else w


def _word_hits(text: str, general: bool = False) -> list[str]:
    raw = unicodedata.normalize("NFC", text or "")
    t = _fold(raw)
    general = general or _is_general(raw)
    # 案内・規程・研修などの名前では、取り扱いの印（社外秘・㊙など）だけで当てる
    hit = [w for w in SENSITIVE_STRONG if (not general or w in SENSITIVE_MARKS) and _has(t, _fold(w))]
    if _SECRET_MARK.search(raw) or _SECRET_MARK.search(t):
        hit.append("秘")
    if not general:
        hit += [w for w in SENSITIVE_WEAK if w in t and not any(w in h for h in hit)]
    return [_orig(raw, w) for w in hit]


def roster_columns(head: str | None) -> list[str]:
    """本文の頭（表なら見出しの行）に「氏名」と連絡先・番号の列があれば、その語（名簿・連絡先らしい表。N7）。"""
    t = _fold((head or "")[:1500])
    if not t or not any(w in t for w in _ROSTER_NAME):
        return []
    cols = [w for w in _ROSTER_COLS if w in t]
    if not cols:
        return []
    name = next(w for w in _ROSTER_NAME if w in t)
    return [name] + cols[:2]


def sensitive_reasons(name: str, rel_path: str, unanalyzed: str | None, facets_: list[dict],
                      head: str | None = None) -> list[str]:
    """見られる人が限られていそうな理由（利用者に見せる短い文）。当てはまらなければ空。
    head は読み取った本文の頭（表の見出しで名簿・連絡先を見る。無ければ見ない）。
    分析の担当の中身の見分け（file_facets の facet=sensitive。値は種類、label は利用者向けの名前）があれば理由に使う。"""
    out: list[str] = []
    for fc in facets_:
        if fc.get("facet") == "sensitive":
            lab = str(fc.get("label") or fc.get("value") or "")
            if lab:
                out.append(f"中身が「{lab}」らしい")
    base = os.path.splitext(name or "")[0]
    folder = (rel_path or "").rsplit("/", 1)[0] if "/" in (rel_path or "") else ""
    # 研修資料・規程・様式のフォルダにある文書も「だれに見せてもよい文書」として扱う
    general = _is_general(base) or _is_general(folder)
    hit = _word_hits(base, general)
    if hit:
        out.append("名前に「" + "」「".join(hit[:3]) + "」")
    else:
        hit = [w for w in _word_hits(folder, general) if w != "契約"]
        if hit:
            out.append("フォルダ名に「" + "」「".join(hit[:2]) + "」")
    # 表（Excel・CSV）の見出しだけで見る（申込書の様式などの「氏名　メール」の欄では当てない）
    table = (name or "").lower().endswith((".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".ods"))
    cols = roster_columns(head) if table and not general else []
    if cols:
        out.append("表の見出しに「" + "」「".join(cols) + "」（名簿・連絡先らしい表）")
    if unanalyzed == "encrypted":
        out.append("パスワードで保護されている")
    labels = []
    for fc in facets_:
        if general or fc.get("facet") not in _SENSITIVE_FACETS:
            continue
        lab = str(fc.get("label") or fc.get("value") or "")
        if any(w in lab for w in _SENSITIVE_FACET_WORDS) and lab not in labels:
            labels.append(lab)
    if labels:
        out.append("中身の分類が「" + "」「".join(labels[:2]) + "」")
    return out


def personal_reasons(rel_path: str, facets_: list[dict], prefix: list[str] | None = None) -> list[str]:
    """個人のフォルダにあった資料の理由（M1）。個人のメールは分けて書く。
    prefix は、調査の対象そのものが個人の置き場のときの、その置き場からの並び（digger.personal.root_prefix）。"""
    o = personal.origin(rel_path, prefix,
                        private_facet=any(fc.get("facet") == "personal" and fc.get("value") == "private"
                                          for fc in facets_))
    private = o.source in ("facet", "path")
    mail = any(fc.get("facet") == "state" and fc.get("value") == "mail" for fc in facets_) \
        or (rel_path or "").lower().endswith((".eml", ".msg"))
    what = "メール" if mail else "資料"
    if private:
        return [f"個人のフォルダにあった{what}"]
    if prefix:
        return [f"個人の置き場（調査の対象の「{personal.place_name(prefix[0])}」）にあった{what}"]
    return []


def _table_exists(c: sqlite3.Connection, name: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


# 拡張子でシステム系（隔離の対象）になるもののうち、利用者のデータが入り得る形式（第 28 回 高3）
QUARANTINE_DATA_EXTS = frozenset({".db", ".ini", ".reg", ".inf", ".lock", ".cab", ".msp", ".jar"})
_TOGETHER_LIMIT = 50     # 1 件ごとに返す「一緒に外れる写し」の番号の数の上限（件数は別に返す）


def _sensitive_all(ctx: Context, plan_id: int | None) -> dict:
    """sensitive_files の判定の本体。調査（と整理案）ごとに 1 回だけ判定し、台帳が変わるまで結果を使い回す
    （ページ送りのたびに全件を判定し直さない。Codex 第 26 回 中11）。
    使い回しは同じ接続の中だけ（接続ごとの変更番号は別の接続と比べられない。接続を閉じたら捨てる）。取引の途中で
    作った結果は持ち出さない（巻き戻ると変更番号が戻らないため。Codex 第 27 回 中2）。"""
    c = ctx.conn
    key = (id(c), ctx.session_id, plan_id, current_generation(c), ctx.root, c.total_changes,
           c.execute("PRAGMA data_version").fetchone()[0])
    cache = getattr(ctx, "_sensitive_cache", None)
    if cache is not None and cache[0] == key and cache[2] is c:
        return cache[1]
    out = _sensitive_compute(ctx, plan_id)
    ctx._sensitive_cache = None if c.in_transaction else (key, out, c)
    return out


def sensitive_judge(ctx: Context, file_ids: list[int], include_noise: bool = False,
                    check: Callable[[], None] | None = None) -> dict[int, dict]:
    """指定したファイルだけを、sensitive_files と同じ決まりで判定する（実行の前の確認用。Codex 第 27 回 中7・中1）。
    判定に要るのは、そのファイルと、中身がまったく同じファイル（写しの組）だけなので、台帳の全件は読まない。
    include_noise=True なら、指定したファイルがノイズ（隔離するシステム系ファイルなど）でも判定する。
    返り値は当たったファイルの番号 → 一覧の 1 件（sensitive_files の items と同じ項目）。"""
    ids = sorted({int(i) for i in file_ids})
    if not ids:
        return {}
    c = ctx.conn
    was = c.in_transaction
    try:
        want = set(ids)
        return {int(d["file_id"]): d for d in _sensitive_compute(ctx, None, ids, include_noise, check)["items"]
                if int(d["file_id"]) in want}
    finally:
        # 判定に使う一時の表（TEMP）の書き込みで始まった取引は、ここで閉じる（呼ぶ側の取引の中なら触らない）
        if not was and c.in_transaction:
            c.commit()


def sensitive_judge_api(ctx: Context, params: dict) -> dict:
    """指定したファイルだけの判定（実行の前の確認が使う。画面からは使わない）。
    params：file_ids（整数の並び）、include_noise（真偽）。返り値：{items: [sensitive_files の items と同じ項目]}。"""
    ctx.require()
    ids = params.get("file_ids") or []
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ApiError("bad_params", "file_ids は整数の並びで指定してください")
    check = params.get("_check_cancel")
    got = sensitive_judge(ctx, ids, bool(params.get("include_noise")), check if callable(check) else None)
    return {"items": [got[i] for i in sorted(got)]}


def _sensitive_compute(ctx: Context, plan_id: int | None, only_ids: list[int] | None = None,
                       include_noise: bool = False, check: Callable[[], None] | None = None) -> dict:
    if check is not None:
        check()
    c = ctx.conn
    gen = current_generation(c)
    root = ctx.root
    args: list[Any] = [gen]
    join = ""
    if plan_id is not None and _table_exists(c, "plan_items"):
        join = ("JOIN plan_items i ON i.file_id=f.id AND i.plan_id=? AND i.action IN ('place','dup_copy') "
                "LEFT JOIN plan_nodes n ON n.id=i.node_id")
        args = [plan_id, gen]
    only = ""
    if only_ids is not None:
        # 指定したファイルと、その写しの組（同じ SHA-256）だけ。組は閉じているので、組ごとの判定は全件のときと同じになる
        c.execute("CREATE TEMP TABLE IF NOT EXISTS _sens_only(id INTEGER PRIMARY KEY)")
        c.execute("DELETE FROM _sens_only")
        c.executemany("INSERT OR IGNORE INTO _sens_only(id) VALUES(?)", [(int(i),) for i in only_ids])
        only = (" AND (f.id IN (SELECT id FROM _sens_only) OR f.sha256 IN (SELECT sha256 FROM files WHERE "
                "sha256 IS NOT NULL AND id IN (SELECT id FROM _sens_only)))")
    noise = "(f.noise IS NULL OR f.id IN (SELECT id FROM _sens_only))" if include_noise and only else "f.noise IS NULL"
    has_facets = _table_exists(c, "file_facets")
    fac: dict[int, list[dict]] = {}
    # 持ち主（Codex 第 26 回 中10）：ファイルごとに決める。分析の性質 owner があればそれ（facet）。owner を付ける版の分析
    # （meta の owner_facet_version）が個人の置き場と見て owner を付けなかったものは持ち主不明（analysis）。
    # それ以外（前の版の分析・分析が見ていないファイル）は道筋から（path）。ほかのファイルの owner の有無には依らない
    try:
        owner_ver = int(get_meta(c, "owner_facet_version") or 0)
    except (TypeError, ValueError):
        owner_ver = 0
    current_owner = owner_ver >= personal.OWNER_FACET_VERSION
    # 調査の対象そのものが個人の置き場（デスクトップ・個人の OneDrive・「個人/〈人〉」など）なら、中の資料はすべて個人の資料
    prefix = personal.root_prefix(root)
    cols = ", n.rel_path AS node_path, i.dest_name, i.action" if join else ""
    # 案件のまとまりに入るファイル（契約書・NDA だけで当たったものは注意の度合いを下げる。N8）
    in_case: set[int] = set()
    if _table_exists(c, "groups"):
        in_case = {int(r[0]) for r in c.execute(
            "SELECT m.file_id FROM group_members m JOIN groups g ON g.id=m.group_id WHERE g.kind='case' "
            "AND COALESCE(g.status,'auto') NOT IN ('dismissed','candidate')")}
    rows = c.execute(f"""SELECT f.id, f.rel_path, f.name, f.size, f.noise, f.sha256, f.hash_state, f.ext,
                         e.status AS est, substr(e.text, 1, 1500) AS head,
                         ({_UNANALYZED_SQL}) AS un {cols}
                         FROM files f {join} LEFT JOIN extracts e ON e.file_id=f.id
                         WHERE f.seen_gen=? AND {noise}{only} ORDER BY f.rel_path""", args).fetchall()
    if has_facets:
        names = _SENSITIVE_FACETS + ("personal", "state", "sensitive", "owner")
        q = ",".join("?" * len(names))
        if only_ids is None:
            src = c.execute(f"SELECT file_id, facet, value, label FROM file_facets WHERE facet IN ({q})", names)
        else:
            c.execute("CREATE TEMP TABLE IF NOT EXISTS _sens_rows(id INTEGER PRIMARY KEY)")
            c.execute("DELETE FROM _sens_rows")
            c.executemany("INSERT OR IGNORE INTO _sens_rows(id) VALUES(?)", [(int(r["id"]),) for r in rows])
            src = c.execute(f"SELECT file_id, facet, value, label FROM file_facets WHERE facet IN ({q}) "
                            "AND file_id IN (SELECT id FROM _sens_rows)", names)
        for i, r in enumerate(src):
            if check is not None and i % 128 == 0:
                check()
            fac.setdefault(r[0], []).append({"facet": r[1], "value": r[2], "label": r[3]})

    def owner_of(fid: int, rel: str) -> tuple[str | None, str]:
        fs = fac.get(fid, [])
        fo = next((str(x.get("label") or x.get("value") or "") for x in fs if x["facet"] == "owner"), "")
        if fo:
            return personal_owner(rel, fo), "facet"
        if current_owner and any(x["facet"] == "personal" and x["value"] == "private" for x in fs):
            return None, "analysis"
        return personal_owner(rel, None, prefix), "path"
    by_sha: dict[str, list[Any]] = {}
    for r in rows:
        if r["sha256"] and r["hash_state"] == "full":
            by_sha.setdefault(r["sha256"], []).append(r)
    # 事前確認と同じ決まりで「一緒に外れる」もの：外したファイルと中身（SHA-256）が同じものは、どの設定でも整理先に
    # 置かない（preflight の excluded_same_content。Codex 第 26 回 中9）
    same_ids: dict[str, list[int]] = {}
    for r in rows:
        if r["sha256"]:
            same_ids.setdefault(r["sha256"], []).append(int(r["id"]))
    sha_of = {int(r["id"]): r["sha256"] for r in rows}
    hits: dict[int, dict] = {}
    pers_of: dict[int, list[str]] = {}

    def item(r: Any, kind: str, why: list[str]) -> dict:
        fid = int(r["id"])
        d: dict[str, Any] = {"file_id": fid, "rel_path": r["rel_path"], "name": r["name"], "size": r["size"],
                             "kind": kind, "reasons": why, "same": None, "same_count": 1, "tier": "high",
                             "sensitive": kind == "sensitive", "personal": bool(pers_of.get(fid)),
                             "same_as_personal": False}
        if d["personal"]:
            own, src = owner_of(fid, r["rel_path"])
            o = personal.origin(r["rel_path"], prefix)
            d.update(owner=own, owner_label=owner_label(r["rel_path"], own, prefix),
                     owner_key=owner_key(r["rel_path"], own, prefix), owner_known=own is not None,
                     owner_place=personal_place(r["rel_path"], prefix), owner_source=src,
                     owner_place_path=o.place_path)
        else:
            d.update(owner=None, owner_label=None, owner_key=None, owner_known=False, owner_place=None,
                     owner_source=None, owner_place_path=None)
        # 一緒に外れる写し：組の先頭から 51 件だけを見る（大きな組で 1 件ごとに組の全部をなめない。Codex 第 27 回 中7）
        grp = same_ids.get(sha_of.get(fid) or "", []) if sha_of.get(fid) else []
        d["excluded_together"] = [x for x in grp[:_TOGETHER_LIMIT + 1] if x != fid][:_TOGETHER_LIMIT]
        d["excluded_together_count"] = max(0, len(grp) - 1) if grp else 0
        if join:
            d["action"] = r["action"]
            d["dest_path"] = (f"{r['node_path']}/{r['dest_name']}" if r["node_path"] else None) \
                if r["action"] == "place" else None
        return d
    for i, r in enumerate(rows):
        if check is not None and i % 128 == 0:
            check()
        f = fac.get(r["id"], [])
        why = sensitive_reasons(r["name"], r["rel_path"], r["un"], f, r["head"])
        if include_noise and r["noise"] and r["est"] != "ok":
            # 隔離に入るもので、中身を判定できていないもの（第 28 回 高3・第 29 回 高3）
            why = why + [f"中身を確かめていないファイル（{(r['ext'] or '').lower() or '拡張子なし'}）。名前と場所だけでは、"
                         "個人の情報や見られる人が限られる情報が入っていないか分かりません"]
        pers = personal_reasons(r["rel_path"], f, prefix)
        pers_of[int(r["id"])] = pers
        if why:
            hits[r["id"]] = item(r, "sensitive", why + pers)
            # 案件の契約書・NDA：当たったのが名前の契約・NDA だけで、案件のまとまりに入るもの（N8）
            words = [w for x in why if x.startswith("名前に「") for w in x[4:-1].split("」「")]
            if (r["id"] in in_case and len(why) == 1 and words
                    and all(_fold(w) in _SENSITIVE_CASE_WORDS for w in words)):
                hits[r["id"]]["tier"] = "low"
                hits[r["id"]]["reasons"] = why + ["案件の資料（案件のフォルダへ置きます）"] + pers
        elif pers:
            hits[r["id"]] = item(r, "personal", pers)
    # 整理案に入らない個人の置き場のファイル（置かないもの）と中身が同じ資料も、個人の資料の写しとして出す
    # （整理案の一覧だけを見ると、個人の側が外れていて業務の側だけが残る。Codex 第 27 回 高6）
    outside: dict[str, str] = {}
    if join and by_sha:
        in_rows = {int(r["id"]) for r in rows}
        for r in c.execute("SELECT id, rel_path, name, sha256 FROM files WHERE seen_gen=? AND noise IS NULL "
                           "AND hash_state='full' AND sha256 IS NOT NULL", (gen,)):
            if (r["sha256"] in by_sha and int(r["id"]) not in in_rows and r["sha256"] not in outside
                    and personal_reasons(r["rel_path"], fac.get(r["id"], []), prefix)):
                outside[r["sha256"]] = r["name"]
    # 中身が同じものは組でまとめる（外すときは一緒に外れる）。当たったものと同じ中身の写しも出す
    for i, (sha, grp) in enumerate(by_sha.items()):
        if check is not None and i % 128 == 0:
            check()
        if not any(g["id"] in hits for g in grp) and sha not in outside:
            continue
        if len(grp) < 2 and sha not in outside:
            continue
        kind = "sensitive" if any(hits.get(g["id"], {}).get("kind") == "sensitive" for g in grp) else "personal"
        first = next((g for g in grp if hits.get(g["id"], {}).get("kind") == kind), grp[0])
        if kind == "personal":
            # 個人のフォルダの資料と中身が同じ業務のフォルダの資料にも、確認を求める。個人の側が写し（dup_copy）や
            # 整理案に入らないもので、業務の側が置く 1 件（place）になっていても、整理先に個人の中身が出るため
            # （Codex 第 27 回 高6）。業務の側は personal（個人の置き場の資料）ではない。same_as_personal で見分ける
            mine = [g for g in grp if g["id"] in hits]
            pname = mine[0]["name"] if mine else outside.get(sha, "")
            for g in grp:
                if g["id"] not in hits:
                    hits[g["id"]] = item(g, "personal", [f"個人のフォルダの資料と同じ中身（「{pname}」と中身がまったく同じ写し）"])
                    hits[g["id"]]["same_as_personal"] = True
                hits[g["id"]]["same"] = sha[:16]
                hits[g["id"]]["same_count"] = len(grp)
            # 業務のフォルダに同じ中身がある。外すと、その業務の側も一緒に外れる（excluded_together。中9）
            if len(mine) < len(grp) or sha in outside:
                for g in mine:
                    hits[g["id"]]["same_in_work"] = True
            continue
        high = any(hits[x["id"]].get("tier") == "high" for x in grp if x["id"] in hits)
        for g in grp:
            if g["id"] not in hits:
                hits[g["id"]] = item(g, kind, [f"「{first['name']}」と中身がまったく同じ写し"])
            hits[g["id"]]["same"] = sha[:16]
            hits[g["id"]]["same_count"] = len(grp)
            hits[g["id"]]["kind"] = kind
            hits[g["id"]]["sensitive"] = True
            if high:
                hits[g["id"]]["tier"] = "high"
    # 表示名が同じで鍵が違う持ち主（別の置き場・別の部門の同じ名前）は、置き場の道筋を足して見分ける（第 27 回 中4）
    keys_of: dict[str, set[str]] = {}
    for d in hits.values():
        if d.get("owner_key"):
            keys_of.setdefault(d["owner_label"], set()).add(d["owner_key"])
    for d in hits.values():
        if d.get("owner_key") and len(keys_of.get(d["owner_label"], ())) > 1 and d.get("owner_place_path"):
            d["owner_label"] = f"{d['owner_label']}（{d['owner_place_path']}）"
    allv = sorted(hits.values(), key=lambda d: (d["kind"] != "sensitive", d["tier"] != "high", d["same"] or "",
                                                d["rel_path"]))
    counts = {"sensitive": sum(1 for d in allv if d["kind"] == "sensitive"),
              "personal": sum(1 for d in allv if d["kind"] == "personal"),
              "sensitive_low": sum(1 for d in allv if d["kind"] == "sensitive" and d["tier"] == "low"),
              "personal_origin": sum(1 for d in allv if d["personal"]),
              "same_as_personal": sum(1 for d in allv if d["same_as_personal"])}
    srcs = {d["owner_source"] for d in allv if d["owner_source"]}
    out = {"items": allv, "counts": counts, "used_facets": bool(fac), "root_personal": bool(prefix),
           "owner_source": "facet" if srcs & {"facet", "analysis"} else "path"}
    return out


def _sensitive_filter(items: list[dict], params: dict) -> list[dict]:
    """一覧と全番号の取得で共通の絞り込み。指定した kind・owner_key が正しくなければ bad_params（Codex 第 27 回 中5：
    書き間違いや空の鍵で、絞り込みが外れて全部を返さない）。"""
    if params.get("kind") is not None and params.get("kind") not in ("sensitive", "personal"):
        raise ApiError("bad_params", "kind は sensitive か personal で指定してください")
    if "owner_key" in params and params["owner_key"] is not None and \
            (not isinstance(params["owner_key"], str) or not params["owner_key"].strip()):
        raise ApiError("bad_params", "owner_key は、一覧の owner_key の値（空でない文字列）で指定してください")
    want = _str(params, "kind")
    if want in ("sensitive", "personal"):
        items = [d for d in items if d["kind"] == want]
    for flag in ("personal", "sensitive"):
        if flag in params and params[flag] is not None:
            v = _bool(params, flag)
            items = [d for d in items if bool(d[flag]) == v]
    ok = _str(params, "owner_key")
    if ok:
        items = [d for d in items if d.get("owner_key") == ok]
    return items


def sensitive_files(ctx: Context, params: dict) -> dict:
    """見られる人が限られていそうな資料（kind=sensitive）と、個人のフォルダにあった資料（kind=personal）の一覧。
    plan_id を渡すと、その整理案で整理先に置くもの（place）と、置く 1 件と中身が同じ写し（dup_copy）だけ（H1）。
    中身がまったく同じファイルは same（同じ中身の組の印）と same_count でまとめ、どれかが当たれば組の全部を出す。
    判定は名前・フォルダ名の語、パスワード付き、分析の担当の性質（file_facets）、個人のフォルダ（M1）。
    kind とは別に、sensitive（見られる人が限られそう）と personal（個人の置き場の資料）を 1 件ずつ返す（中7）。"""
    ctx.require()
    offset, limit = _page(params)
    plan_id = _int(params, "plan_id")
    res = _sensitive_all(ctx, plan_id)
    allv = _sensitive_filter(res["items"], params)
    return {"total": len(allv), "offset": offset, "limit": limit, "items": allv[offset:offset + limit],
            "counts": res["counts"], "plan_id": plan_id, "used_facets": res["used_facets"],
            "owner_source": res["owner_source"], "root_personal": res["root_personal"],
            "basis": "名前・フォルダ名の語（人事・給与・評価・社外秘・個人情報・名簿・連絡先・パスワードなど）、"
                     "パスワード付き、表の見出し（氏名と社員番号・住所・電話など）"
                     + ("、中身の分類" if res["used_facets"] else "") + "。個人のフォルダは「個人」「個人用」「私用」・"
                     "個人の OneDrive・デスクトップなど（調査の対象そのものがそうなら、中の資料すべて）。"
                     "中身がまったく同じ写しも一緒に出します",
            "limits": "名前・フォルダ名と本文の頭で見ているので、漏れがあります。一覧に無くても心配な資料は、"
                      "「ほかのファイルを探して外す」で名前・本文の言葉から探して外せます"}


def sensitive_file_ids(ctx: Context, params: dict) -> dict:
    """sensitive_files と同じ判定・同じ絞り込み（kind・personal・sensitive・owner_key）に当たるファイルの番号を、
    ページに分けずに全部返す（持ち主の分をすべて外す、を一覧の読み込みの途中でも正しく行うため。中8）。
    same_content_ids は、それらを外すと事前確認で一緒に外れる、同じ中身のファイル（ids に無いもの）。
    mode（copy/move）と options.dup_policy を渡すと、その設定で実際に整理先に置くはずだったものだけにする
    （複製で写しを集める設定では、写し（dup_copy）は初めから置かないので数えない。same_content_basis: "execution"）。
    渡さなければ同じ中身の候補の全部（same_content_basis: "candidates"。Codex 第 27 回 中5）。
    候補は一覧と同じ条件（今の世代・ノイズでない・案の place と dup_copy）から出す。"""
    ctx.require()
    plan_id = _int(params, "plan_id")
    if params.get("same_as_file_id") is not None:
        return _same_content_group(ctx, plan_id, _int(params, "same_as_file_id"))
    mode = _str(params, "mode")
    if mode is not None and mode not in ("copy", "move"):
        raise ApiError("bad_params", "mode は copy か move で指定してください")
    raw_opts = params.get("options")
    opts: dict = raw_opts if isinstance(raw_opts, dict) else {}
    collect = (opts.get("dup_policy") or "collect") == "collect"
    from .execute.preflight import exclusion_candidates, exclusion_effect
    res = _sensitive_all(ctx, plan_id)
    items = _sensitive_filter(res["items"], params)
    ids = [int(d["file_id"]) for d in items]
    together: set[int] = set()
    candidates: set[int] = set()
    if items:
        # 事前確認と同じ計算で、一緒に外れるものを出す（第 28 回 中5）
        cands = exclusion_candidates(ctx.conn, plan_id)
        for i in exclusion_effect(cands, set(ids))["same_content"]:
            candidates.add(i)
            if mode is None or not (cands[i][1] == "dup_copy" and mode == "copy" and collect):
                together.add(i)
    return {"ids": ids, "count": len(ids), "same_content_ids": sorted(together), "plan_id": plan_id,
            "same_content_basis": "execution" if mode else "candidates",
            "same_content_candidate_count": len(candidates)}


def _same_content_group(ctx: Context, plan_id: int | None, fid: int | None) -> dict:
    """sensitive_file_ids の same_as_file_id：そのファイルと中身（SHA-256）がまったく同じファイルの番号を全部返す
    （本人も含む。行から写しを「戻す」ときに、一覧に読み込んでいない写しも戻すため。第 27 回の画面の担当の依頼）。
    条件は一覧と同じ（今の世代・ノイズでない・plan_id があれば案の place と dup_copy）。組の構成員を 1 回引くだけ。
    照合値の無いファイルなら本人だけ。"""
    if fid is None:
        raise ApiError("bad_params", "same_as_file_id はファイルの番号（整数）で指定してください")
    from .execute.preflight import exclusion_candidates
    c = ctx.conn
    row = c.execute("SELECT id, sha256 FROM files WHERE id=?", (fid,)).fetchone()
    if row is None:
        raise ApiError("not_found", f"ファイル {fid} は見つかりません")
    if not row["sha256"]:
        ids = [int(fid)]
    else:
        # 組の構成員は、事前確認で外す起点・一緒に外れる側になるものと同じ定義（第 28 回 中5）
        ids = sorted(exclusion_candidates(c, plan_id, row["sha256"]))
    if int(fid) not in ids:
        ids = sorted(ids + [int(fid)])
    # 構成員ごとの持ち主：組を戻すと、別の持ち主が明示で外したものの除外も消えることを、画面が示せるように
    owner = {int(d["file_id"]): d for d in _sensitive_all(ctx, plan_id)["items"]}
    members = [{"file_id": i, "owner_key": (owner.get(i) or {}).get("owner_key"),
                "owner_label": (owner.get(i) or {}).get("owner_label")} for i in ids]
    return {"ids": ids, "count": len(ids), "same_content_ids": [], "plan_id": plan_id,
            "same_as_file_id": int(fid), "same_content_basis": "group", "same_content_candidate_count": len(ids),
            "members": members}


def sensitive_owners(ctx: Context, params: dict) -> dict:
    """持ち主ごとの一覧（Codex 第 27 回 中6：持ち主のボタンを、読み込んだ一覧ではなく全件から作るため）。
    params：plan_id?、exclude_file_ids?（今外しているファイルの番号。画面の選択をそのまま渡す）。
    持ち主（owner_key）ごとに、全件数（total）・そのうち見られる人が限られていそうなもの（sensitive）・
    外している件数（excluded）・外していないが、外したファイルと中身が同じで事前確認で一緒に外れる件数
    （excluded_by_content）・残り（remaining）を返す。持ち主の無いもの（業務の側の資料）は others にまとめる。
    判定は sensitive_files と同じ（使い回す）。"""
    ctx.require()
    from .execute.preflight import parse_file_ids
    plan_id = _int(params, "plan_id")
    exclude = set(parse_file_ids(params.get("exclude_file_ids"), "exclude_file_ids"))
    from .execute.preflight import exclusion_candidates, exclusion_effect
    res = _sensitive_all(ctx, plan_id)
    items = res["items"]
    # 外す起点と、同じ中身で一緒に外れる効果は、事前確認と同じ計算（第 28 回 中5）
    cands = exclusion_candidates(ctx.conn, plan_id)
    same = exclusion_effect(cands, exclude)["same_content"]
    origins_of_sha: dict[str, set[int]] = {}
    for i in exclude:
        if i in cands and cands[i][0]:
            origins_of_sha.setdefault(str(cands[i][0]), set()).add(i)
    member: dict[str, set[int]] = {}
    for d in items:
        member.setdefault(d.get("owner_key") or "", set()).add(int(d["file_id"]))
    zero = {"total": 0, "sensitive": 0, "excluded": 0, "excluded_by_content": 0, "excluded_by_other_owner": 0,
            "returns_if_released": 0, "remaining": 0}
    groups: dict[str, dict[str, Any]] = {}
    others: dict[str, Any] = dict(zero)
    for d in items:
        fid = int(d["file_id"])
        k = d.get("owner_key")
        if k:
            g = groups.setdefault(k, {"owner_key": k, "owner_label": d.get("owner_label"),
                                      "owner_known": d.get("owner_known"), "owner_place": d.get("owner_place"),
                                      "owner_place_path": d.get("owner_place_path"), **zero})
        else:
            g = others
        own = member[k or ""]
        g["total"] += 1
        g["sensitive"] += 1 if d.get("sensitive") else 0
        sha = cands[fid][0] if fid in cands else None
        outside = (origins_of_sha.get(str(sha), set()) - own) if sha else set()
        if fid in exclude:
            g["excluded"] += 1
        elif fid in same:
            g["excluded_by_content"] += 1
            if not (same[fid] & own):
                g["excluded_by_other_owner"] += 1      # この持ち主の側の除外を戻しても、外れたまま
        else:
            g["remaining"] += 1
            continue
        if not outside:
            g["returns_if_released"] += 1              # この持ち主の除外をやめれば戻る
    owners = sorted(groups.values(), key=lambda g: (not g["owner_known"], str(g["owner_label"] or ""), g["owner_key"]))
    for g in owners:
        g["state"] = "all" if g["remaining"] == 0 else ("none" if g["excluded"] + g["excluded_by_content"] == 0
                                                         else "some")
    return {"plan_id": plan_id, "owners": owners, "owner_count": len(owners), "others": others,
            "total": len(items), "excluded": sum(1 for d in items if int(d["file_id"]) in exclude),
            "excluded_by_content": sum(1 for d in items if int(d["file_id"]) not in exclude
                                       and int(d["file_id"]) in same),
            "exclude_not_listed": len(exclude - {int(d["file_id"]) for d in items})}


def _chunks_sha(c: sqlite3.Connection, ids: list[int]) -> list[Any]:
    out: list[Any] = []
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        out += c.execute(f"SELECT sha256 FROM files WHERE sha256 IS NOT NULL AND id IN ({','.join('?' * len(part))})",
                         part).fetchall()
    return out


def plan_place_search(ctx: Context, params: dict) -> dict:
    """整理案で整理先に置くファイル（place・dup_copy）を、名前・場所・題名・本文・タグの語で探す（一覧に無い
    ファイルを外す入口。H2・N7・N25。探し方は file_list と同じ）。found_in は当たった所（名前・場所／題名／本文・タグ）。"""
    ctx.require()
    c = ctx.conn
    pid = _int(params, "plan_id", required=True)
    q = (_str(params, "q", max_len=200) or "").strip()
    offset, limit = _page(params)
    if not q or not _table_exists(c, "plan_items"):
        return {"total": 0, "offset": offset, "limit": limit, "items": []}
    where, args = _text_search_sql(c, q)
    rows = c.execute(f"""SELECT f.id, f.rel_path, f.name, f.size, i.action, i.dest_name, n.rel_path AS node_path,
                                e.title AS title
                         FROM plan_items i JOIN files f ON f.id=i.file_id LEFT JOIN plan_nodes n ON n.id=i.node_id
                         LEFT JOIN extracts e ON e.file_id=f.id
                         WHERE i.plan_id=? AND i.action IN ('place','dup_copy') AND {' AND '.join(where)}
                         ORDER BY f.rel_path""", [pid, *args]).fetchall()
    terms = [_fold(t) for t in q.split()]

    def found(r: Any) -> str:
        if all(t in _fold(r["rel_path"]) for t in terms):
            return "名前・場所"
        if all(t in _fold(r["rel_path"]) or t in _fold(r["title"]) for t in terms):
            return "題名"
        return "本文・タグ"
    hits = [{"file_id": r["id"], "rel_path": r["rel_path"], "name": r["name"], "size": r["size"], "action": r["action"],
             "dest_path": f"{r['node_path']}/{r['dest_name']}" if r["node_path"] and r["action"] == "place" else None,
             "found_in": found(r)}
            for r in rows]
    return {"total": len(hits), "offset": offset, "limit": limit, "items": hits[offset:offset + limit]}


# ------------------------------------------------------------------ 要確認のファイル（F12）
def review_check_files(ctx: Context, params: dict) -> dict:
    """整理案で「要確認」（置き場所の確からしさが低い）のファイル。level を渡すと、その階層で確かめるもの
    （その階層のフォルダにじかに置くもの。確認する最後の階層ではそれより深いものも）。
    整理の担当が同じ働きの API（plan_check_files）を出したら、そちらを使う。"""
    api: Api = ctx.api  # type: ignore[attr-defined]
    if "plan_check_files" in api.methods:
        return api.methods["plan_check_files"](ctx, params)
    ctx.require()
    c = ctx.conn
    pid = _int(params, "plan_id", required=True)
    level = _int(params, "level")
    last = _int(params, "last_level")
    offset, limit = _page(params)
    if not _table_exists(c, "plan_items"):
        return {"total": 0, "items": [], "by_level": {}, "offset": offset, "limit": limit}
    p = c.execute("SELECT options_json FROM plans WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise ApiError("not_found", "整理案が見つかりません。作り直された可能性があります")
    opts = loads(p[0], {}) or {}
    unsure = opts.get("unsure", {}) or {}
    # 整理の担当の「なぜここに置いたか」（options_json.why_here = {texts: [...], of: {file_id: 番号}}）を優先する
    wh = opts.get("why_here") or {}
    wh_texts, wh_of = (wh.get("texts") or [], wh.get("of") or {}) if isinstance(wh, dict) else ([], {})

    def _why(fid: int) -> str | None:
        k = wh_of.get(str(fid))
        if isinstance(k, int) and 0 <= k < len(wh_texts):
            return str(wh_texts[k])
        return unsure.get(str(fid))
    by_level = {int(lv): n for lv, n in c.execute(
        """SELECT n.level, COUNT(*) FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id
           WHERE i.plan_id=? AND i.source='check' GROUP BY n.level""", (pid,))}
    where, args = "i.plan_id=? AND i.source='check'", [pid]
    node_id = _int(params, "node_id")
    if node_id is not None:
        nr = c.execute("SELECT rel_path FROM plan_nodes WHERE id=? AND plan_id=?", (node_id, pid)).fetchone()
        if nr is None:
            raise ApiError("not_found", "フォルダが見つかりません。整理案が作り直された可能性があります")
        where += " AND (n.rel_path=? OR substr(n.rel_path,1,?)=?)"
        args += [nr[0], len(nr[0]) + 1, nr[0] + "/"]
    if level is not None:
        if last is not None and level >= last:
            where += " AND n.level>=?"
        else:
            where += " AND n.level=?"
        args.append(level)
    total = c.execute(f"SELECT COUNT(*) FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id WHERE {where}",
                      args).fetchone()[0]
    rows = c.execute(f"""SELECT i.file_id, i.node_id, i.dest_name, f.rel_path, f.name, n.rel_path AS node_path, n.level
                         FROM plan_items i JOIN plan_nodes n ON n.id=i.node_id JOIN files f ON f.id=i.file_id
                         WHERE {where} ORDER BY n.rel_path, f.name LIMIT ? OFFSET ?""", args + [limit, offset]).fetchall()
    items = [{"file_id": r["file_id"], "node_id": r["node_id"], "rel_path": r["rel_path"], "name": r["name"],
              "dest_path": f"{r['node_path']}/{r['dest_name']}", "node_path": r["node_path"], "level": r["level"],
              "why": _why(r["file_id"])} for r in rows]
    return {"total": total, "items": items, "by_level": by_level, "offset": offset, "limit": limit}


# ------------------------------------------------------------------ 実行の結果を開く（F16）
def open_result(ctx: Context, params: dict) -> dict:
    """実行の整理先のフォルダ（what=dest）か、対応表の CSV（what=mapping）を開く。
    開けるのは、この調査の実行の記録にある場所だけ。"""
    ctx.require()
    api: Api = ctx.api  # type: ignore[attr-defined]
    fn = api.methods.get("execution_detail")
    if fn is None:
        raise ApiError("not_found", "実行の記録がありません")
    d = fn(ctx, {"execution_id": _int(params, "execution_id", required=True)})
    what = _str(params, "what") or "dest"
    if what == "dest":
        p = d.get("dest_root")
        if not p or not os.path.isdir(p):
            raise ApiError("not_found", "整理先のフォルダが見つかりません（取り消したか、別の場所へ動かした可能性があります）")
        if not _no_open():
            platform_fs.reveal(p)
        return {"opened": not _no_open(), "path": p}
    files = [x for x in (d.get("mapping_files") or []) if str(x).lower().endswith(".csv") and os.path.isfile(x)]
    if not files:
        raise ApiError("not_found", "対応表のファイルが見つかりません。「対応表をもう一度書き出す」で作り直せます")
    # 整理先にあるものを先に（無ければ保存場所の写し）
    dest = d.get("dest_root") or ""
    files.sort(key=lambda x: 0 if dest and platform_fs.is_inside(dest, x) else 1)
    if not _no_open():
        platform_fs.open_with_default_app(files[0])
    return {"opened": not _no_open(), "path": files[0]}


def execution_renamed(ctx: Context, params: dict) -> dict:
    """実行（または事前確認）で、名前を変えて置くファイル（S8）。整理先の同じ場所に同じ名前が重なると、
    実行の担当が「 (2)」などを付ける。その件数と例を、操作の記録（ops）から読むだけ。"""
    ctx.require()
    c = ctx.conn
    eid = _int(params, "execution_id", params.get("id"), required=True)
    offset, limit = _page(params)
    if not _table_exists(c, "ops"):
        return {"total": 0, "offset": offset, "limit": limit, "items": []}
    hits = []
    for r in c.execute("SELECT src, dst, status FROM ops WHERE execution_id=? AND op IN ('copy','move') "
                       "AND status IN ('planned','doing','done') ORDER BY seq", (eid,)):
        a = os.path.basename(str(r[0] or "").replace("\\", "/"))
        b = os.path.basename(str(r[1] or "").replace("\\", "/"))
        if a and b and a != b:
            hits.append({"src": r[0], "dst": r[1], "from_name": a, "to_name": b})
    return {"total": len(hits), "offset": offset, "limit": limit, "items": hits[offset:offset + limit]}


def folder_tree(ctx: Context, params: dict) -> dict:
    ctx.require()
    c = ctx.conn
    gen = current_generation(c)
    parent = params.get("parent", params.get("folder_id"))
    if parent is None:
        folder = c.execute("SELECT * FROM folders WHERE rel_path='' AND seen_gen=?", (gen,)).fetchone()
        if folder is None:
            return {"folder": None, "children": [], "total": 0, "offset": 0, "limit": 0}
    else:
        folder = c.execute("SELECT * FROM folders WHERE id=?", (_int(params, "parent", parent),)).fetchone()
        if folder is None:
            raise ApiError("not_found", "フォルダが見つかりません")
    offset, limit = _page(params)
    total = c.execute("SELECT COUNT(*) FROM folders WHERE parent_id=? AND seen_gen=?",
                      (folder["id"], gen)).fetchone()[0]
    rows = c.execute(
        """SELECT d.*, (SELECT COUNT(*) FROM folders c WHERE c.parent_id=d.id AND c.seen_gen=?) AS child_count
           FROM folders d WHERE d.parent_id=? AND d.seen_gen=? ORDER BY d.name LIMIT ? OFFSET ?""",
        (gen, folder["id"], gen, limit, offset)).fetchall()

    def fmt(d: sqlite3.Row) -> dict:
        out = {"id": d["id"], "name": d["name"], "rel_path": d["rel_path"], "parent_id": d["parent_id"],
               "direct_files": d["direct_files"], "desc_files": d["desc_files"], "state": d["state"],
               "reason": d["reason"], "mtime": ns_to_iso(d["mtime_ns"])}
        if "child_count" in d.keys():
            out["child_count"] = d["child_count"]
        return out

    return {"folder": fmt(folder), "children": [fmt(d) for d in rows], "total": total, "offset": offset,
            "limit": limit}


# ------------------------------------------------------------------ 出力
def export_inventory(ctx: Context, params: dict) -> dict:
    ctx.require()
    try:
        return inventory_json.write(ctx.conn, _export_target(ctx, params),
                                    include_excerpt=_bool(params, "include_excerpt"))
    except OSError as exc:
        raise ApiError("write_failed", f"書き出せませんでした（{exc.strerror or exc}）。"
                       "出力先のフォルダと空き容量を確かめてください")


CORE_METHODS: dict[str, Callable] = {
    "app_info": app_info, "open_logs": open_logs, "pick_folder": pick_folder, "open_in_explorer": open_in_explorer, "open_copy": open_copy,
    "session_list": session_list, "session_create": session_create, "session_open": session_open,
    "session_delete": session_delete, "session_state": session_state,
    "job_start": job_start, "job_status": job_status, "job_cancel": job_cancel, "job_list": job_list,
    "inventory_summary": inventory_summary, "file_list": file_list, "file_detail": file_detail,
    "folder_tree": folder_tree, "export_inventory": export_inventory,
    "session_close": session_close, "sensitive_files": sensitive_files, "sensitive_file_ids": sensitive_file_ids,
    "sensitive_judge": sensitive_judge_api, "sensitive_owners": sensitive_owners,
    "review_check_files": review_check_files,
    "open_result": open_result,
    "execution_renamed": execution_renamed,
    "plan_place_search": plan_place_search,
}
CORE_JOBS: dict[str, Callable] = {"scan": _job_scan, "export": _job_export}


class Api:
    def __init__(self, ctx: Context | None = None, mode: str = "dev", window: Any = None):
        logs.setup()
        self.ctx = ctx or Context()
        self.ctx.api = self
        self.mode = mode
        self.window = window
        self.methods: dict[str, Callable] = dict(CORE_METHODS)
        self.job_kinds: dict[str, Callable] = dict(CORE_JOBS)
        self.state_hooks: dict[str, Callable] = {}
        self.extensions: dict[str, dict] = {}
        self.extension_errors: dict[str, str] = {}
        self._load_extensions()

    def _load_extensions(self) -> None:
        for pkg in EXTENSION_PACKAGES:
            modname = f"digger.{pkg}.api"
            try:
                mod = importlib.import_module(modname)
            except ModuleNotFoundError as exc:
                if exc.name in (modname, f"digger.{pkg}"):
                    continue  # まだ無い（配布版でパッケージごと無い場合も）：黙って飛ばす
                self.extension_errors[pkg] = f"{type(exc).__name__}: {exc}"
                logs.get("api").exception("拡張 %s を読み込めません", modname)
                continue
            except Exception as exc:
                self.extension_errors[pkg] = f"{type(exc).__name__}: {exc}"
                logs.get("api").exception("拡張 %s を読み込めません", modname)
                continue
            added_m, added_j = [], []
            for name, fn in (getattr(mod, "METHODS", None) or {}).items():
                if name in self.methods:
                    self.extension_errors[f"{pkg}.{name}"] = "同じ名前のメソッドが既にあるため登録しませんでした"
                    continue
                self.methods[name] = fn
                added_m.append(name)
            for kind, fn in (getattr(mod, "JOBS", None) or {}).items():
                if kind in self.job_kinds:
                    self.extension_errors[f"{pkg}.job.{kind}"] = "同じ名前のジョブが既にあるため登録しませんでした"
                    continue
                self.job_kinds[kind] = fn
                added_j.append(kind)
            hook = getattr(mod, "SESSION_STATE", None)
            if callable(hook):
                self.state_hooks[pkg] = hook
            self.extensions[pkg] = {"methods": sorted(added_m), "jobs": sorted(added_j),
                                    "session_state": callable(hook)}

    def call(self, method: str, params: dict | None = None) -> dict:
        fn = self.methods.get(method)
        if fn is None:
            return {"ok": False, "error": {"code": "unknown_method", "message": f"この API はありません：{method}"}}
        if params is not None and not isinstance(params, dict):
            return {"ok": False, "error": {"code": "bad_params", "message": "params はオブジェクトで渡してください"}}
        try:
            with self.ctx.lock:
                data = fn(self.ctx, params or {})
            return {"ok": True, "data": data}
        except ApiError as exc:
            if exc.code not in ("no_session", "not_found", "bad_params"):
                logs.get("api").info("%s: %s（%s）", method, exc.code, exc.message)
            return {"ok": False, "error": {"code": exc.code, "message": exc.message}}
        except Exception as exc:
            logs.get("api").exception("API %s で想定外の例外", method)
            return {"ok": False, "error": {
                "code": "internal",
                "message": f"想定外のエラーで処理できませんでした（{type(exc).__name__}）。"
                           f"もう一度試し、続くようならログ（{logs.log_dir()}）を添えて担当者に連絡してください"}}

    def close(self) -> None:
        self.ctx.close()
