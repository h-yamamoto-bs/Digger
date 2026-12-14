"""対応表（設計 7.3）。操作ログ（ops）から作る。CSV（UTF-8 BOM）と JSON。

列：連番、操作、結果、元のパス、整理先のパス、サイズ、中身の指紋（SHA-256）、根拠、理由。
- 整理（organize）：根拠は整理案のフォルダのたどり方（「案件＝PJ-001 / 年度＝2024年度」）。
- 隔離：「システム系のファイル」。重複の写し：代表のパス（ops.dst に代表を持つ）。
- 書き出し先：完全な表は DIGGER_HOME/exports（利用者の側）に置く。整理と隔離は、整理先（隔離は `_Digger隔離`）の直下にも
  `_Digger対応表_<日時>.csv/.json` を置くが、こちらは共有される場所なので、置いた資料の行だけにし、元の場所は対象の
  フォルダからの道筋、整理先の場所は整理先からの道筋にして、照合値・理由・除外や未実行の行・実行の設定を入れない
  （Codex 第 28 回 高6：外した個人の資料の名前・場所・照合値・理由を共有先に出さない）。取り消しと重複の写しは exports だけ。
"""
from __future__ import annotations

import csv
import json
import os
import sqlite3
import stat
from datetime import datetime
from typing import Any, Iterator

from .. import paths, platform_fs
from ..ledger import loads

OP_TEXT = {"copy": "複製", "move": "移動", "mkdir": "フォルダ作成", "rmdir": "空フォルダ削除",
           "remove_copy": "複製の削除", "trash": "ごみ箱へ", "delete": "完全削除"}
STATUS_TEXT = {"planned": "まだ行っていません", "doing": "中断", "done": "完了", "failed": "失敗", "skipped": "除外",
               "undone": "取り消し済み"}
REASON_TEXT = {
    "published_content_changed": "置いた後に整理先のファイルの中身が変わりました",
    "published_content_unverified": "置いた記録はありますが、現在の中身は確認できません",
    "temp_cleanup_pending": "中断時の一時ファイルの後始末が残っています",
    "noise_system": "システム系のファイルのため整理に入れず、元の場所に残しました",
    "noise_temp": "一時ファイル・自動生成のファイルのため、元の場所に残しました",
    "link": "ショートカットやリンクのため扱いません",
    "cloud_placeholder": "クラウドにだけあるファイルのため扱いません（開くとダウンロードが起きます）",
    "dup_not_copied": "整理先に置く 1 件と中身がまったく同じ写しのため、複製しませんでした",
    "no_folder": "整理案にフォルダがありません",
    "source_missing": "読み取りの後に元のファイルが無くなりました",
    "changed_since_scan": "読み取りの後にファイルが変わりました（大きさ・更新日時・中身のどれかが違うか、別のファイルに置き換わっています）",
    "changed_during_copy": "複製しているあいだに元のファイルが変わりました",
    "not_a_file": "ファイルではありません",
    "dest_exists": "整理先に同じ名前のものが既にあります（上書きしません）",
    "dest_duplicate": "整理先の同じ場所に別のファイルが割り当てられています",
    "dest_conflict": "整理先に、Digger が作ったものではないファイルがあります（手を付けません）",
    "dest_dir_missing": "整理先のフォルダが無くなっていました",
    "name_too_long": "名前が長すぎます（255 文字超）",
    "existed": "既にあったフォルダです（取り消しでも消しません）",
    "not_a_dir": "フォルダではありません",
    "missing": "既にありません",
    "not_empty": "フォルダが空でないため残しました",
    "verify_size": "複製した大きさが元と合わないため、複製を消しました",
    "verify_hash": "複製した中身が元と一致しないため、複製を消しました",
    "lost": "元にも整理先にも見つかりません（実行中に別の操作があった可能性があります）",
    "outside_roots": "対象フォルダと整理先の外を指しているため扱いません",
    "access_denied": "アクセスが拒否されました",
    "sharing_violation": "ほかのアプリが使用中です",
    "timeout": "時間内に終わりませんでした",
    "changed_after_copy": "複製の後に変更されているため消さずに残しました",
    "source_occupied": "元の場所に別のファイルができているため戻せませんでした（上書きしません）",
    "rep_missing": "残す 1 件のファイルが見つからないため、消しませんでした",
    "rep_mismatch": "残す 1 件と中身が同じだと確かめられなかったため、消しませんでした",
    "hash_mismatch": "読み取りの後に中身が変わったため、消しませんでした",
    "trash_failed": "ごみ箱へ送れませんでした",
    "not_run": "実行の途中で取り消したため、行っていません",
    "not_undoable": "ごみ箱へ送ったもの・完全に削除したものは Digger からは戻せません",
    "unproven_copy": "中断した操作で、整理先のファイルが元と同じ中身だと確かめられないため、元と整理先の両方を残しました（どちらが正しいか確かめてください）",
    "interrupted_kept_source": "移動の途中で止まったため元を残しました（取り消しで整理先の複製を消します）",
    "original_missing": "元のファイルが無くなっているため、複製を消さずに残しました（これが唯一の写しです）",
    "original_changed": "元のファイルと中身が違うため、複製を消さずに残しました",
    "source_unreadable": "元のファイルを読めなかったため動かしていません",
    "dev_files": "プログラム・開発用のファイルのため、フォルダの構成ごと元の場所に残しました",
    "older_version": "「最新だけ残す」で旧版を出力から外し、元の場所に残しました",
    "personal_kept": "個人のフォルダの資料のため、設定により元の場所に残しました",
    "unknown_op": "知らない操作です",
    "no_safe_rename": "この場所では、同じ名前のものを上書きしない名前の付け方ができないため、動かしませんでした",
    "kept_both": "元を消す直前に確かめられなかったため、元と整理先の両方を残しました（どちらが正しいか確かめてください）",
    "link_in_path": "途中のフォルダがショートカットやリンクになっているため扱いません",
    "base_changed": "対象フォルダか整理先が、実行の初めと別のフォルダに変わっているため扱いません",
    "same_file": "残す 1 件と消す写しが同じファイルを指しているため、消しませんでした",
    "replaced_dir": "Digger が作ったフォルダではなくなっているため残しました",
    "too_large_to_verify": "大きすぎて事前確認のときに中身の指紋を取れず、実行の直前に中身を確かめられないため、動かしませんでした",
    "unverified_in_dest": "整理先の同じ場所にあるのが移動したときの資料だと確かめられない（ファイルの識別も中身の指紋も合わない）ため、元の場所へ戻さずに残しました",
    "dest_not_synced": "整理先のフォルダを媒体へ書き出せたと確かめられなかったため、元を消さずに残しました（元と整理先の写しが両方あります）。取り消すと整理先の写しを片付けます",
    "mapping_backup_changed": "手元に残した完全な対応表が書き換わっていて、整理先の対応表と同じ記録だと確かめられないため、整理先の対応表を消さずに残しました。手元の表を元に戻してから、もう一度取り消すと片付けます",
    "not_judged": "続きを行うときに、今の読み取りの記録でこのファイルを確かめられなかったため、動かしませんでした（読み取り直してから整理し直してください）",
    "replaced_in_dest": "整理先の同じ場所にあるのが、移動したときとは別のファイルのため、元の場所へ戻さずに残しました",
    "removed_rep_unverified": "写しは既にありませんが、残す 1 件の中身を確かめられませんでした（残す 1 件を開いて確かめてください）",
    "trash_unavailable": "この場所ではごみ箱が使えないため送りませんでした",
    "excluded_by_user": "あなたが整理から外したため、元の場所から動かしませんでした",
    "excluded_same_content": "整理から外したファイルと中身がまったく同じため、一緒に外して元の場所から動かしませんでした",
    "dup_rep_not_placed": "中身がまったく同じ写しのため複製しない予定でしたが、同じ中身の 1 件も整理先に置かなかったため、"
                          "この中身は整理先にありません（元の場所に残っています）",
}
# 実行の前（事前確認・対象の一覧）に出す文。まだ何もしていないので「〜しません」「〜残します」と書く（L20）。
# ここに無い理由は、実行の前には出ないもの（実行の中で起きるもの）
REASON_TEXT_PLANNED = {
    "too_large_to_verify": "大きすぎて事前確認のときに中身の指紋を取れず、実行の直前に中身を確かめられないため、動かしません",
    "noise_system": "システム系のファイルのため整理に入れず、元の場所に残します",
    "noise_temp": "一時ファイル・自動生成のファイルのため、元の場所に残します",
    "link": "ショートカットやリンクのため扱いません",
    "cloud_placeholder": "クラウドにだけあるファイルのため扱いません（開くとダウンロードが起きます）",
    "dup_not_copied": "整理先に置く 1 件と中身がまったく同じ写しのため、複製しません（元の場所に残ります）",
    "no_folder": "整理案にフォルダが無いため、動かしません",
    "source_missing": "読み取りの後に元のファイルが無くなっているため、動かしません",
    "changed_since_scan": "読み取りの後にファイルが変わっているため、動かしません（読み取り直してください）",
    "not_a_file": "ファイルではないため扱いません",
    "dest_exists": "整理先に同じ名前のものが既にあるため、動かしません（上書きしません）",
    "dest_duplicate": "整理先の同じ場所に別のファイルが割り当てられているため、動かしません",
    "name_too_long": "名前が長すぎる（255 文字超）ため、動かしません",
    "outside_roots": "対象フォルダと整理先の外を指しているため扱いません",
    "link_in_path": "途中のフォルダがショートカットやリンクになっているため扱いません",
    "access_denied": "アクセスが拒否されたため、動かしません",
    "sharing_violation": "ほかのアプリが使用中のため、動かしません",
    "timeout": "時間内に調べられなかったため、動かしません",
    "rep_missing": "残す 1 件のファイルが見つからないため、消しません",
    "dev_files": "プログラム・開発用のファイルのため、フォルダの構成ごと元の場所に残します",
    "older_version": "「最新だけ残す」で旧版を出力から外し、元の場所に残します",
    "personal_kept": "個人のフォルダの資料のため、設定により元の場所に残します",
    "excluded_by_user": "あなたが整理から外したため、元の場所から動かしません",
    "excluded_same_content": "整理から外したファイルと中身がまったく同じため、一緒に外して元の場所から動かしません",
    "dup_rep_not_placed": "中身がまったく同じ写しですが、同じ中身の 1 件も整理先に置かないため、この写しも複製しません"
                          "（この中身は整理先に入りません。元の場所に残ります）",
}
STATUS_TEXT_PLANNED = {"planned": "これから", "skipped": "外す"}


def reason_text(code: str | None, before_run: bool = False) -> str:
    """理由コードの文。before_run（実行の前）なら「〜しません」の時制で。"""
    if not code:
        return ""
    if before_run and code in REASON_TEXT_PLANNED:
        return REASON_TEXT_PLANNED[code]
    return REASON_TEXT.get(code, code)


def status_text(status: str, before_run: bool = False) -> str:
    if before_run and status in STATUS_TEXT_PLANNED:
        return STATUS_TEXT_PLANNED[status]
    return STATUS_TEXT.get(status, status)


COLUMNS = ["連番", "操作", "結果", "元のパス", "整理先のパス", "サイズ", "中身の指紋（同じなら同じ中身）", "根拠", "理由"]
# 整理先（共有される場所）に置く表の列
PUBLIC_COLUMNS = ["連番", "操作", "結果", "元の場所（対象のフォルダから）", "整理先の場所（整理先から）", "サイズ", "根拠"]
PUBLIC_NOTE = "置いた資料の行だけです。外したファイル・置かなかったファイル・中身の指紋・理由を含む完全な対応表は、実行した人の Digger の保存場所にあります"


def _rel(path: str, base: str | None) -> str:
    """base からの道筋（「/」区切り）。base の外なら名前だけ（絶対パスを出さない）。"""
    if not path:
        return ""
    if base:
        try:
            r = os.path.relpath(path, base)
            if not r.startswith(".."):
                return r.replace(os.sep, "/")
        except ValueError:
            pass
    return os.path.basename(path)


def _public_opts(opts: dict) -> dict:
    """表に書く設定：確認の印の値（digest）は書かない（第 28 回 高1）。"""
    out = dict(opts)
    for k in ("sensitive_check", "sensitive_ack"):
        if isinstance(out.get(k), dict) and "digest" in out[k]:
            out[k] = {x: y for x, y in out[k].items() if x != "digest"}
    return out


def public_rows(data: list[dict[str, Any]], root: str | None, dest: str | None) -> list[dict[str, Any]]:
    """整理先に置く表の行：置いた（複製・移動が済んだ）資料だけ。元は対象からの、先は整理先からの道筋。"""
    out = []
    for r in data:
        if r["op"] not in ("copy", "move") or r["status"] != "done":
            continue
        out.append({"seq": r["seq"], "op": r["op"], "op_text": r["op_text"], "status": r["status"],
                    "status_text": r["status_text"], "src": _rel(r["src"], root), "dst": _rel(r["dst"], dest),
                    "size": r["size"], "basis": r["basis"]})
    return out


def _basis_map(conn: sqlite3.Connection, ex: sqlite3.Row) -> dict[int, str]:
    if ex["kind"] != "organize" or not ex["plan_id"]:
        return {}
    out: dict[int, str] = {}
    for r in conn.execute("""SELECT i.file_id, i.action, n.basis_json FROM plan_items i
                             LEFT JOIN plan_nodes n ON n.id=i.node_id WHERE i.plan_id=?""", (ex["plan_id"],)):
        if r["action"] == "dup_copy":
            out[r["file_id"]] = "中身がまったく同じ写し（整理先に置く 1 件と同じ中身）"
        elif r["basis_json"]:
            out[r["file_id"]] = (loads(r["basis_json"], {}) or {}).get("path_text") or ""
    return out


def rows(conn: sqlite3.Connection, eid: int, status: Any = None, op: Any = None, offset: int = 0,
         limit: int | None = None) -> Iterator[dict[str, Any]]:
    ex = conn.execute("SELECT * FROM executions WHERE id=?", (eid,)).fetchone()
    saved = (loads(ex["options_json"], {}) or {}).get("selection_basis")
    basis = _basis_map(conn, ex) if saved is None else {}
    where, args = "o.execution_id=?", [eid]
    for col, val in (("o.status", status), ("o.op", op)):
        vals = val if isinstance(val, list) else ([val] if val else [])
        if vals:
            where += f" AND {col} IN ({','.join('?' * len(vals))})"
            args += vals
    q = f"""SELECT o.*, f.sha256 AS f_sha FROM ops o LEFT JOIN files f ON f.id=o.file_id WHERE {where}
            ORDER BY o.seq"""
    if limit is not None:
        q += " LIMIT ? OFFSET ?"
        args += [limit, offset]
    before = ex["status"] == "planned"          # まだ始めていない実行（事前確認・対象の一覧）は「これから」の時制
    for o in conn.execute(q, args):
        kind = ex["kind"]
        if kind == "quarantine":
            b = "システム系のファイル（隔離）"
        elif o["op"] in ("trash", "delete"):
            b = f"中身がまったく同じ写し（残す 1 件：{o['dst']}）"
        elif saved is not None and o["file_id"] and o["dst"]:
            folder = os.path.relpath(os.path.dirname(o["dst"]), ex["dest_root"]).replace(os.sep, "/")
            b = saved.get(folder, "")
        elif kind == "undo":
            b = f"実行 {(loads(ex['options_json'], {}) or {}).get('undo_of')} の取り消し"
        else:
            b = basis.get(o["file_id"], "") if o["file_id"] else ""
        dst = o["dst"]
        if o["op"] == "trash":
            dst = "（ごみ箱）"
        elif o["op"] == "delete":
            dst = "（完全削除）"
        elif o["op"] in ("rmdir", "remove_copy"):
            dst = ""
        src = o["src"] or ""
        if o["op"] == "mkdir":
            src = ""
        yield {"seq": o["seq"], "op": o["op"], "op_text": OP_TEXT.get(o["op"], o["op"]), "status": o["status"],
               "status_text": status_text(o["status"], before), "src": src, "dst": dst or "",
               "size": o["size"], "sha256": o["sha256"] or "", "basis": b,
               "reason": o["error"], "reason_text": reason_text(o["error"], before),
               "file_id": o["file_id"], "op_id": o["id"]}


def write(conn: sqlite3.Connection, eid: int, session_id: str, to_dest: bool,
          label: str = "対応表", root: str | None = None) -> list[dict[str, Any]]:
    """対応表を書き出す。既にあるファイルは上書きしない（名前に連番を付ける）。戻り値は書いたファイル。
    完全な表は DIGGER_HOME/exports に、整理先には置いた資料の行だけの表（public）を置く（第 28 回 高6）。
    整理先の表の項目には、同じ形式の完全な表のパス（full_copy）を付ける（取り消しで整理先の表を消すときの予備の確かめ）。"""
    ex = conn.execute("SELECT * FROM executions WHERE id=?", (eid,)).fetchone()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = ex["dest_root"]
    opts = loads(ex["options_json"], {}) or {}
    root = root or opts.get("root")
    exp = paths.digger_home() / "exports"
    exp.mkdir(parents=True, exist_ok=True)
    targets: list[tuple[str, str, bool]] = [(str(exp), f"{session_id}_exec{eid}_{label}_{stamp}", False)]
    if to_dest and dest and os.path.isdir(platform_fs.long_path(dest)):
        targets.append((dest, f"_Digger{label}_{stamp}", True))
    data = list(rows(conn, eid))
    meta = {"execution_id": eid, "kind": ex["kind"], "mode": ex["mode"], "dest_root": dest,
            "status": ex["status"], "plan_id": ex["plan_id"], "written_at": stamp,
            "options": _public_opts(opts), "summary": loads(ex["summary_json"], {})}
    pub = public_rows(data, root, dest)
    pub_meta = {"execution_id": eid, "kind": ex["kind"], "mode": ex["mode"], "written_at": stamp,
                "placed": len(pub), "note": PUBLIC_NOTE}
    out: list[dict[str, Any]] = []
    full: dict[str, str] = {}
    for d, base, public in targets:
        for ext in (".csv", ".json"):
            p = os.path.join(d, base + ext)
            n = 1
            while os.path.lexists(platform_fs.long_path(p)):
                n += 1
                p = os.path.join(d, f"{base}_{n}{ext}")
            item = _write_one(p, ext, pub, pub_meta, PUBLIC_COLUMNS) if public else _write_one(p, ext, data, meta)
            if item is not None:
                item["in_dest"] = public
                if public:
                    item["public"] = True
                    if ext in full:
                        item["full_copy"] = full[ext]
                else:
                    full[ext] = p
                out.append(item)
    return out


def backup_records(summary: dict) -> dict[str, dict | None]:
    """共有先の表ごとに、台帳に記録された完全な予備のパスと照合値を返す。"""
    files = summary.get("mapping_files") or []
    local = [m for m in files if not m.get("in_dest") and m.get("path") and m.get("sha256")]
    backups: dict[str, dict | None] = {}
    for mf in files:
        if not mf.get("in_dest") or not mf.get("path"):
            continue
        wanted = mf.get("full_copy")
        other = next((m for m in local if (m["path"] == wanted if wanted else m["sha256"] == mf.get("sha256"))),
                     None)
        backups[mf["path"]] = {"path": other["path"], "sha256": other["sha256"]} if other else None
    return backups


def backup_matches(backup: dict | None) -> bool:
    from . import fsops
    if not backup:
        return False
    path = backup["path"]
    try:
        before = fsops.stat_or_none(path)
        if before is None or not stat.S_ISREG(before.st_mode) or platform_fs.is_link_like(before):
            return False
        actual = fsops.hash_facts(path)
        return (actual.sha256 == backup["sha256"] and fsops.same_facts(before, actual)
                and fsops.same_facts(fsops.stat_or_none(path), actual))
    except OSError:
        return False


def _write_one(p: str, ext: str, data: list[dict[str, Any]], meta: dict[str, Any],
               columns: list[str] | None = None) -> dict[str, Any] | None:
    """一時ファイルに書いて媒体へ書き出してから、上書きしない改名で正式な名前にする（途中で止まっても、
    正式な名前には完全な表しか現れない）。書いたものの照合値と識別を返す（取り消しで「Digger が書いたまま」かを見る）。"""
    from . import fsops
    tmp = fsops.tmp_name(p, "map", fsops.new_token())
    try:
        if ext == ".csv":
            with open(platform_fs.long_path(tmp), "x", encoding="utf-8-sig", newline="") as fp:
                wr = csv.writer(fp)
                wr.writerow(columns or COLUMNS)
                for r in data:
                    if columns:
                        wr.writerow([r["seq"], r["op_text"], r["status_text"], r["src"], r["dst"],
                                     "" if r["size"] is None else r["size"], r["basis"]])
                    else:
                        wr.writerow([r["seq"], r["op_text"], r["status_text"], r["src"], r["dst"],
                                     "" if r["size"] is None else r["size"], r["sha256"], r["basis"],
                                     r["reason_text"]])
                fp.flush()
                platform_fs.fsync_fd(fp.fileno())
        else:
            with open(platform_fs.long_path(tmp), "x", encoding="utf-8") as fp:
                json.dump({"execution": meta, "columns": columns or COLUMNS, "rows": data}, fp, ensure_ascii=False,
                          indent=1)
                fp.flush()
                platform_fs.fsync_fd(fp.fileno())
        f = fsops.hash_facts(tmp)
        try:
            fsops.rename_noreplace(tmp, p)
        except fsops.DestNotSynced:
            # 書き出した表の正式名も記録する。利用者の原本ではなく、台帳から書き出し直せる。
            if not fsops.same_facts(fsops.stat_or_none(p), f):
                raise
            fsops.remove_owned_tmp(tmp, f.ident)
        platform_fs.fsync_dir(os.path.dirname(p))
    except OSError:
        try:
            if os.path.lexists(platform_fs.long_path(tmp)):
                os.unlink(platform_fs.long_path(tmp))
        except OSError:
            pass
        return None
    st = os.lstat(platform_fs.long_path(p))
    return {"path": p, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": f.sha256,
            "ident": platform_fs.ident_of(st)}
