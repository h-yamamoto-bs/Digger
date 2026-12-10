"""OS 差を閉じ込める層（属性、安定キー、長いパス、共有モード、ごみ箱、関連付けで開く）。

Windows 側の分岐は書いてあるが、開発機（macOS）でしか動かしていない。README の「未検証」を参照。
"""
from __future__ import annotations

import errno
import os
import shutil
import stat as statmod
import subprocess
import sys
from typing import BinaryIO

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

# --- Windows のファイル属性（設計 3.1。自前で定義する） ---------------------------
FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_DIRECTORY = 0x10
FILE_ATTRIBUTE_ARCHIVE = 0x20
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
CLOUD_ATTRS = FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS

# 再解析ポイントのうち「たどらない」もの。OneDrive の実体化済みファイル（IO_REPARSE_TAG_CLOUD_*）は
# 再解析ポイントでも普通のファイルとして読む。
IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003  # ジャンクション、マウントポイント
IO_REPARSE_TAG_SYMLINK = 0xA000000C
LINK_REPARSE_TAGS = {IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK}

LONG_PATH_THRESHOLD = 240

# Windows のエラー番号
ERROR_SHARING_VIOLATION = 32
ERROR_LOCK_VIOLATION = 33
ERROR_ACCESS_DENIED = 5


def long_path(path: str) -> str:
    """Windows で 240 文字を超える絶対パスに \\\\?\\ を付ける。他 OS はそのまま。"""
    if not IS_WINDOWS:
        return path
    p = os.path.abspath(path)
    if len(p) <= LONG_PATH_THRESHOLD or p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def lstat(path: str) -> os.stat_result:
    return os.stat(long_path(path), follow_symlinks=False)


def attrs_of(st: os.stat_result) -> int:
    """Windows の属性ビット。他 OS は 0。"""
    return int(getattr(st, "st_file_attributes", 0) or 0)


def file_key(st: os.stat_result, rel_path: str) -> str:
    """安定キー "dev:ino"。どちらかが 0 なら "path:<rel_path>"（SMB 等）。"""
    dev = int(getattr(st, "st_dev", 0) or 0)
    ino = int(getattr(st, "st_ino", 0) or 0)
    if dev == 0 or ino == 0:
        return "path:" + rel_path
    return f"{dev}:{ino}"


def birth_ns(st: os.stat_result) -> int:
    """作成時刻（ナノ秒）。取れない OS では状態変更時刻で代える。"""
    bns = getattr(st, "st_birthtime_ns", None)  # Python 3.12+
    if bns:
        return int(bns)
    bt = getattr(st, "st_birthtime", None)  # macOS / BSD
    if bt:
        return int(bt * 1_000_000_000)
    # Windows（3.11）では st_ctime が作成時刻。Linux では状態変更時刻。
    return int(st.st_ctime_ns)


def is_link_like(st: os.stat_result) -> bool:
    """シンボリックリンク・ジャンクション（たどらないもの）。"""
    if statmod.S_ISLNK(st.st_mode):
        return True
    if IS_WINDOWS and attrs_of(st) & FILE_ATTRIBUTE_REPARSE_POINT:
        tag = int(getattr(st, "st_reparse_tag", 0) or 0)
        return tag in LINK_REPARSE_TAGS
    return False


def is_cloud_placeholder(st: os.stat_result) -> bool:
    """中身を開くとダウンロードが起きるファイル（属性だけで判定）。"""
    return bool(attrs_of(st) & CLOUD_ATTRS)


def skip_reason(st: os.stat_result) -> str | None:
    """走査で中身を読まない理由。読んでよいなら None。"""
    if is_link_like(st):
        return "reparse_point"
    if is_cloud_placeholder(st):
        return "cloud_placeholder"
    return None


def open_readonly(path: str, deny_write: bool = False) -> BinaryIO:
    """読み取り専用で開く。

    Windows では既定で共有モードを全部許して開く（走査：他のプロセスの書き込み・削除を妨げない）。
    `deny_write=True`（実行で中身を照合するとき）は読み取りの共有だけを許す。開いているあいだ、ほかのプロセスは
    書き込みも削除も改名もできない（既に書き込み用に開かれていれば、こちらが共有違反で開けない）。
    POSIX には同じ仕組みが無いので、呼び出し側が読む前と後のハンドルの状態（fstat）を比べる。
    Windows の分岐は開発機（macOS）では動かしていない（docs/WINDOWS_CHECKLIST.md）。"""
    if sys.platform != "win32":
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes

    GENERIC_READ = 0x80000000
    FILE_SHARE_READ = 0x1
    FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
    OPEN_EXISTING = 3
    FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    h = kernel32.CreateFileW(long_path(path), GENERIC_READ, FILE_SHARE_READ if deny_write else FILE_SHARE_ALL,
                             None, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, None)
    if h in (None, wintypes.HANDLE(-1).value):
        err = ctypes.get_last_error()
        if err == 2 or err == 3:
            raise FileNotFoundError(errno.ENOENT, ctypes.FormatError(err), path)
        raise OSError(errno.EACCES, ctypes.FormatError(err), path, err)
    fd = msvcrt.open_osfhandle(h, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    return os.fdopen(fd, "rb")


# --- 実体の識別と永続化（実行の安全。設計 7.3） ----------------------------------------
def ident_of(st: os.stat_result | None) -> str | None:
    """ファイルの識別 "dev:ino"（Windows はボリュームのシリアル番号とファイル ID）。取れなければ None。"""
    if st is None:
        return None
    dev = int(getattr(st, "st_dev", 0) or 0)
    ino = int(getattr(st, "st_ino", 0) or 0)
    if dev == 0 or ino == 0:
        return None
    return f"{dev}:{ino}"


def ident_from_key(key: str | None) -> str | None:
    """走査の安定キー（file_key）から識別を取り出す。"path:..." の形（識別が取れなかった）なら None。"""
    if not key or key.startswith("path:"):
        return None
    dev, _, ino = key.partition(":")
    return key if dev.isdigit() and ino.isdigit() and int(ino) else None


def ident_match(st: os.stat_result | None, ident: str | None, with_dev: bool = False) -> bool | None:
    """st が ident と同じ実体か。どちらかの識別が取れなければ None（分からない）。

    既定はファイル ID（ino）だけを比べる：同じパスで比べるので、取り外し・再接続でボリューム番号（dev）が
    変わっても同じファイルと分かるように。別のパスどうしを比べるときは with_dev=True。"""
    mine = ident_of(st)
    if mine is None or not ident:
        return None
    if with_dev:
        return mine == ident
    return mine.split(":", 1)[1] == ident.split(":", 1)[1]


def fsync_dir(path: str) -> bool:
    """フォルダの中の名前の変更（作成・改名・削除）を媒体へ書き出す。できなければ False（例外は出さない）。

    - POSIX：フォルダを読み取りで開いて fsync。macOS の fsync はディスクの書き込みキャッシュまでは書き出さないので、
      元を消す前などの区切りで `barrier` を呼ぶ（F_FULLFSYNC。1 回でそのディスクの書き込みキャッシュ全体を書き出す）。
    - Windows：フォルダをバックアップの意味づけ（FILE_FLAG_BACKUP_SEMANTICS）で書き込み可として開き、
      FlushFileBuffers。NTFS ではフォルダの更新はログに記録され、ファイルの FlushFileBuffers でもログが書き出される
      ことが多いが、保証の範囲はファイルシステムとドライバ次第（docs/WINDOWS_CHECKLIST.md で実機確認）。
      ネットワーク上の場所・FAT では成功しても媒体に届いた保証は無い。"""
    p = long_path(path)
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
            FILE_SHARE_ALL = 0x1 | 0x2 | 0x4
            OPEN_EXISTING = 3
            FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateFileW.restype = wintypes.HANDLE
            k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            h = k32.CreateFileW(p, GENERIC_READ | GENERIC_WRITE, FILE_SHARE_ALL, None, OPEN_EXISTING,
                                FILE_FLAG_BACKUP_SEMANTICS, None)
            if h in (None, wintypes.HANDLE(-1).value):
                return False
            try:
                return bool(k32.FlushFileBuffers(h))
            finally:
                k32.CloseHandle(h)
        except Exception:
            return False
    try:
        fd = os.open(p, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return False
    try:
        return fsync_fd(fd)
    finally:
        os.close(fd)


def fsync_fd(fd: int, full: bool = False) -> bool:
    """開いているファイル（またはフォルダ）の内容と属性を書き出す。Windows の os.fsync は FlushFileBuffers
    （ディスクの書き込みキャッシュまで）。macOS は full=True のときだけ F_FULLFSYNC（遅いので区切りごとに `barrier`）。"""
    try:
        if IS_MAC and full:
            import fcntl
            try:
                fcntl.fcntl(fd, getattr(fcntl, "F_FULLFSYNC", 51))
                return True
            except OSError:
                pass        # F_FULLFSYNC を受け付けない FS（ネットワーク等）は通常の fsync
        os.fsync(fd)
        return True
    except OSError:
        return False


def barrier(path: str) -> bool:
    """path のあるディスクの書き込みキャッシュを書き出す（それまでに fsync したものを媒体に届ける区切り）。

    macOS：F_FULLFSYNC（fsync だけではディスクのキャッシュに残り得る）。Windows：FlushFileBuffers が毎回ディスクの
    キャッシュまで書き出すので何もしない。Linux：fsync がキャッシュの書き出しまで行うので何もしない。"""
    if not IS_MAC:
        return True
    try:
        fd = os.open(long_path(path), os.O_RDONLY)
    except OSError:
        return False
    try:
        return fsync_fd(fd, full=True)
    finally:
        os.close(fd)


def reason_from_oserror(exc: BaseException) -> str:
    """OSError を理由コード（設計 3.1）へ。"""
    if isinstance(exc, FileNotFoundError):
        return "not_found_during_scan"
    winerror = getattr(exc, "winerror", None)
    if winerror in (ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION):
        return "sharing_violation"
    if isinstance(exc, PermissionError) or winerror == ERROR_ACCESS_DENIED:
        return "access_denied"
    if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EPERM):
        return "access_denied"
    if isinstance(exc, TimeoutError):
        return "timeout"
    return "access_denied" if isinstance(exc, OSError) else "corrupted"


def reveal(path: str) -> None:
    """エクスプローラー／Finder で場所を開く（ファイルなら選択した状態）。"""
    if sys.platform == "win32":
        if os.path.isdir(path):
            os.startfile(path)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["explorer", "/select,", path])
    elif IS_MAC:
        subprocess.Popen(["open", "-R", path] if os.path.isfile(path) else ["open", path])
    else:
        subprocess.Popen(["xdg-open", path if os.path.isdir(path) else os.path.dirname(path)])


def open_with_default_app(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    elif IS_MAC:
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def make_readonly(path: str) -> None:
    mode = os.stat(path).st_mode
    os.chmod(path, mode & ~(statmod.S_IWUSR | statmod.S_IWGRP | statmod.S_IWOTH))


def same_volume(a: str, b: str) -> bool:
    """2 つの場所が同じボリュームか（移動が改名で済むか）。b は無ければ存在する親で判定する。"""
    def _dev(p: str) -> int:
        p = os.path.abspath(p)
        while not os.path.exists(p):
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        return os.stat(p).st_dev
    return _dev(a) == _dev(b)


def free_bytes(path: str) -> int:
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return shutil.disk_usage(p).free


def trash(path: str) -> None:
    """ごみ箱へ送る（send2trash）。完全削除はしない（設計 7.5）。"""
    from send2trash import send2trash
    send2trash(path)


# --- 多重オープンを防ぐロック（設計 8.3） ------------------------------------------
class FileLock:
    """OS のファイルロック（POSIX は flock、Windows は msvcrt.locking）。プロセスが落ちれば OS が外す。

    同じプロセスの中でも、別の FileLock からは取れない（同じ調査を 2 回開かない）。
    """

    def __init__(self, path: str):
        self.path = path
        self._f: BinaryIO | None = None

    @property
    def held(self) -> bool:
        return self._f is not None

    def acquire(self) -> bool:
        if self._f is not None:
            return True
        f = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        try:
            f.seek(0)
            f.truncate()
            f.write(f"pid={os.getpid()}\n".encode("ascii"))
            f.flush()
        except OSError:
            pass
        self._f = f
        return True

    def release(self) -> None:
        f, self._f = self._f, None
        if f is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        f.close()

    def holder(self) -> str:
        """ロックを持っているプロセスの印（読めなければ空）。"""
        try:
            with open(self.path, "rb") as f:
                return f.read(64).decode("ascii", errors="replace").strip()
        except OSError:
            return ""


# --- 危険な対象ルート（設計 7.2） -------------------------------------------
def _norm(p: str) -> str:
    p = os.path.normcase(os.path.realpath(os.path.abspath(p)))
    return p.rstrip("\\/") or p


def _is_under(path: str, base: str) -> bool:
    path, base = _norm(path), _norm(base)
    if not base:
        return False
    try:
        return os.path.commonpath([path, base]) == base
    except ValueError:  # 別ドライブ
        return False


def _system_dirs() -> list[str]:
    if IS_WINDOWS:
        env = os.environ
        cands = [env.get("SystemRoot") or env.get("WINDIR") or "C:\\Windows",
                 env.get("ProgramFiles") or "C:\\Program Files",
                 env.get("ProgramFiles(x86)") or "C:\\Program Files (x86)",
                 env.get("ProgramW6432") or "",
                 env.get("ProgramData") or "C:\\ProgramData"]
    elif IS_MAC:
        cands = ["/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/opt"]
    else:
        cands = ["/usr", "/bin", "/sbin", "/etc", "/proc", "/sys", "/boot", "/lib", "/var", "/opt"]
    return [c for c in cands if c]


def is_drive_root(path: str) -> bool:
    """ドライブ直下・ボリュームの最上位（C:\\、\\\\server\\share、/、/Volumes/X）。"""
    p = os.path.abspath(path)
    drive, rest = os.path.splitdrive(p)
    if IS_WINDOWS:
        return rest.strip("\\/") == ""
    if p == "/":
        return True
    try:
        return os.path.ismount(p)
    except OSError:
        return False


def root_risks(path: str, home: str | None = None) -> list[dict[str, str]]:
    """対象ルートとして危険な理由の一覧。空なら問題なし。各要素は {code, message}。

    code：drive_root / user_home / users_dir / system_dir / digger_home
    - 第 1・第 2 段階（読むだけ）は警告して続けてよい。第 3 段階（実行）は `execution_blocked` で不可にする。
    """
    out: list[dict[str, str]] = []
    if is_drive_root(path):
        out.append({"code": "drive_root", "message": "ドライブ（ボリューム）の直下が対象になっています"})
    user_home = os.path.expanduser("~")
    if _norm(path) == _norm(user_home):
        out.append({"code": "user_home", "message": "ユーザーフォルダの直下が対象になっています"})
    if _norm(path) == _norm(os.path.dirname(user_home)):
        out.append({"code": "users_dir", "message": "全ユーザーのフォルダ（Users）が対象になっています"})
    for d in _system_dirs():
        if _is_under(path, d):
            out.append({"code": "system_dir", "message": f"Windows やアプリのフォルダ（{d}）の中が対象になっています"})
            break
    if home and (_is_under(path, home) or _is_under(home, path)):
        out.append({"code": "digger_home", "message": "Digger の保存場所と重なっています"})
    return out


def execution_blocked(path: str, home: str | None = None) -> bool:
    """第 3 段階（ファイルの複製・移動・削除）をしてはいけない対象か。"""
    return bool(root_risks(path, home))


def is_inside(base: str, path: str) -> bool:
    """path が base の中（同じ場所を含む）か。`..` とシンボリックリンクを解決してから比べる。

    文字列での比較に加えて、実体（ボリュームとフォルダ ID）でも比べる：大文字小文字を区別しないボリュームでの
    書き方の違い（`Root` と `ROOT`）や、Unicode の正規化の違い（NFC と NFD）で同じフォルダを指す場合も中と判定する。"""
    return _is_under(path, base) or _is_under_by_id(path, base)


def _dir_id(p: str) -> tuple[int, int] | None:
    try:
        st = os.stat(long_path(p))
    except (OSError, ValueError):
        return None
    if not statmod.S_ISDIR(st.st_mode) or not st.st_ino:
        return None
    return (st.st_dev, st.st_ino)


def _is_under_by_id(path: str, base: str) -> bool:
    """path（リンクを解決した後）かその上のフォルダのどれかが、base と同じ実体か（存在する部分だけで判定する）。
    解決前の文字どおりの親をたどると、リンクの手前の親が base に当たってしまうので、解決後だけを見る。"""
    want = _dir_id(base)
    if want is None:
        return False
    d = os.path.realpath(os.path.abspath(path))
    while True:
        if _dir_id(d) == want:
            return True
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return False


def path_problem(path: str | None, base: str, anchor: str) -> str | None:
    """実行で触るパスの検証（隔離先・整理先・重複の写しの置き場・対象のどれにも使う 1 つの関数）。

    - path は絶対パスで、`..`・`.` の要素を持たず、文字どおり base の中（base 自身を含む）。
    - base は anchor（利用者が選んだ対象フォルダか整理先）の中。
    - anchor より下で path より上のフォルダ（base を含む）に、シンボリックリンク・ジャンクション・
      ファイルが 1 つも無い（存在する分だけ調べる。まだ無いフォルダは後で Digger が作る）。
    問題が無ければ None、あれば理由コード（outside_roots / link_in_path）。anchor 自身の実体が実行の初めと
    同じかは呼び出し側が確かめる。path 自身（ファイル）がリンクかは、操作ごとに確かめる。"""
    if not path or not os.path.isabs(path):
        return "outside_roots"
    parts = path.replace("\\", "/").split("/")
    if any(x in ("..", ".") for x in parts[1:]):
        return "outside_roots"

    def n(x: str) -> str:
        x = os.path.normcase(os.path.normpath(x))
        return x.rstrip("\\/") or x
    p, b, a = n(path), n(base), n(anchor)

    def under(x: str, y: str) -> bool:
        return x == y or x.startswith(y if y.endswith(os.sep) else y + os.sep)
    if not under(p, b) or not under(b, a):
        return "outside_roots"
    d = os.path.dirname(path.rstrip("\\/"))
    while n(d) != a and under(n(d), a):
        try:
            st = lstat(d)
        except FileNotFoundError:
            st = None
        except OSError:
            return "link_in_path"
        if st is not None and (is_link_like(st) or not statmod.S_ISDIR(st.st_mode)):
            return "link_in_path"
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


# --- WebView2（Windows） ----------------------------------------------------------
WEBVIEW2_CLIENT_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"


def webview2_version() -> str | None:
    """WebView2 ランタイムの版。Windows 以外、または入っていなければ None。"""
    if sys.platform != "win32":
        return None
    import winreg
    keys = [
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT_GUID}"),
        (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT_GUID}"),
        (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{WEBVIEW2_CLIENT_GUID}"),
    ]
    for hive, key in keys:
        try:
            with winreg.OpenKey(hive, key) as k:
                v, _t = winreg.QueryValueEx(k, "pv")
                if v and v != "0.0.0.0":
                    return str(v)
        except OSError:
            continue
    return None


def message_box(title: str, text: str) -> None:
    """配布版で、画面を出せないときの最後の案内（Windows はメッセージボックス、他は標準エラー）。"""
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
    else:
        import sys as _sys
        print(f"{title}: {text}", file=_sys.stderr)
