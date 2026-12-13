"""事前確認を通った配置だけを ZIP に保存する。元ファイルと仮想の出力先には書き込まない。"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import zipfile
from dataclasses import asdict
from typing import Any

from .. import platform_fs
from ..errors import ApiError
from ..ledger import utc_now
from . import fsops, preflight


def _append(archive: zipfile.ZipFile, op: sqlite3.Row, root: str, dest: str, progress: Any) -> None:
    src = op["src"]
    rel = os.path.relpath(op["dst"], dest).replace(os.sep, "/")
    if any(x in ("", ".", "..") for x in rel.split("/")) or "\\" in rel or ":" in rel:
        raise ApiError("bad_params", "ZIP に使えないパスが含まれます")
    if platform_fs.path_problem(src, root, root) or preflight.src_state(
            src, op["size"], op["src_mtime_ns"], op["src_ident"]):
        raise ApiError("changed_since_scan", f"読み取り後にファイルが変わりました。ZIP を保存しませんでした。{src}")
    digest = hashlib.sha256()
    with platform_fs.open_readonly(src, deny_write=True) as fp:
        st = os.fstat(fp.fileno())
        if (not stat.S_ISREG(st.st_mode) or st.st_size != op["size"] or st.st_mtime_ns != op["src_mtime_ns"]
                or platform_fs.ident_match(st, op["src_ident"]) is False):
            raise ApiError("changed_since_scan", f"ファイルが変わりました。{src}")
        info = zipfile.ZipInfo.from_file(platform_fs.long_path(src), rel, strict_timestamps=False)
        info.compress_type = zipfile.ZIP_DEFLATED
        with archive.open(info, "w", force_zip64=st.st_size >= zipfile.ZIP64_LIMIT) as out:
            while chunk := fp.read(1024 * 1024):
                progress.check()
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != op["sha256"] or not fsops.same_facts(os.fstat(fp.fileno()), fsops.facts_of(st)):
            raise ApiError("changed_since_scan", f"内容が変わりました。ZIP を保存しませんでした。{src}")


def publish(conn: sqlite3.Connection, root: str, eid: int, dest: str, progress: Any) -> dict[str, Any]:
    sql = "FROM ops WHERE execution_id=? AND op='copy' AND status='planned'"
    count = conn.execute("SELECT COUNT(*) " + sql, (eid,)).fetchone()[0]
    if not count:
        raise ApiError("nothing_to_do", "ZIP に入れるファイルがありません")
    tmp = fsops.tmp_name(dest, "zip", fsops.new_token())
    ident = None
    published = False
    try:
        with open(platform_fs.long_path(tmp), "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as raw:
            ident = platform_fs.ident_of(os.fstat(raw.fileno()))
            with zipfile.ZipFile(raw, "w", allowZip64=True) as archive:
                for i, op in enumerate(conn.execute("SELECT * " + sql + " ORDER BY seq", (eid,))):
                    progress.check()
                    progress.update(phase="zip", label="ZIP を作成中", done=i, total=count, current=op["src"])
                    _append(archive, op, root, dest, progress)
            raw.flush()
            os.fsync(raw.fileno())
            size = raw.tell()
        # Windows では更新日時が書き込みハンドルを閉じた時点で決まる。閉じた後の同じ実体を照合する。
        progress.update(phase="zip", label="ZIP を照合中", done=count, total=count, current=dest)
        st = fsops.stat_or_none(tmp)
        if not ident or not st or st.st_size != size or platform_fs.ident_of(st) != ident:
            raise ApiError("dest_unsafe", "ZIP の一時ファイルを確認できません")
        facts = fsops.hash_facts(tmp, check=progress.check)
        progress.check()
        if not fsops.same_facts(st, facts) or not fsops.same_facts(fsops.stat_or_none(tmp), facts):
            raise ApiError("dest_unsafe", "照合中に ZIP の一時ファイルが変わりました")
        preflight.validate_dest(root, dest)
        progress.begin_commit()
        fsops.rename_noreplace(tmp, dest)
        published = True
        conn.execute("UPDATE ops SET status='done', phase='done', done_at=? "
                     "WHERE execution_id=? AND status='planned' AND op='copy'", (utc_now(), eid))
        return asdict(facts)
    except OSError as exc:
        raise ApiError("archive_failed", f"ZIP を保存できませんでした。{exc}") from exc
    finally:
        if ident and not published:
            fsops.remove_owned_tmp(tmp, ident)
