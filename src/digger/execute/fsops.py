"""実行で使うファイル操作。どれも「既にあるものを上書きしない」（設計 7.3）。

- `rename_noreplace`：移し先があれば必ず失敗する改名（Windows は MoveFileExW の既定、macOS は renamex_np の
  RENAME_EXCL、Linux は renameat2 の RENAME_NOREPLACE）。使えない FS ではハードリンクを作り、同じ実体を指すことを
  確かめてから元の名前を外す。ハードリンクも作れない FS では **止める**（`NoReplaceUnsupported`）。
  「無いことを確かめてから普通に改名」は先客を上書きし得るので使わない。
- `copy_to_tmp`：移し先と同じフォルダの一時ファイル（`~digger-<実行>-<操作>-<乱数>.partial`）を排他作成で作り、
  元を読み取りの共有だけを許すハンドルで開いて写す。日時を写してから fsync する。乱数の名前は書く前に台帳に
  確定してあるので、残骸が Digger のものかは台帳で確かめられる。
- `hash_facts`：開いたハンドルで中身の照合値を取り、読む前と後のハンドルの状態（識別・大きさ・更新時刻）を返す。
  削除の直前に、パスの今の状態がこの値と同じかを `same_facts` で確かめる（照合した実体と消す実体を結び付ける）。
- `fsync_dir`：フォルダの中の名前の変更を媒体へ書き出す（platform_fs）。
- `checkpoint`：試験が「ここで落ちる」を差し込むための印。製品では何もしない。
- 長いパスは `platform_fs.long_path` を通す（Windows の `\\\\?\\`）。
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import hashlib
import os
import secrets
import shutil
import stat as statmod
import sys
from dataclasses import dataclass
from typing import Callable

from .. import logs, paths, platform_fs
from ..errors import ApiError

lp = platform_fs.long_path
log = logs.get("execute")

_RENAME_EXCL_DARWIN = 0x4
_RENAME_NOREPLACE_LINUX = 1
_AT_FDCWD = -100
_libc: ctypes.CDLL | None = None
TMP_PREFIX = "~digger-"
TMP_SUFFIX = ".partial"


def checkpoint(name: str) -> None:
    """試験用の印（落ちる瞬間を差し込む）。製品では何もしない。"""


class NoReplaceUnsupported(OSError):
    """この場所では「上書きしない改名」ができない（止める）。"""


class DestNotSynced(OSError):
    """ハードリンクの名前を同期できず、両方の名前を残した。"""


class ChangedWhileReading(OSError):
    """読んでいるあいだにファイルが変わった（ハンドルの状態が読む前と後で違う）。"""


class ContentMismatch(OSError):
    """写すのに読んだ中身が、確かめた照合値と違う（事前確認・走査の後に中身が変わった）。"""


@dataclass(frozen=True)
class Facts:
    """開いたハンドルで確かめたファイルの状態。"""
    size: int
    mtime_ns: int
    ident: str | None
    sha256: str | None = None


def facts_of(st: os.stat_result, sha: str | None = None) -> Facts:
    return Facts(int(st.st_size), int(st.st_mtime_ns), platform_fs.ident_of(st), sha)


def same_facts(st: os.stat_result | None, f: Facts) -> bool:
    """パスの今の状態（lstat）が、照合したときのハンドルの状態と同じか（識別・大きさ・更新時刻）。"""
    if st is None or not statmod.S_ISREG(st.st_mode) or platform_fs.is_link_like(st):
        return False
    if st.st_size != f.size or st.st_mtime_ns != f.mtime_ns:
        return False
    if f.ident is not None and platform_fs.ident_match(st, f.ident, with_dev=True) is False:
        return False
    return True


def _get_libc() -> ctypes.CDLL | None:
    global _libc
    if _libc is None and sys.platform != "win32":
        name = ctypes.util.find_library("c")
        try:
            _libc = ctypes.CDLL(name, use_errno=True)
        except OSError:
            _libc = None
    return _libc


def is_exdev(exc: BaseException) -> bool:
    return isinstance(exc, OSError) and (exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17)


def _native_noreplace(s: str, d: str) -> bool | None:
    """OS の上書き禁止の改名。成功 True、使えない None。それ以外の失敗は例外。"""
    libc = _get_libc()
    if libc is None:
        return None
    fs_enc = os.fsencode
    try:
        if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
            rc = libc.renamex_np(fs_enc(s), fs_enc(d), ctypes.c_uint(_RENAME_EXCL_DARWIN))
        elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
            rc = libc.renameat2(_AT_FDCWD, fs_enc(s), _AT_FDCWD, fs_enc(d), ctypes.c_uint(_RENAME_NOREPLACE_LINUX))
        else:
            return None
    except (AttributeError, TypeError):
        return None
    if rc == 0:
        return True
    e = ctypes.get_errno()
    if e == errno.EEXIST:
        raise FileExistsError(errno.EEXIST, "移し先に同じ名前があります", d)
    if e in (errno.ENOTSUP, errno.EINVAL, errno.ENOSYS, getattr(errno, "EOPNOTSUPP", -1)):
        return None
    raise OSError(e, os.strerror(e), s)


def _link_then_unlink(s: str, d: str) -> None:
    """ハードリンクで「無ければ作る」を保ち、同じ実体を指すと確かめて、移し先のフォルダを同期してから元の名前を外す。"""
    try:
        os.link(s, d, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError as exc:
        if is_exdev(exc):
            raise
        raise NoReplaceUnsupported(exc.errno or errno.ENOTSUP,
                                   "この場所では上書きしない名前の変更ができません", s) from exc
    checkpoint("linked")
    a, b = os.lstat(s), os.lstat(d)
    original = (a.st_dev, a.st_ino)
    if original != (b.st_dev, b.st_ino) or not a.st_ino:
        # 作った名前が同じ実体を指していない（作った直後に差し替えられた等）。どちらの名前も外さない
        raise OSError(errno.EIO, "作った名前が元と同じファイルを指していません", d)
    parent = os.path.dirname(d)
    if not platform_fs.fsync_dir(parent) or not platform_fs.barrier(parent):
        raise DestNotSynced(errno.EIO, "移し先の名前を媒体へ書き出せません", d)
    # 同期中に移し先の名前が消えると、元を外した時点で唯一の名前が失われる。
    for path in (s, d):
        current = os.lstat(path)
        if (current.st_dev, current.st_ino) != original:
            raise OSError(errno.EIO, "同期の間にファイルの実体が変わりました", path)
    os.unlink(s)


def rename_noreplace(src: str, dst: str) -> None:
    """src を dst へ改名する。dst があれば FileExistsError。別ボリュームなら errno.EXDEV の OSError。
    上書きしない改名ができない場所では NoReplaceUnsupported（何も変えずに止める）。"""
    s, d = lp(src), lp(dst)
    if sys.platform == "win32":
        os.rename(s, d)          # MoveFileExW（MOVEFILE_REPLACE_EXISTING なし）：あれば失敗する
        return
    if _native_noreplace(s, d):
        return
    _link_then_unlink(s, d)


def new_token() -> str:
    return secrets.token_hex(6)


def tmp_name(dst: str, tag: str, token: str) -> str:
    """一時ファイルの名前（乱数入り）。乱数は書く前に台帳へ確定する。"""
    return os.path.join(os.path.dirname(dst), f"{TMP_PREFIX}{tag}-{token}{TMP_SUFFIX}")


def legacy_partial_name(dst: str, tag: str) -> str:
    """版 2 までの台帳の一時ファイルの名前（乱数なし）。名前だけでは Digger のものと言えないので消さない。"""
    return os.path.join(os.path.dirname(dst), f"{TMP_PREFIX}{tag}{TMP_SUFFIX}")


@dataclass
class CopyResult:
    src: Facts          # 写すのに読んだ元（読む前と後で同じだったハンドルの状態と、読んだ中身の照合値）
    tmp: Facts          # 書いた一時ファイル（fsync の後のハンドルの状態）


def copy_to_tmp(src: str, tmp: str, chunk: int, check: Callable[[], None] | None = None,
                expect_sha: str | None = None) -> CopyResult:
    """src を tmp（無いこと）へ写す。日時を写し、fsync する。失敗したら自分で作った tmp だけを消す。

    一時ファイルは自分だけが読める形（0o600）で作る。expect_sha を与えたら、読んだ中身がそれと同じと分かってから
    元の権限・日時を写す。違えば権限を写さずに一時ファイルを消して ContentMismatch（Codex 第 28 回 中2：確かめる前の
    中身を、元の権限で整理先に見せない）。

    元は読み取りの共有だけを許して開く（Windows：写しているあいだ、ほかから書き込み・削除・改名できない）。
    読む前と後でハンドルの状態が違えば ChangedWhileReading。"""
    mine: str | None = None
    try:
        with platform_fs.open_readonly(src, deny_write=True) as fi:
            st0 = os.fstat(fi.fileno())
            if not statmod.S_ISREG(st0.st_mode):
                raise ChangedWhileReading(errno.EINVAL, "ファイルではありません", src)
            fd = os.open(lp(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
            try:
                mine = platform_fs.ident_of(os.fstat(fd)) or "?"
                checkpoint("tmp_created")
                h = hashlib.sha256()
                with os.fdopen(fd, "wb", closefd=False) as fo:
                    while True:
                        b = fi.read(chunk)
                        if not b:
                            break
                        fo.write(b)
                        h.update(b)
                        if check is not None:
                            check()
                    fo.flush()
                st1 = os.fstat(fi.fileno())
                if (st1.st_size, st1.st_mtime_ns, st1.st_ino) != (st0.st_size, st0.st_mtime_ns, st0.st_ino):
                    raise ChangedWhileReading(errno.EAGAIN, "写しているあいだに元が変わりました", src)
                if expect_sha is not None and h.hexdigest() != expect_sha:
                    raise ContentMismatch(errno.EAGAIN, "確かめた後に元の中身が変わりました", src)
                # 日時（と属性）を写してから fsync する：書き出す前に日時を変えると、日時が媒体に届かないことがある
                shutil.copystat(lp(src), lp(tmp), follow_symlinks=False)
                times = (st0.st_atime_ns, st0.st_mtime_ns)       # 読んだハンドルの日時（パスを引き直した日時ではなく）
                if os.utime in os.supports_fd:
                    os.utime(fd, ns=times)
                else:
                    os.utime(lp(tmp), ns=times)
                if not platform_fs.fsync_fd(fd):
                    raise OSError(errno.EIO, "一時ファイルを媒体へ書き出せませんでした", tmp)
                tst = os.fstat(fd)
            finally:
                os.close(fd)
        checkpoint("tmp_written")
        return CopyResult(facts_of(st0, h.hexdigest()), facts_of(tst, h.hexdigest()))
    except BaseException:
        if mine is not None:
            remove_owned_tmp(tmp, None if mine == "?" else mine)
        raise


def remove_owned_tmp(tmp: str, ident: str | None) -> bool:
    """自分が作った一時ファイルだけを消す（名前の乱数は台帳にあるもの。識別が分かれば識別も同じとき）。"""
    try:
        st = os.lstat(lp(tmp))
    except FileNotFoundError:
        return False
    except OSError:
        return False
    if not statmod.S_ISREG(st.st_mode) or platform_fs.is_link_like(st):
        return False
    if ident is not None and platform_fs.ident_match(st, ident, with_dev=True) is False:
        log.warning("一時ファイルが作ったときと別のものに変わっているため消しません：%s", tmp)
        return False
    try:
        remove_file(tmp)
    except OSError as exc:
        log.warning("一時ファイルを消せません：%s（%s）", tmp, exc)
        return False
    return True


def hash_facts(path: str, chunk: int = 1024 * 1024, check: Callable[[], None] | None = None) -> Facts:
    """開いたハンドルで照合値を取る。読む前と後でハンドルの状態が違えば ChangedWhileReading。"""
    h = hashlib.sha256()
    with platform_fs.open_readonly(path, deny_write=True) as fp:
        st0 = os.fstat(fp.fileno())
        if not statmod.S_ISREG(st0.st_mode):
            raise ChangedWhileReading(errno.EINVAL, "ファイルではありません", path)
        while True:
            if check is not None:
                check()
            b = fp.read(chunk)
            if not b:
                break
            h.update(b)
        st1 = os.fstat(fp.fileno())
    if (st1.st_size, st1.st_mtime_ns, st1.st_ino) != (st0.st_size, st0.st_mtime_ns, st0.st_ino):
        raise ChangedWhileReading(errno.EAGAIN, "読んでいるあいだに変わりました", path)
    return facts_of(st0, h.hexdigest())


def sha256_of(path: str, chunk: int = 1024 * 1024) -> str:
    sha = hash_facts(path, chunk).sha256
    assert sha is not None
    return sha


def remove_file(path: str) -> None:
    """ファイルを消す。Windows で読み取り専用の属性があれば外してから消し、消せなければ属性を元に戻す。"""
    p = lp(path)
    try:
        os.unlink(p)
    except PermissionError:
        if sys.platform != "win32":
            raise
        st = os.lstat(p)
        if not st.st_file_attributes & platform_fs.FILE_ATTRIBUTE_READONLY:  # type: ignore[attr-defined]
            raise
        os.chmod(p, statmod.S_IWRITE | statmod.S_IREAD)
        try:
            os.unlink(p)
        except OSError:
            try:
                os.chmod(p, statmod.S_IREAD)           # 読み取り専用に戻す（消せなかったファイルの属性を変えたままにしない）
            except OSError:
                pass
            raise


def remove_if_same(path: str, f: Facts) -> bool:
    """パスの今の状態が照合したときと同じなら消す（True）。違えば消さない（False）。
    lstat と削除のあいだのごく短い競合は残る（docs/API.md「原本を守る決まり」）。"""
    if not same_facts(stat_or_none(path), f):
        return False
    remove_file(path)
    return True


def stat_or_none(path: str) -> os.stat_result | None:
    try:
        return os.lstat(lp(path))
    except FileNotFoundError:
        return None
    except NotADirectoryError:
        return None


# ------------------------------------------------------------------ ごみ箱
def trash_support(path: str) -> tuple[bool, str]:
    """この場所でごみ箱が使えるか。使えないと分かっている場所（ネットワーク・リムーバブル）は False。"""
    p = os.path.abspath(path)
    if sys.platform == "win32":
        if p.startswith("\\\\"):
            return False, "ネットワーク上の場所ではごみ箱が使えないことがあります（完全に消えるおそれがあるため送りません）"
        drive = os.path.splitdrive(p)[0] + "\\"
        try:
            kind = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive))  # type: ignore[attr-defined]
        except Exception:
            kind = 0
        if kind == 3:      # DRIVE_FIXED
            return True, ""
        if kind == 4:
            return False, "ネットワークドライブではごみ箱が使えないことがあります（完全に消えるおそれがあるため送りません）"
        if kind == 2:
            return False, "USB メモリなどのリムーバブルドライブではごみ箱が使えないことがあります"
        return False, "この場所の種類を確かめられないため、ごみ箱へ送りません"
    return True, ""


def send_to_trash(path: str) -> None:
    """ごみ箱へ送る。試験ではこの関数を差し替える。"""
    platform_fs.trash(path)


# ------------------------------------------------------------------ 実行のロック（同じ対象への実行を並行させない）
def _lock_path(target: str) -> str:
    import hashlib as _h
    norm = os.path.normcase(os.path.realpath(os.path.abspath(target)))
    d = paths.digger_home() / "locks"
    d.mkdir(parents=True, exist_ok=True)
    return str(d / ("exec-" + _h.sha1(norm.encode("utf-8")).hexdigest()[:16] + ".lock"))


class ExecLocks:
    """対象ルートと整理先のロック。別の調査（別の台帳）から同じ場所へ同時に実行しないため。"""

    def __init__(self, targets: list[str]):
        self.locks = [platform_fs.FileLock(_lock_path(t)) for t in sorted(set(targets))]

    def __enter__(self) -> "ExecLocks":
        got: list[platform_fs.FileLock] = []
        for lk in self.locks:
            if not lk.acquire():
                for g in got:
                    g.release()
                raise ApiError("execution_locked", "同じフォルダへの実行が別の画面か別の処理で動いています。"
                                                   "終わってからやり直してください")
            got.append(lk)
        return self

    def __exit__(self, *exc: object) -> None:
        for lk in self.locks:
            lk.release()
