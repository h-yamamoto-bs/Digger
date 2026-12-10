"""操作ログに沿って実行する（設計 7.3）。

手順：
1. 全操作は実行の前に `ops` へ `planned` で確定してある（preflight / quarantine / dups / undo が書く）。
2. まとまり（`exec_commit_every_ops` 件か `exec_commit_every_seconds` 秒）ごとに `doing`（段階 `queued`）と、
   一時ファイルの名前の乱数・元の識別を確定してから手を動かす。台帳の同期は FULL（停電でも操作ログが遅れない）。
3. 操作の段階（`ops.phase`）：
   - 同じボリュームの移動は改名 1 回（元の識別がそのまま整理先に移るので、落ちた後も識別で由来が分かる）。
   - 複製と、別ボリュームへの移動は「複製して確かめてから元を消す」：
     queued → 一時ファイルへ写す（読み取りの共有だけで開いた元のハンドルから。日時を写して fsync）→
     一時ファイルを開き直して照合値を確かめる → **copied_verified を確定**（一時ファイルの識別と照合値）→
     上書きしない改名で公開 → 整理先のフォルダを fsync（published）→ 消す直前に、元が写したときと同じ実体・
     大きさ・更新時刻で、整理先も公開したときのままかを確かめて元を消す（source_removed）→ done。
   まとまりの終わりに、改名・削除したフォルダを fsync してから結果を確定する。
4. 落ちた後は、`doing` のまま残った操作を、記録された段階と実物の両方で調べ直す（`reconcile`）。両方が合うときだけ
   進め、合わなければ元も整理先も残して failed（`unproven_copy` など）。一時ファイルは、台帳にある乱数の名前で、
   識別も合うもの（自分が作ったもの）だけを消す。調べるだけの `assess` はファイルに触らない（取り消しの準備はこちら）。
5. 1 件の失敗で止めない。

パスは絶対パスで `ops.src` / `ops.dst` に持つ。動かす前に必ず、役割ごとの置き場（対象・整理先・隔離先）の中にあり、
途中にリンク・ジャンクションが無く、置き場そのものが実行の初めと同じ実体であることを確かめる（`platform_fs.path_problem`）。
"""
from __future__ import annotations

import errno
import os
import sqlite3
import stat as statmod
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .. import defaults, logs, platform_fs
from ..errors import ApiError, JobCancelled
from ..ledger import dumps, loads, utc_now
from . import fsops, mapping

log = logs.get("execute")

ACTIVE = ("planned", "doing")
FILE_OPS = ("copy", "move")
Result = tuple[str, Optional[str], Optional[int]]


def tune_for_execution(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA synchronous=FULL")


def tune_back(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        pass


def insert_execution(conn: sqlite3.Connection, plan_id: Any, kind: str, mode: str, dest: str | None,
                     options: dict) -> int:
    """実行の予定を作る。番号は使い回さない（消した予定の番号を新しい予定に当てない）。予定ごとに再利用されない
    識別子 execution_token も付ける（Codex 第 30 回 高5：古い画面が持つ番号の確定・破棄が、新しい予定に当たらないように）。"""
    import uuid
    hi = conn.execute("SELECT value FROM meta WHERE key='execution_id_high'").fetchone()
    top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM executions").fetchone()[0]
    eid = max(int(top or 0), int(hi[0]) if hi and hi[0] is not None else 0) + 1
    conn.execute("INSERT INTO meta(key, value) VALUES('execution_id_high', ?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(eid),))
    opts = {**options, "execution_token": uuid.uuid4().hex}
    conn.execute("INSERT INTO executions(id, plan_id, kind, mode, dest_root, options_json, status, started_at, "
                 "finished_at, summary_json) VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (eid, plan_id, kind, mode, dest, dumps(opts), "planned", None, None, dumps({"planned_at": utc_now()})))
    return eid


def get_execution(conn: sqlite3.Connection, execution_id: int | None) -> sqlite3.Row:
    if execution_id is None:
        raise ApiError("bad_params", "execution_id を指定してください")
    r = conn.execute("SELECT * FROM executions WHERE id=?", (execution_id,)).fetchone()
    if r is None:
        raise ApiError("not_found", f"実行 {execution_id} はありません")
    return r


def effective_status(r: sqlite3.Row, running_ids: set[int] | None = None) -> str:
    """台帳に running のまま残っていて、このプロセスで動いていなければ interrupted（落ちた・止めた）。"""
    st = r["status"]
    if st == "running" and int(r["id"]) not in (running_ids or set()):
        return "interrupted"
    return str(st)


@dataclass
class _Staged:
    """写して確かめ終え、名前を付けるのを待つ一時ファイル。"""
    op: sqlite3.Row
    res: fsops.CopyResult
    tmp: str
    sha: str
    delete_src: bool


def _ncase(p: str) -> str:
    return os.path.normcase(os.path.normpath(p))


def _distinct_entries(a: str, b: str, st: os.stat_result) -> bool:
    """同じ実体を指す 2 つのパスが、別々のフォルダの項目（ハードリンクの 2 つの名前）だと確かめられるか。"""
    if st.st_nlink < 2:
        return False
    da, db = fsops.stat_or_none(os.path.dirname(a)), fsops.stat_or_none(os.path.dirname(b))
    if da is None or db is None:
        return False
    if platform_fs.ident_of(da) is None or platform_fs.ident_of(db) is None:
        return False
    if platform_fs.ident_of(da) != platform_fs.ident_of(db):
        return True
    na = unicodedata.normalize("NFC", os.path.basename(a)).casefold()
    nb = unicodedata.normalize("NFC", os.path.basename(b)).casefold()
    return na != nb


class Runner:
    def __init__(self, conn: sqlite3.Connection, ex: sqlite3.Row, root: str, progress: Any,
                 trash_fn: Callable[[str], None] | None = None, read_only: bool = False):
        self.read_only = read_only           # 調べるだけ（台帳にも書かない）。中断した実行の件数を数えるときに使う
        self.conn = conn
        self.ex = ex
        self.eid = int(ex["id"])
        self.kind = ex["kind"]
        self.root = root
        self.dest = ex["dest_root"] or ""
        self.opts = loads(ex["options_json"], {}) or {}
        self.mapping_backups = self.opts.get("mapping_backups") or {}
        if self.kind == "undo" and "mapping_backups" not in self.opts and self.opts.get("undo_of") is not None:
            # 以前に準備した取り消しでも、元の実行に残っている予備の記録で照らす。
            original = get_execution(conn, int(self.opts["undo_of"]))
            self.mapping_backups = mapping.backup_records(loads(original["summary_json"], {}) or {})
        self.progress = progress
        s = defaults.effective(conn)
        self.batch_n = int(s["exec_commit_every_ops"])
        self.batch_t = float(s["exec_commit_every_seconds"])
        self.chunk = int(s["exec_copy_chunk_bytes"])
        self.tol = int(s["exec_mtime_tolerance_ns"])
        self.verify_hash = self.opts.get("verify") == "sha256"
        self.trash_fn = trash_fn or fsops.send_to_trash
        # 置き場：対象（root）と、書き込む側（整理先・隔離先。対象の中なら起点は対象）
        inside = bool(self.dest) and _ncase(self.dest).startswith(_ncase(root).rstrip(os.sep) + os.sep)
        self.dest_anchor = root if inside else self.dest
        # 置き場の起点の実体（最初に見たときの識別）。台帳に残し、続きの実行でも同じ実体かを確かめる
        self.anchor_ids: dict[str, str | None] = dict(self.opts.get("anchor_ids") or {})
        self._sync_dirs: set[str] = set()
        self._x: dict[str, Any] = {}
        self._staged: list[_Staged] = []
        self.dir_sync_failed = 0

    # -------------------------------------------------------------- 安全の確かめ
    def _anchor_problem(self, anchor: str) -> str | None:
        """置き場の起点（利用者が選んだ対象・整理先）が、この実行で最初に見たときと同じ実体か。"""
        try:
            st = os.stat(platform_fs.long_path(anchor))
        except FileNotFoundError:
            return None if self.anchor_ids.get(anchor) is None else "base_changed"
        except OSError:
            return "base_changed"
        if not statmod.S_ISDIR(st.st_mode):
            return "base_changed"
        now = platform_fs.ident_of(st)
        was = self.anchor_ids.get(anchor)
        if was is None:
            self.anchor_ids[anchor] = now
            self._save_anchors()
            return None
        return None if now == was else "base_changed"

    def _save_anchors(self) -> None:
        if self.read_only:
            return
        self.opts["anchor_ids"] = self.anchor_ids
        self.conn.execute("UPDATE executions SET options_json=? WHERE id=?", (dumps(self.opts), self.eid))

    def _roles(self, op: sqlite3.Row) -> list[tuple[str | None, str, str]]:
        """操作の各パスと、それが入っているべき置き場・起点。"""
        root, dest, da = self.root, self.dest, self.dest_anchor
        kind = op["op"]
        src_side_dest = (root, root)        # 既定：元は対象の中
        if self.kind == "undo":
            # 取り消し：整理先（隔離先）から対象へ戻す。作ったフォルダは整理先、戻す先のフォルダは対象
            if kind == "move":
                return [(op["src"], dest, da), (op["dst"], root, root)]
            if kind == "remove_copy":
                return [(op["src"], dest, da)] + ([(op["dst"], root, root)] if op["dst"] else [])
            if kind == "mkdir":
                return [(op["dst"], root, root)]
            if kind == "rmdir":
                return [(op["src"], dest, da)]
            return [(op["src"], root, root), (op["dst"], root, root)]
        if kind in FILE_OPS or kind == "mkdir":
            out = [(op["dst"], dest, da)]
            if op["src"]:
                out.append((op["src"],) + src_side_dest)
            return out
        if kind == "rmdir":
            return [(op["src"], root, root)]
        if kind in ("trash", "delete"):
            return [(op["src"], root, root), (op["dst"], root, root)]
        if kind == "remove_copy":
            return [(op["src"], dest or root, da or root)]
        return [(op["src"], root, root)]

    def _check_paths(self, op: sqlite3.Row) -> str | None:
        if self.kind in ("organize", "quarantine", "undo") and op["op"] != "rmdir" and not self.dest:
            return "outside_roots"
        for path, base, anchor in self._roles(op):
            if path is None:
                continue
            if not base or not anchor:
                return "outside_roots"
            bad = platform_fs.path_problem(path, base, anchor) or self._anchor_problem(anchor)
            if bad:
                return bad
        if op["op"] == "rmdir" and op["src"]:
            t = _ncase(op["src"])
            if t == _ncase(self.root) or (self.kind != "undo" and self.dest and t == _ncase(self.dest)):
                return "outside_roots"           # 対象そのものは消さない（取り消しで、Digger が作った整理先は消してよい）
            if self.kind != "undo" and self.dest and platform_fs.path_problem(op["src"], self.dest, self.dest) is None:
                return "outside_roots"           # 整理の空フォルダの片付けで、整理先（対象の中）には入らない
        return None

    # -------------------------------------------------------------- 落ちた後の調べ直し
    def reconcile(self, pre: dict[int, tuple] | None = None) -> dict[str, int]:
        """`doing` のまま残った操作を実物で調べ直し、続きができる状態にする（実行の中だけで呼ぶ）。

        1 件の後始末の失敗で全体を止めない（その操作だけ failed にして残す）。"""
        rows = self.conn.execute("SELECT * FROM ops WHERE execution_id=? AND status='doing' ORDER BY seq",
                                 (self.eid,)).fetchall()
        out = {"done": 0, "redo": 0, "failed": 0}
        for op in rows:
            self._x = {}
            try:
                st, err, dmt = self._reconcile_one(op, (pre or {}).get(int(op["id"])))
            except OSError as exc:
                log.warning("実行 %s：中断した操作 %s を調べ直せません：%s", self.eid, op["seq"], exc)
                st, err, dmt = "failed", "unproven_copy", None
            if st == "planned":
                out["redo"] += 1
                self.conn.execute("UPDATE ops SET status='planned', error=NULL, phase=NULL, tmp_token=NULL, "
                                  "tmp_ident=NULL WHERE id=?", (op["id"],))
            else:
                out["done" if st == "done" else "failed"] += 1
                self._finish(op, st, err, dmt)
        self._flush_dirs()
        self.conn.commit()
        if rows:
            log.info("実行 %s：中断時の操作 %s 件を調べ直しました（完了 %s、やり直し %s、失敗 %s）", self.eid,
                     len(rows), out["done"], out["redo"], out["failed"])
        return out

    def _matches(self, st: os.stat_result | None, size: int | None, mtime_ns: int | None, tol: int = 0) -> bool:
        if st is None or not statmod.S_ISREG(st.st_mode) or platform_fs.is_link_like(st):
            return False
        if size is not None and st.st_size != size:
            return False
        if mtime_ns is not None and abs(st.st_mtime_ns - mtime_ns) > tol:
            return False
        return True

    def _hash_or_none(self, path: str) -> str | None:
        try:
            return fsops.hash_facts(path, self.chunk).sha256
        except OSError:
            return None

    def tmp_of(self, op: sqlite3.Row) -> str | None:
        """この操作の一時ファイル（台帳に乱数があるときだけ。無ければ Digger のものと確かめられない）。"""
        if not op["tmp_token"] or not op["dst"]:
            return None
        return fsops.tmp_name(op["dst"], f"{self.eid}-{op['id']}", op["tmp_token"])

    def _src_is_original(self, st: os.stat_result | None, op: sqlite3.Row) -> bool:
        return self._matches(st, op["size"], op["src_mtime_ns"]) and \
            platform_fs.ident_match(st, op["src_ident"]) is not False

    def _dest_is_ours(self, d: os.stat_result | None, op: sqlite3.Row, s_dir_dev: int | None) -> str | None:
        """整理先が Digger の作ったもの（またはこの操作で改名したもの）だと台帳で示せるか。
        示せれば根拠（"copy" / "rename"）、示せなければ None。"""
        if d is None or not statmod.S_ISREG(d.st_mode) or platform_fs.is_link_like(d):
            return None
        if op["tmp_ident"]:
            m = platform_fs.ident_match(d, op["tmp_ident"], with_dev=True)
            if m:
                return "copy"
            # FAT など改名で識別が変わる FS：一時ファイルが消えていて、大きさと中身が確かめた照合値と同じなら公開済み
            tmp = self.tmp_of(op)
            if tmp and fsops.stat_or_none(tmp) is None and op["sha256"] and d.st_size == op["size"] and \
                    self._hash_or_none(op["dst"]) == op["sha256"]:
                return "copy"
            return None
        if op["op"] == "move" and op["src_ident"] and s_dir_dev is not None and d.st_dev == s_dir_dev and \
                platform_fs.ident_match(d, op["src_ident"]):
            return "rename"          # 同じボリュームの改名：元の実体（識別）がそのまま整理先にある
        return None

    def _src_dir_stat(self, src: str) -> os.stat_result | None:
        """元のフォルダ（のボリューム）を見る。元のフォルダが消されていたら、残っている一番近い上のフォルダ（対象の中）で
        見る（Codex 第 30 回 高3：改名の後に空の元のフォルダが消されても、同じボリュームの改名と分かるように）。"""
        d = os.path.dirname(src)
        root = _ncase(self.root).rstrip(os.sep)
        while d:
            st = fsops.stat_or_none(d)
            if st is not None:
                return st if statmod.S_ISDIR(st.st_mode) else None
            parent = os.path.dirname(d)
            if parent == d or not _ncase(parent).startswith(root):
                return None
            d = parent
        return None

    def assess(self, op: sqlite3.Row) -> tuple[str, str | None, int | None, dict[str, Any]]:
        """中断した操作がどこまで進んだかを、読むだけで調べる（ファイルには触らない）。

        戻り値 (状態, 理由, 整理先の更新時刻, 付記)。状態は
        planned（始まっていない・やり直す）／done（済んでいる）／failed（手を付けない）／
        half（整理先に Digger が作って確かめた写しがあり、元も残っている。続きなら元を消す、取り消しなら写しを消す）。
        付記：tmp（消してよい自分の一時ファイル）、tmp_ident、sha、how（整理先が自分のものと分かった根拠）、link（同じ実体の
        2 つの名前が残っている）。"""
        info: dict[str, Any] = {}
        kind, src, dst = op["op"], op["src"], op["dst"]
        bad = self._check_paths(op)
        if bad:
            return "failed", bad, None, info
        if kind in FILE_OPS:
            if op["phase"] is None and not op["tmp_token"]:
                return self._assess_legacy(op) + (info,)
            tmp = self.tmp_of(op)
            if tmp:
                t = fsops.stat_or_none(tmp)
                if t is not None and statmod.S_ISREG(t.st_mode) and not platform_fs.is_link_like(t) and \
                        platform_fs.ident_match(t, op["tmp_ident"], with_dev=True) is not False:
                    info["tmp"], info["tmp_ident"] = tmp, platform_fs.ident_of(t)
            s, d = fsops.stat_or_none(src), fsops.stat_or_none(dst)
            if info.get("tmp"):
                info["source_present"] = self._src_is_original(s, op)
            sdir = self._src_dir_stat(src) if src else None
            how = self._dest_is_ours(d, op, sdir.st_dev if sdir else None)
            if how:
                info["how"] = how
                info["dst_ident"] = platform_fs.ident_of(d)
                info["sha"] = op["sha256"]
                assert d is not None
                if kind == "copy" or s is None:
                    # 公開した実体の識別は取り消しのために保持する。現在の中身は別に検査して記録する。
                    reason = None
                    if op["size"] is not None and d.st_size != op["size"]:
                        reason = "published_content_changed"
                    elif op["sha256"]:
                        current_sha = self._hash_or_none(dst)
                        if current_sha != op["sha256"]:
                            reason = "published_content_changed" if current_sha else "published_content_unverified"
                    else:
                        reason = "published_content_unverified"
                    # 編集後の日時で上書きすると、取り消しが古い照合値を今の本文に適用してしまう。
                    return "done", reason, d.st_mtime_ns if reason is None else None, info
                if how == "copy" and d.st_size != op["size"]:
                    return "failed", "unproven_copy", None, info
                if platform_fs.ident_match(s, platform_fs.ident_of(d), with_dev=True):
                    info["link"] = True           # ハードリンクで名前を付けた直後：同じ実体の名前が 2 つ
                    return "half", None, d.st_mtime_ns, info
                if how == "copy" and self._src_is_original(s, op):
                    return "half", None, d.st_mtime_ns, info
                return "failed", "unproven_copy", None, info      # 元が写したときと違う：両方を残す
            if d is not None:
                # 整理先にあるのは Digger が作ったと示せないもの（先客）。元が残っていればやり直し（先客は上書きしない）
                if s is not None and self._src_is_original(s, op):
                    return "planned", None, None, info
                if s is None and kind == "move" and sdir is not None and d.st_dev == sdir.st_dev and \
                        (not op["src_ident"] or platform_fs.ident_of(d) is None) and \
                        self._matches(d, op["size"], op["src_mtime_ns"]):
                    # 実体の識別が取れないときは、記録のハッシュでも照合してから確定する。
                    if not op["sha256"] or self._hash_or_none(dst) != op["sha256"]:
                        return "failed", "unverified_in_dest", None, info
                    info["how"] = "rename_weak"
                    info["dst_ident"] = platform_fs.ident_of(d)
                    return "done", None, d.st_mtime_ns, info
                return "failed", ("dest_conflict" if s is not None else "source_missing"), None, info
            if s is None:
                if info.get("tmp"):
                    return "planned", None, None, info
                return ("failed", "lost", None, info) if kind == "move" else ("planned", None, None, info)
            return "planned", None, None, info
        if kind == "mkdir":
            st = fsops.stat_or_none(dst)
            ok = st is not None and statmod.S_ISDIR(st.st_mode) and not platform_fs.is_link_like(st)
            info["dst_ident"] = platform_fs.ident_of(st) if ok else None
            return ("done", None, None, info) if ok else ("planned", None, None, info)
        if kind in ("trash", "delete"):
            if os.path.lexists(fsops.lp(src)):
                return "planned", None, None, info
            # 写しが既に無い：代表が残っていて中身が同じかを確かめて記録する（消えた理由までは分からない）
            if op["sha256"] and self._hash_or_none(dst) == op["sha256"]:
                return "done", None, None, info
            return "failed", "removed_rep_unverified", None, info
        if kind in ("rmdir", "remove_copy"):
            return ("done", None, None, info) if not os.path.lexists(fsops.lp(src)) else \
                ("planned", None, None, info)
        return "failed", "unknown_op", None, info

    def _assess_legacy(self, op: sqlite3.Row) -> tuple[str, str | None, int | None]:
        """版 2 までの台帳に `doing` のまま残った複製・移動（段階も一時ファイルの乱数も無い）。
        Digger が作ったと示す記録が無いので、元と整理先が両方あれば両方を残す。名前だけで一時ファイルを消さない。"""
        s, d = fsops.stat_or_none(op["src"]), fsops.stat_or_none(op["dst"])
        if d is None:
            if op["op"] == "move" and s is None:
                return "failed", "lost", None
            return "planned", None, None
        if not self._matches(d, op["size"], op["src_mtime_ns"], self.tol):
            return "failed", "dest_conflict", None
        if s is None:
            if not op["sha256"]:
                return "failed", "unverified_in_dest", None
            if self._hash_or_none(op["dst"]) != op["sha256"]:
                return "failed", "dest_conflict", None
            return "done", None, d.st_mtime_ns
        return "failed", "unproven_copy", None

    def _reconcile_one(self, op: sqlite3.Row, assessed: tuple | None = None) -> Result:
        # 続きの前に（ロックの中で）調べた結果があれば、それを使う。操作ごとに実物を見るのは 1 回だけ（Codex 第 30 回 高2）
        st, err, dmt, info = assessed if assessed is not None else self.assess(op)
        if info.get("dst_ident"):
            self._x["dst_ident"] = info["dst_ident"]
        if info.get("tmp"):
            # 正式名があっても、一時ファイルの後始末は独立して記録する。
            only_temp = not (info.get("source_present") or info.get("how"))
            if only_temp or not fsops.remove_owned_tmp(info["tmp"], info.get("tmp_ident")):
                self._x.update(tmp_left=True, tmp_ident=info.get("tmp_ident"))
                if st == "planned":
                    return "failed", "temp_cleanup_pending", None
        if st == "done" and op["op"] in FILE_OPS and op["dst"]:
            self._sync_dirs.add(os.path.dirname(op["dst"]))
            if op["src"]:
                self._sync_dirs.add(os.path.dirname(op["src"]))
            self._x["phase"] = "done"
        if st != "half":
            return st, err, dmt
        # 整理先が Digger の作った写しと分かり、元も残っている（移動の途中）。消す直前に両方をもう一度確かめる
        src, dst = op["src"], op["dst"]
        if not platform_fs.fsync_dir(os.path.dirname(dst)) or not platform_fs.barrier(os.path.dirname(dst)):
            self.dir_sync_failed += 1
            return "failed", "dest_not_synced", dmt       # 写しが媒体に届いたと確かめられないので元を消さない（第 30 回 高6）
        dcur = fsops.stat_or_none(dst)
        if info.get("link"):
            scur = fsops.stat_or_none(src)
            if dcur is None or scur is None or \
                    not platform_fs.ident_match(scur, platform_fs.ident_of(dcur), with_dev=True):
                return "failed", "unproven_copy", None
            os.unlink(fsops.lp(src))                    # 同じ実体のもう 1 つの名前を外すだけ（中身は整理先の名前に残る）
            self._sync_dirs.add(os.path.dirname(src))
            self._x["phase"] = "source_removed"
            return "done", None, dmt
        try:
            sf = fsops.hash_facts(src, self.chunk)
        except OSError:
            return "failed", "unproven_copy", None
        if not op["sha256"] or sf.sha256 != op["sha256"] or not self._src_is_original(fsops.stat_or_none(src), op):
            return "failed", "unproven_copy", None
        if dcur is None or dcur.st_size != op["size"] or self._hash_or_none(dst) != op["sha256"]:
            return "failed", "unproven_copy", None
        try:
            if not fsops.remove_if_same(src, sf):
                return "failed", "unproven_copy", None
        except OSError as exc:
            log.warning("実行 %s：続きの実行で元を消せません：%s（%s）", self.eid, src, exc)
            return "failed", "unproven_copy", None
        self._sync_dirs.add(os.path.dirname(src))
        self._x["phase"] = "source_removed"
        return "done", None, dmt

    # -------------------------------------------------------------- 1 件ずつ
    def _do(self, op: sqlite3.Row) -> Result:
        self._x = {}
        bad = self._check_paths(op)
        if bad:
            return "failed", bad, None
        kind = op["op"]
        try:
            if kind == "mkdir":
                return self._mkdir(op)
            if kind in FILE_OPS:
                return self._transfer(op)
            if kind == "rmdir":
                return self._rmdir(op)
            if kind == "remove_copy":
                return self._remove_copy(op)
            if kind in ("trash", "delete"):
                return self._dispose(op)
            return "failed", "unknown_op", None
        except JobCancelled:
            raise
        except fsops.NoReplaceUnsupported:
            return "failed", "no_safe_rename", None
        except fsops.ChangedWhileReading:
            return "skipped", ("changed_after_copy" if kind == "remove_copy" else "changed_since_scan"), None
        except OSError as exc:
            log.warning("実行 %s 操作 %s（%s）に失敗：%s（%s）", self.eid, op["seq"], kind, op["src"] or op["dst"], exc)
            return "failed", platform_fs.reason_from_oserror(exc).replace("not_found_during_scan", "source_missing"), None

    def _sync_now(self, d: str) -> None:
        if not platform_fs.fsync_dir(d):
            self.dir_sync_failed += 1

    def _flush_dirs(self) -> None:
        """まとまりで改名・作成・削除したフォルダを媒体へ書き出す（結果を確定する前に）。"""
        dirs = {d for d in self._sync_dirs if os.path.isdir(fsops.lp(d))}
        for d in sorted(dirs):
            self._sync_now(d)
        self._barrier(dirs)
        self._sync_dirs.clear()

    def _mkdir(self, op: sqlite3.Row) -> Result:
        p = fsops.lp(op["dst"])
        st = fsops.stat_or_none(op["dst"])
        if st is not None:
            if statmod.S_ISDIR(st.st_mode) and not platform_fs.is_link_like(st):
                return "skipped", "existed", None
            return "failed", ("link" if platform_fs.is_link_like(st) else "not_a_dir"), None
        if not os.path.isdir(os.path.dirname(p)):
            return "failed", "dest_dir_missing", None
        os.mkdir(p)
        # 作ったフォルダの名前を親に書き出す（中へ写したファイルより先に消えないように）
        self._sync_now(os.path.dirname(op["dst"]))
        self._x["dst_ident"] = platform_fs.ident_of(fsops.stat_or_none(op["dst"]))
        if op["dst"] and _ncase(op["dst"]) == _ncase(self.dest_anchor or ""):
            self._anchor_problem(op["dst"])      # 整理先そのものを作った：この実体を以後の基準にする
        return "done", None, None

    def _rmdir(self, op: sqlite3.Row) -> Result:
        p = fsops.lp(op["src"])
        st = fsops.stat_or_none(op["src"])
        if st is None:
            return "skipped", "missing", None
        if platform_fs.is_link_like(st):
            return "skipped", "link", None            # シンボリックリンク・ジャンクションは消さない（たどりもしない）
        if not statmod.S_ISDIR(st.st_mode):
            return "skipped", "not_a_dir", None
        if op["src_ident"] and platform_fs.ident_match(st, op["src_ident"]) is False:
            return "skipped", "replaced_dir", None    # Digger が作ったフォルダと別のものになっている
        try:
            os.rmdir(p)
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST) or getattr(exc, "winerror", None) == 145:
                return "skipped", "not_empty", None
            raise
        self._sync_dirs.add(os.path.dirname(op["src"]))
        return "done", None, None

    def _src_check(self, op: sqlite3.Row) -> tuple[tuple[str, str] | None, os.stat_result | None]:
        st = fsops.stat_or_none(op["src"])
        if st is None:
            return ("skipped", "source_missing"), None
        if platform_fs.is_link_like(st):
            return ("skipped", "link"), st
        if not statmod.S_ISREG(st.st_mode):
            return ("skipped", "not_a_file"), st
        if (op["size"] is not None and st.st_size != op["size"]) or \
                (op["src_mtime_ns"] is not None and st.st_mtime_ns != op["src_mtime_ns"]):
            return ("skipped", "changed_since_scan"), st
        if platform_fs.ident_match(st, op["src_ident"]) is False:
            return ("skipped", "changed_since_scan"), st      # 同じ名前・大きさ・日時の別のファイルに差し替わった
        return None, st

    def _dst_dir_ok(self, dst: str) -> bool:
        st = fsops.stat_or_none(os.path.dirname(dst))
        return st is not None and statmod.S_ISDIR(st.st_mode) and not platform_fs.is_link_like(st)

    def _transfer(self, op: sqlite3.Row) -> Result:
        src, dst = op["src"], op["dst"]
        bad, sst = self._src_check(op)
        if bad:
            return bad[0], bad[1], None
        assert sst is not None
        if os.path.lexists(fsops.lp(dst)):
            return "skipped", "dest_exists", None
        if not self._dst_dir_ok(dst):
            return "failed", "dest_dir_missing", None
        if op["op"] == "move":
            want = fsops.facts_of(sst)          # 改名した後に、確かめた実体が来たかを見る（第 28 回 中1）
            if self.verify_hash or op["sha256"]:
                # 「中身まで確かめる」：動かす直前に元を（書き込みを止めたハンドルで）読み、台帳の照合値と比べる。
                # 台帳に照合値があるものは、既定（verify=size）でも比べる。事前確認の後に、大きさも更新日時も同じまま
                # 中身だけが変わったものを動かさない（Codex 第 27 回 高7）
                try:
                    f = fsops.hash_facts(src, self.chunk)
                except fsops.ChangedWhileReading:
                    return "skipped", "changed_since_scan", None
                except OSError:
                    return "skipped", "source_unreadable", None
                if (op["sha256"] and f.sha256 != op["sha256"]) or not fsops.same_facts(fsops.stat_or_none(src), f) \
                        or not fsops.same_facts(sst, f):
                    return "skipped", "changed_since_scan", None
                self._x["sha256"] = f.sha256
                want = f
            try:
                fsops.rename_noreplace(src, dst)
            except FileExistsError:
                return "skipped", "dest_exists", None
            except fsops.DestNotSynced:
                self.dir_sync_failed += 1
                d = fsops.stat_or_none(dst)
                if d is None or not fsops.same_facts(d, want):
                    return "failed", "kept_both", None
                self._x["dst_ident"] = platform_fs.ident_of(d)
                return "failed", "dest_not_synced", d.st_mtime_ns
            except fsops.NoReplaceUnsupported:
                return "failed", "no_safe_rename", None
            except OSError as exc:
                if not fsops.is_exdev(exc):
                    raise
            else:
                fsops.checkpoint("renamed")
                self._sync_dirs.update({os.path.dirname(dst), os.path.dirname(src)})
                d = os.lstat(fsops.lp(dst))
                if not fsops.same_facts(d, want):
                    # 確かめてから改名するまでのあいだに、元のパスが別の実体に差し替わった（改名はパスで行うので、
                    # 確かめたものと別のものが動いた）。上書きしない改名で元の場所へ戻し、動かさなかったことにする。
                    # 戻せなければ、整理先に置いたまま記録する（識別を残すので、取り消しで戻せる）
                    try:
                        fsops.rename_noreplace(dst, src)
                    except OSError as exc:
                        log.warning("確かめた後に差し替わったファイルを元の場所へ戻せません：%s（%s）", src, exc)
                    else:
                        return "skipped", "changed_since_scan", None
                self._x.update(phase="done", dst_ident=platform_fs.ident_of(d))
                return "done", None, d.st_mtime_ns
            return self._copy_then(op, sst, delete_src=True)
        return self._copy_then(op, sst, delete_src=False)

    def _copy_then(self, op: sqlite3.Row, sst: os.stat_result, delete_src: bool) -> Result:
        """一時ファイルへ写して確かめるところまで（「staged」）。名前を付けて元を消すのは、まとまりの終わりに
        `_publish_staged` がまとめて行う（媒体への書き出しの区切りを、1 件ごとではなくまとまりごとにするため）。"""
        src, dst = op["src"], op["dst"]
        token = op["tmp_token"]
        if not token:
            return "failed", "unknown_op", None
        tmp = fsops.tmp_name(dst, f"{self.eid}-{op['id']}", token)
        try:
            res = fsops.copy_to_tmp(src, tmp, self.chunk, self.progress.check, expect_sha=op["sha256"] or None)
        except fsops.ContentMismatch:
            return "skipped", "changed_since_scan", None     # 大きさも日時も同じなのに、確かめた時と中身が違う
        except FileExistsError:
            return "failed", "dest_conflict", None       # 乱数の名前に先客：自分のものではないので触らない
        except fsops.ChangedWhileReading:
            return "skipped", "changed_during_copy", None

        def drop_tmp(status: str, code: str) -> Result:
            fsops.remove_owned_tmp(tmp, res.tmp.ident)     # 今作った一時ファイルだけを消す（元には触らない）
            return status, code, None

        if not fsops.same_facts(sst, res.src):
            return drop_tmp("skipped", "changed_during_copy")   # 確かめた元と、写すのに開いた元が別の実体・状態
        if op["size"] is not None and res.tmp.size != op["size"]:
            return drop_tmp("failed", "verify_size")
        if op["sha256"] and res.src.sha256 != op["sha256"]:
            return drop_tmp("skipped", "changed_since_scan")     # 大きさも日時も同じなのに、走査の時と中身が違う
        # 一時ファイルを開き直して読み、写したときの照合値と同じかを確かめる（書いた中身の確認）
        try:
            vf = fsops.hash_facts(tmp, self.chunk)
        except OSError:
            return drop_tmp("failed", "verify_hash")
        if vf.sha256 != res.src.sha256 or (res.tmp.ident and vf.ident != res.tmp.ident):
            return drop_tmp("failed", "verify_hash")
        assert res.src.sha256 is not None
        self._staged.append(_Staged(op, res, tmp, op["sha256"] or res.src.sha256, delete_src))
        return "staged", None, None

    def _barrier(self, dirs: set[str]) -> None:
        """ディスクごとに 1 回、書き込みキャッシュを書き出す（macOS。Windows・Linux は fsync で済んでいる）。"""
        seen: set[int] = set()
        for d in sorted(dirs):
            st = fsops.stat_or_none(d)
            if st is None or st.st_dev in seen:
                continue
            seen.add(st.st_dev)
            if not platform_fs.barrier(d):
                self.dir_sync_failed += 1

    def _publish_staged(self) -> list[tuple[sqlite3.Row, Result, dict[str, Any]]]:
        """まとまりで写して確かめた一時ファイルを公開し、移動なら元を消す。順序（停電で元と先の両方を失わない）：
        1. 一時ファイルの中身を媒体へ（ファイルごとの fsync は済み。macOS はディスクのキャッシュの区切り）
        2. 「複製を確かめた」（一時ファイルの識別と照合値）を台帳に確定（copied_verified）
        3. 上書きしない改名で名前を付け、整理先が一時ファイルと同じ実体かを確かめる（published）
        4. 整理先のフォルダを fsync し、区切り（macOS）
        5. 元を消す直前に、元が写したときのまま・整理先が公開したときのままかを確かめて元を消す（source_removed）"""
        staged, self._staged = self._staged, []
        if not staged:
            return []
        self._barrier({os.path.dirname(x.tmp) for x in staged})
        self._flush_dirs()          # 先に済んだ操作の結果も一緒に確定するので、その改名・削除を先に書き出す
        self.conn.executemany("UPDATE ops SET phase='copied_verified', tmp_ident=?, sha256=COALESCE(sha256, ?) "
                              "WHERE id=?", [(x.res.tmp.ident, x.sha, x.op["id"]) for x in staged])
        self.conn.commit()
        fsops.checkpoint("copied_verified")
        out: list[tuple[sqlite3.Row, Result, dict[str, Any]]] = []
        published: list[tuple[_Staged, fsops.Facts]] = []
        for x in staged:
            r, pub = self._publish_one(x)
            if r[0] != "done" or pub is None:
                out.append((x.op, r, {"sha256": x.sha, "dst_ident": pub.ident if pub else None}))
            else:
                published.append((x, pub))
        dirs = {os.path.dirname(x.op["dst"]) for x, _ in published}
        unsynced: set[str] = set()
        for d in sorted(dirs):
            if not platform_fs.fsync_dir(d):
                self.dir_sync_failed += 1
                unsynced.add(d)
        before = self.dir_sync_failed
        self._barrier(dirs)
        if self.dir_sync_failed != before:
            unsynced |= dirs                   # 区切り（ディスクのキャッシュの書き出し）に失敗：どれも確かでない
        fsops.checkpoint("dir_synced")
        for x, pub in published:
            self._x = {"sha256": x.sha, "phase": "published", "dst_ident": pub.ident}
            if x.delete_src and os.path.dirname(x.op["dst"]) in unsynced:
                # 写しの名前が媒体に届いたと確かめられない。元を消さず、元と写しを両方残して保留にする（Codex 第 30 回
                # 高6：停電などで写しの名前だけを失い、元の削除だけが残ると、唯一の資料を失う）。取り消しでは写しを片付ける
                log.warning("実行 %s：整理先のフォルダを媒体へ書き出せないため、元を消さずに残します：%s", self.eid,
                            x.op["src"])
                r = ("failed", "dest_not_synced", pub.mtime_ns)
            elif x.delete_src:
                try:
                    r = self._remove_source(x, pub)
                except OSError as exc:
                    log.warning("実行 %s：複製後に元を消せません：%s（%s）", self.eid, x.op["src"], exc)
                    r = self._unpublish(x.op, pub, platform_fs.reason_from_oserror(exc), "failed")
            else:
                r = ("done", None, pub.mtime_ns)
            out.append((x.op, r, dict(self._x)))
        return out

    def _publish_one(self, x: "_Staged") -> tuple[Result, fsops.Facts | None]:
        dst = x.op["dst"]
        try:
            fsops.rename_noreplace(x.tmp, dst)
        except FileExistsError:
            fsops.remove_owned_tmp(x.tmp, x.res.tmp.ident)
            return ("skipped", "dest_exists", None), None
        except fsops.DestNotSynced:
            self.dir_sync_failed += 1
            d = fsops.stat_or_none(dst)
            if d is None or not fsops.same_facts(d, x.res.tmp):
                return ("failed", "temp_cleanup_pending", None), None
            return ("failed", "dest_not_synced", d.st_mtime_ns), fsops.facts_of(d, x.sha)
        except fsops.NoReplaceUnsupported:
            fsops.remove_owned_tmp(x.tmp, x.res.tmp.ident)
            return ("failed", "no_safe_rename", None), None
        except OSError as exc:
            fsops.remove_owned_tmp(x.tmp, x.res.tmp.ident)
            return ("failed", platform_fs.reason_from_oserror(exc), None), None
        fsops.checkpoint("published")
        d = fsops.stat_or_none(dst)
        if d is None or not (fsops.same_facts(d, x.res.tmp) or
                             (platform_fs.ident_match(d, x.res.tmp.ident, with_dev=True) is not True and
                              d.st_size == x.res.tmp.size and self._hash_or_none(dst) == x.sha)):
            # 名前を付けた直後に別のものに変わった：何も消さず、両方を残す
            return ("failed", "kept_both", None), None
        return ("done", None, d.st_mtime_ns), fsops.facts_of(d, x.sha)

    def _remove_source(self, x: "_Staged", published: fsops.Facts) -> Result:
        src, dst = x.op["src"], x.op["dst"]
        # 消す直前：元が写したときと同じ実体・大きさ・日時か、整理先が公開したときのままか
        if not fsops.same_facts(fsops.stat_or_none(src), x.res.src):
            return self._unpublish(x.op, published, "changed_during_copy", "skipped")
        if not fsops.same_facts(fsops.stat_or_none(dst), published):
            return "failed", "kept_both", None
        fsops.checkpoint("src_removing")
        fsops.remove_file(src)
        fsops.checkpoint("source_removed")
        self._sync_dirs.add(os.path.dirname(src))
        self._x["phase"] = "source_removed"
        return "done", None, published.mtime_ns

    def _unpublish(self, op: sqlite3.Row, published: fsops.Facts, code: str, status: str) -> Result:
        """元を消さずに終える移動で、公開した整理先の写しを片付ける。
        元が今もファイルとして残り、整理先が公開したときのまま（自分の写し）のときだけ消す。どちらかが確かめられなければ
        両方を残して kept_both。"""
        s = fsops.stat_or_none(op["src"])
        if s is None or not statmod.S_ISREG(s.st_mode) or platform_fs.is_link_like(s):
            return "failed", "kept_both", None
        try:
            if not fsops.remove_if_same(op["dst"], published):
                return "failed", "kept_both", None
        except OSError:
            return "failed", "kept_both", None
        self._sync_dirs.add(os.path.dirname(op["dst"]))
        self._x["phase"] = "rolled_back"
        return status, code, None

    def _remove_copy(self, op: sqlite3.Row) -> Result:
        """Digger が作った複製（src）を消す。dst に元のパスがあれば、元が残っていて中身が同じときだけ消す。
        写しは台帳の識別（作ったときの実体）と照合値で確かめ、消す直前に、読んだハンドルの状態と今の状態を比べる。"""
        st = fsops.stat_or_none(op["src"])
        if st is None:
            return "skipped", "missing", None
        if not self._matches(st, op["size"], op["src_mtime_ns"]):
            return "skipped", "changed_after_copy", None
        if platform_fs.ident_match(st, op["src_ident"]) is False:
            return "skipped", "changed_after_copy", None
        cf: fsops.Facts | None = None
        of: fsops.Facts | None = None
        if op["sha256"] or op["dst"] or not op["src_ident"]:
            cf = fsops.hash_facts(op["src"], self.chunk)
            if (op["sha256"] and cf.sha256 != op["sha256"]) or not fsops.same_facts(st, cf):
                return "skipped", "changed_after_copy", None
        if op["dst"]:
            o = fsops.stat_or_none(op["dst"])
            if o is None or not statmod.S_ISREG(o.st_mode) or platform_fs.is_link_like(o):
                return "skipped", "original_missing", None    # 複製が唯一の写しになっている。消さない
            if platform_fs.ident_match(o, platform_fs.ident_of(st), with_dev=True):
                # 元と写しが同じ実体。別のフォルダ（または別の名前）の 2 つ目の名前と確かめられるときだけ、写しの名前を外す
                # （ハードリンクで名前を付けた直後に止まった移動の取り消し）。同じ名前の別の書き方なら消すと元が無くなる
                if not _distinct_entries(op["src"], op["dst"], st):
                    return "skipped", "same_file", None
                os.unlink(fsops.lp(op["src"]))
                self._sync_dirs.add(os.path.dirname(op["src"]))
                return "done", None, None
            try:
                of = fsops.hash_facts(op["dst"], self.chunk)
            except fsops.ChangedWhileReading:
                return "skipped", "original_changed", None
            assert cf is not None
            if of.sha256 != cf.sha256:
                return "skipped", "original_changed", None
            if not fsops.same_facts(fsops.stat_or_none(op["dst"]), of):
                return "skipped", "original_changed", None
        f = cf or fsops.facts_of(st)
        if op["src"] in self.mapping_backups and not mapping.backup_matches(self.mapping_backups[op["src"]]):
            return "skipped", "mapping_backup_changed", None
        if not fsops.remove_if_same(op["src"], f):
            return "skipped", "changed_after_copy", None     # 読んでいるあいだ・読んだ後に変わった
        self._sync_dirs.add(os.path.dirname(op["src"]))
        return "done", None, None

    def _dispose(self, op: sqlite3.Row) -> Result:
        """重複の写しをごみ箱へ（trash）／完全削除（delete）。代表が残っていて内容が同じことを確かめてから。
        代表も写しも、1 件ごとに読み直す（代表の照合値を使い回さない）。"""
        bad, sst = self._src_check(op)
        if bad:
            return bad[0], bad[1], None
        assert sst is not None
        rep = op["dst"]
        rs = fsops.stat_or_none(rep)
        if rs is None or not statmod.S_ISREG(rs.st_mode) or platform_fs.is_link_like(rs):
            return "skipped", "rep_missing", None
        if platform_fs.ident_match(rs, platform_fs.ident_of(sst), with_dev=True):
            return "skipped", "same_file", None       # 代表と写しが同じ実体（別名で同じものを指す）
        if rs.st_size != op["size"] or not op["sha256"]:
            return "skipped", "rep_mismatch", None
        if op["op"] == "trash":
            ok, _why = fsops.trash_support(op["src"])
            if not ok:
                return "skipped", "trash_unavailable", None
        try:
            rf = fsops.hash_facts(rep, self.chunk)
        except fsops.ChangedWhileReading:
            return "skipped", "rep_mismatch", None
        if rf.sha256 != op["sha256"]:
            return "skipped", "rep_mismatch", None
        cf = fsops.hash_facts(op["src"], self.chunk)
        if cf.sha256 != op["sha256"]:
            return "skipped", "hash_mismatch", None
        if not fsops.same_facts(sst, cf):
            return "skipped", "changed_since_scan", None
        # 消す直前：代表が読んだときのまま残っていて、写しも読んだときと同じ実体・状態か
        if not fsops.same_facts(fsops.stat_or_none(rep), rf):
            return "skipped", "rep_mismatch", None
        if not fsops.same_facts(fsops.stat_or_none(op["src"]), cf):
            return "skipped", "changed_since_scan", None
        if op["op"] == "trash":
            self.trash_fn(fsops.lp(op["src"]))
            if os.path.lexists(fsops.lp(op["src"])):
                return "failed", "trash_failed", None
        else:
            fsops.remove_file(op["src"])
            self._sync_dirs.add(os.path.dirname(op["src"]))
        return "done", None, None

    def _finish(self, op: sqlite3.Row, status: str, err: str | None, dmt: int | None,
                x: dict[str, Any] | None = None) -> None:
        if self.kind == "undo" and err == "dest_exists":
            err = "source_occupied"      # 取り消しで戻す先（元の場所）に別のものがある
        x = self._x if x is None else x
        phase = x.get("phase") if status == "done" or x.get("phase") == "rolled_back" else None
        if status == "done" and phase is None:
            phase = "done"
        if x.get("tmp_left"):
            phase = "tmp_left"
        self.conn.execute("UPDATE ops SET status=?, error=?, dst_mtime_ns=COALESCE(?, dst_mtime_ns), done_at=?, "
                          "phase=COALESCE(?, phase), dst_ident=COALESCE(?, dst_ident), sha256=COALESCE(sha256, ?), "
                          "tmp_ident=COALESCE(?, tmp_ident) WHERE id=?",
                          (status, err, dmt, utc_now(), phase, x.get("dst_ident"), x.get("sha256"), x.get("tmp_ident"),
                           op["id"]))

    # -------------------------------------------------------------- 全体
    def _queue(self, batch: list[sqlite3.Row]) -> None:
        """まとまりを doing（段階 queued）にし、一時ファイルの乱数と元の識別を確定する。"""
        rows = []
        for op in batch:
            ident = op["src_ident"]
            if ident is None and op["src"] and op["op"] in FILE_OPS + ("trash", "delete", "remove_copy"):
                ident = platform_fs.ident_of(fsops.stat_or_none(op["src"]))
            token = fsops.new_token() if op["op"] in FILE_OPS else None
            rows.append((token, ident, op["id"]))
        self.conn.executemany("UPDATE ops SET status='doing', phase='queued', tmp_token=?, tmp_ident=NULL, "
                              "src_ident=? WHERE id=?", rows)
        self.conn.commit()

    def _end_staged(self) -> None:
        for op, (st, err, dmt), x in self._publish_staged():
            fsops.checkpoint("op_done")
            self._finish(op, st, err, dmt, x)
            if st == "failed":
                self.progress.add_failed()

    def run(self, pre: dict[int, tuple] | None = None) -> dict[str, Any]:
        c = self.conn
        total = c.execute("SELECT COUNT(*) FROM ops WHERE execution_id=?", (self.eid,)).fetchone()[0]
        label = {"organize": "整理の実行", "quarantine": "隔離", "trash_dups": "重複の写しの削除",
                 "undo": "取り消し"}.get(self.kind, "実行")
        self.progress.update(phase="execute", label=label, total=total, done=0, current="")
        for a in {self.root, self.dest_anchor} - {""}:
            self._anchor_problem(a)
        rec = self.reconcile(pre)
        done_n = c.execute("SELECT COUNT(*) FROM ops WHERE execution_id=? AND status NOT IN ('planned','doing')",
                           (self.eid,)).fetchone()[0]
        self.progress.update(done=done_n)
        while True:
            ids_rows = c.execute("SELECT id FROM ops WHERE execution_id=? AND status='planned' ORDER BY seq LIMIT ?",
                                 (self.eid, self.batch_n)).fetchall()
            if not ids_rows:
                break
            ids = [r[0] for r in ids_rows]
            self._queue(c.execute(f"SELECT * FROM ops WHERE id IN ({','.join('?' * len(ids))}) ORDER BY seq",
                                  ids).fetchall())
            batch = c.execute(f"SELECT * FROM ops WHERE id IN ({','.join('?' * len(ids))}) ORDER BY seq",
                              ids).fetchall()
            fsops.checkpoint("batch_queued")
            t0 = time.monotonic()
            for k, op in enumerate(batch):
                try:
                    st, err, dmt = self._do(op)
                except JobCancelled:
                    # 止めるときも、写し終えたものは公開して結果を確定する（書きかけは続きの実行で片付ける）
                    self._end_staged()
                    self._flush_dirs()
                    c.commit()
                    raise
                done_n += 1
                if st == "staged":
                    continue
                fsops.checkpoint("op_done")
                self._finish(op, st, err, dmt)
                if st == "failed":
                    self.progress.add_failed()
                if time.monotonic() - t0 >= self.batch_t and k < len(batch) - 1:
                    # 時間で区切る：残りは planned に戻して確定（まだ手を付けていない）
                    rest = ids[k + 1:]
                    c.execute(f"UPDATE ops SET status='planned', phase=NULL, tmp_token=NULL WHERE id IN "
                              f"({','.join('?' * len(rest))})", rest)
                    break
            self._end_staged()
            self._flush_dirs()
            c.commit()
            fsops.checkpoint("batch_committed")
            self.progress.update(done=done_n, current=str(batch[-1]["src"] or batch[-1]["dst"] or ""))
            self.progress.check()
        out: dict[str, Any] = {"reconciled": rec}
        if self.dir_sync_failed:
            out["dir_sync_failed"] = self.dir_sync_failed
            log.warning("実行 %s：フォルダの書き出し（同期）ができなかった回数 %s（この場所では停電への備えが弱くなります）",
                        self.eid, self.dir_sync_failed)
        return out


def summarize(conn: sqlite3.Connection, eid: int) -> dict[str, Any]:
    rows = conn.execute("SELECT op, status, COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM ops WHERE execution_id=? "
                        "GROUP BY op, status", (eid,)).fetchall()
    by: dict[str, dict[str, int]] = {}
    for r in rows:
        by.setdefault(r["op"], {})[r["status"]] = r["n"]
    st = {s: sum(v.get(s, 0) for v in by.values()) for s in ("planned", "doing", "done", "failed", "skipped", "undone")}
    reasons = {r["error"]: r["n"] for r in conn.execute(
        "SELECT error, COUNT(*) AS n FROM ops WHERE execution_id=? AND error IS NOT NULL GROUP BY error", (eid,))}
    moved_bytes = conn.execute("SELECT COALESCE(SUM(size),0) FROM ops WHERE execution_id=? AND status='done' "
                               "AND op IN ('copy','move','trash','delete')", (eid,)).fetchone()[0]
    k = count_kinds(conn, eid)
    return {"by_op": by, "by_status": st, "reasons": reasons, "bytes_done": moved_bytes,
            "files_done": k["files"]["done"], "dirs_done": k["dirs"]["done"], "extras_done": k["extras"]["done"],
            "by_kind": k, "total": sum(st.values())}


_FILE_OPS = ("copy", "move", "trash", "delete", "remove_copy")


def interrupted_check(conn: sqlite3.Connection, eid: int, root: str) -> dict[str, int]:
    """落ちた実行の「途中」（doing）の利用者のファイルの操作が、実物ではどこまで進んでいるかを、読むだけで数える（L3）。

    台帳は何件かまとめて確定するので、落ちた直後は実際に整理先へ動いたものも doing のまま残る。続きの実行の
    初めに行う調べ直し（assess）と同じ判定で数え、台帳もファイルも変えない。
    done：済んでいる（続きで「完了」になる）／half：整理先に確かめた写しがあり元も残る（続きで元を消す）／
    not_done：まだ／failed：続きで両方を残すなど手を付けないもの。"""
    out = {"doing": 0, "done": 0, "half": 0, "not_done": 0, "failed": 0}
    ex = get_execution(conn, eid)
    rows = conn.execute("SELECT * FROM ops WHERE execution_id=? AND status='doing' AND file_id IS NOT NULL "
                        f"AND op IN ({','.join('?' * len(_FILE_OPS))}) ORDER BY seq", (eid, *_FILE_OPS)).fetchall()
    if not rows:
        return out
    r = Runner(conn, ex, root, None, read_only=True)
    for op in rows:
        out["doing"] += 1
        try:
            st = r.assess(op)[0]
        except OSError:
            st = "failed"
        out[{"done": "done", "half": "half", "planned": "not_done"}.get(st, "failed")] += 1
    return out


def count_kinds(conn: sqlite3.Connection, eid: int) -> dict[str, dict[str, int]]:
    """操作を、利用者のファイル（files）・フォルダ（dirs）・Digger が付随して作ったもの（extras：対応表のファイル、
    書きかけの一時ファイル）に分けて、結果ごとに数える（S5）。利用者のファイルの操作は file_id を持つ。
    files.done は「完了」と、後で取り消した（undone）ものを合わせた数。"""
    out = {k: {s: 0 for s in ("planned", "doing", "done", "failed", "skipped")} for k in ("files", "dirs", "extras")}
    for op, has_file, status, n in conn.execute(
            "SELECT op, file_id IS NOT NULL, status, COUNT(*) FROM ops WHERE execution_id=? GROUP BY 1, 2, 3", (eid,)):
        if op in ("mkdir", "rmdir"):
            kind = "dirs"
        elif op in _FILE_OPS and has_file:
            kind = "files"
        else:
            kind = "extras"
        key = "done" if status == "undone" else status
        if key in out[kind]:
            out[kind][key] += int(n)
    return out


def finish_execution(conn: sqlite3.Connection, eid: int, status: str, extra: dict | None = None) -> dict[str, Any]:
    s = summarize(conn, eid)
    ex = get_execution(conn, eid)
    prev = loads(ex["summary_json"], {}) or {}
    prev.update(s)
    if extra:
        prev.update(extra)
    conn.execute("UPDATE executions SET status=?, finished_at=?, summary_json=? WHERE id=?",
                 (status, utc_now() if status in ("done", "undone") else ex["finished_at"], dumps(prev), eid))
    conn.commit()
    return prev
