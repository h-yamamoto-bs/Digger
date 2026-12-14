"""事前確認（設計 7.2）と操作ログの作成。ディスクは読むだけ（stat）。書くのは台帳だけ。

承認済みの整理案から、実行（`executions` status = planned）と全操作（`ops`）を作る。問題のあるファイルは
`skipped` と理由を付けて操作ログに残す（対応表に出る）。画面はこの結果と `mapping_preview` を見せ、
利用者が実行を押したら `job_start(execute, {execution_id, execution_token})` で動かす。
"""
from __future__ import annotations

import os
import posixpath
import sqlite3
import stat as statmod
import unicodedata
from typing import Any

from .. import defaults, paths, platform_fs
from ..errors import ApiError
from ..ledger import loads
from ..plan.facets import leave_code
from ..plan.names import RESERVED_DEST_NAMES
from .runner import insert_execution

DUP_DIR = RESERVED_DEST_NAMES[0]          # 整理先/_重複の写し
INSIDE_DEST_NAME = "_Digger整理"          # 設計 7.1：対象の中に置くならここだけ
QUARANTINE_NAME = "_Digger隔離"           # 設計 7.5

MODES = ("copy", "move", "zip")
RENAMED_LIMIT = 500                       # 事前確認で返す「名前を変えて置くファイル」の一覧の上限（件数は全部）
OPTION_CHOICES = {"dup_policy": ("collect", "keep_all"), "empty_dirs": ("keep", "remove"),
                  "verify": ("size", "sha256")}
OPTION_DEFAULTS = {"dup_policy": "collect", "empty_dirs": "keep", "verify": "size"}


def norm(p: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(p)))


def abs_in(base: str, rel: str) -> str:
    parts = [x for x in rel.split("/") if x not in ("", ".")]
    if ".." in parts:
        raise ApiError("outside_root", "対象フォルダの外を指すパスがあります")
    p = os.path.join(base, *parts) if parts else base
    if not platform_fs.is_inside(base, p):
        raise ApiError("outside_root", "対象フォルダの外を指すパスがあります（リンクを経由しています）")
    return p


def default_dest(root: str) -> str:
    r = os.path.abspath(root).rstrip("\\/")
    return os.path.join(os.path.dirname(r), os.path.basename(r) + "_Digger整理")


def default_zip(root: str) -> str:
    """既存のファイルは残す。ここでの空き名は候補で、公開するときにも上書きを禁じる。"""
    base = default_dest(root)
    for i in range(1, 1001):
        path = (base if i == 1 else f"{base} ({i})") + ".zip"
        if not os.path.lexists(platform_fs.long_path(path)):
            return path
    return base + ".zip"


def size_text(n: int) -> str:
    """1.2 GB のような、人が読む大きさ。"""
    x = float(n)
    for unit in ("バイト", "KB", "MB", "GB", "TB"):
        if x < 1024 or unit == "TB":
            return f"{int(x):,} {unit}" if unit == "バイト" else f"{x:.1f} {unit}"
        x /= 1024
    return f"{n:,} バイト"


def check_root(root: str) -> None:
    risks = platform_fs.root_risks(root, str(paths.digger_home()))
    if risks:
        raise ApiError("execution_blocked", "この対象フォルダでは実行できません（" + "、".join(r["message"] for r in risks)
                       + "）。もっと下のフォルダを対象にした調査で実行してください")
    if not os.path.isdir(root):
        raise ApiError("root_missing", f"対象フォルダが見つかりません：{root}")


def validate_dest(root: str, dest_root: str | None) -> str:
    """整理先の検証（設計 7.1・7.2）。だめなら ApiError。"""
    if not dest_root:
        dest_root = default_dest(root)
    if not os.path.isabs(os.path.expanduser(dest_root)):
        raise ApiError("bad_params", "整理先は絶対パスで指定してください")
    dest = os.path.abspath(os.path.expanduser(dest_root))
    home = str(paths.digger_home())
    if platform_fs.is_inside(root, dest):
        if norm(dest) != norm(os.path.join(root, INSIDE_DEST_NAME)):
            raise ApiError("dest_inside_root", f"整理先を対象フォルダの中にする場合は「{INSIDE_DEST_NAME}」だけにできます"
                                               f"（{os.path.join(root, INSIDE_DEST_NAME)}）")
    elif platform_fs.is_inside(dest, root):
        raise ApiError("dest_contains_root", "整理先に、対象フォルダ自身かその上のフォルダは指定できません")
    if platform_fs.is_inside(home, dest) or platform_fs.is_inside(dest, home):
        raise ApiError("dest_unsafe", "整理先を Digger の保存場所と重ねることはできません")
    risks = [r for r in platform_fs.root_risks(dest, home) if r["code"] != "digger_home"]
    if risks:
        raise ApiError("dest_unsafe", "この整理先には実行できません（" +
                       "、".join(r["message"].replace("対象", "整理先") for r in risks) + "）")
    if os.path.lexists(platform_fs.long_path(dest)) and not os.path.isdir(platform_fs.long_path(dest)):
        raise ApiError("dest_not_dir", "整理先がフォルダではありません")
    if platform_fs.is_inside(root, dest):
        # 対象の中の `_Digger整理` は Digger の置き場：リンク・ジャンクションで外や別の場所を指していてはいけない
        prob = platform_fs.path_problem(os.path.join(dest, "x"), dest, root)
        if prob or _is_link(dest):
            raise ApiError("dest_unsafe", f"「{INSIDE_DEST_NAME}」がリンク（ショートカットの類）になっているため使えません")
    if not os.path.isdir(platform_fs.long_path(os.path.dirname(dest))):
        raise ApiError("dest_parent_missing", f"整理先の親フォルダがありません：{os.path.dirname(dest)}")
    return dest


def _is_link(p: str) -> bool:
    try:
        return platform_fs.is_link_like(platform_fs.lstat(p))
    except OSError:
        return False


def output_base_problem(root: str, kind: str, dest: str | None) -> tuple[str, str] | None:
    """書き込む置き場（整理先・隔離先）の検証。実行の始め（続きを含む）と、対応表を置く前に呼ぶ。

    整理：`validate_dest` と同じ（対象の中なら `_Digger整理` だけで、リンクでないこと）。
    隔離：対象の直下の `_Digger隔離` そのもので、リンク・ジャンクションでもファイルでもないこと。
    問題が無ければ None、あれば (理由コード, 文)。"""
    if kind == "organize":
        if not dest:
            return "bad_params", "整理先がありません"
        try:
            validate_dest(root, dest)
        except ApiError as e:
            return e.code, e.message
        return None
    if kind == "quarantine":
        want = os.path.join(root, QUARANTINE_NAME)
        if not dest or os.path.normcase(os.path.normpath(dest)) != os.path.normcase(os.path.normpath(want)):
            return "dest_unsafe", f"隔離先が対象フォルダの直下の「{QUARANTINE_NAME}」ではありません"
        if os.path.lexists(platform_fs.long_path(dest)):
            if _is_link(dest):
                return "dest_unsafe", f"「{QUARANTINE_NAME}」がリンク（ショートカットの類）になっているため使えません"
            if not os.path.isdir(platform_fs.long_path(dest)):
                return "dest_not_dir", f"「{QUARANTINE_NAME}」という名前のファイルがあるため隔離できません"
        return None
    return None


def check_output_base(root: str, kind: str, dest: str | None) -> None:
    bad = output_base_problem(root, kind, dest)
    if bad:
        raise ApiError(bad[0], bad[1])


def parse_options(options: Any) -> dict[str, str]:
    if options is None:
        options = {}
    if not isinstance(options, dict):
        raise ApiError("bad_params", "options はオブジェクトで指定してください")
    out = dict(OPTION_DEFAULTS)
    for k, v in options.items():
        if k not in OPTION_CHOICES:
            raise ApiError("bad_params", f"知らないオプションです：{k}（{', '.join(OPTION_CHOICES)}）")
        if v not in OPTION_CHOICES[k]:
            raise ApiError("bad_params", f"{k} は {' / '.join(OPTION_CHOICES[k])} のどれかで指定してください")
        out[k] = v
    return out


def src_state(src: str, size: int | None, mtime_ns: int | None, ident: str | None = None) -> str | None:
    """走査のときと違えば理由コード。同じなら None。ident（走査の識別）があれば、同じ実体かも確かめる。"""
    try:
        st = os.lstat(platform_fs.long_path(src))
    except FileNotFoundError:
        return "source_missing"
    except OSError as exc:
        return platform_fs.reason_from_oserror(exc)
    if platform_fs.is_link_like(st):
        return "link"
    if not statmod.S_ISREG(st.st_mode):
        return "not_a_file"
    if st.st_size != size or st.st_mtime_ns != mtime_ns:
        return "changed_since_scan"
    if platform_fs.ident_match(st, ident) is False:
        return "changed_since_scan"
    return None


def _too_long_name(rel: str) -> bool:
    return any(len(part) > 255 for part in rel.split("/"))


class OpWriter:
    """ops をためて一度に書く。seq は書いた順。"""

    def __init__(self) -> None:
        self.rows: list[tuple] = []

    def add(self, op: str, src: str | None, dst: str | None, status: str = "planned", error: str | None = None,
            file_id: int | None = None, size: int | None = None, sha256: str | None = None,
            src_mtime_ns: int | None = None, src_ident: str | None = None, dst_ident: str | None = None) -> None:
        self.rows.append((op, src, dst, file_id, size, sha256, status, error, src_mtime_ns, src_ident, dst_ident))

    def write(self, conn: sqlite3.Connection, eid: int) -> None:
        conn.executemany("INSERT INTO ops(execution_id, seq, op, src, dst, file_id, size, sha256, status, error, "
                         "src_mtime_ns, src_ident, dst_ident) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         [(eid, i, *r) for i, r in enumerate(self.rows, 1)])


def mkdir_ops(dirs: set[str]) -> list[str]:
    """作るフォルダを浅い順に並べる。"""
    return sorted(dirs, key=lambda d: (d.count(os.sep), d))


def need_dirs(dst: str, dest_root: str, known: dict[str, bool]) -> list[str]:
    """dst の親のうち、まだ無いフォルダ（整理先自身を含む）。"""
    out: list[str] = []
    d = os.path.dirname(dst)
    stop = os.path.dirname(dest_root)
    while d and d != stop and len(d) >= len(dest_root):
        if d not in known:
            known[d] = os.path.isdir(platform_fs.long_path(d))
        if known[d]:
            break
        out.append(d)
        d = os.path.dirname(d)
    return out


def discard_planned(conn: sqlite3.Connection, plan_id: int | None, kind: str) -> None:
    q = "SELECT id FROM executions WHERE status='planned' AND kind=?" + (" AND plan_id=?" if plan_id else "")
    for (eid,) in conn.execute(q, (kind, plan_id) if plan_id else (kind,)).fetchall():
        conn.execute("DELETE FROM ops WHERE execution_id=?", (eid,))
        conn.execute("DELETE FROM sensitive_items WHERE execution_id=?", (eid,))
        conn.execute("DELETE FROM executions WHERE id=?", (eid,))


# 事前確認の結果の形の版。置くファイルの照合値（事前確認で取る）・確認の明細の表など、実行が頼る記録の形を変えたら上げる。
# 版が違う始まっていない予定は動かさず、事前確認をやり直させる（Codex 第 29 回 高1：版 3 の台帳の予定は、照合値の無い
# ファイルに事前確認の照合値が無く、前の確認のまま置けた）。中断した実行の続きは、残りだけ照合値を取り直して判定し直す
PREFLIGHT_VERSION = 29


def preflight_stale(ex: Any, opts: dict) -> bool:
    """始まっていない整理・隔離の予定が、前の版の事前確認のままか。"""
    return ex["status"] == "planned" and ex["kind"] in ("organize", "quarantine") and \
        opts.get("preflight_version") != PREFLIGHT_VERSION


def parse_file_ids(v: Any, name: str) -> list[int]:
    """ファイルの番号の一覧（整数の配列）。None は空。"""
    if v is None:
        return []
    if not isinstance(v, (list, tuple)) or any(isinstance(x, bool) or not isinstance(x, int) for x in v):
        raise ApiError("bad_params", f"{name} はファイルの番号（整数）の配列で指定してください")
    return sorted(set(int(x) for x in v))


def exclusion_candidates(conn: sqlite3.Connection, plan_id: int | None,
                         sha: str | None = None) -> dict[int, tuple[str | None, str]]:
    """「整理から外す」が効くファイル（番号 → (照合値, 案の action)）。外す起点にも、同じ中身で一緒に外れる側にも、
    これだけを使う（Codex 第 28 回 中5：事前確認・同じ中身の組・持ち主の集計で、対象の定義をそろえる）。
    案があれば、その案で整理先に置くもの（place）と写し（dup_copy）で、今の世代・ノイズでないもの。
    案が無ければ、今の世代のノイズでないファイル全部（action は place とみなす）。sha を渡せば、その中身のものだけ。"""
    from ..ledger import current_generation
    gen = current_generation(conn)
    by_sha = " AND f.sha256=?" if sha else ""
    extra: tuple = (sha,) if sha else ()
    if plan_id is not None and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='plan_items'").fetchone():
        return {int(r[0]): (r[1], r[2]) for r in conn.execute(
            "SELECT f.id, f.sha256, i.action FROM plan_items i JOIN files f ON f.id=i.file_id "
            "WHERE i.plan_id=? AND i.action IN ('place','dup_copy') AND f.seen_gen=? AND f.noise IS NULL" + by_sha,
            (plan_id, gen) + extra)}
    return {int(r[0]): (r[1], "place") for r in conn.execute(
        "SELECT f.id, f.sha256 FROM files f WHERE f.seen_gen=? AND f.noise IS NULL" + by_sha, (gen,) + extra)}


def exclusion_effect(cands: dict[int, tuple[str | None, str]], exclude: set[int]) -> dict[str, Any]:
    """外したファイル（起点）と、その効果（同じ中身で一緒に外れるもの）を 1 つの計算で出す。
    返す：origins（起点：外したもののうち候補に入るもの）、same_content（一緒に外れる番号 → 起点の番号の集合）。
    候補に入らない番号（置かないファイル・古い世代）は起点にしない。"""
    origins = {i for i in exclude if i in cands}
    by_sha: dict[str, set[int]] = {}
    for i in origins:
        sha = cands[i][0]
        if sha:
            by_sha.setdefault(sha, set()).add(i)
    same: dict[int, set[int]] = {}
    if by_sha:
        for i, (sha, _act) in cands.items():
            if i not in origins and sha in by_sha:
                same[i] = by_sha[sha]
    return {"origins": origins, "same_content": same}


def organize(conn: sqlite3.Connection, root: str, plan_id: int, mode: str, dest_root: str | None,
             options: Any, exclude_file_ids: Any = None, node_ids: Any = None,
             plan_version: str | None = None) -> dict[str, Any]:
    """exclude_file_ids：利用者が「整理から外す」と選んだファイル（見られる人が限られていそうな資料など。S7）。
    元の場所から動かさず、対応表に理由 `excluded_by_user` で残す。"""
    from ..plan import store
    check_root(root)
    p = store.get_plan(conn, plan_id)
    if node_ids is None and p["status"] not in ("approved", "executed"):
        raise ApiError("plan_not_approved", "整理案のすべてのフォルダが承認（または確認の省略）されていません。"
                                            "整理案の画面で確認を終えてください")
    store.require_fresh(conn, p)          # 作った後に読み取り・分析をやり直した古い案では事前確認しない
    if mode not in MODES:
        raise ApiError("bad_params", "mode は copy・move・zip で指定してください")
    opts = parse_options(options)
    exclude = set(parse_file_ids(exclude_file_ids, "exclude_file_ids"))
    selected: set[int] | None = None
    branches: list[str] = []
    basis: dict[str, str] = {}
    if node_ids is not None:
        if not plan_version or plan_version != p["updated_at"]:
            raise ApiError("plan_changed", "整理案の版が違います。出力するフォルダを選び直してください")
        selected, branches = store.selected_nodes(conn, plan_id, node_ids)
        for row in conn.execute("SELECT id, rel_path, status, basis_json FROM plan_nodes WHERE plan_id=?", (plan_id,)):
            if row["status"] == "rejected" and (row["id"] in selected or
                    any(branch.startswith(row["rel_path"] + "/") for branch in branches)):
                raise ApiError("plan_changed", "選択したフォルダに反映前の修正があります。先に反映してください")
            if row["id"] in selected:
                basis[row["rel_path"]] = (loads(row["basis_json"], {}) or {}).get("path_text") or ""
        if opts["empty_dirs"] != "keep" or opts["dup_policy"] != "collect":
            raise ApiError("bad_params", "選択出力では元の空フォルダと重複の写しを残してください")
    if mode == "zip":
        if not dest_root or not dest_root.lower().endswith(".zip") or os.path.lexists(platform_fs.long_path(os.path.expanduser(dest_root))):
            raise ApiError("bad_params", "未使用の ZIP ファイル名を絶対パスで指定してください")
        opts["verify"] = "sha256"
    dest = validate_dest(root, dest_root)
    s = defaults.effective(conn)
    warn_len = int(s["long_path_warn_chars"])
    same_vol = platform_fs.same_volume(root, dest)

    items = conn.execute("""SELECT i.file_id, i.node_id, i.action, i.source, i.dest_name, n.rel_path AS node_path, f.rel_path, f.size,
                                   f.mtime_ns, f.sha256, f.noise, f.reason, f.file_key
                            FROM plan_items i JOIN files f ON f.id=i.file_id LEFT JOIN plan_nodes n ON n.id=i.node_id
                            WHERE i.plan_id=? ORDER BY n.rel_path, i.dest_name, f.rel_path""", (plan_id,)).fetchall()
    # 外したファイルと中身がまったく同じファイル（写し・残す 1 件のどちらでも）も、どの設定でも整理先に置かない（H1）。
    # 中身が同じなら見せてよい相手も同じと見なす（写しだけを外しても、同じ中身の残す 1 件も一緒に外す）
    # 起点は、整理先に置くはずのもの（place・dup_copy）だけ。一覧・持ち主の集計と同じ計算（第 28 回 中5）
    together = exclusion_effect(exclusion_candidates(conn, plan_id), exclude)["same_content"]
    w = OpWriter()
    file_ops: list[tuple[str, str, str | None, str, str | None, dict[str, Any]]] = []
    known: dict[str, bool] = {}
    dirs: set[str] = set()
    taken: set[str] = set()
    long_paths: list[str] = []
    required = 0
    moved_rel: set[str] = set()
    op_kind = "copy" if mode == "zip" else mode
    for it in items:
        if selected is not None and (it["node_id"] not in selected or it["action"] != "place"):
            continue
        rel = it["rel_path"]
        src = abs_in(root, rel)
        act = it["action"]
        args = dict(file_id=it["file_id"], size=it["size"], sha256=it["sha256"], src_mtime_ns=it["mtime_ns"],
                    src_ident=platform_fs.ident_from_key(it["file_key"]))
        if act == "leave":
            code = leave_code(it["noise"], it["reason"], it["source"] != "personal", it["source"])
            file_ops.append((op_kind, src, None, "skipped", code, args))
            continue
        if it["file_id"] in exclude:
            file_ops.append((op_kind, src, None, "skipped", "excluded_by_user", args))
            continue
        if it["file_id"] in together:
            file_ops.append((op_kind, src, None, "skipped", "excluded_same_content", args))
            continue
        if act == "dup_copy" and opts["dup_policy"] == "collect":
            if op_kind == "copy":
                file_ops.append((op_kind, src, None, "skipped", "dup_not_copied", args))
                continue
            dst = abs_in(dest, DUP_DIR + "/" + rel)
        else:
            if not it["node_path"]:
                file_ops.append((op_kind, src, None, "skipped", "no_folder", args))
                continue
            dst = abs_in(dest, it["node_path"] + "/" + it["dest_name"])
        reason = src_state(src, it["size"], it["mtime_ns"], args["src_ident"])
        if reason is None and _too_long_name(os.path.relpath(dst, dest).replace(os.sep, "/")):
            reason = "name_too_long"
        if reason is None:
            # 大文字小文字・Unicode の正規化の違いだけの名前も同じ場所とみなす（Windows・macOS の既定のボリュームと同じ）
            key = unicodedata.normalize("NFC", norm(dst)).casefold()
            if key in taken:
                reason = "dest_duplicate"
            elif os.path.lexists(platform_fs.long_path(dst)):
                reason = "dest_exists"
            taken.add(key)
        if reason:
            file_ops.append((op_kind, src, dst, "skipped", reason, args))
            continue
        if len(dst) > warn_len or len(src) > warn_len:
            long_paths.append(dst)
        if mode != "zip":
            dirs.update(need_dirs(dst, dest, known))
        if op_kind == "copy" or not same_vol:
            required += int(it["size"] or 0)
        if mode == "move":
            moved_rel.add(rel)
        file_ops.append((op_kind, src, dst, "planned", None, args))

    # 複製で「写しは置かない」としたのに、同じ中身の 1 件も整理先に置かないことになったもの（外れた・置けない）は、
    # 理由を分ける（「置く 1 件と同じ」と書くと、整理先にその中身があるように読めてしまう。L4）
    placed_sha = {fo[5]["sha256"] for fo in file_ops if fo[3] == "planned" and fo[5]["sha256"]}
    file_ops = [fo if not (fo[4] == "dup_not_copied" and fo[5]["sha256"] not in placed_sha)
                else (fo[0], fo[1], fo[2], fo[3], "dup_rep_not_placed", fo[5]) for fo in file_ops]
    for d in mkdir_ops(dirs):
        w.add("mkdir", None, d)
    for fo in sorted(file_ops, key=lambda t: (t[3] != "planned", t[2] or "", t[1])):
        w.add(fo[0], fo[1], fo[2], fo[3], fo[4], **fo[5])
    rmdirs: list[str] = []
    if mode == "move" and opts["empty_dirs"] == "remove":
        rmdirs = empty_dir_candidates(conn, moved_rel)
        for rel in rmdirs:
            w.add("rmdir", abs_in(root, rel), None)

    if mode == "zip":
        # ヘッダーと圧縮時の増加分の概算。書き込みに失敗した場合は部分 ZIP を公開しない。
        required += required // 100 + sum(512 + 2 * len((fo[2] or "").encode("utf-8")) for fo in file_ops)
    free = platform_fs.free_bytes(dest)
    blockers: list[dict] = []
    if required > free:
        blockers.append({"code": "no_space", "message": f"整理先の空き容量が足りません（必要 {size_text(required)}、"
                                                        f"空き {size_text(free)}）"})
    warnings: list[dict] = []
    if mode == "move" and not same_vol:
        warnings.append({"code": "cross_volume", "message": "整理先は別のドライブです。移動は「複製してから元を消す」で"
                         "行うため時間がかかります。また、ファイルのアクセス権は引き継がれず、整理先の設定になります"})
    if long_paths:
        warnings.append({"code": "long_path", "message": f"パスが {warn_len} 文字を超えるファイルが {len(long_paths)} 件"
                         "あります。Digger は扱えますが、エクスプローラーや一部のアプリで開けないことがあります"})
    if os.path.isdir(platform_fs.long_path(dest)) and os.listdir(platform_fs.long_path(dest)):
        warnings.append({"code": "dest_not_empty", "message": "整理先のフォルダは空ではありません。既にある同じ名前の"
                         "ファイルは上書きせず、実行から外します"})
    if mode == "move":
        warnings.append({"code": "move_changes_source", "message": "移動すると元のフォルダからファイルが無くなります。"
                         "取り消しで元に戻せますが、ほかの人やアプリが元の場所を参照している場合は使えなくなります"})

    discard_planned(conn, plan_id, "organize")
    ex_opts = {**opts, "scope_total": len(items), "selected_folders": branches,
               "plan_updated_at": p["updated_at"], "same_volume": same_vol, "root": root,
               "required_bytes": required, "free_bytes": free, "warnings": warnings, "blockers": blockers,
               "generation": conn.execute("SELECT value FROM meta WHERE key='scan_generation'").fetchone()[0],
               "long_path_count": len(long_paths), "exclude_file_ids": sorted(exclude),
               "exclude_not_in_plan": sorted(exclude - {int(it["file_id"]) for it in items})}
    if selected is not None:
        # 出力後に案を編集しても対応表の根拠は確認時点のまま保つ。
        ex_opts["selection_basis"] = basis
    eid = insert_execution(conn, plan_id, "organize", mode, dest, ex_opts)
    w.write(conn, eid)
    return describe(conn, eid)


def empty_dir_candidates(conn: sqlite3.Connection, moved: set[str]) -> list[str]:
    """移動で空になるはずのフォルダ（深い順）。移さないファイルが 1 件でも残るフォルダは入れない。"""
    if not moved:
        return []
    keep: set[str] = set()
    for (rel,) in conn.execute("SELECT rel_path FROM current_files"):
        if rel in moved:
            continue
        d = posixpath.dirname(rel)
        while d:
            keep.add(d)
            d = posixpath.dirname(d)
    cands: set[str] = set()
    for rel in moved:
        d = posixpath.dirname(rel)
        while d and d not in keep:
            cands.add(d)
            d = posixpath.dirname(d)
    # 走査の時点で中に空フォルダがあったフォルダも、その空フォルダは消さないので結果として残る（rmdir が失敗する）
    return sorted(cands, key=lambda d: (-d.count("/"), d))


def describe(conn: sqlite3.Connection, eid: int) -> dict[str, Any]:
    """事前確認の結果（画面に出すもの）。"""
    ex = conn.execute("SELECT * FROM executions WHERE id=?", (eid,)).fetchone()
    opts = loads(ex["options_json"], {}) or {}
    rows = conn.execute("SELECT op, status, error, COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM ops "
                        "WHERE execution_id=? GROUP BY op, status, error", (eid,)).fetchall()
    planned_files = sum(r["n"] for r in rows if r["status"] == "planned" and r["op"] not in ("mkdir", "rmdir"))
    planned_bytes = sum(r["b"] for r in rows if r["status"] == "planned" and r["op"] not in ("mkdir", "rmdir"))
    skipped: dict[str, int] = {}
    for r in rows:
        if r["status"] == "skipped":
            skipped[r["error"]] = skipped.get(r["error"], 0) + r["n"]
    k = int(defaults.DEFAULTS["exec_preview_examples"])
    examples: dict[str, list[str]] = {}
    for reason in skipped:
        examples[reason] = [x[0] for x in conn.execute(
            "SELECT src FROM ops WHERE execution_id=? AND status='skipped' AND error=? ORDER BY seq LIMIT ?",
            (eid, reason, k))]
    from .mapping import reason_text
    before = ex["status"] == "planned"
    renamed = renamed_files(conn, eid) if ex["kind"] in ("organize", "quarantine") else []
    rk = RENAMED_LIMIT
    return {
        "execution_id": eid, "kind": ex["kind"], "mode": ex["mode"], "dest_root": ex["dest_root"],
        "plan_id": ex["plan_id"], "status": ex["status"], "options": {k2: opts.get(k2) for k2 in OPTION_DEFAULTS},
        "same_volume": opts.get("same_volume"),
        "selected_folders": opts.get("selected_folders", []),
        "scope_total": opts.get("scope_total"),
        "files_planned": planned_files, "bytes_planned": planned_bytes,
        "dirs_to_create": sum(r["n"] for r in rows if r["op"] == "mkdir"),
        "dirs_to_remove": sum(r["n"] for r in rows if r["op"] == "rmdir"),
        "skipped": skipped, "skipped_text": {r: reason_text(r, before) for r in skipped}, "skipped_examples": examples,
        "required_bytes": opts.get("required_bytes"), "free_bytes": opts.get("free_bytes"),
        "warnings": opts.get("warnings") or [], "blockers": opts.get("blockers") or [],
        "can_execute": not (opts.get("blockers") or []) and planned_files > 0 and not preflight_stale(ex, opts),
        "preflight_stale": preflight_stale(ex, opts),
        # 予定ごとの、使い回さない識別子。実行の開始・破棄・明細に execution_token として渡す（第 30 回 高5）
        "execution_token": opts.get("execution_token"),
        "total_ops": sum(r["n"] for r in rows),
        # 整理先で名前を変えて置くファイル（同じ場所に同じ名前が重なるため、後ろに番号を付ける。S8）
        "renamed_count": len(renamed), "renamed": renamed[:rk], "renamed_truncated": len(renamed) > rk,
        "renamed_text": "整理先の同じフォルダに同じ名前のファイルが重なるため、名前の後ろに番号を付けて置きます"
                        if before else "整理先の同じフォルダに同じ名前のファイルが重なったため、名前の後ろに番号を付けて置きました",
        "excluded_count": skipped.get("excluded_by_user", 0),
        # 外したファイルと中身が同じため、一緒に外したファイル（H1）
        "excluded_same_content_count": skipped.get("excluded_same_content", 0),
        "excluded_same_content": [{"file_id": x[0], "src": x[1]} for x in conn.execute(
            "SELECT file_id, src FROM ops WHERE execution_id=? AND status='skipped' AND error='excluded_same_content' "
            "ORDER BY seq LIMIT ?", (eid, RENAMED_LIMIT))],
        "exclude_not_in_plan": opts.get("exclude_not_in_plan") or [],
        **_sensitive_view(conn, eid, opts),
    }


def _sensitive_view(conn: sqlite3.Connection, eid: int, opts: dict) -> dict[str, Any]:
    """見られる人が限られていそうな資料のうち、この実行で整理先に置くもの（L5）。確認の印が要るか。"""
    chk = opts.get("sensitive_check") or {}
    ids = [int(i) for i in chk.get("file_ids") or []]
    why = chk.get("reasons") or {}
    items: list[dict[str, Any]] = []
    if ids:
        q = ",".join("?" * min(len(ids), RENAMED_LIMIT))
        for r in conn.execute(f"SELECT file_id, src, dst FROM ops WHERE execution_id=? AND op IN ('copy','move') "
                              f"AND file_id IN ({q}) ORDER BY seq", (eid, *ids[:RENAMED_LIMIT])):
            own = (chk.get("owners") or {}).get(str(r["file_id"])) or {}
            items.append({"file_id": r["file_id"], "src": r["src"], "dst": r["dst"],
                          "reasons": why.get(str(r["file_id"]), []),
                          "owner_key": own.get("owner_key"), "owner_label": own.get("owner_label")})
    ack = opts.get("sensitive_ack") or {}
    # 明細が載り切らないときは、確認の印の値をここでは渡さない。execution_sensitive で最後のページまで読んだときに渡す
    # （全件を読めないまま確認を終えさせない。Codex 第 27 回 高3）
    truncated = len(ids) > RENAMED_LIMIT
    from ..personal import SENSITIVE_RULES_VERSION
    return {"sensitive_count": len(ids), "sensitive_planned": items,
            "sensitive_planned_total": len(ids), "sensitive_planned_truncated": truncated,
            "sensitive_ack_required": bool(ids) and ack.get("digest") != chk.get("digest"),
            "sensitive_ack_token": chk.get("digest") if ids and not truncated else None,
            "sensitive_checked": bool(chk.get("available")) if chk else False,
            "sensitive_rules_current": bool(chk) and chk.get("rules_version") == SENSITIVE_RULES_VERSION}


def renamed_files(conn: sqlite3.Connection, eid: int) -> list[dict[str, Any]]:
    """整理先で元と違う名前になるファイル（複製・移動で、元の名前と整理先の名前が違うもの）。"""
    out = []
    for r in conn.execute("SELECT seq, file_id, src, dst, status FROM ops WHERE execution_id=? AND op IN ('copy','move') "
                          "AND dst IS NOT NULL AND status IN ('planned','doing','done') ORDER BY seq", (eid,)):
        a = os.path.basename(str(r["src"] or ""))
        b = os.path.basename(str(r["dst"] or ""))
        if a and b and unicodedata.normalize("NFC", a) != unicodedata.normalize("NFC", b):
            out.append({"seq": r["seq"], "file_id": r["file_id"], "src": r["src"], "dst": r["dst"],
                        "from_name": a, "to_name": b, "status": r["status"]})
    return out
