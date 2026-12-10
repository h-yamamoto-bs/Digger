"""部分ハッシュと SHA-256（設計 3.2）。読む前後でサイズか更新時刻が変わったら Changed を投げる。"""
from __future__ import annotations

import hashlib
import os

from .. import platform_fs
from ..defaults import DEFAULTS

CHUNK = 1024 * 1024


class Changed(Exception):
    """読んでいる間にファイルが変わった。"""

    def __init__(self, size: int, mtime_ns: int):
        super().__init__("changed_during_scan")
        self.size = size
        self.mtime_ns = mtime_ns


def _check(path: str, expect_size: int, expect_mtime: int) -> None:
    st = platform_fs.lstat(path)
    if st.st_size != expect_size or st.st_mtime_ns != expect_mtime:
        raise Changed(st.st_size, st.st_mtime_ns)


def partial_hash(path: str, size: int, mtime_ns: int, part: int | None = None) -> tuple[str, str | None]:
    """(部分ハッシュ, 全体の SHA-256 または None)。

    先頭と末尾が重なる小さいファイル（128KB 以下）は全体を読むことになるので、全体の SHA-256 も返す。
    """
    part = int(part or DEFAULTS["partial_hash_bytes"])
    _check(path, size, mtime_ns)
    with platform_fs.open_readonly(platform_fs.long_path(path)) as f:
        if size <= 2 * part:
            data = f.read()
            if len(data) != size:
                raise Changed(len(data), mtime_ns)
            digest = hashlib.sha256(data).hexdigest()
            _check(path, size, mtime_ns)
            return digest, digest
        h = hashlib.sha256()
        h.update(f.read(part))
        f.seek(size - part, os.SEEK_SET)
        h.update(f.read(part))
    _check(path, size, mtime_ns)
    return "p:" + h.hexdigest(), None


def full_hash(path: str, size: int, mtime_ns: int) -> str:
    _check(path, size, mtime_ns)
    h = hashlib.sha256()
    n = 0
    with platform_fs.open_readonly(platform_fs.long_path(path)) as f:
        while True:
            b = f.read(CHUNK)
            if not b:
                break
            n += len(b)
            h.update(b)
    if n != size:
        raise Changed(n, mtime_ns)
    _check(path, size, mtime_ns)
    return h.hexdigest()
