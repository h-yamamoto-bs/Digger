"""Write the selected part of an organized plan as a local ZIP archive."""
from __future__ import annotations

import hashlib
import os
from contextlib import suppress
from pathlib import Path
import stat
import tempfile
import time
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .. import paths, platform_fs
from ..errors import ApiError
from ..execute import fsops, preflight
from . import names, output, store


def _write_member(archive: ZipFile, root: str, item, member: str, progress) -> None:
    src = preflight.abs_in(root, item["rel_path"])
    ident = platform_fs.ident_from_key(item["file_key"])
    if platform_fs.path_problem(src, root, root) or preflight.src_state(src, item["size"], item["mtime_ns"], ident):
        raise ApiError("source_changed", f"再調査してからZIPに出力してください。対象が変わりました（{item['rel_path']}）")

    def matches(st):
        return (stat.S_ISREG(st.st_mode) and not platform_fs.skip_reason(st) and st.st_size == item["size"]
                and st.st_mtime_ns == item["mtime_ns"] and platform_fs.ident_match(st, ident) is not False)

    with platform_fs.open_readonly(src, deny_write=True) as source:
        before = os.fstat(source.fileno())
        if not matches(before):
            raise ApiError("source_changed", f"対象が変わりました（{item['rel_path']}）")
        digest = hashlib.sha256() if item["sha256"] else None
        written = 0
        mtime = time.localtime(before.st_mtime)
        stamp = mtime[:6] if 1980 <= mtime.tm_year <= 2107 else (1980, 1, 1, 0, 0, 0)
        entry = ZipInfo(member, stamp)
        entry.file_size = item["size"]
        entry.compress_type = ZIP_DEFLATED
        with archive.open(entry, "w") as target:
            while chunk := source.read(1024 * 1024):
                progress.check()
                target.write(chunk)
                written += len(chunk)
                if digest:
                    digest.update(chunk)
        after = os.fstat(source.fileno())
        if (written != item["size"] or not matches(after) or before.st_ctime_ns != after.st_ctime_ns
                or digest and digest.hexdigest() != item["sha256"]):
            raise ApiError("source_changed", f"読み取り中に対象が変わりました（{item['rel_path']}）")


def write(conn, root: str, plan, node_id: int, directory: str | None, progress) -> dict:
    store.require_fresh(conn, plan)
    if plan["status"] not in ("approved", "executed"):
        raise ApiError("plan_not_approved", "すべてのフォルダを確認してからZIPを保存してください")
    preflight.check_root(root)
    rows, _, _ = output.zip_selection(conn, plan, node_id)
    if not rows:
        raise ApiError("nothing_to_do", "ZIPに入れるファイルがありません")

    if directory:
        dest = Path(directory).expanduser()
        if not dest.is_absolute() or not os.path.isdir(platform_fs.long_path(str(dest))):
            raise ApiError("bad_params", "実在する保存先フォルダを絶対パスで指定してください")
        dest = Path(os.path.realpath(dest))
    else:
        dest = paths.digger_home() / "exports"
    if platform_fs.is_inside(root, str(dest)):
        raise ApiError("bad_params", "調査対象の外にあるフォルダを保存先に指定してください")
    if not directory:
        dest.mkdir(parents=True, exist_ok=True)

    folder_path = conn.execute("SELECT rel_path FROM plan_nodes WHERE plan_id=? AND id=?",
                               (plan["id"], node_id)).fetchone()[0]
    stem = names.safe_folder_name(folder_path.rsplit("/", 1)[-1], 100)
    progress.update(phase="export", done=0, total=len(rows), label="ZIPを作成中")
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix=".digger-zip-", suffix=".tmp",
                                         dir=platform_fs.long_path(str(dest)), delete=False) as tmp:
            tmp_path = tmp.name
            seen: set[str] = set()
            with ZipFile(tmp, "w", compression=ZIP_DEFLATED) as archive:
                for idx, item in enumerate(rows):
                    progress.check()
                    member = f"{item['node_path']}/{item['dest_name']}"[len(folder_path) + 1:]
                    key = unicodedata.normalize("NFC", member).casefold()
                    if (not member or any(c in ("", ".", "..") for c in member.split("/"))
                            or "\\" in member or ":" in member or "\0" in member or key in seen):
                        raise ApiError("bad_zip_entry", f"ZIPに使えないパスがあります（{member}）")
                    seen.add(key)
                    progress.update(done=idx, current=member)
                    _write_member(archive, root, item, member, progress)
            tmp.flush()
            os.fsync(tmp.fileno())
        progress.begin_commit()
        for attempt in range(1, 10000):
            target = dest / (f"{stem}.zip" if attempt == 1 else f"{stem} ({attempt}).zip")
            try:
                fsops.rename_noreplace(tmp_path, str(target))
            except FileExistsError:
                continue
            progress.update(done=len(rows), current="")
            return {"path": str(target), "files": len(rows)}
        raise ApiError("zip_name_unavailable", "ZIPの空いているファイル名を見つけられませんでした")
    except OSError as exc:
        raise ApiError("zip_failed", f"ZIPを保存できませんでした（{exc}）") from exc
    finally:
        if tmp_path:
            with suppress(FileNotFoundError):
                os.unlink(tmp_path)
